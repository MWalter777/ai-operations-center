import os
import tempfile

# Before any test module imports `main`: never touch the real execution history,
# and keep run_tests unregistered unless a test sets up its own runner.
os.environ["AOC_DATABASE_PATH"] = os.path.join(tempfile.mkdtemp(prefix="aoc-test-"), "aoc.db")
os.environ.pop("RUNNER_URL", None)

import pytest

from core.model_gateway import (
    GenerateRequest,
    GenerateResponse,
    Message,
    ModelGateway,
    ModelProvider,
    ProviderRegistry,
    Role,
    Usage,
)
from core.model_gateway.providers import MockProvider


class ExplodingProvider(ModelProvider):
    """Simulates an SDK/transport failure inside a provider."""

    name = "exploding"

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        raise RuntimeError("connection reset")


class ScriptedProvider(ModelProvider):
    """Returns scripted output and records every request.

    Set ``content`` for a fixed reply, or queue per-call replies in ``responses``
    (consumed in order; an Exception instance is raised instead of returned).
    Once the queue is empty, ``content`` is used.
    """

    name = "scripted"

    def __init__(self) -> None:
        self.content = ""
        self.responses: list[str | Exception] = []
        self.requests: list[GenerateRequest] = []

    @property
    def last_request(self) -> GenerateRequest | None:
        return self.requests[-1] if self.requests else None

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        self.requests.append(request)
        reply = self.responses.pop(0) if self.responses else self.content
        if isinstance(reply, Exception):
            raise reply
        return GenerateResponse(
            provider=self.name,
            model=request.model,
            content=reply,
            usage=Usage(input_tokens=10, output_tokens=len(reply.split())),
        )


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
