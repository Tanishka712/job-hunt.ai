"""FastAPI observability endpoints for S12 run traces and cost-per-run metrics."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.core.container import StorageContainer
from app.core.observability import RunsMetricsSummary, RunTrace

router = APIRouter(prefix="/metrics", tags=["observability"])


def _get_storage(request: Request) -> StorageContainer:
    storage: StorageContainer = request.app.state.storage
    return storage


@router.get("/runs", response_model=RunsMetricsSummary)
async def get_runs_metrics(request: Request, limit: int = 20) -> RunsMetricsSummary:
    """Return aggregate DAG run count, latency, token usage, and estimated USD cost."""
    return _get_storage(request).trace_store.summary(limit=max(1, min(limit, 100)))


@router.get("/runs/{thread_id}", response_model=RunTrace)
async def get_run_trace(thread_id: str, request: Request) -> RunTrace:
    """Return the detailed span trace and cost-per-run breakdown for `thread_id`."""
    trace = _get_storage(request).trace_store.get(thread_id)
    if trace is None:
        raise HTTPException(status_code=404, detail=f"Trace for thread '{thread_id}' not found.")
    return trace
