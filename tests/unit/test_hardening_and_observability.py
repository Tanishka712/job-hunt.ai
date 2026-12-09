"""Unit tests for S12 Hardening: DAG load test, trace/cost recording, backup/restore, retention."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.fakes.llm import MockAgentLLM
from app.agents.email.state import build_email_session_id
from app.agents.resume.state import build_resume_session_id
from app.cli import async_main
from app.core.backup import (
    BackupIntegrityError,
    export_storage_backup,
    restore_storage_backup,
)
from app.core.container import build_in_memory_storage
from app.core.retention import RETENTION_POLICIES, verify_storage_retention_config
from app.core.seed import seed_user_data
from app.graphs.dag import run_application_dag
from app.graphs.schemas import DAGRunRequest, DAGStatus
from app.main import create_app

VALID_HTML = Path("tests/fixtures/jobs/valid_job.html").read_text(encoding="utf-8")


@pytest.mark.unit
async def test_dag_concurrent_load_test_records_trace_and_cost_per_run() -> None:
    """15 concurrent DAG runs all succeed without cross-thread leaks and record cost-per-run."""
    concurrency = 15

    async def _run_one(idx: int) -> tuple[str, float, int]:
        storage = build_in_memory_storage()
        uid = f"load-user-{idx}"
        await seed_user_data(
            user_id=uid,
            profile_repo=storage.profile_repo,
            blob_store=storage.blob_store,
            vector_store=storage.vector_store,
        )
        cp = await run_application_dag(
            DAGRunRequest(
                user_id=uid,
                url=f"https://jobs.example.com/load-{idx}",
                raw_html_override=VALID_HTML,
            ),
            llm=MockAgentLLM(),
            storage=storage,
        )
        assert cp.status == DAGStatus.AWAITING_APPROVAL
        assert cp.user_id == uid
        trace = storage.trace_store.get(cp.thread_id)
        assert trace is not None
        assert trace.thread_id == cp.thread_id
        assert trace.total_duration_ms >= 0.0
        assert trace.total_tokens > 0
        assert trace.total_estimated_cost_usd > 0.0
        assert len(trace.spans) >= 5
        return cp.thread_id, trace.total_estimated_cost_usd, trace.total_tokens

    results = await asyncio.gather(*(_run_one(i) for i in range(concurrency)))
    assert len(results) == concurrency
    thread_ids = {tid for tid, _, _ in results}
    assert len(thread_ids) == concurrency


@pytest.mark.unit
def test_observability_metrics_endpoints_return_run_traces_and_costs() -> None:
    """GET /metrics/runs and GET /metrics/runs/{thread_id} expose latency and cost-per-run."""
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

    run_resp = client.post(
        "/runs",
        json={
            "user_id": "tanishka",
            "url": "https://jobs.example.com/obs-endpoint",
            "raw_html_override": VALID_HTML,
        },
    )
    assert run_resp.status_code == 200
    thread_id = run_resp.json()["thread_id"]

    summary = client.get("/metrics/runs")
    assert summary.status_code == 200
    data = summary.json()
    assert data["total_runs"] == 1
    assert data["total_estimated_cost_usd"] > 0.0
    assert len(data["recent_traces"]) == 1

    single = client.get(f"/metrics/runs/{thread_id}")
    assert single.status_code == 200
    trace = single.json()
    assert trace["thread_id"] == thread_id
    assert trace["total_tokens"] > 0
    assert any(s["stage"] == "job_finder" for s in trace["spans"])


@pytest.mark.unit
async def test_cosmos_backup_and_restore_drill_verifies_checksum_and_parity() -> None:
    """Backup exports checksummed snapshot, rejects tampering, and restores cleanly to new store."""
    src_storage = build_in_memory_storage()
    await seed_user_data(
        user_id="tanishka",
        profile_repo=src_storage.profile_repo,
        blob_store=src_storage.blob_store,
        vector_store=src_storage.vector_store,
    )
    cp = await run_application_dag(
        DAGRunRequest(
            user_id="tanishka",
            url="https://jobs.example.com/backup-drill",
            raw_html_override=VALID_HTML,
        ),
        llm=MockAgentLLM(),
        storage=src_storage,
    )

    resume_sid = build_resume_session_id("tanishka", cp.job_id)
    email_sid = build_email_session_id("tanishka", cp.job_id, cp.selected_contact_id)

    snapshot = await export_storage_backup(
        src_storage,
        user_ids=["tanishka"],
        thread_ids=[cp.thread_id],
        session_ids=[resume_sid, email_sid],
    )
    assert len(snapshot.sha256_checksum) == 64

    # Tampered snapshot MUST be rejected
    tampered = snapshot.model_copy(update={"sha256_checksum": "0" * 64})
    with pytest.raises(BackupIntegrityError, match="checksum mismatch"):
        await restore_storage_backup(tampered, build_in_memory_storage())

    # Clean restore into brand-new storage container
    dst_storage = build_in_memory_storage()
    report = await restore_storage_backup(snapshot, dst_storage)
    assert report.verified_checksum is True
    assert report.restored_profiles == 1
    assert report.restored_applications == 1
    assert report.restored_threads == 1
    assert report.restored_sessions == 2

    restored_profile = await dst_storage.profile_repo.get("tanishka")
    assert restored_profile is not None
    assert restored_profile.full_name != ""
    restored_cp = await dst_storage.thread_store.get_checkpoint(cp.thread_id)
    assert restored_cp is not None
    assert restored_cp["job_id"] == cp.job_id
    restored_resume_versions = await dst_storage.agent_session_store.list_versions(resume_sid)
    assert len(restored_resume_versions) == 1


@pytest.mark.unit
def test_retention_policies_verified_against_storage_containers() -> None:
    """All storage container TTLs comply with declared S12 retention rules."""
    assert "job_hashes" in RETENTION_POLICIES
    assert "company_briefs" in RETENTION_POLICIES
    assert "screenshots" in RETENTION_POLICIES

    storage = build_in_memory_storage()
    report = verify_storage_retention_config(storage)
    assert report.compliant is True
    assert report.violations == []


@pytest.mark.unit
async def test_cli_load_test_and_backup_drill_subcommands(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`load-test` and `backup-drill` CLI diagnostics run cleanly in mock mode."""
    code1 = await async_main(["load-test", "--concurrency", "4", "--user-id", "cli-load", "--mock"])
    assert code1 == 0
    out1 = capsys.readouterr().out
    assert "=== S12 DAG Concurrent Load Test ===" in out1
    assert "[Success Rate]     4 / 4" in out1
    assert "[Avg Cost / Run]" in out1

    code2 = await async_main(["backup-drill", "--user-id", "cli-drill", "--mock"])
    assert code2 == 0
    out2 = capsys.readouterr().out
    assert "=== S12 Storage Backup & Restore Drill ===" in out2
    assert "[Checksum Valid]   True" in out2
    assert "[Restore Parity]   PASS" in out2
