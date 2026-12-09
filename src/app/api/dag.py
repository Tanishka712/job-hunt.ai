"""FastAPI endpoints for S8/S9 DAG runs, SSE progress streaming, and HITL approval gate."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.adapters.llm.groq_adapter import MissingAPIKeyError, RateLimitExceededError
from app.core.container import StorageContainer
from app.core.settings import get_settings
from app.graphs.dag import (
    approve_dag_thread,
    get_dag_thread,
    issue_approval_challenge,
    run_application_dag,
)
from app.graphs.events import DAGProgressEvent, format_sse_frame
from app.graphs.schemas import (
    ApprovalChallengeRequest,
    ApprovalResult,
    DAGRunCheckpoint,
    DAGRunRequest,
)
from app.guardrails.approval import (
    ApprovalInvalidError,
    ApprovalPayload,
    NonceReplayError,
    StaleVersionError,
)
from app.ports.llm import LLMClient

router = APIRouter(tags=["dag-hitl"])


def _get_storage(request: Request) -> StorageContainer:
    storage: StorageContainer = request.app.state.storage
    return storage


def _get_llm(request: Request) -> LLMClient:
    llm: LLMClient = request.app.state.llm
    return llm


@router.post("/runs", response_model=DAGRunCheckpoint)
async def start_dag_run(
    payload: DAGRunRequest,
    request: Request,
) -> DAGRunCheckpoint:
    """Execute S3 -> (S5 || S4 || S6) -> S7 and pause at HITL `AWAITING_APPROVAL`."""
    try:
        return await run_application_dag(
            payload,
            llm=_get_llm(request),
            storage=_get_storage(request),
        )
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        raise HTTPException(
            status_code=429 if isinstance(exc, RateLimitExceededError) else 401,
            detail={"message": str(exc), "ui_action": exc.ui_action},
        ) from exc


@router.post("/runs/stream")
async def stream_dag_run(
    payload: DAGRunRequest,
    request: Request,
) -> StreamingResponse:
    """Execute the full DAG while streaming ordered SSE `progress` frames and final `checkpoint`."""
    llm = _get_llm(request)
    storage = _get_storage(request)

    async def _event_stream() -> AsyncIterator[str]:
        queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def _on_event(evt: DAGProgressEvent) -> None:
            await queue.put(format_sse_frame("progress", evt.model_dump(mode="json")))

        async def _runner() -> None:
            try:
                cp = await run_application_dag(
                    payload,
                    llm=llm,
                    storage=storage,
                    on_event=_on_event,
                )
                await queue.put(format_sse_frame("checkpoint", cp.model_dump(mode="json")))
            except (RateLimitExceededError, MissingAPIKeyError) as exc:
                await queue.put(
                    format_sse_frame(
                        "error",
                        {"message": str(exc), "ui_action": exc.ui_action},
                    )
                )
            except Exception as exc:
                await queue.put(format_sse_frame("error", {"message": str(exc)}))
            finally:
                await queue.put(None)

        task = asyncio.create_task(_runner())
        try:
            while True:
                chunk = await queue.get()
                if chunk is None:
                    break
                yield chunk
        finally:
            await task

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/runs/{thread_id}", response_model=DAGRunCheckpoint)
async def get_dag_run(thread_id: str, request: Request) -> DAGRunCheckpoint:
    """Fetch a persisted DAG thread checkpoint from `ThreadStore`."""
    checkpoint = await get_dag_thread(thread_id, storage=_get_storage(request))
    if checkpoint is None:
        raise HTTPException(status_code=404, detail=f"Thread '{thread_id}' not found.")
    return checkpoint


@router.get("/runs/{thread_id}/events")
async def replay_dag_run_events(thread_id: str, request: Request) -> StreamingResponse:
    """Replay ordered SSE `progress` events and the latest `checkpoint` for a persisted thread."""
    checkpoint = await get_dag_thread(thread_id, storage=_get_storage(request))
    if checkpoint is None:
        raise HTTPException(status_code=404, detail=f"Thread '{thread_id}' not found.")

    async def _replay() -> AsyncIterator[str]:
        for evt in checkpoint.progress_events:
            yield format_sse_frame("progress", evt.model_dump(mode="json"))
        yield format_sse_frame("checkpoint", checkpoint.model_dump(mode="json"))

    return StreamingResponse(
        _replay(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/runs/{thread_id}/approval-challenge", response_model=ApprovalPayload)
async def create_approval_challenge(
    thread_id: str,
    payload: ApprovalChallengeRequest,
    request: Request,
) -> ApprovalPayload:
    """Sign a version-locked HITL `ApprovalPayload` server-side (secret never leaves backend)."""
    secret = get_settings().approval_hmac_secret
    try:
        return await issue_approval_challenge(
            thread_id=thread_id,
            contact_id=payload.contact_id,
            resume_version=payload.resume_version,
            email_version=payload.email_version,
            storage=_get_storage(request),
            approval_secret=secret,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/approve", response_model=ApprovalResult)
async def approve_hitl_gate(
    payload: ApprovalPayload,
    request: Request,
) -> ApprovalResult:
    """Verify HMAC-signed HITL approval and publish an event to `ApprovalQueue`."""
    secret = get_settings().approval_hmac_secret
    try:
        return await approve_dag_thread(
            payload,
            storage=_get_storage(request),
            approval_secret=secret,
        )
    except ValueError as exc:
        if isinstance(exc, (StaleVersionError, NonceReplayError)):
            code = "STALE_VERSION" if isinstance(exc, StaleVersionError) else "NONCE_REPLAY"
            raise HTTPException(
                status_code=409,
                detail={"code": code, "message": str(exc)},
            ) from exc
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ApprovalInvalidError as exc:
        raise HTTPException(
            status_code=403,
            detail={"code": "INVALID_APPROVAL", "message": str(exc)},
        ) from exc
