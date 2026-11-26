"""Gateway tool contract + Anthropic native tool use. HTTP is mocked: no key, no network."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from core.model_gateway import (
    GenerateRequest,
    Message,
    ModelGateway,
    ProviderCapabilityError,
    ProviderInvalidResponseError,
    ProviderRegistry,
    Role,
    ToolCall,
    ToolDefinition,
    ToolResult,
)
from core.model_gateway.providers import AnthropicProvider, MockProvider, OllamaProvider
from core.tools import WriteFileTool
from main import app
from routers.models import get_model_gateway

from .test_anthropic import Recorder, message_body

TOOL = WriteFileTool().definition()


def tool_use_body(*blocks, text="I'll write the file.", stop_reason="tool_use"):
    content = [{"type": "thinking", "thinking": "", "signature": "sig-1"}]
    if text:
        content.append({"type": "text", "text": text})
    content += list(blocks)
    return message_body(content=content, stop_reason=stop_reason)


def tool_use(call_id="toolu_01", name="write_file", arguments=None):
    return {"type": "tool_use", "id": call_id, "name": name,
            "input": {"path": "a.py", "content": "x = 1"} if arguments is None else arguments}


def request(messages=None, tools=(TOOL,), **kwargs):
    return GenerateRequest(
        provider="anthropic", model="claude-opus-5-5",
        messages=messages or [Message(role=Role.SYSTEM, content="sys"), Message(role=Role.USER, content="hi")],
        tools=list(tools), **kwargs,
    )


def provider(recorder):
    return AnthropicProvider(api_key="k", transport=httpx.MockTransport(recorder))


# --- contract -------------------------------------------------------------------


def test_message_shapes_are_validated():
    with pytest.raises(ValidationError):
        Message(role=Role.TOOL, content="x")  # tool role needs tool_results
    with pytest.raises(ValidationError):
        Message(role=Role.USER, content="x", tool_calls=[ToolCall(id="1", name="t")])
    with pytest.raises(ValidationError):
        Message(role=Role.ASSISTANT, content="x", tool_results=[ToolResult(tool_call_id="1", content="r")])
    with pytest.raises(ValidationError):
        Message(role=Role.USER, content="")
    assert Message(role=Role.ASSISTANT, tool_calls=[ToolCall(id="1", name="t")]).content == ""


def test_tool_names_are_restricted():
    with pytest.raises(ValidationError):
        ToolDefinition(name="rm -rf", description="d", input_schema={})


# --- Anthropic request conversion ------------------------------------------------


def test_text_only_payload_is_unchanged():
    payload = AnthropicProvider.build_payload(request(tools=()))

    assert payload == {
        "model": "claude-opus-5-5",
        "max_tokens": 1024,
        "messages": [{"role": "user", "content": "hi"}],
        "system": "sys",
    }


def test_tool_definitions_are_converted():
    payload = AnthropicProvider.build_payload(request())

    assert payload["tools"] == [
        {"name": "write_file", "description": TOOL.description, "input_schema": TOOL.input_schema}
    ]
    assert payload["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    assert "temperature" not in payload


async def test_tool_use_response_is_parsed():
    recorder = Recorder(httpx.Response(200, json=tool_use_body(tool_use())))
    response = await provider(recorder).generate(request())

    assert response.content == "I'll write the file."
    assert response.tool_calls == [ToolCall(id="toolu_01", name="write_file",
                                            arguments={"path": "a.py", "content": "x = 1"})]
    assert response.finish_reason == "tool_calls"
    assert response._provider_content[0]["type"] == "thinking"


async def test_tool_use_without_text_is_accepted():
    recorder = Recorder(httpx.Response(200, json=tool_use_body(tool_use(), text="")))
    response = await provider(recorder).generate(request())

    assert response.content == ""
    assert len(response.tool_calls) == 1


async def test_tool_results_are_sent_in_anthropic_format():
    recorder = Recorder(httpx.Response(200, json=tool_use_body(tool_use())))
    first = await provider(recorder).generate(request())
    followup = request(messages=[
        Message(role=Role.SYSTEM, content="sys"),
        Message(role=Role.USER, content="hi"),
        first.assistant_message(),
        Message(role=Role.TOOL, tool_results=[
            ToolResult(tool_call_id="toolu_01", content='{"ok": false}', is_error=True)
        ]),
    ])
    recorder.response = httpx.Response(200, json=message_body(text='{"summary": "done"}'))
    await provider(recorder).generate(followup)

    sent = recorder.last_json["messages"]
    assert sent[1] == {"role": "assistant", "content": tool_use_body(tool_use())["content"]}  # verbatim
    assert sent[2] == {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_01", "content": '{"ok": false}', "is_error": True}
    ]}


def test_tool_calls_without_native_content_become_tool_use_blocks():
    payload = AnthropicProvider.build_payload(request(messages=[
        Message(role=Role.USER, content="hi"),
        Message(role=Role.ASSISTANT, content="ok", tool_calls=[ToolCall(id="c1", name="write_file", arguments={"a": 1})]),
        Message(role=Role.TOOL, tool_results=[ToolResult(tool_call_id="c1", content="done")]),
    ]))

    assert payload["messages"][1]["content"] == [
        {"type": "text", "text": "ok"},
        {"type": "tool_use", "id": "c1", "name": "write_file", "input": {"a": 1}},
    ]
    assert "is_error" not in payload["messages"][2]["content"][0]


async def test_gateway_preserves_tool_calls_and_native_content():
    registry = ProviderRegistry()
    registry.register(provider(Recorder(httpx.Response(200, json=tool_use_body(tool_use())))))
    response = await ModelGateway(registry).generate(request())

    assert response.tool_calls[0].id == "toolu_01"
    assert response.assistant_message()._provider_content is not None
    assert "latency_ms" in response.metadata


# --- malformed tool calls -----------------------------------------------------------


@pytest.mark.parametrize(
    ("block", "stop_reason", "tools", "match"),
    [
        (tool_use(call_id=""), "tool_use", (TOOL,), "missing id or name"),
        ({"type": "tool_use", "name": "write_file", "input": {}}, "tool_use", (TOOL,), "missing id or name"),
        (tool_use(name=None), "tool_use", (TOOL,), "missing id or name"),
        (tool_use(arguments="path=a.py"), "tool_use", (TOOL,), "non-object arguments"),
        (tool_use(arguments=["a"]), "tool_use", (TOOL,), "non-object arguments"),
        (tool_use(), "max_tokens", (TOOL,), "cut off by max_tokens"),
        (tool_use(), "tool_use", (), "no tools were offered"),
    ],
    ids=["empty-id", "no-id", "no-name", "string-input", "list-input", "truncated", "unrequested"],
)
async def test_malformed_tool_calls_are_rejected(block, stop_reason, tools, match):
    recorder = Recorder(httpx.Response(200, json=tool_use_body(block, stop_reason=stop_reason)))

    with pytest.raises(ProviderInvalidResponseError, match=match):
        await provider(recorder).generate(request(tools=tools))


# --- unsupported providers -----------------------------------------------------------


@pytest.mark.parametrize("unsupported", [MockProvider()])  # Ollama: per model, see test_openai_ollama.py
async def test_providers_without_tool_support_fail_clearly(unsupported):
    registry = ProviderRegistry()
    registry.register(unsupported)
    gateway = ModelGateway(registry)
    tool_request = request().model_copy(update={"provider": unsupported.name})
    history_request = request(tools=(), messages=[
        Message(role=Role.USER, content="hi"),
        Message(role=Role.TOOL, tool_results=[ToolResult(tool_call_id="1", content="x")]),
    ]).model_copy(update={"provider": unsupported.name})

    for req in (tool_request, history_request):
        with pytest.raises(ProviderCapabilityError, match="does not support tool calling"):
            await gateway.generate(req)
    assert gateway.supports_tools(unsupported.name) is False


def test_generate_endpoint_tool_support():
    registry = ProviderRegistry()
    registry.register(MockProvider())
    registry.register(provider(Recorder(httpx.Response(200, json=tool_use_body(tool_use())))))
    app.dependency_overrides[get_model_gateway] = lambda: ModelGateway(registry)
    tools = [TOOL.model_dump()]
    body = {"model": "m", "messages": [{"role": "user", "content": "hi"}], "tools": tools}
    try:
        with TestClient(app) as client:
            unsupported = client.post("/api/v1/models/generate", json={**body, "provider": "mock"})
            supported = client.post("/api/v1/models/generate", json={**body, "provider": "anthropic"})
            text_only = client.post("/api/v1/models/generate",
                                    json={"provider": "mock", "model": "m", "messages": body["messages"]})
    finally:
        app.dependency_overrides.clear()

    assert unsupported.status_code == 400
    assert unsupported.json()["error"]["code"] == "provider_capability_unsupported"
    assert supported.status_code == 200
    data = supported.json()
    assert data["tool_calls"][0]["name"] == "write_file"  # requested only, never executed
    assert "provider_content" not in json.dumps(data) and "signature" not in json.dumps(data)
    assert text_only.status_code == 200 and text_only.json()["tool_calls"] == []
