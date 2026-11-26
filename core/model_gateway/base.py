"""Provider interface and the gateway's error hierarchy."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from .schemas import GenerateRequest, GenerateResponse, StreamEvent


class ModelGatewayError(Exception):
    """Base class for every error the gateway raises on purpose."""

    code = "model_gateway_error"

    def __init__(self, message: str, *, provider: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.provider = provider


class ProviderNotFoundError(ModelGatewayError):
    code = "provider_not_found"


class ProviderAlreadyRegisteredError(ModelGatewayError):
    code = "provider_already_registered"


class ProviderNotConfiguredError(ModelGatewayError):
    """The provider exists but lacks configuration (e.g. a missing API key)."""

    code = "provider_not_configured"


class ProviderNotImplementedError(ModelGatewayError):
    """The provider is scaffolded but cannot make real calls yet."""

    code = "provider_not_implemented"


class ProviderAuthenticationError(ProviderNotConfiguredError):
    """The upstream API rejected the configured credentials (401/403)."""

    code = "provider_authentication_failed"


class ProviderError(ModelGatewayError):
    """The provider failed while handling a request."""

    code = "provider_error"


class ProviderBadRequestError(ProviderError):
    """The upstream API rejected the request itself (bad model id, too large, ...)."""

    code = "provider_bad_request"


class ProviderCapabilityError(ProviderBadRequestError):
    """The request needs a capability (e.g. tool calling) the provider does not have."""

    code = "provider_capability_unsupported"


class ProviderRateLimitError(ProviderError):
    code = "provider_rate_limited"

    def __init__(
        self, message: str, *, provider: str | None = None, retry_after: str | None = None
    ) -> None:
        super().__init__(message, provider=provider)
        self.retry_after = retry_after


class ProviderTimeoutError(ProviderError):
    code = "provider_timeout"


class ProviderUnavailableError(ProviderError):
    """The provider's server could not be reached (e.g. a local Ollama that is not running)."""

    code = "provider_unavailable"


class ProviderInvalidResponseError(ProviderError):
    """The upstream API answered, but not in the shape the provider expects."""

    code = "provider_invalid_response"


class ProviderRefusalError(ProviderError):
    """The model declined to answer (a safety refusal)."""

    code = "provider_refusal"


class ModelProvider(ABC):
    """Common async interface every model provider implements.

    Subclasses set ``name`` (the registry key) and translate a
    ``GenerateRequest`` into their own API format inside ``generate``.
    Providers that implement native tool calling set ``supports_tools = True``;
    the gateway rejects tool requests for all others.
    """

    name: str
    supports_tools: bool = False
    # Self-description for the provider status endpoint and the UI. Never secrets.
    label: str = ""
    kind: str = "cloud"  # "cloud" | "local" | "demo"
    suggested_models: tuple[str, ...] = ()
    required_env: tuple[str, ...] = ()
    notes: str = ""

    @property
    def is_configured(self) -> bool:
        return True

    @abstractmethod
    async def generate(self, request: GenerateRequest) -> GenerateResponse:
        """Run one generation and return a normalized response."""

    # True when ``stream`` yields text as the model produces it.
    supports_streaming: bool = False

    async def stream(self, request: GenerateRequest) -> AsyncIterator[StreamEvent]:
        """Stream a generation. Default for providers without native streaming:
        one delta with the whole answer, then ``done``."""
        response = await self.generate(request)
        yield StreamEvent(type="delta", text=response.content)
        yield StreamEvent(type="done", response=response)
