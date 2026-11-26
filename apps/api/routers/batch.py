"""Batch processing: long texts split into parts and processed in the background."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel

from core.batch import (
    BatchConflictError,
    BatchJob,
    BatchManager,
    BatchNotFoundError,
    BatchPage,
    CreateBatch,
)
from core.model_gateway import ModelGateway
from routers.models import get_model_gateway

router = APIRouter(prefix="/api/v1/batch", tags=["batch"])


def get_batch_manager(request: Request) -> BatchManager:
    return request.app.state.batch_manager


Manager = Annotated[BatchManager, Depends(get_batch_manager)]
Gateway = Annotated[ModelGateway, Depends(get_model_gateway)]


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": {"code": code, "message": message}})


async def batch_error_handler(_: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, BatchNotFoundError):
        return _error(status.HTTP_404_NOT_FOUND, exc.code, exc.message)
    if isinstance(exc, BatchConflictError):
        return _error(status.HTTP_409_CONFLICT, exc.code, exc.message)
    raise exc


class DeleteBatchesResult(BaseModel):
    deleted: int
    skipped_active: int


@router.post("/jobs", response_model=BatchJob, status_code=status.HTTP_202_ACCEPTED)
async def create_job(body: CreateBatch, manager: Manager, gateway: Gateway) -> BatchJob:
    return await manager.create(body, gateway)


@router.get("/jobs", response_model=BatchPage)
async def list_jobs(
    manager: Manager,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> BatchPage:
    jobs, total = manager.list(limit, offset)
    return BatchPage(items=[j.to_summary() for j in jobs], total=total, limit=limit, offset=offset)


@router.get("/jobs/{job_id}", response_model=BatchJob)
async def get_job(job_id: str, manager: Manager) -> BatchJob:
    return manager.get(job_id)


@router.get("/jobs/{job_id}/result", response_class=PlainTextResponse)
async def download_result(job_id: str, manager: Manager) -> PlainTextResponse:
    job = manager.get(job_id)
    if job.result is None:
        raise BatchConflictError("batch_no_result", "This job has no result yet.")
    safe = "".join(ch if ch.isalnum() or ch in "-_ " else "_" for ch in job.title)[:60].strip() or "result"
    return PlainTextResponse(
        job.result,
        headers={"Content-Disposition": f'attachment; filename="{safe}.txt"'},
    )


@router.get("/jobs/{job_id}/source", response_class=PlainTextResponse)
async def download_source(job_id: str, manager: Manager) -> PlainTextResponse:
    manager.get(job_id)
    return PlainTextResponse(manager.store.source(job_id))


@router.post("/jobs/{job_id}/cancel", response_model=BatchJob)
async def cancel_job(job_id: str, manager: Manager) -> BatchJob:
    return manager.cancel(job_id)


@router.post("/jobs/{job_id}/resume", response_model=BatchJob, status_code=status.HTTP_202_ACCEPTED)
async def resume_job(job_id: str, manager: Manager, gateway: Gateway) -> BatchJob:
    return manager.resume(job_id, gateway)


@router.delete("/jobs/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_job(job_id: str, manager: Manager) -> Response:
    manager.delete(job_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/jobs", response_model=DeleteBatchesResult)
async def delete_all_jobs(manager: Manager) -> DeleteBatchesResult:
    deleted, skipped = manager.delete_all()
    return DeleteBatchesResult(deleted=deleted, skipped_active=skipped)
