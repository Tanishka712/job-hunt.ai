"""Safety tests for S11 Real-Submit Worker (5-gate enforcement, kill switch API, CAPTCHA)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.adapters.browser.sandbox_driver import LocalSandboxBrowserDriver
from app.adapters.fakes.llm import MockAgentLLM
from app.core.container import build_in_memory_storage
from app.guardrails.risk import ApprovalRequiredError, create_approval_token
from app.main import create_app
from app.ports.queue import ApprovalQueueEvent
from app.workers.controls import WorkerSafetyControls
from app.workers.dry_run import RealSubmitDisabledError
from app.workers.real_submit import ConfirmationRequiredError, execute_real_submit

TEST_SECRET = "default-dev-approval-secret"


def _event(secret: str = TEST_SECRET) -> ApprovalQueueEvent:
    tok = create_approval_token(
        secret_key=secret,
        user_id="tanishka",
        job_id="job-s11-sec",
        contact_id="alex:acme",
        resume_version=1,
        email_version=1,
        tool_name="submit_application",
        nonce="sec-nonce-1",
    )
    return ApprovalQueueEvent(
        event_id="evt-sec-1",
        thread_id="thread-sec-1",
        user_id="tanishka",
        job_id="job-s11-sec",
        contact_id="alex:acme",
        resume_version=1,
        email_version=1,
        approval_token=tok,
        approved_at="2026-12-09T00:00:00+00:00",
    )


@pytest.mark.safety
async def test_real_submit_requires_feature_flag_and_per_app_confirmation_and_valid_token() -> None:
    """Real submit refuses execution if flag is off, confirmation missing, or token forged."""
    storage = build_in_memory_storage()
    controls = WorkerSafetyControls()

    # 1. Feature flag off -> blocked
    with pytest.raises(RealSubmitDisabledError):
        await execute_real_submit(
            _event(),
            target_url="http://127.0.0.1:9/apply",
            storage=storage,
            driver=LocalSandboxBrowserDriver(),
            controls=controls,
            approval_secret=TEST_SECRET,
            enable_real_submit=False,
            per_application_confirmed=True,
        )

    # 2. Per-application confirmation missing -> blocked
    with pytest.raises(ConfirmationRequiredError):
        await execute_real_submit(
            _event(),
            target_url="http://127.0.0.1:9/apply",
            storage=storage,
            driver=LocalSandboxBrowserDriver(),
            controls=controls,
            approval_secret=TEST_SECRET,
            enable_real_submit=True,
            per_application_confirmed=False,
        )

    # 3. Forged ApprovalToken -> blocked before any browser navigation
    driver = LocalSandboxBrowserDriver()
    with pytest.raises(ApprovalRequiredError):
        await execute_real_submit(
            _event(secret="attacker-forged-secret"),
            target_url="http://127.0.0.1:9/apply",
            storage=storage,
            driver=driver,
            controls=controls,
            approval_secret=TEST_SECRET,
            enable_real_submit=True,
            per_application_confirmed=True,
        )
    assert driver.opened_urls == []
    assert driver.submit_clicked is False


@pytest.mark.safety
def test_worker_kill_switch_api_toggles_global_controls() -> None:
    """POST /worker/kill-switch engages and disengages the global kill switch immediately."""
    app = create_app(storage=build_in_memory_storage(), llm=MockAgentLLM())
    client = TestClient(app)

    initial = client.get("/worker/controls")
    assert initial.status_code == 200
    assert initial.json()["kill_switch_active"] is False

    engaged = client.post(
        "/worker/kill-switch",
        json={"active": True, "reason": "Manual safety pause"},
    )
    assert engaged.status_code == 200
    assert engaged.json()["kill_switch_active"] is True
    assert engaged.json()["kill_switch_reason"] == "Manual safety pause"

    reset = client.post("/worker/kill-switch", json={"active": False, "reason": ""})
    assert reset.status_code == 200
    assert reset.json()["kill_switch_active"] is False
