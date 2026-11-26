import pytest

from core.model_gateway import ProviderNotConfiguredError
from core.model_gateway.providers import (
    AnthropicProvider,
    MockProvider,
    OllamaProvider,
    OpenAIProvider,
)

from .conftest import make_request


async def test_mock_generates_normalized_response():
    response = await MockProvider().generate(make_request())

    assert response.provider == "mock"
    assert response.model == "mock-1"
    assert response.content == "Mock response to: hello there"
    assert response.finish_reason == "stop"
    assert response.usage.input_tokens == 5  # "You are terse." + "hello there"
    assert response.usage.output_tokens == 5
    assert response.metadata["mock"] is True


async def test_mock_respects_max_tokens():
    response = await MockProvider().generate(make_request(max_tokens=2))

    assert response.content == "Mock response"
    assert response.usage.output_tokens == 2
    assert response.finish_reason == "length"


@pytest.mark.parametrize(
    ("provider_cls", "env_var"),
    [(AnthropicProvider, "ANTHROPIC_API_KEY"), (OpenAIProvider, "OPENAI_API_KEY")],
)
async def test_keyed_providers_require_api_key(monkeypatch, provider_cls, env_var):
    monkeypatch.delenv(env_var, raising=False)

    with pytest.raises(ProviderNotConfiguredError):
        await provider_cls().generate(make_request(provider=provider_cls.name))


# All providers are implemented now; HTTP behavior is covered in test_anthropic.py
# and test_openai_ollama.py. An unreachable Ollama server is a clear 503-class error.
async def test_unreachable_ollama_is_reported_as_unavailable():
    from core.model_gateway import ProviderUnavailableError

    with pytest.raises(ProviderUnavailableError, match="Is Ollama running"):
        await OllamaProvider(base_url="http://127.0.0.1:9").generate(make_request(provider="ollama"))


def test_anthropic_payload_lifts_system_prompt():
    payload = AnthropicProvider.build_payload(make_request(provider="anthropic"))

    assert payload["system"] == "You are terse."
    assert payload["messages"] == [{"role": "user", "content": "hello there"}]
    assert payload["max_tokens"] == 1024


def test_openai_payload_keeps_system_message():
    payload = OpenAIProvider.build_payload(make_request(provider="openai"))

    assert payload["messages"][0] == {"role": "system", "content": "You are terse."}
    assert payload["max_completion_tokens"] == 1024


async def test_mock_json_mode_returns_example_from_system_prompt():
    from core.model_gateway import Message, ResponseFormat, Role

    request = make_request(
        response_format=ResponseFormat.JSON,
        messages=[
            Message(role=Role.SYSTEM, content='Example:\n```json\n{"ok": true}\n```'),
            Message(role=Role.USER, content='```json\n{"from_user": 1}\n```'),
        ],
    )
    response = await MockProvider().generate(request)

    assert response.content == '{"ok": true}'


async def test_mock_json_mode_without_example_wraps_echo():
    from core.model_gateway import ResponseFormat

    response = await MockProvider().generate(make_request(response_format=ResponseFormat.JSON))

    assert response.content == '{"response": "Mock response to: hello there"}'


def test_json_mode_payload_flags():
    from core.model_gateway import ResponseFormat

    request = make_request(response_format=ResponseFormat.JSON)

    assert OpenAIProvider.build_payload(request)["response_format"] == {"type": "json_object"}
    assert OllamaProvider.build_payload(request)["format"] == "json"
    assert "response_format" not in OpenAIProvider.build_payload(make_request())
    assert "format" not in OllamaProvider.build_payload(make_request())


def test_ollama_payload_and_base_url(monkeypatch):
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama:11434/")
    provider = OllamaProvider()
    payload = provider.build_payload(make_request(provider="ollama", temperature=0.2))

    assert provider.base_url == "http://ollama:11434"
    assert payload["stream"] is False
    assert payload["options"] == {"temperature": 0.2, "num_predict": 1024}
