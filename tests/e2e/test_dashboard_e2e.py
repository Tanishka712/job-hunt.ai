"""End-to-end tests for S9 HITL Dashboard UI assets and full API user journey."""

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.fakes.llm import MockAgentLLM
from app.core.container import build_in_memory_storage
from app.core.seed import seed_user_data
from app.main import create_app

WEB_DIR = Path("web")
VALID_HTML = Path("tests/fixtures/jobs/valid_job.html").read_text(encoding="utf-8")


@pytest.mark.e2e
def test_dashboard_static_swa_assets_and_security_hygiene() -> None:
    """Azure Static Web Apps dashboard files exist, wire API routes, and embed zero secrets."""
    index_html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    app_js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    styles_css = (WEB_DIR / "styles.css").read_text(encoding="utf-8")
    swa_cfg = json.loads((WEB_DIR / "staticwebapp.config.json").read_text(encoding="utf-8"))

    assert "MINT Job Hunt AI" in index_html
    assert "resume-chat" in index_html
    assert "email-chat" in index_html
    assert "approve-btn" in index_html
    assert "/runs/stream" in app_js
    assert "/approval-challenge" in app_js
    assert "/approve" in app_js
    assert len(styles_css) > 200
    assert "navigationFallback" in swa_cfg

    # Security check: HMAC secret must never appear in frontend code
    for content in (index_html, app_js, styles_css):
        assert "default-dev-approval-secret" not in content
        assert "gsk_" not in content


@pytest.mark.e2e
def test_full_dashboard_user_journey_stream_refine_and_approve() -> None:
    """Simulate full HITL dashboard flow: stream DAG -> refine resume & email -> HITL approve."""
    storage = build_in_memory_storage()
    asyncio.run(
        seed_user_data(
            user_id="tanishka",
            profile_repo=storage.profile_repo,
            blob_store=storage.blob_store,
            vector_store=storage.vector_store,
        )
    )
    app = create_app(storage=storage, llm=MockAgentLLM())
    client = TestClient(app)

    # 1. Dashboard health check
    assert client.get("/health").status_code == 200

    # 2. User triggers SSE DAG stream from dashboard
    stream_resp = client.post(
        "/runs/stream",
        json={
            "user_id": "tanishka",
            "url": "https://jobs.example.com/e2e-journey",
            "raw_html_override": VALID_HTML,
        },
    )
    assert stream_resp.status_code == 200
    assert "event: checkpoint" in stream_resp.text

    # Extract final checkpoint JSON from SSE payload
    checkpoint_json = ""
    capture_next = False
    for line in stream_resp.text.splitlines():
        if line == "event: checkpoint":
            capture_next = True
        elif capture_next and line.startswith("data:"):
            checkpoint_json = line.split(":", 1)[1].strip()
            break
    checkpoint = json.loads(checkpoint_json)
    thread_id = checkpoint["thread_id"]
    job_id = checkpoint["job_id"]
    contact_id = checkpoint["selected_contact_id"]

    # 3. User refines Resume in isolated S4 chat (v1 -> v2)
    res_refine = client.post(
        f"/jobs/{job_id}/resume/refine",
        json={"user_id": "tanishka", "message": "Emphasize multi-agent LangGraph systems"},
    )
    assert res_refine.status_code == 200
    assert res_refine.json()["current_version"] == 2

    # 4. User refines Outreach Email in isolated S7 chat (v1 -> v2)
    email_refine = client.post(
        f"/jobs/{job_id}/email/{contact_id}/refine",
        json={"user_id": "tanishka", "message": "Make it warmer and concise"},
    )
    assert email_refine.status_code == 200
    assert email_refine.json()["current_version"] == 2

    # 5. Stale v1/v1 approval challenge is rejected with HTTP 409
    stale_challenge = client.post(
        f"/runs/{thread_id}/approval-challenge",
        json={"contact_id": contact_id, "resume_version": 1, "email_version": 1},
    ).json()
    stale_resp = client.post("/approve", json=stale_challenge)
    assert stale_resp.status_code == 409
    assert stale_resp.json()["detail"]["code"] == "STALE_VERSION"

    # 6. Current v2/v2 approval challenge succeeds and double-click is idempotent
    fresh_challenge = client.post(
        f"/runs/{thread_id}/approval-challenge",
        json={"contact_id": contact_id, "resume_version": 2, "email_version": 2},
    ).json()
    approve_1 = client.post("/approve", json=fresh_challenge)
    assert approve_1.status_code == 200
    assert approve_1.json()["status"] == "APPROVED"
    assert approve_1.json()["already_approved"] is False

    approve_2 = client.post("/approve", json=fresh_challenge)
    assert approve_2.status_code == 200
    assert approve_2.json()["already_approved"] is True
