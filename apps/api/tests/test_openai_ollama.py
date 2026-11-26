"""OpenAI and Ollama providers over mocked HTTP: no keys, no network."""

import json

import httpx
import pytest

from core.model_gateway import (
    GenerateRequest,
    Message,
    ModelGateway,
    ProviderAuthenticationError,
    ProviderBadRequestError,
    ProviderCapabilityError,
    ProviderError,
    ProviderInvalidResponseError,
    ProviderRateLimitError,
    ProviderRefusalError,
    ProviderRegistry,
    ProviderTimeoutError,
    ProviderUnavailableError,
    ResponseFormat,
    Role,
    ToolCall,
    ToolResult,
)
from core.model_gateway.providers import OllamaProvider, OpenAIProvider
from core.tools import WriteFileTool

KEY = "sk-openai-test-SECRET"
TOOL = WriteFileTool().definition()


class Recorder:
    def __init__(self, response=None, exc=None):
        self.response, self.exc, self.requests = response, exc, []

    def __call__(self, request):
        self.requests.append(request)
        if self.exc:
            raise self.exc
        return self.response

    @property
    def body(self):
        return json.loads(self.requests[-1].content)


def chat(content="hello", tool_calls=None, finish="stop", **extra):
    message = {"role": "assistant", "content": content, **({"tool_calls": tool_calls} if tool_calls else {})}
    return {"id": "chatcmpl-1", "model": "gpt-test", "choices": [{"message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3}, **extra}


def request(provider="openai", tools=(), **kwargs):
    return GenerateRequest(provider=provider, model="m", tools=list(tools), messages=[
        Message(role=Role.SYSTEM, content="Be terse. Answer in JSON."), Message(role=Role.USER, content="hi")], **kwargs)


def openai(recorder):
    return OpenAIProvider(api_key=KEY, transport=httpx.MockTransport(recorder))


# --- OpenAI ---------------------------------------------------------------------------


async def test_openai_text_response():
    recorder = Recorder(httpx.Response(200, json=chat()))
    response = await openai(recorder).generate(request())

    assert (response.content, response.model, response.finish_reason) == ("hello", "gpt-test", "stop")
    assert (response.usage.input_tokens, response.usage.output_tokens) == (12, 3)
    sent = recorder.requests[0]
    assert sent.url.path == "/v1/chat/completions"
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    assert recorder.body["messages"][0] == {"role": "system", "content": "Be terse. Answer in JSON."}


async def test_openai_json_mode_and_tools_payload():
    recorder = Recorder(httpx.Response(200, json=chat("{}")))
    await openai(recorder).generate(request(tools=[TOOL], response_format=ResponseFormat.JSON))

    body = recorder.body
    assert body["response_format"] == {"type": "json_object"}
    assert body["tools"] == [{"type": "function", "function": {
        "name": "write_file", "description": TOOL.description, "parameters": TOOL.input_schema}}]
    assert body["parallel_tool_calls"] is False


async def test_openai_tool_call_roundtrip():
    call = {"id": "call_1", "type": "function", "function": {"name": "write_file", "arguments": '{"path": "a.py", "content": "x"}'}}
    recorder = Recorder(httpx.Response(200, json=chat(None, [call], "tool_calls")))
    first = await openai(recorder).generate(request(tools=[TOOL]))

    assert first.tool_calls == [ToolCall(id="call_1", name="write_file", arguments={"path": "a.py", "content": "x"})]
    assert first.finish_reason == "tool_calls" and first.content == ""

    payload = OpenAIProvider.build_payload(request(tools=[TOOL]).model_copy(update={"messages": [
        Message(role=Role.USER, content="hi"),
        first.assistant_message(),
        Message(role=Role.TOOL, tool_results=[ToolResult(tool_call_id="call_1", content='{"ok": true}')]),
    ]}))
    assert payload["messages"][1] == {"role": "assistant", "content": None, "tool_calls": [
        {"id": "call_1", "type": "function", "function": {"name": "write_file", "arguments": '{"path": "a.py", "content": "x"}'}}]}
    assert payload["messages"][2] == {"role": "tool", "tool_call_id": "call_1", "content": '{"ok": true}'}


@pytest.mark.parametrize(
    ("calls", "finish", "tools", "match"),
    [
        ([{"id": "c", "function": {"name": "write_file", "arguments": "{not json"}}], "tool_calls", True, "not valid JSON"),
        ([{"id": "c", "function": {"name": "write_file", "arguments": "[1]"}}], "tool_calls", True, "non-object"),
        ([{"function": {"name": "write_file", "arguments": "{}"}}], "tool_calls", True, "malformed"),
        ([{"id": "c", "function": {"name": "write_file", "arguments": "{}"}}], "length", True, "cut off"),
        ([{"id": "c", "function": {"name": "write_file", "arguments": "{}"}}], "tool_calls", False, "no tools were offered"),
    ],
)
async def test_openai_malformed_tool_calls(calls, finish, tools, match):
    recorder = Recorder(httpx.Response(200, json=chat(None, calls, finish)))
    with pytest.raises(ProviderInvalidResponseError, match=match):
        await openai(recorder).generate(request(tools=[TOOL] if tools else []))


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, ProviderAuthenticationError), (403, ProviderAuthenticationError), (429, ProviderRateLimitError),
     (400, ProviderBadRequestError), (404, ProviderBadRequestError), (500, ProviderError)],
)
async def test_openai_http_errors_never_echo_the_key(status, error):
    recorder = Recorder(httpx.Response(status, json={"error": {"message": f"bad things {KEY}"}},
                                       headers={"retry-after": "7"}))
    with pytest.raises(error) as info:
        await openai(recorder).generate(request())
    if status in (401, 403):
        assert KEY not in info.value.message
    if status == 429:
        assert info.value.retry_after == "7"


async def test_openai_refusal_timeout_and_empty():
    with pytest.raises(ProviderRefusalError):
        await openai(Recorder(httpx.Response(200, json={"choices": [{"message": {"refusal": "no", "content": None}}]}))).generate(request())
    with pytest.raises(ProviderTimeoutError):
        await openai(Recorder(exc=httpx.ReadTimeout("slow"))).generate(request())
    with pytest.raises(ProviderInvalidResponseError):
        await openai(Recorder(httpx.Response(200, json={"choices": []}))).generate(request())
    with pytest.raises(ProviderInvalidResponseError):
        await openai(Recorder(httpx.Response(200, text="<html>"))).generate(request())


def test_openai_repr_hides_key():
    assert KEY not in repr(OpenAIProvider(api_key=KEY))


# --- Ollama -----------------------------------------------------------------------------


def ollama(recorder):
    return OllamaProvider(base_url="http://ollama:11434", transport=httpx.MockTransport(recorder))


async def test_ollama_chat():
    recorder = Recorder(httpx.Response(200, json={
        "model": "llama3.2", "message": {"role": "assistant", "content": '{"a": 1}'},
        "done_reason": "stop", "prompt_eval_count": 20, "eval_count": 5}))
    response = await ollama(recorder).generate(request("ollama", response_format=ResponseFormat.JSON))

    assert (response.content, response.model, response.finish_reason) == ('{"a": 1}', "llama3.2", "stop")
    assert (response.usage.input_tokens, response.usage.output_tokens) == (20, 5)
    # First the model's context length is looked up (/api/show), then the chat call.
    assert [r.url.path for r in recorder.requests] == ["/api/show", "/api/chat"]
    assert recorder.body["format"] == "json" and recorder.body["stream"] is False
    assert recorder.body["options"]["num_ctx"] == 16_384  # show reply had no model_info: configured value


async def test_ollama_context_window_is_capped_per_model():
    def handler(request):
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"model_info": {"llama.context_length": 8192}})
        return httpx.Response(200, json={"message": {"content": "ok"}, "done_reason": "stop"})
    calls = []
    provider = OllamaProvider(base_url="http://ollama:11434", num_ctx=16_384,
                              transport=httpx.MockTransport(lambda r: calls.append(r) or handler(r)))
    assert await provider.context_window("m") == 8192  # request() uses model "m"
    await provider.generate(request("ollama"))
    await provider.generate(request("ollama"))
    chats = [json.loads(c.content) for c in calls if c.url.path == "/api/chat"]
    assert [c["options"]["num_ctx"] for c in chats] == [8192, 8192]
    assert sum(c.url.path == "/api/show" for c in calls) == 1  # cached per model
    assert await OllamaProvider(num_ctx=4096, transport=httpx.MockTransport(handler)).context_window("m") == 4096


async def test_ollama_errors():
    missing = Recorder(httpx.Response(404, json={"error": "model 'x' not found"}))
    with pytest.raises(ProviderBadRequestError, match="ollama pull m"):
        await ollama(missing).generate(request("ollama"))
    with pytest.raises(ProviderUnavailableError, match="Is Ollama running"):
        await ollama(Recorder(exc=httpx.ConnectError("refused"))).generate(request("ollama"))
    with pytest.raises(ProviderInvalidResponseError):
        await ollama(Recorder(httpx.Response(200, json={"message": {"content": ""}}))).generate(request("ollama"))


async def test_ollama_list_models():
    recorder = Recorder(httpx.Response(200, json={"models": [{"name": "qwen2.5"}, {"name": "llama3.2"}]}))
    assert await ollama(recorder).list_models() == ["llama3.2", "qwen2.5"]
    assert await ollama(Recorder(exc=httpx.ConnectError("x"))).list_models() is None


def ollama_with(show, chat):
    """Ollama double: /api/show answers ``show``, /api/chat answers ``chat`` (a list consumed in order)."""
    seen = []

    def handler(req):
        seen.append(req)
        if req.url.path == "/api/show":
            return httpx.Response(200, json=show)
        return httpx.Response(200, json=chat.pop(0))
    return OllamaProvider(base_url="http://ollama:11434", transport=httpx.MockTransport(handler)), seen


async def test_ollama_tool_support_is_per_model():
    with_tools, _ = ollama_with({"capabilities": ["completion", "tools"]}, [])
    without, _ = ollama_with({"capabilities": ["completion"]}, [])
    old_server, _ = ollama_with({"model_info": {}}, [])
    for provider, expected in ((with_tools, True), (without, False), (old_server, False)):
        registry = ProviderRegistry()
        registry.register(provider)
        assert await ModelGateway(registry).tools_supported("ollama", "m") is expected
    unreachable = ollama(Recorder(exc=httpx.ConnectError("refused")))
    assert await unreachable.model_supports_tools("m") is False


async def test_ollama_tool_calls_round_trip():
    provider, seen = ollama_with({"capabilities": ["tools"]}, [
        {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "write_file", "arguments": {"path": "a.txt", "content": "hi"}}},
            {"function": {"name": "read_file", "arguments": '{"path": "b.txt"}'}},  # JSON string variant
        ]}, "done_reason": "stop"},
        {"message": {"role": "assistant", "content": '{"status": "completed", "summary": "s", "output": "o"}'},
         "done_reason": "stop"},
    ])
    first = await provider.generate(request("ollama", tools=[TOOL], response_format=ResponseFormat.JSON))
    assert [(c.id, c.name, c.arguments) for c in first.tool_calls] == [
        ("call_0", "write_file", {"path": "a.txt", "content": "hi"}),
        ("call_1", "read_file", {"path": "b.txt"}),
    ]
    assert first.finish_reason == "tool_calls" and first.content == ""
    body = json.loads(next(r for r in seen if r.url.path == "/api/chat").content)
    assert body["tools"][0]["function"]["name"] == TOOL.name and "format" not in body  # no JSON mode with tools

    followup = GenerateRequest(provider="ollama", model="m", tools=[TOOL], messages=[
        Message(role=Role.USER, content="go"),
        first.assistant_message(),
        Message(role=Role.TOOL, tool_results=[ToolResult(tool_call_id="call_0", content='{"ok": true}'),
                                              ToolResult(tool_call_id="call_1", content="text")]),
    ])
    final = await provider.generate(followup)
    assert final.tool_calls == [] and "completed" in final.content
    sent = json.loads([r for r in seen if r.url.path == "/api/chat"][-1].content)["messages"]
    assert sent[1]["tool_calls"][0]["function"] == {"name": "write_file", "arguments": {"path": "a.txt", "content": "hi"}}
    assert [(m["role"], m["tool_name"]) for m in sent[2:]] == [("tool", "write_file"), ("tool", "read_file")]


async def test_ollama_malformed_tool_calls_are_rejected():
    for bad in ([{"function": {"arguments": {}}}], [{"function": {"name": "x", "arguments": "{nope"}}],
                [{"function": {"name": "x", "arguments": [1]}}], "nope"):
        provider, _ = ollama_with({}, [{"message": {"content": "", "tool_calls": bad}}])
        with pytest.raises(ProviderInvalidResponseError):
            await provider.generate(request("ollama", tools=[TOOL]))
    provider, _ = ollama_with({}, [{"message": {"content": "", "tool_calls": [{"function": {"name": "x"}}]}}])
    with pytest.raises(ProviderInvalidResponseError, match="no tools were offered"):
        await provider.generate(request("ollama"))
