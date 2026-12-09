"""FastAPI operator endpoints for S11 global worker kill switch and daily cap controls."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.core.settings import get_settings
from app.workers.controls import WorkerControlsSnapshot, WorkerSafetyControls

router = APIRouter(prefix="/worker", tags=["worker-controls"])


class KillSwitchRequest(BaseModel):
    """Toggle payload for `POST /worker/kill-switch`."""

    active: bool
    reason: str = ""


def _get_controls(request: Request) -> WorkerSafetyControls:
    controls: WorkerSafetyControls = request.app.state.worker_controls
    return controls


def _snapshot(controls: WorkerSafetyControls) -> WorkerControlsSnapshot:
    return WorkerControlsSnapshot(
        kill_switch_active=controls.kill_switch_active,
        kill_switch_reason=controls.kill_switch_reason,
        daily_application_cap=controls.daily_application_cap,
        enable_real_submit=get_settings().enable_real_submit,
    )


@router.get("/controls", response_model=WorkerControlsSnapshot)
async def get_worker_controls(request: Request) -> WorkerControlsSnapshot:
    """Return current global kill switch, daily cap, and submit flag status."""
    return _snapshot(_get_controls(request))


@router.post("/kill-switch", response_model=WorkerControlsSnapshot)
async def toggle_kill_switch(
    payload: KillSwitchRequest,
    request: Request,
) -> WorkerControlsSnapshot:
    """Immediately engage or reset the global worker kill switch."""
    controls = _get_controls(request)
    if payload.active:
        controls.activate_kill_switch(payload.reason or "Manual operator halt")
    else:
        controls.reset_kill_switch()
    return _snapshot(controls)
