"""Central entry point for model requests."""

import logging
import time
from collections.abc import AsyncIterator

from .base import ModelGatewayError, ProviderCapabilityError, ProviderError
from .registry import ProviderRegistry
from .schemas import GenerateRequest, GenerateResponse, StreamEvent

logger = logging.getLogger(__name__)


class ModelGateway:
    def __init__(self, registry: ProviderRegistry) -> None:
        self.registry = registry

    def supports_tools(self, provider: str) -> bool:
        """Whether the provider can do tool calling at all (some only for some models)."""
        return bool(getattr(self.registry.get(provider), "supports_tools", False))

    async def tools_supported(self, provider: str, model: str) -> bool:
        """Whether this provider *and model* take tools. Providers whose support
        depends on the model (Ollama) implement ``model_supports_tools``."""
        impl = self.registry.get(provider)
        if not getattr(impl, "supports_tools", False):
            return False
        check = getattr(impl, "model_supports_tools", None)
        if check is None:
            return True
        try:
            return bool(await check(model))
        except Exception:  # a capability lookup must never break a request
            logger.warning("Could not read the tool support of %s/%s", provider, model)
            return False

    async def context_window(self, provider: str, model: str) -> int | None:
        """Tokens a model reads per call, when the provider knows it (local models).
        None for providers with large, model-specific windows (cloud APIs)."""
        lookup = getattr(self.registry.get(provider), "context_window", None)
        if lookup is None:
            return None
        try:
            return await lookup(model)
        except Exception:  # a status lookup must never break a request
            logger.warning("Could not read the context window of %s/%s", provider, model)
            return None

    async def stream(self, request: GenerateRequest) -> AsyncIterator[StreamEvent]:
        """Stream text as it is generated. Text and JSON only: tool calls need the
        complete response, so tool requests must use ``generate``. Providers
        without native streaming yield the whole answer as one delta."""
        provider = self.registry.get(request.provider)
        if request.uses_tools:
            raise ProviderCapabilityError("Streaming does not support tool calling; use generate.",
                                          provider=request.provider)
        started = time.perf_counter()
        try:
            async for event in provider.stream(request):
                if event.type == "done" and event.response is not None:
                    response = event.response
                    yield StreamEvent(type="done", response=response.model_copy(update={
                        "provider": request.provider,
                        "model": response.model or request.model,
                        "metadata": {**response.metadata,
                                     "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                                     "streamed": bool(getattr(provider, "supports_streaming", False))},
                    }))
                    return
                if event.text:
                    yield event
        except ModelGatewayError:
            raise
        except Exception as exc:
            logger.exception("Provider '%s' failed while streaming", request.provider)
            raise ProviderError(
                f"Provider '{request.provider}' failed: {type(exc).__name__}", provider=request.provider
            ) from exc
        raise ProviderError(f"Provider '{request.provider}' ended the stream without a result.",
                            provider=request.provider)

    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        provider = self.registry.get(request.provider)
        if request.uses_tools and not getattr(provider, "supports_tools", False):
            # Never silently drop tools: the caller must know they were not offered.
            raise ProviderCapabilityError(
                f"Provider '{request.provider}' does not support tool calling.",
                provider=request.provider,
            )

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
