"""Built-in providers. Each one lives in its own module and only imports from the gateway core."""

from ..registry import ProviderRegistry
from .anthropic import AnthropicProvider
from .mock import MockProvider
from .ollama import OllamaProvider
from .openai import OpenAIProvider

__all__ = [
    "AnthropicProvider",
    "MockProvider",
    "OllamaProvider",
    "OpenAIProvider",
    "build_default_registry",
]


def build_default_registry() -> ProviderRegistry:
    """Registry with every built-in provider. Credentials are read from env vars lazily."""
    registry = ProviderRegistry()
    for provider in (MockProvider(), AnthropicProvider(), OpenAIProvider(), OllamaProvider()):
        registry.register(provider)
    return registry
