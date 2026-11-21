import pytest

from core.model_gateway import (
    GenerateRequest,
    GenerateResponse,
    ModelGateway,
    ModelProvider,
    ProviderError,
    ProviderNotFoundError,
)

from .conftest import make_request


async def test_gateway_routes_to_provider(gateway):
    response = await gateway.generate(make_request())

    assert response.provider == "mock"
    assert response.content == "Mock response to: hello there"
    assert response.metadata["latency_ms"] >= 0


async def test_gateway_unknown_provider(gateway):
    with pytest.raises(ProviderNotFoundError):
        await gateway.generate(make_request(provider="missing"))


async def test_gateway_wraps_unexpected_provider_exceptions(gateway):
    with pytest.raises(ProviderError) as exc_info:
        await gateway.generate(make_request(provider="exploding"))

    assert exc_info.value.provider == "exploding"
    assert isinstance(exc_info.value.__cause__, RuntimeError)


async def test_gateway_normalizes_provider_and_model(registry):
    class SloppyProvider(ModelProvider):
        """Returns blank/foreign identifiers; the gateway should fix them."""

        name = "sloppy"

        async def generate(self, request: GenerateRequest) -> GenerateResponse:
            return GenerateResponse(provider="something-else", model="", content="ok")

    registry.register(SloppyProvider())
    response = await ModelGateway(registry).generate(make_request(provider="sloppy", model="m-2"))

    assert response.provider == "sloppy"
    assert response.model == "m-2"
