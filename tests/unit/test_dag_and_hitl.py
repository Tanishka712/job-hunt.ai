"""Unit tests for S8 Full DAG Integration, parallel tolerance, checkpoints, HITL gate, API, CLI."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.fakes.llm import MockAgentLLM
from app.agents.resume.graph import refine_resume
from app.cli import async_main
from app.core.container import StorageContainer, build_in_memory_storage
from app.core.seed import seed_user_data
from app.graphs.dag import approve_dag_thread, get_dag_thread, run_application_dag
from app.graphs.schemas import DAGRunRequest, DAGStatus
from app.guardrails.approval import (
    ApprovalInvalidError,
    NonceReplayError,
    StaleVersionError,
    sign_approval_payload,
)
from app.main import create_app
from app.ports.storage import ApplicationStatus

VALID_HTML = Path("tests/fixtures/jobs/valid_job.html").read_text(encoding="utf-8")
TEST_SECRET = "test-s8-approval-secret"


async def _seeded_storage() -> StorageContainer:
    storage = build_in_memory_storage()
    await seed_user_data(
        user_id="tanishka",
        profile_repo=storage.profile_repo,
        blob_store=storage.blob_store,
        vector_store=storage.vector_store,
    )
    return storage


@pytest.mark.unit
async def test_dag_happy_path_runs_all_agents_and_pauses_at_hitl() -> None:
    """DAG executes S3 -> (S5 || S4 || S6) -> S7 and checkpoints AWAITING_APPROVAL."""
    storage = await _seeded_storage()
    llm = MockAgentLLM()

    req = DAGRunRequest(
        user_id="tanishka",
        url="https://jobs.example.com/agentic-ai",
        raw_html_override=VALID_HTML,
    )
    checkpoint = await run_application_dag(req, llm=llm, storage=storage)

    assert checkpoint.status == DAGStatus.AWAITING_APPROVAL
    assert checkpoint.thread_id.startswith("thread-")
    assert checkpoint.job_result is not None
    assert checkpoint.job_spec is not None
    assert checkpoint.contact_list is not None
    assert checkpoint.resume_artifact is not None
    assert checkpoint.company_brief is not None
    assert checkpoint.email_draft is not None
    assert checkpoint.branch_errors == {}

    # Persisted in ThreadStore & ApplicationRepo
    saved = await get_dag_thread(checkpoint.thread_id, storage=storage)
    assert saved is not None
    assert saved.status == DAGStatus.AWAITING_APPROVAL
    app_rec = await storage.application_repo.get("tanishka", checkpoint.job_id)
    assert app_rec is not None
    assert app_rec.status == ApplicationStatus.AWAITING_APPROVAL
    # Zero queue events before human approval
    assert await storage.approval_queue.list_events() == []


@pytest.mark.unit
async def test_dag_stops_early_on_duplicate_job() -> None:
    """Duplicate job stops after S3 without running downstream S4/S5/S6/S7 branches."""
    storage = await _seeded_storage()
    llm = MockAgentLLM()
    req = DAGRunRequest(
        user_id="tanishka",
        url="https://jobs.example.com/dup-job",
        raw_html_override=VALID_HTML,
    )

    first = await run_application_dag(req, llm=llm, storage=storage)
    assert first.status == DAGStatus.AWAITING_APPROVAL

    second = await run_application_dag(req, llm=llm, storage=storage)
    assert second.status == DAGStatus.DUPLICATE
    assert second.resume_artifact is None
    assert second.contact_list is None
    assert second.company_brief is None
    assert second.email_draft is None


@pytest.mark.unit
async def test_dag_branch_failure_does_not_cancel_sibling_branches() -> None:
    """If Company Research fails, Networker, Resume, and Email still complete gracefully."""
    storage = await _seeded_storage()
    llm = MockAgentLLM()

    async def _failing_research(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("Upstream search timeout")

    req = DAGRunRequest(
        user_id="tanishka",
        url="https://jobs.example.com/resilient-job",
        raw_html_override=VALID_HTML,
    )
    checkpoint = await run_application_dag(
        req,
        llm=llm,
        storage=storage,
        company_research_runner=_failing_research,
    )

    assert checkpoint.status == DAGStatus.AWAITING_APPROVAL
    assert "company_research" in checkpoint.branch_errors
    assert "Upstream search timeout" in checkpoint.branch_errors["company_research"]
    # Sibling branches & downstream email still completed
    assert checkpoint.contact_list is not None
    assert checkpoint.resume_artifact is not None
    assert checkpoint.company_brief is None
    assert checkpoint.email_draft is not None


@pytest.mark.unit
async def test_hitl_approval_valid_idempotent_and_rejects_stale_forged_replayed() -> None:
    """Approve validates HMAC, rejects stale/forged/replayed requests, and is idempotent."""
    storage = await _seeded_storage()
    llm = MockAgentLLM()

    checkpoint = await run_application_dag(
        DAGRunRequest(
            user_id="tanishka",
            url="https://jobs.example.com/hitl-job",
            raw_html_override=VALID_HTML,
        ),
        llm=llm,
        storage=storage,
    )
    assert checkpoint.resume_artifact is not None
    assert checkpoint.email_draft is not None

    contact_id = checkpoint.selected_contact_id

    # 1. Forged HMAC is rejected
    bad_sig = sign_approval_payload(
        secret_key="wrong-secret",
        thread_id=checkpoint.thread_id,
        user_id="tanishka",
        job_id=checkpoint.job_id,
        contact_id=contact_id,
        resume_version=1,
        email_version=1,
        nonce="nonce-forged",
    )
    with pytest.raises(ApprovalInvalidError):
        await approve_dag_thread(bad_sig, storage=storage, approval_secret=TEST_SECRET)
    assert await storage.approval_queue.list_events() == []

    # 2. Refine resume to v2, then try to approve stale v1 -> rejected
    ref_res = await refine_resume(
        user_id="tanishka",
        job_id=checkpoint.job_id,
        message="Emphasize LangGraph orchestration",
        llm=llm,
        storage=storage,
    )
    assert ref_res.current_version == 2

    stale_payload = sign_approval_payload(
        secret_key=TEST_SECRET,
        thread_id=checkpoint.thread_id,
        user_id="tanishka",
        job_id=checkpoint.job_id,
        contact_id=contact_id,
        resume_version=1,  # stale! active is now v2
        email_version=1,
        nonce="nonce-stale",
    )
    with pytest.raises(StaleVersionError):
        await approve_dag_thread(stale_payload, storage=storage, approval_secret=TEST_SECRET)
    assert await storage.approval_queue.list_events() == []

    # 3. Valid approval for current v2 resume + v1 email succeeds and publishes 1 event
    valid_payload = sign_approval_payload(
        secret_key=TEST_SECRET,
        thread_id=checkpoint.thread_id,
        user_id="tanishka",
        job_id=checkpoint.job_id,
        contact_id=contact_id,
        resume_version=2,
        email_version=1,
        nonce="nonce-valid-1",
    )
    first_approve = await approve_dag_thread(
        valid_payload,
        storage=storage,
        approval_secret=TEST_SECRET,
    )
    assert first_approve.status == DAGStatus.APPROVED
    assert first_approve.already_approved is False
    assert first_approve.event.resume_version == 2
    assert first_approve.event.email_version == 1
    assert len(await storage.approval_queue.list_events()) == 1

    # 4. Double-click idempotency: same payload returns already_approved=True and still 1 event
    second_approve = await approve_dag_thread(
        valid_payload,
        storage=storage,
        approval_secret=TEST_SECRET,
    )
    assert second_approve.already_approved is True
    assert second_approve.event.event_id == first_approve.event.event_id
    assert len(await storage.approval_queue.list_events()) == 1

    # 5. Replaying the same nonce with a DIFFERENT contact_id is rejected
    replay_payload = sign_approval_payload(
        secret_key=TEST_SECRET,
        thread_id=checkpoint.thread_id,
        user_id="tanishka",
        job_id=checkpoint.job_id,
        contact_id="different-contact",
        resume_version=2,
        email_version=1,
        nonce="nonce-valid-1",
    )
    with pytest.raises(NonceReplayError):
        await approve_dag_thread(replay_payload, storage=storage, approval_secret=TEST_SECRET)


@pytest.mark.unit
def test_checkpoint_survives_process_restart_via_fastapi() -> None:
    """Creating a fresh FastAPI app against the same storage resumes and approves the thread."""
    storage = build_in_memory_storage()
    llm = MockAgentLLM()

    # Process 1: start DAG and pause at HITL
    app_before_restart = create_app(storage=storage, llm=llm)
    client1 = TestClient(app_before_restart)
    run_resp = client1.post(
        "/runs",
        json={
            "user_id": "tanishka",
            "url": "https://jobs.example.com/restart-test",
            "raw_html_override": VALID_HTML,
        },
    )
    assert run_resp.status_code == 200
    run_data = run_resp.json()
    thread_id = run_data["thread_id"]
    assert run_data["status"] == "AWAITING_APPROVAL"

    # Simulate process restart: brand-new FastAPI app instance backed by the persisted ThreadStore
    app_after_restart = create_app(storage=storage, llm=llm)
    client2 = TestClient(app_after_restart)

    get_resp = client2.get(f"/runs/{thread_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["status"] == "AWAITING_APPROVAL"

    # Sign using default dev secret configured in Settings
    payload = sign_approval_payload(
        secret_key="default-dev-approval-secret",
        thread_id=thread_id,
        user_id="tanishka",
        job_id=run_data["job_id"],
        contact_id=run_data["selected_contact_id"],
        resume_version=run_data["resume_artifact"]["version"],
        email_version=run_data["email_draft"]["version"],
        nonce="restart-nonce-1",
    )
    approve_resp = client2.post("/approve", json=payload.model_dump(mode="json"))
    assert approve_resp.status_code == 200
    assert approve_resp.json()["status"] == "APPROVED"
    assert approve_resp.json()["already_approved"] is False

    # Double-click on restarted app is idempotent
    approve_resp_2 = client2.post("/approve", json=payload.model_dump(mode="json"))
    assert approve_resp_2.status_code == 200
    assert approve_resp_2.json()["already_approved"] is True


@pytest.mark.unit
async def test_cli_run_subcommand_executes_dag_and_approve_demo(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`run` CLI subcommand executes full S3->(S4||S5||S6)->S7 DAG and HITL approve demo."""
    code = await async_main(
        [
            "run",
            "tests/fixtures/jobs/valid_job.html",
            "--user-id",
            "cli-tester",
            "--approve-demo",
            "--mock",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "=== S8 Full Application DAG ===" in out
    assert "[DAG Status]       AWAITING_APPROVAL" in out
    assert "[HITL Approval]    APPROVED" in out
    assert "[Idempotency]      already_approved=True" in out
