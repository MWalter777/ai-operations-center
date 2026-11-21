from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse

from core.model_gateway import ModelGateway
from core.orchestrator import Orchestrator, OrchestratorError, PlanRequest, PlanResponse
from routers.models import get_model_gateway

router = APIRouter(prefix="/api/v1/orchestrator", tags=["orchestrator"])


def get_orchestrator(
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
) -> Orchestrator:
    return Orchestrator(gateway)


async def orchestrator_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, OrchestratorError)
    # Both current error types mean the model produced unusable output: an
    # upstream failure (502), not a problem with the client's request.
    return JSONResponse(
        status_code=status.HTTP_502_BAD_GATEWAY,
        content={
            "error": {
                "code": exc.code,
                "message": exc.message,
                "provider": exc.provider,
                "details": exc.details,
                "attempts": exc.attempts,
            }
        },
    )


@router.post("/plan", response_model=PlanResponse)
async def create_plan(
    body: PlanRequest,
    orchestrator: Annotated[Orchestrator, Depends(get_orchestrator)],
) -> PlanResponse:
    return await orchestrator.create_plan(body)
