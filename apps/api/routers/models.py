from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse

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
