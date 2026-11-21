"""AnthropicProvider tests. All HTTP is mocked with httpx.MockTransport: no key, no network."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from core.model_gateway import (
    Message,
    ModelGateway,
    ProviderAuthenticationError,
    ProviderBadRequestError,
    ProviderError,
    ProviderInvalidResponseError,
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderRefusalError,
    ProviderRegistry,
    ProviderTimeoutError,
    ResponseFormat,
    Role,
)
from core.model_gateway.providers import AnthropicProvider
from core.model_gateway.providers.anthropic import API_VERSION, FALLBACK_BETA
from main import app
from routers.models import get_model_gateway

from .conftest import make_request

API_KEY = "sk-ant-test-SECRET-123"


def message_body(text='{"ok": true}', **overrides):
    body = {
        "id": "msg_01",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": text},
        ],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 120, "output_tokens": 45},
    }
    body.update(overrides)
    return body


class Recorder:
    """MockTransport handler that records requests and replays a canned response."""

    def __init__(self, response=None, exc=None):
        self.response = response or httpx.Response(200, json=message_body())
        self.exc = exc
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.exc:
            raise self.exc
        return self.response

    @property
    def last_json(self):
        return json.loads(self.requests[-1].content)


def provider_for(recorder, **kwargs):
    kwargs.setdefault("api_key", API_KEY)
    return AnthropicProvider(transport=httpx.MockTransport(recorder), **kwargs)


def request(model="claude-opus-5-5", **overrides):
    return make_request(provider="anthropic", model=model, **overrides)


# --- success path -----------------------------------------------------------------


async def test_success_normalizes_response():
    recorder = Recorder(httpx.Response(200, json=message_body(), headers={"request-id": "req_9"}))
    response = await provider_for(recorder).generate(request())

    assert response.provider == "anthropic"
    assert response.model == "claude-opus-5-5"
    assert response.content == '{"ok": true}'  # thinking block skipped
    assert response.finish_reason == "stop"
    assert response.usage.input_tokens == 120
    assert response.usage.output_tokens == 45
    assert response.metadata["id"] == "msg_01"
    assert response.metadata["request_id"] == "req_9"
    assert response.metadata["stop_reason"] == "end_turn"
    assert response.metadata["ignored_parameters"] == ["temperature"]


async def test_request_url_headers_and_payload():
    recorder = Recorder()
    await provider_for(recorder).generate(request(max_tokens=777, temperature=0.3))

    sent = recorder.requests[-1]
    assert sent.method == "POST"
    assert str(sent.url) == "https://api.anthropic.com/v1/messages"
    assert sent.headers["x-api-key"] == API_KEY
    assert sent.headers["anthropic-version"] == API_VERSION
    assert sent.headers["content-type"] == "application/json"

    body = recorder.last_json
    assert body["model"] == "claude-opus-5-5"
    assert body["max_tokens"] == 777
    assert body["messages"] == [{"role": "user", "content": "hello there"}]
    # Sampling parameters are rejected by the API version we send.
    assert "temperature" not in body
    # JSON mode is prompt-driven for Anthropic: no extra request fields.
    assert "response_format" not in body


async def test_system_prompts_are_lifted_and_joined():
    recorder = Recorder()
    await provider_for(recorder).generate(
        request(
            messages=[
                Message(role=Role.SYSTEM, content="Rule one."),
                Message(role=Role.USER, content="Hi"),
                Message(role=Role.ASSISTANT, content="Hello"),
                Message(role=Role.SYSTEM, content="Rule two."),
                Message(role=Role.USER, content="Plan it"),
            ],
            response_format=ResponseFormat.JSON,
        )
    )

    body = recorder.last_json
    assert body["system"] == "Rule one.\n\nRule two."
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]


async def test_no_system_field_without_system_messages():
    recorder = Recorder()
    await provider_for(recorder).generate(
        request(messages=[Message(role=Role.USER, content="Hi")])
    )

    assert "system" not in recorder.last_json


async def test_refusal_fallback_enabled_for_supported_models_only():
    recorder = Recorder()
    provider = provider_for(recorder)

    await provider.generate(request(model="claude-opus-5-5"))
    assert recorder.last_json["fallbacks"] == "default"
    assert recorder.requests[-1].headers["anthropic-beta"] == FALLBACK_BETA

    await provider.generate(request(model="claude-haiku-5-5"))
    assert "fallbacks" not in recorder.last_json
    assert "anthropic-beta" not in recorder.requests[-1].headers


async def test_refusal_fallback_can_be_disabled(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_REFUSAL_FALLBACK", "false")
    recorder = Recorder()
    await AnthropicProvider(api_key=API_KEY, transport=httpx.MockTransport(recorder)).generate(request())

    assert "fallbacks" not in recorder.last_json


async def test_fallback_block_and_served_model_reported():
    body = message_body(model="claude-opus-5")
    body["content"].insert(0, {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-opus-5"}})
    response = await provider_for(Recorder(httpx.Response(200, json=body))).generate(request())

    assert response.model == "claude-opus-5"
    assert response.metadata["fallback_used"] is True


async def test_usage_includes_cache_tokens_with_breakdown():
    usage = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 1000}
    response = await provider_for(Recorder(httpx.Response(200, json=message_body(usage=usage)))).generate(request())

    assert response.usage.input_tokens == 1110
    assert response.metadata["cache_creation_input_tokens"] == 100
    assert response.metadata["cache_read_input_tokens"] == 1000


@pytest.mark.parametrize(
    "usage",
    [None, {}, {"input_tokens": "12", "output_tokens": 3}, {"input_tokens": -1, "output_tokens": 3}],
)
async def test_invalid_usage_is_tolerated_and_flagged(usage):
    body = message_body()
    body["usage"] = usage
    response = await provider_for(Recorder(httpx.Response(200, json=body))).generate(request())

    assert response.content == '{"ok": true}'
    assert response.usage.input_tokens == 0
    assert response.usage.output_tokens == 0
    assert response.metadata["usage_invalid"] is True


async def test_max_tokens_stop_reason_maps_to_length():
    body = message_body(stop_reason="max_tokens")
    response = await provider_for(Recorder(httpx.Response(200, json=body))).generate(request())

    assert response.finish_reason == "length"


async def test_base_url_override(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://proxy.internal/anthropic/")
    recorder = Recorder()
    await AnthropicProvider(api_key=API_KEY, transport=httpx.MockTransport(recorder)).generate(request())

    assert str(recorder.requests[-1].url) == "https://proxy.internal/anthropic/v1/messages"


@pytest.mark.parametrize(("raw", "expected"), [("", 180.0), ("45", 45.0), ("nope", 180.0), ("-3", 180.0)])
def test_timeout_from_env(monkeypatch, raw, expected):
    monkeypatch.setenv("ANTHROPIC_TIMEOUT_SECONDS", raw)

    assert AnthropicProvider(api_key=API_KEY).timeout == expected


# --- configuration ----------------------------------------------------------------


async def test_missing_api_key_makes_no_request(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    recorder = Recorder()
    provider = AnthropicProvider(transport=httpx.MockTransport(recorder))

    with pytest.raises(ProviderNotConfiguredError):
        await provider.generate(request())
    assert recorder.requests == []


def test_repr_never_contains_key():
    assert API_KEY not in repr(AnthropicProvider(api_key=API_KEY))


# --- HTTP errors --------------------------------------------------------------------


def error_response(status, error_type, message, headers=None):
    return httpx.Response(
        status,
        json={"type": "error", "error": {"type": error_type, "message": message}, "request_id": "req_x"},
        headers={"request-id": "req_x", **(headers or {})},
    )


@pytest.mark.parametrize("status", [401, 403])
async def test_authentication_failure(status):
    response = error_response(status, "authentication_error", f"invalid x-api-key {API_KEY}")

    with pytest.raises(ProviderAuthenticationError) as exc_info:
        await provider_for(Recorder(response)).generate(request())

    message = exc_info.value.message
    assert f"HTTP {status}" in message
    assert "req_x" in message
    assert API_KEY not in message  # upstream detail is never echoed for auth errors


async def test_rate_limit_carries_retry_after():
    response = error_response(429, "rate_limit_error", "Too many requests", {"retry-after": "17"})

    with pytest.raises(ProviderRateLimitError) as exc_info:
        await provider_for(Recorder(response)).generate(request())
    assert exc_info.value.retry_after == "17"


@pytest.mark.parametrize(
    ("status", "error_type", "message"),
    [
        (400, "invalid_request_error", "max_tokens: too large"),
        (404, "not_found_error", "model: claude-nope"),
        (413, "request_too_large", "Request exceeds the maximum size"),
    ],
)
async def test_client_side_errors_are_bad_requests(status, error_type, message):
    with pytest.raises(ProviderBadRequestError) as exc_info:
        await provider_for(Recorder(error_response(status, error_type, message))).generate(request())

    assert message in exc_info.value.message
    assert error_type in exc_info.value.message


async def test_billing_error_is_configuration_problem():
    with pytest.raises(ProviderNotConfiguredError):
        await provider_for(Recorder(error_response(402, "billing_error", "Credit balance too low"))).generate(request())


@pytest.mark.parametrize(
    ("status", "expected"),
    [(500, "HTTP 500 api_error"), (529, "overloaded"), (503, "HTTP 503")],
)
async def test_server_errors(status, expected):
    response = error_response(status, "api_error", "Internal") if status == 500 else httpx.Response(status, text="oops")

    with pytest.raises(ProviderError) as exc_info:
        await provider_for(Recorder(response)).generate(request())

    assert type(exc_info.value) is ProviderError
    assert expected in exc_info.value.message


async def test_connection_failure():
    recorder = Recorder(exc=httpx.ConnectError("connection refused"))

    with pytest.raises(ProviderError) as exc_info:
        await provider_for(recorder).generate(request())
    assert "ConnectError" in exc_info.value.message


async def test_timeout():
    recorder = Recorder(exc=httpx.ReadTimeout("timed out"))

    with pytest.raises(ProviderTimeoutError) as exc_info:
        await provider_for(recorder, timeout=12).generate(request())
    assert "12s" in exc_info.value.message


# --- malformed responses ---------------------------------------------------------


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>gateway</html>"),
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(200, json={"id": "msg", "usage": {}}),
        httpx.Response(200, json=message_body(content="text, not a list")),
    ],
    ids=["non-json", "json-array", "no-content", "content-not-list"],
)
async def test_malformed_responses(response):
    with pytest.raises(ProviderInvalidResponseError):
        await provider_for(Recorder(response)).generate(request())


async def test_missing_text_content():
    body = message_body(content=[{"type": "thinking", "thinking": "", "signature": "s"}])

    with pytest.raises(ProviderInvalidResponseError) as exc_info:
        await provider_for(Recorder(httpx.Response(200, json=body))).generate(request())
    assert "no text content" in exc_info.value.message


async def test_missing_text_after_max_tokens_explains_thinking_budget():
    body = message_body(content=[], stop_reason="max_tokens")

    with pytest.raises(ProviderInvalidResponseError) as exc_info:
        await provider_for(Recorder(httpx.Response(200, json=body))).generate(request())
    assert "raise it" in exc_info.value.message


async def test_refusal():
    body = message_body(content=[], stop_reason="refusal", stop_details={"type": "refusal", "category": "cyber"})

    with pytest.raises(ProviderRefusalError) as exc_info:
        await provider_for(Recorder(httpx.Response(200, json=body))).generate(request())
    assert "cyber" in exc_info.value.message


# --- through the API ------------------------------------------------------------


@pytest.fixture
def anthropic_client():
    """App wired to a registry whose Anthropic provider talks to a mock transport."""
    recorder = Recorder()
    registry = ProviderRegistry()
    registry.register(provider_for(recorder))
    app.dependency_overrides[get_model_gateway] = lambda: ModelGateway(registry)
    with TestClient(app) as client:
        yield client, recorder
    app.dependency_overrides.clear()


def test_orchestrator_plans_with_anthropic(anthropic_client):
    client, recorder = anthropic_client
    plan = {
        "objective": "x",
        "summary": "Research then build.",
        "tasks": [
            {"id": "r", "title": "Research", "description": "Look around", "agent_type": "researcher", "dependencies": []},
            {"id": "b", "title": "Build", "description": "Make it", "agent_type": "developer", "dependencies": ["r"]},
        ],
    }
    recorder.response = httpx.Response(200, json=message_body(text=f"```json\n{json.dumps(plan)}\n```"))

    response = client.post(
        "/api/v1/orchestrator/plan",
        json={"objective": "Build a REST API", "provider": "anthropic", "model": "claude-opus-5-5"},
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert [t["id"] for t in data["plan"]["tasks"]] == ["r", "b"]
    assert data["usage"] == {"input_tokens": 120, "output_tokens": 45}
    sent = recorder.last_json
    assert sent["max_tokens"] == 16_000  # orchestrator default leaves room for thinking
    assert "Break the user's objective" in sent["system"]
    assert API_KEY not in response.text


@pytest.mark.parametrize(
    ("upstream", "status", "code"),
    [
        (error_response(401, "authentication_error", "bad key"), 503, "provider_authentication_failed"),
        (error_response(429, "rate_limit_error", "slow down", {"retry-after": "30"}), 429, "provider_rate_limited"),
        (error_response(404, "not_found_error", "model: nope"), 400, "provider_bad_request"),
        (error_response(500, "api_error", "boom"), 502, "provider_error"),
        (httpx.Response(200, text="garbage"), 502, "provider_invalid_response"),
    ],
)
def test_http_status_mapping(anthropic_client, upstream, status, code):
    client, recorder = anthropic_client
    recorder.response = upstream

    response = client.post(
        "/api/v1/models/generate",
        json={"provider": "anthropic", "model": "claude-opus-5-5", "messages": [{"role": "user", "content": "hi"}]},
    )

    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    if status == 429:
        assert response.headers["retry-after"] == "30"


def test_timeout_maps_to_504(anthropic_client):
    client, recorder = anthropic_client
    recorder.exc = httpx.ReadTimeout("slow")

    response = client.post(
        "/api/v1/models/generate",
        json={"provider": "anthropic", "model": "claude-opus-5-5", "messages": [{"role": "user", "content": "hi"}]},
    )

    assert response.status_code == 504
    assert response.json()["error"]["code"] == "provider_timeout"
