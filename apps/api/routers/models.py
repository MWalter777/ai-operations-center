from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from core.model_gateway import (
    GenerateRequest,
    GenerateResponse,
    ModelGateway,
    ModelGatewayError,
    ProviderAlreadyRegisteredError,
    ProviderBadRequestError,
    ProviderError,
    ProviderNotConfiguredError,
    ProviderNotFoundError,
    ProviderNotImplementedError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)

router = APIRouter(prefix="/api/v1/models", tags=["models"])

# Gateway error type -> HTTP status. Subclasses without an entry inherit their
# nearest listed parent's status (e.g. ProviderAuthenticationError -> 503,
# ProviderInvalidResponseError -> 502). Anything unmatched becomes a 500.
ERROR_STATUS: dict[type[ModelGatewayError], int] = {
    ProviderNotFoundError: status.HTTP_404_NOT_FOUND,
    ProviderNotConfiguredError: status.HTTP_503_SERVICE_UNAVAILABLE,
    ProviderNotImplementedError: status.HTTP_501_NOT_IMPLEMENTED,
    ProviderError: status.HTTP_502_BAD_GATEWAY,
    ProviderBadRequestError: status.HTTP_400_BAD_REQUEST,
    ProviderRateLimitError: status.HTTP_429_TOO_MANY_REQUESTS,
    ProviderTimeoutError: status.HTTP_504_GATEWAY_TIMEOUT,
    ProviderUnavailableError: status.HTTP_503_SERVICE_UNAVAILABLE,
    ProviderAlreadyRegisteredError: status.HTTP_409_CONFLICT,
}


def get_model_gateway(request: Request) -> ModelGateway:
    return request.app.state.model_gateway


async def model_gateway_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ModelGatewayError)
    # Walk the MRO so the most specific listed class wins.
    status_code = next(
        (ERROR_STATUS[cls] for cls in type(exc).__mro__ if cls in ERROR_STATUS),
        status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
    retry_after = getattr(exc, "retry_after", None)
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": exc.code, "message": exc.message, "provider": exc.provider}},
        headers={"Retry-After": retry_after} if retry_after else None,
    )


@router.post("/generate", response_model=GenerateResponse)
async def generate(
    body: GenerateRequest,
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
) -> GenerateResponse:
    return await gateway.generate(body)


class ProviderInfo(BaseModel):
    """Public provider status. Says *whether* a provider is configured, never with what."""

    name: str
    label: str
    kind: str  # "cloud" | "local" | "demo"
    configured: bool
    supports_tools: bool
    supports_json: bool = True
    suggested_models: list[str]
    installed_models: list[str] | None = None  # Ollama only, when reachable
    context_windows: dict[str, int] | None = None  # tokens per call, per installed model (Ollama)
    tool_models: list[str] | None = None  # installed models that take tools (Ollama: per model)
    reachable: bool | None = None  # Ollama only
    required_env: list[str]
    notes: str


@router.get("/providers", response_model=list[ProviderInfo])
async def list_providers(
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
) -> list[ProviderInfo]:
    infos = []
    for name in gateway.registry.names():
        provider = gateway.registry.get(name)
        info = ProviderInfo(
            name=name,
            label=getattr(provider, "label", "") or name,
            kind=getattr(provider, "kind", "cloud"),
            configured=bool(getattr(provider, "is_configured", True)),
            supports_tools=bool(getattr(provider, "supports_tools", False)),
            suggested_models=list(getattr(provider, "suggested_models", ())),
            required_env=list(getattr(provider, "required_env", ())),
            notes=getattr(provider, "notes", ""),
        )
        list_models = getattr(provider, "list_models", None)
        if list_models is not None:
            installed = await list_models()
            info.reachable = installed is not None
            info.installed_models = installed
            info.configured = installed is not None
            if installed:
                info.context_windows = {m: await gateway.context_window(name, m) or 0 for m in installed}
                info.tool_models = [m for m in installed if await gateway.tools_supported(name, m)]
        infos.append(info)
    return infos
