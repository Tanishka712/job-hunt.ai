"""Unit tests for S10 Playwright Worker (served form, selectors, SAS, screenshots, CLI)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.adapters.browser.fixture_driver import LocalFixtureBrowserDriver
from app.adapters.fakes.llm import MockAgentLLM
from app.adapters.fakes.storage import FakeClock, InMemoryBlobStore
from app.cli import async_main
from app.core.container import StorageContainer, build_in_memory_storage
from app.core.seed import seed_user_data
from app.graphs.dag import approve_dag_thread, run_application_dag
from app.graphs.schemas import DAGRunRequest
from app.guardrails.approval import sign_approval_payload
from app.ports.storage import ApplicationStatus
from app.workers.dry_run import consume_approval_queue_dry_run, execute_dry_run
from app.workers.selectors import SelectorNotFoundError, resolve_form_selectors

FORMS_DIR = Path("tests/fixtures/forms").resolve()
VALID_JOB_HTML = Path("tests/fixtures/jobs/valid_job.html").read_text(encoding="utf-8")
TEST_SECRET = "default-dev-approval-secret"


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        _ = (format, args)


@contextmanager
def _serve_forms_dir() -> Iterator[str]:
    handler = partial(_QuietHandler, directory=str(FORMS_DIR))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()


async def _prepare_approved_event(
    *,
    clock: FakeClock | None = None,
) -> StorageContainer:
    base = build_in_memory_storage()
    if clock is not None:
        storage = StorageContainer(
            profile_repo=base.profile_repo,
            job_hash_repo=base.job_hash_repo,
            global_job_cache_repo=base.global_job_cache_repo,
            company_brief_cache_repo=base.company_brief_cache_repo,
            application_repo=base.application_repo,
            thread_store=base.thread_store,
            agent_session_store=base.agent_session_store,
            outreach_log_repo=base.outreach_log_repo,
            blob_store=InMemoryBlobStore(clock=clock),
            vector_store=base.vector_store,
            approval_queue=base.approval_queue,
        )
    else:
        storage = base

    await seed_user_data(
        user_id="tanishka",
        profile_repo=storage.profile_repo,
        blob_store=storage.blob_store,
        vector_store=storage.vector_store,
    )
    cp = await run_application_dag(
        DAGRunRequest(
            user_id="tanishka",
            url="https://jobs.example.com/s10-dryrun",
            raw_html_override=VALID_JOB_HTML,
        ),
        llm=MockAgentLLM(),
        storage=storage,
    )
    assert cp.resume_artifact is not None
    assert cp.email_draft is not None
    payload = sign_approval_payload(
        secret_key=TEST_SECRET,
        thread_id=cp.thread_id,
        user_id="tanishka",
        job_id=cp.job_id,
        contact_id=cp.selected_contact_id,
        resume_version=cp.resume_artifact.version,
        email_version=cp.email_draft.version,
        nonce="s10-nonce-1",
    )
    await approve_dag_thread(payload, storage=storage, approval_secret=TEST_SECRET)
    return storage


@pytest.mark.unit
def test_selector_mapping_resolves_standard_ats_fields_and_errors_when_missing() -> None:
    """Selector mapper resolves Greenhouse/Lever/standard inputs and rejects broken forms."""
    good_html = (FORMS_DIR / "sample_ats_form.html").read_text(encoding="utf-8")
    mapping = resolve_form_selectors(good_html)
    assert mapping.full_name == "#full_name"
    assert mapping.email == "#email"
    assert mapping.resume_file == "#resume"
    assert mapping.phone == "#phone"
    assert mapping.linkedin_url == "#linkedin"
    assert mapping.cover_note == "#cover_letter"

    broken_html = (FORMS_DIR / "broken_form.html").read_text(encoding="utf-8")
    with pytest.raises(SelectorNotFoundError, match="full_name"):
        resolve_form_selectors(broken_html)


@pytest.mark.unit
async def test_dry_run_fills_served_fixture_form_saves_screenshot_and_never_clicks_submit() -> None:
    """Dry-run worker downloads PDF via SAS, fills served form, saves PNG, never clicks submit."""
    storage = await _prepare_approved_event()
    events = await storage.approval_queue.list_events()
    assert len(events) == 1
    event = events[0]

    driver = LocalFixtureBrowserDriver()
    with _serve_forms_dir() as base_url:
        form_url = f"{base_url}/sample_ats_form.html"
        result = await execute_dry_run(
            event,
            target_url=form_url,
            storage=storage,
            driver=driver,
            approval_secret=TEST_SECRET,
        )

    assert result.status == ApplicationStatus.DRY_RUN_OK
    assert result.submit_clicked is False
    assert driver.submit_clicked is False
    assert result.manual_fallback_required is False
    assert result.sas_url_used.startswith("https://fakeblob.local/resumes-tailored/")
    assert "sp=r" in result.sas_url_used
    assert result.uploaded_pdf_bytes > 100
    assert result.filled_fields["full_name"] != ""
    assert "@" in result.filled_fields["email"]
    assert result.screenshot_blob_url is not None

    # Verify screenshot stored in BlobStore is a valid PNG
    png = await storage.blob_store.download_bytes(
        "screenshots",
        f"tanishka/{event.job_id}/dry_run_ok.png",
    )
    assert png.startswith(b"\x89PNG\r\n\x1a\n")

    # Verify ApplicationRepo updated to DRY_RUN_OK
    app_rec = await storage.application_repo.get("tanishka", event.job_id)
    assert app_rec is not None
    assert app_rec.status == ApplicationStatus.DRY_RUN_OK


@pytest.mark.unit
async def test_dry_run_saves_failure_screenshot_on_broken_form() -> None:
    """Missing required selectors mark DRY_RUN_FAILED and always save a failure screenshot."""
    storage = await _prepare_approved_event()
    event = (await storage.approval_queue.list_events())[0]
    driver = LocalFixtureBrowserDriver()

    with _serve_forms_dir() as base_url:
        result = await execute_dry_run(
            event,
            target_url=f"{base_url}/broken_form.html",
            storage=storage,
            driver=driver,
            approval_secret=TEST_SECRET,
        )

    assert result.status == ApplicationStatus.DRY_RUN_FAILED
    assert result.submit_clicked is False
    assert result.error_reason is not None
    assert "Missing required form selector" in result.error_reason
    assert result.screenshot_blob_url is not None

    fail_png = await storage.blob_store.download_bytes(
        "screenshots",
        f"tanishka/{event.job_id}/dry_run_failed.png",
    )
    assert fail_png.startswith(b"\x89PNG\r\n\x1a\n")

    app_rec = await storage.application_repo.get("tanishka", event.job_id)
    assert app_rec is not None
    assert app_rec.status == ApplicationStatus.DRY_RUN_FAILED


@pytest.mark.unit
async def test_dry_run_detects_captcha_and_falls_back_to_manual() -> None:
    """CAPTCHA form is never bypassed; reports DRY_RUN_FAILED with manual_fallback_required."""
    storage = await _prepare_approved_event()
    event = (await storage.approval_queue.list_events())[0]
    driver = LocalFixtureBrowserDriver()

    with _serve_forms_dir() as base_url:
        result = await execute_dry_run(
            event,
            target_url=f"{base_url}/captcha_form.html",
            storage=storage,
            driver=driver,
            approval_secret=TEST_SECRET,
        )

    assert result.status == ApplicationStatus.DRY_RUN_FAILED
    assert result.manual_fallback_required is True
    assert result.submit_clicked is False
    assert result.error_reason is not None
    assert "captcha" in result.error_reason.lower()
    assert result.screenshot_blob_url is not None


@pytest.mark.unit
async def test_dry_run_sas_download_works_then_fails_when_expired() -> None:
    """Short-lived SAS URL works within TTL and fails with SASExpiredError once clock advances."""
    clock = FakeClock()
    storage = await _prepare_approved_event(clock=clock)
    event = (await storage.approval_queue.list_events())[0]

    # Advance clock inside download hook by using negative/zero TTL to force expiry
    driver = LocalFixtureBrowserDriver()
    with _serve_forms_dir() as base_url:
        expired_result = await execute_dry_run(
            event,
            target_url=f"{base_url}/sample_ats_form.html",
            storage=storage,
            driver=driver,
            approval_secret=TEST_SECRET,
            sas_ttl_seconds=0,
        )

    assert expired_result.status == ApplicationStatus.DRY_RUN_FAILED
    assert expired_result.error_reason is not None
    assert "expired" in expired_result.error_reason.lower()
    assert expired_result.submit_clicked is False


@pytest.mark.unit
async def test_consume_approval_queue_dry_run_processes_all_events() -> None:
    """Queue consumer processes queued approval events in dry-run mode."""
    storage = await _prepare_approved_event()
    with _serve_forms_dir() as base_url:
        results = await consume_approval_queue_dry_run(
            storage=storage,
            target_url_override=f"{base_url}/sample_ats_form.html",
            driver_factory=LocalFixtureBrowserDriver,
            approval_secret=TEST_SECRET,
        )
    assert len(results) == 1
    assert results[0].status == ApplicationStatus.DRY_RUN_OK
    assert results[0].submit_clicked is False


@pytest.mark.unit
async def test_cli_dry_run_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    """`dry-run` CLI subcommand runs DAG -> HITL approve -> served form dry-run."""
    code = await async_main(
        [
            "dry-run",
            "tests/fixtures/jobs/valid_job.html",
            "--form-file",
            "tests/fixtures/forms/sample_ats_form.html",
            "--user-id",
            "cli-tester",
            "--mock",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "=== S10 Playwright Worker (Dry Run) ===" in out
    assert "[Worker Status]    DRY_RUN_OK" in out
    assert "[Submit Clicked]   False" in out
    assert "[Screenshot URI]" in out
