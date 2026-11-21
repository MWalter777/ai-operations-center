
from fastapi import FastAPI

from core.model_gateway import ModelGateway, ModelGatewayError
from core.model_gateway.providers import build_default_registry
from core.orchestrator import OrchestratorError
from routers import models, orchestrator

app = FastAPI(
    title="AI Operations Center",
    description="Autonomous AI agent orchestration platform",
    version="0.1.0",
)

app.state.model_gateway = ModelGateway(build_default_registry())
app.add_exception_handler(ModelGatewayError, models.model_gateway_error_handler)
app.add_exception_handler(OrchestratorError, orchestrator.orchestrator_error_handler)
app.include_router(models.router)
app.include_router(orchestrator.router)


@app.get("/health")
async def health_check():
    return {
        "status": "healthy",
        "service": "ai-operations-center",
        "version": "0.1.0",
    }
