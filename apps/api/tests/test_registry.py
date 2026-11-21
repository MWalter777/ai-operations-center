import pytest

from core.model_gateway import (
    ProviderAlreadyRegisteredError,
    ProviderNotFoundError,
    ProviderRegistry,
)
from core.model_gateway.providers import MockProvider, build_default_registry


def test_register_and_get():
    registry = ProviderRegistry()
    provider = MockProvider()
    registry.register(provider)

    assert registry.get("mock") is provider
    assert "mock" in registry
    assert registry.names() == ["mock"]


def test_unknown_provider_raises_with_available_names():
    registry = ProviderRegistry()
    registry.register(MockProvider())

    with pytest.raises(ProviderNotFoundError) as exc_info:
        registry.get("nope")

    assert exc_info.value.provider == "nope"
    assert "mock" in exc_info.value.message


def test_duplicate_registration_rejected_unless_replace():
    registry = ProviderRegistry()
    registry.register(MockProvider())

    with pytest.raises(ProviderAlreadyRegisteredError):
        registry.register(MockProvider())

    replacement = MockProvider()
    registry.register(replacement, replace=True)
    assert registry.get("mock") is replacement


def test_provider_without_name_rejected():
    class Nameless(MockProvider):
        name = ""

    with pytest.raises(ValueError):
        ProviderRegistry().register(Nameless())


def test_unregister():
    registry = ProviderRegistry()
    registry.register(MockProvider())
    registry.unregister("mock")

    assert "mock" not in registry
    with pytest.raises(ProviderNotFoundError):
        registry.unregister("mock")


def test_default_registry_contains_builtin_providers():
    assert build_default_registry().names() == ["anthropic", "mock", "ollama", "openai"]
