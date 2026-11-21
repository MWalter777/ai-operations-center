"""Central entry point for model requests."""

import logging
import time

from .base import ModelGatewayError, ProviderError
from .registry import ProviderRegistry
from .schemas import GenerateRequest, GenerateResponse

logger = logging.getLogger(__name__)


class ModelGateway:
    def __init__(self, registry: ProviderRegistry) -> None:
        self.registry = registry

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        provider = self.registry.get(request.provider)

        started = time.perf_counter()
        try:
            response = await provider.generate(request)
        except ModelGatewayError:
            raise
        except Exception as exc:
            # Never leak raw SDK/transport exceptions past the gateway.
            logger.exception("Provider '%s' failed", request.provider)
            raise ProviderError(
                f"Provider '{request.provider}' failed: {type(exc).__name__}",
                provider=request.provider,
            ) from exc

        # Normalize: the response always names the provider/model that served it
        # and carries the gateway-measured latency.
        return response.model_copy(
            update={
                "provider": request.provider,
                "model": response.model or request.model,
                "metadata": {
                    **response.metadata,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                },
            }
        )
