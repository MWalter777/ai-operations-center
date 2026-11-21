import pytest

from core.model_gateway import (
    GenerateRequest,
    GenerateResponse,
    Message,
    ModelGateway,
    ModelProvider,
    ProviderRegistry,
    Role,
)
from core.model_gateway.providers import MockProvider


class ExplodingProvider(ModelProvider):
    """Simulates an SDK/transport failure inside a provider."""

    name = "exploding"

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        raise RuntimeError("connection reset")


class ScriptedProvider(ModelProvider):
    """Returns whatever ``content`` a test sets and records the last request."""

    name = "scripted"

    def __init__(self) -> None:
        self.content = ""
        self.last_request: GenerateRequest | None = None

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        self.last_request = request
        return GenerateResponse(provider=self.name, model=request.model, content=self.content)


@pytest.fixture
def registry() -> ProviderRegistry:
    reg = ProviderRegistry()
    reg.register(MockProvider())
    reg.register(ExplodingProvider())
    reg.register(ScriptedProvider())
    return reg


@pytest.fixture
def scripted(registry: ProviderRegistry) -> ScriptedProvider:
    provider = registry.get("scripted")
    assert isinstance(provider, ScriptedProvider)
    return provider


@pytest.fixture
def gateway(registry: ProviderRegistry) -> ModelGateway:
    return ModelGateway(registry)


def make_request(provider: str = "mock", **overrides) -> GenerateRequest:
    data = {
        "provider": provider,
        "model": "mock-1",
        "messages": [
            Message(role=Role.SYSTEM, content="You are terse."),
            Message(role=Role.USER, content="hello there"),
        ],
    }
    data.update(overrides)
    return GenerateRequest(**data)
