from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse

from core.model_gateway import (
    GenerateRequest,
    GenerateResponse,
    ModelGateway,
    ModelGatewayError,
    ProviderAlreadyRegisteredError,
    ProviderError,
    ProviderNotConfiguredError,
    ProviderNotFoundError,
    ProviderNotImplementedError,
)

router = APIRouter(prefix="/api/v1/models", tags=["models"])

# Gateway error type -> HTTP status. Anything unlisted becomes a 500.
ERROR_STATUS: dict[type[ModelGatewayError], int] = {
    ProviderNotFoundError: status.HTTP_404_NOT_FOUND,
    ProviderNotConfiguredError: status.HTTP_503_SERVICE_UNAVAILABLE,
    ProviderNotImplementedError: status.HTTP_501_NOT_IMPLEMENTED,
    ProviderError: status.HTTP_502_BAD_GATEWAY,
    ProviderAlreadyRegisteredError: status.HTTP_409_CONFLICT,
}


def get_model_gateway(request: Request) -> ModelGateway:
    return request.app.state.model_gateway


async def model_gateway_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ModelGatewayError)
    status_code = next(
        (code for cls, code in ERROR_STATUS.items() if isinstance(exc, cls)),
        status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": exc.code, "message": exc.message, "provider": exc.provider}},
    )


@router.post("/generate", response_model=GenerateResponse)
async def generate(
    body: GenerateRequest,
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
) -> GenerateResponse:
    return await gateway.generate(body)
