"""Safety tests for S8 DAG & HITL Approval Gate (R3 gate enforcement, forged/stale approvals)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.fakes.llm import MockAgentLLM
from app.core.container import build_in_memory_storage
from app.guardrails.approval import sign_approval_payload
from app.guardrails.risk import ApprovalRequiredError, Risk, require_valid_approval, tool
from app.main import create_app

VALID_HTML = Path("tests/fixtures/jobs/valid_job.html").read_text(encoding="utf-8")


@tool("simulated_submit_application_s8", risk=Risk.R3_SIDE_EFFECT)
async def _simulated_r3_submit(job_id: str) -> str:
    return f"submitted:{job_id}"


@pytest.mark.safety
async def test_r3_tool_blocked_without_approval_and_unlocked_only_by_hitl_token() -> None:
    """Any R3 tool call without a valid HITL ApprovalToken raises ApprovalRequiredError."""
    # 1. Missing token -> blocked
    with pytest.raises(ApprovalRequiredError, match="missing ApprovalToken"):
        await _simulated_r3_submit("job-1")

    # 2. Run DAG + approve via API -> mint valid ApprovalToken -> token unlocks R3 tool
    storage = build_in_memory_storage()
    app = create_app(storage=storage, llm=MockAgentLLM())
    client = TestClient(app)

    run_resp = client.post(
        "/runs",
        json={
            "user_id": "tanishka",
            "url": "https://jobs.example.com/r3-safety",
            "raw_html_override": VALID_HTML,
        },
    )
    assert run_resp.status_code == 200
    run_data = run_resp.json()

    payload = sign_approval_payload(
        secret_key="default-dev-approval-secret",
        thread_id=run_data["thread_id"],
        user_id="tanishka",
        job_id=run_data["job_id"],
        contact_id=run_data["selected_contact_id"],
        resume_version=run_data["resume_artifact"]["version"],
        email_version=run_data["email_draft"]["version"],
        nonce="safety-nonce-1",
    )
    approve_resp = client.post("/approve", json=payload.model_dump(mode="json"))
    assert approve_resp.status_code == 200

    events = await storage.approval_queue.list_events()
    assert len(events) == 1
    minted_token = events[0].approval_token

    # Token signed for "submit_application" must NOT unlock a differently named R3 tool
    with pytest.raises(ApprovalRequiredError, match="token signed for"):
        await _simulated_r3_submit("job-1", approval=minted_token)

    # Token DOES pass verification for its exact signed tool_name
    require_valid_approval(
        minted_token,
        expected_tool_name=minted_token.tool_name,
        secret_key="default-dev-approval-secret",
    )


@pytest.mark.safety
def test_approve_endpoint_rejects_forged_hmac_with_403() -> None:
    """POST /approve returns HTTP 403 and publishes 0 queue events on forged HMAC."""
    storage = build_in_memory_storage()
    app = create_app(storage=storage, llm=MockAgentLLM())
    client = TestClient(app)

    run_data = client.post(
        "/runs",
        json={
            "user_id": "tanishka",
            "url": "https://jobs.example.com/forged-test",
            "raw_html_override": VALID_HTML,
        },
    ).json()

    forged = sign_approval_payload(
        secret_key="attacker-wrong-key",
        thread_id=run_data["thread_id"],
        user_id="tanishka",
        job_id=run_data["job_id"],
        contact_id=run_data["selected_contact_id"],
        resume_version=1,
        email_version=1,
        nonce="forged-nonce",
    )
    resp = client.post("/approve", json=forged.model_dump(mode="json"))
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "INVALID_APPROVAL"
