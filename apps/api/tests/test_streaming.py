"""Streaming: providers (via httpx.MockTransport, never the real APIs), the gateway,
the chat service and the SSE chat endpoint."""

import json

import httpx
import pytest

from core.chat import ChatService, Conversation
from core.model_gateway import (
    GenerateRequest,
    Message,
    ModelGateway,
    ProviderAuthenticationError,
    ProviderBadRequestError,
    ProviderCapabilityError,
    ProviderError,
    ProviderInvalidResponseError,
    ProviderRefusalError,
    ProviderRegistry,
    Role,
)
from core.model_gateway.providers import AnthropicProvider, MockProvider, OllamaProvider, OpenAIProvider
from core.tools import WriteFileTool
from main import app

from .conftest import ExplodingProvider, ScriptedProvider
from .test_projects_chat import client, chat_stub, new_chat, stub  # noqa: F401  (fixtures)

KEY = "sk-test-SECRET"


def req(provider: str, model: str = "m", **kwargs) -> GenerateRequest:
    return GenerateRequest(provider=provider, model=model, messages=[
        Message(role=Role.SYSTEM, content="Be terse."), Message(role=Role.USER, content="hi")], **kwargs)


async def collect(gen):
    deltas, done = [], None
    async for event in gen:
        if event.type == "delta":
            deltas.append(event.text)
        else:
            done = event.response
    return deltas, done


def streaming(body: str | bytes, status: int = 200, content_type: str = "text/event-stream", seen: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, content=body if isinstance(body, bytes) else body.encode(),
                              headers={"content-type": content_type})
    return httpx.MockTransport(handler)


def sse(*events: tuple[str | None, object]) -> str:
    out = []
    for name, data in events:
        out.append((f"event: {name}\n" if name else "") + f"data: {data if isinstance(data, str) else json.dumps(data)}\n\n")
    return "".join(out)


# --- gateway -------------------------------------------------------------------


async def test_gateway_streams_and_normalizes_the_final_response():
    mock = MockProvider()
    mock.stream_delay = 0
    reg = ProviderRegistry()
    reg.register(mock)
    deltas, done = await collect(ModelGateway(reg).stream(req("mock")))
    assert len(deltas) > 1 and "".join(deltas) == done.content == "Mock response to: hi"
    assert done.provider == "mock" and done.metadata["streamed"] is True and "latency_ms" in done.metadata


async def test_providers_without_native_streaming_yield_one_delta(registry):
    scripted = registry.get("scripted")
    assert isinstance(scripted, ScriptedProvider)
    scripted.content = "whole answer"
    deltas, done = await collect(ModelGateway(registry).stream(req("scripted")))
    assert deltas == ["whole answer"] and done.content == "whole answer" and done.metadata["streamed"] is False


async def test_gateway_stream_rejects_tools_and_wraps_raw_errors(registry):
    gateway = ModelGateway(registry)
    with pytest.raises(ProviderCapabilityError):
        await collect(gateway.stream(req("mock", tools=[WriteFileTool().definition()])))
    with pytest.raises(ProviderError) as raised:
        await collect(gateway.stream(req("exploding")))
    assert type(raised.value) is ProviderError and "RuntimeError" in raised.value.message


# --- ollama (NDJSON) -----------------------------------------------------------------


def ollama(transport) -> OllamaProvider:
    return OllamaProvider(base_url="http://ollama:11434", transport=transport)


async def test_ollama_stream():
    lines = [
        {"model": "llama3.2:3b", "message": {"role": "assistant", "content": "Hel"}, "done": False},
        {"model": "llama3.2:3b", "message": {"role": "assistant", "content": "lo"}, "done": False},
        {"model": "llama3.2:3b", "message": {"role": "assistant", "content": ""}, "done": True,
         "done_reason": "stop", "prompt_eval_count": 11, "eval_count": 2},
    ]
    seen: list = []
    body = "\n".join(json.dumps(line) for line in lines) + "\n"
    deltas, done = await collect(ollama(streaming(body, content_type="application/x-ndjson", seen=seen)).stream(req("ollama")))
    assert deltas == ["Hel", "lo"] and done.content == "Hello"
    assert (done.usage.input_tokens, done.usage.output_tokens, done.finish_reason) == (11, 2, "stop")
    chat = next(json.loads(r.content) for r in seen if r.url.path == "/api/chat")
    assert chat["stream"] is True and chat["options"]["num_ctx"] > 0


async def test_ollama_stream_errors():
    missing = streaming(json.dumps({"error": "model 'x' not found"}), status=404, content_type="application/json")
    with pytest.raises(ProviderBadRequestError, match="ollama pull m"):
        await collect(ollama(missing).stream(req("ollama")))
    mid_stream = streaming(json.dumps({"message": {"content": "a"}, "done": False}) + "\n" + json.dumps({"error": "boom"}) + "\n")
    with pytest.raises(ProviderError, match="boom"):
        await collect(ollama(mid_stream).stream(req("ollama")))
    cut_off = streaming(json.dumps({"message": {"content": "a"}, "done": False}) + "\n")
    with pytest.raises(ProviderInvalidResponseError, match="ended"):
        await collect(ollama(cut_off).stream(req("ollama")))

    def refuse(request):
        raise httpx.ConnectError("refused")
    with pytest.raises(ProviderError, match="Could not connect"):
        await collect(ollama(httpx.MockTransport(refuse)).stream(req("ollama")))


# --- openai (SSE) ----------------------------------------------------------------------


def openai(transport) -> OpenAIProvider:
    return OpenAIProvider(api_key=KEY, transport=transport)


async def test_openai_stream():
    seen: list = []
    body = sse(
        (None, {"model": "gpt-test", "choices": [{"delta": {"role": "assistant", "content": ""}}]}),
        (None, {"model": "gpt-test", "choices": [{"delta": {"content": "Hi "}}]}),
        (None, {"model": "gpt-test", "choices": [{"delta": {"content": "there"}, "finish_reason": "stop"}]}),
        (None, {"model": "gpt-test", "choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 2}}),
        (None, "[DONE]"),
    )
    deltas, done = await collect(openai(streaming(body, seen=seen)).stream(req("openai")))
    assert deltas == ["Hi ", "there"] and done.content == "Hi there" and done.model == "gpt-test"
    assert (done.usage.input_tokens, done.usage.output_tokens, done.finish_reason) == (9, 2, "stop")
    sent = json.loads(seen[0].content)
    assert sent["stream"] is True and sent["stream_options"] == {"include_usage": True}


async def test_openai_stream_errors_never_leak_the_key():
    with pytest.raises(ProviderAuthenticationError) as raised:
        await collect(openai(streaming(json.dumps({"error": {"message": f"bad key {KEY}"}}), status=401)).stream(req("openai")))
    assert KEY not in raised.value.message
    refusal = sse((None, {"choices": [{"delta": {"refusal": "no"}}]}), (None, "[DONE]"))
    with pytest.raises(ProviderRefusalError):
        await collect(openai(streaming(refusal)).stream(req("openai")))


# --- anthropic (SSE) ---------------------------------------------------------------------


def anthropic(transport) -> AnthropicProvider:
    return AnthropicProvider(api_key=KEY, transport=transport, refusal_fallback=True)


def anthropic_events(*middle, stop_reason="end_turn", stop_details=None):
    delta = {"stop_reason": stop_reason, **({"stop_details": stop_details} if stop_details else {})}
    return sse(
        ("message_start", {"type": "message_start", "message": {"id": "msg_1", "model": "claude-opus-5-5",
                                                                 "usage": {"input_tokens": 20, "output_tokens": 1}}}),
        ("ping", {"type": "ping"}),
        *middle,
        ("message_delta", {"type": "message_delta", "delta": delta, "usage": {"output_tokens": 6}}),
        ("message_stop", {"type": "message_stop"}),
    )


def text_delta(text, kind="text_delta", field="text"):
    return ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": kind, field: text}})


async def test_anthropic_stream_skips_thinking_and_reports_usage():
    seen: list = []
    body = anthropic_events(text_delta("hmm", "thinking_delta", "thinking"), text_delta("Hello"), text_delta(" world"))
    deltas, done = await collect(anthropic(streaming(body, seen=seen)).stream(req("anthropic", model="claude-opus-5-5")))
    assert deltas == ["Hello", " world"] and done.content == "Hello world"
    assert (done.usage.input_tokens, done.usage.output_tokens, done.finish_reason) == (20, 6, "stop")
    sent = json.loads(seen[0].content)
    assert sent["stream"] is True and "temperature" not in sent and "fallbacks" not in sent
    assert seen[0].headers["anthropic-version"] == "2026-10-21"


async def test_anthropic_stream_refusal_and_errors():
    refused = anthropic_events(text_delta("I"), stop_reason="refusal", stop_details={"category": "cyber"})
    with pytest.raises(ProviderRefusalError, match="cyber"):
        await collect(anthropic(streaming(refused)).stream(req("anthropic")))
    overloaded = sse(("error", {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}))
    with pytest.raises(ProviderError, match="overloaded_error"):
        await collect(anthropic(streaming(overloaded)).stream(req("anthropic")))
    with pytest.raises(ProviderAuthenticationError):
        await collect(anthropic(streaming('{"type":"error"}', status=401, content_type="application/json")).stream(req("anthropic")))


# --- chat service --------------------------------------------------------------------------


async def test_chat_stream_saves_the_finished_turn(registry):
    saved = []
    conv = Conversation(provider="mock", model="mock-model")
    registry.get("mock").stream_delay = 0
    events = [e async for e in ChatService().begin_stream(conv, "ping", ModelGateway(registry), saved.append)]
    assert [e["type"] for e in events][-1] == "done" and len(events) > 2
    assert saved == [conv] and [m.role for m in conv.messages] == ["user", "assistant"]
    assert conv.messages[1].content == "".join(e["text"] for e in events[:-1]) and not conv.messages[1].stopped


async def test_chat_stream_stopped_early_keeps_the_partial_reply(registry):
    saved = []
    service = ChatService()
    conv = Conversation(provider="mock", model="mock-model")
    registry.get("mock").stream_delay = 0
    events = service.begin_stream(conv, "one two three four", ModelGateway(registry), saved.append)
    first = await anext(events)
    await events.aclose()  # what a client disconnect does
    assert saved == [conv] and conv.messages[1].stopped and conv.messages[1].content == first["text"]
    assert conv.conversation_id not in service._busy


async def test_chat_stream_stop_before_any_text_and_errors_store_nothing(registry):
    saved = []
    service = ChatService()
    conv = Conversation(provider="exploding", model="m")
    with pytest.raises(ProviderError):
        _ = [e async for e in service.begin_stream(conv, "hi", ModelGateway(registry), saved.append)]
    assert saved == [] and conv.messages == [] and not service._busy

    quiet = Conversation(provider="mock", model="mock-model")
    events = service.begin_stream(quiet, "hi", ModelGateway(registry), saved.append)
    await events.aclose()
    assert saved == [] and quiet.messages == [] and not service._busy


# --- SSE endpoint -------------------------------------------------------------------------------


def parse_sse(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = block.split("\n")
        name = next(line[6:].strip() for line in lines if line.startswith("event:"))
        out.append((name, json.loads("\n".join(line[5:].lstrip() for line in lines if line.startswith("data:")))))
    return out


def test_stream_endpoint_sends_deltas_then_the_saved_conversation(client):  # noqa: F811
    conv = client.post("/api/v1/chat/conversations", json={"provider": "mock", "model": "mock-model"}).json()
    cid = conv["conversation_id"]
    response = client.post(f"/api/v1/chat/conversations/{cid}/messages/stream", json={"content": "stream me please"})
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(response.text)
    assert {name for name, _ in events[:-1]} == {"delta"} and events[-1][0] == "done"
    final = events[-1][1]
    assert final["messages"][-1]["content"] == "".join(d["text"] for _, d in events[:-1])
    assert client.get(f"/api/v1/chat/conversations/{cid}").json()["messages"] == final["messages"]


def test_stream_endpoint_errors(client):  # noqa: F811
    conv = new_chat(client)
    cid = conv["conversation_id"]
    client.patch(f"/api/v1/chat/conversations/{cid}", json={"provider": "exploding"})
    events = parse_sse(client.post(f"/api/v1/chat/conversations/{cid}/messages/stream", json={"content": "hi"}).text)
    assert events == [("error", {"error": {"code": "provider_error", "provider": "exploding",
                                           "message": "Provider 'exploding' failed: RuntimeError"}})]
    assert client.get(f"/api/v1/chat/conversations/{cid}").json()["messages"] == []

    missing = client.post("/api/v1/chat/conversations/nope/messages/stream", json={"content": "x"})
    assert missing.status_code == 404
    assert client.post(f"/api/v1/chat/conversations/{cid}/messages/stream", json={"content": ""}).status_code == 422
    app.state.chat_service._busy.add(cid)
    try:
        busy = client.post(f"/api/v1/chat/conversations/{cid}/messages/stream", json={"content": "x"})
        assert busy.status_code == 409 and busy.json()["error"]["code"] == "conversation_busy"
    finally:
        app.state.chat_service._busy.discard(cid)


def test_mock_is_still_identified_as_a_demo():
    assert MockProvider.kind == "demo" and "Demonstration" in MockProvider.notes
    assert ExplodingProvider.supports_streaming is False
