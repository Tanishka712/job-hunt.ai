"""Unit tests for S11 Playwright Worker — Real Submit (sandbox form, verifier, kill switch, cap)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.adapters.browser.sandbox_driver import LocalSandboxBrowserDriver
from app.adapters.fakes.llm import MockAgentLLM
from app.cli import async_main
from app.core.container import StorageContainer, build_in_memory_storage
from app.core.seed import seed_user_data
from app.graphs.dag import approve_dag_thread, run_application_dag
from app.graphs.schemas import DAGRunRequest
from app.guardrails.approval import sign_approval_payload
from app.ports.storage import ApplicationStatus
from app.workers.controls import (
    DailyCapExceededError,
    KillSwitchEngagedError,
    WorkerSafetyControls,
)
from app.workers.real_submit import execute_real_submit
from app.workers.verifier import verify_submission_confirmation

SAMPLE_FORM_HTML = Path("tests/fixtures/forms/sample_ats_form.html").read_text(encoding="utf-8")
CAPTCHA_FORM_HTML = Path("tests/fixtures/forms/captcha_form.html").read_text(encoding="utf-8")
VALID_JOB_HTML = Path("tests/fixtures/jobs/valid_job.html").read_text(encoding="utf-8")
TEST_SECRET = "default-dev-approval-secret"


@contextmanager
def _serve_sandbox_ats(
    *,
    confirm_success: bool = True,
    use_captcha: bool = False,
) -> Iterator[tuple[str, list[bytes]]]:
    received_posts: list[bytes] = []
    form_html = CAPTCHA_FORM_HTML if use_captcha else SAMPLE_FORM_HTML

    class _SandboxHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            _ = (format, args)

        def do_GET(self) -> None:
            if self.path.startswith("/apply"):
                body = form_html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path.startswith("/confirmation"):
                body = (
                    b"<html><body><h1>Thank you for applying!</h1>"
                    b"<p>Your application has been received. Confirmation ID: SBX-2026-991</p>"
                    b"</body></html>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            received_posts.append(raw)
            if confirm_success:
                self.send_response(303)
                self.send_header("Location", "/confirmation")
                self.end_headers()
            else:
                body = (
                    b"<html><body><h1>Something went wrong</h1>"
                    b"<p>Validation error: failed to submit your form. Please try again.</p>"
                    b"</body></html>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _SandboxHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/apply", received_posts
    finally:
        server.shutdown()
        server.server_close()


async def _prepare_approved(
    storage: StorageContainer | None = None,
    *,
    job_slug: str = "s11-job-1",
) -> StorageContainer:
    store = storage or build_in_memory_storage()
    if await store.profile_repo.get("tanishka") is None:
        await seed_user_data(
            user_id="tanishka",
            profile_repo=store.profile_repo,
            blob_store=store.blob_store,
            vector_store=store.vector_store,
        )
    cp = await run_application_dag(
        DAGRunRequest(
            user_id="tanishka",
            url=f"https://jobs.example.com/{job_slug}",
            raw_html_override=VALID_JOB_HTML.replace(
                "Senior AI Platform Engineer",
                f"Senior AI Platform Engineer {job_slug}",
            ),
        ),
        llm=MockAgentLLM(),
        storage=store,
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
        nonce=f"nonce-{job_slug}",
    )
    await approve_dag_thread(payload, storage=store, approval_secret=TEST_SECRET)
    return store


@pytest.mark.unit
def test_post_submit_verification_loop_true_and_false() -> None:
    """Verification loop detects real confirmation signals and rejects error/ambiguous pages."""
    ok = verify_submission_confirmation(
        "<h1>Thank you for applying!</h1><p>Application received.</p>",
        "https://ats.example.com/confirmation",
    )
    assert ok.verified is True
    assert "thank you for applying" in ok.confirmation_text.lower()

    bad = verify_submission_confirmation(
        "<h1>Something went wrong</h1><p>Validation error: please try again.</p>",
        "https://ats.example.com/apply",
    )
    assert bad.verified is False
    assert "error" in bad.reason.lower()

    ambiguous = verify_submission_confirmation(
        "<html><body><p>Loading portal...</p></body></html>",
        "https://ats.example.com/apply",
    )
    assert ambiguous.verified is False


@pytest.mark.unit
async def test_real_submit_sandbox_verified_writes_applied_and_increments_cap() -> None:
    """Verified sandbox submission writes APPLIED, saves screenshot, and counts against cap."""
    storage = await _prepare_approved(job_slug="sandbox-ok")
    event = (await storage.approval_queue.list_events())[0]
    controls = WorkerSafetyControls(daily_application_cap=5)
    driver = LocalSandboxBrowserDriver()

    with _serve_sandbox_ats(confirm_success=True) as (apply_url, posts):
        result = await execute_real_submit(
            event,
            target_url=apply_url,
            storage=storage,
            driver=driver,
            controls=controls,
            approval_secret=TEST_SECRET,
            enable_real_submit=True,
            per_application_confirmed=True,
        )

    assert len(posts) == 1
    assert driver.submit_clicked is True
    assert result.submit_clicked is True
    assert result.status == ApplicationStatus.APPLIED
    assert result.verification is not None
    assert result.verification.verified is True
    assert result.dashboard_alert is None
    assert result.screenshot_blob_url is not None
    assert controls.today_count("tanishka") == 1

    app_rec = await storage.application_repo.get("tanishka", event.job_id)
    assert app_rec is not None
    assert app_rec.status == ApplicationStatus.APPLIED


@pytest.mark.unit
async def test_real_submit_unverified_never_writes_applied_and_emits_alert() -> None:
    """Unverified post-submit page writes FAILED, saves screenshot, and emits DashboardAlert."""
    storage = await _prepare_approved(job_slug="sandbox-unverified")
    event = (await storage.approval_queue.list_events())[0]
    controls = WorkerSafetyControls(daily_application_cap=5)
    driver = LocalSandboxBrowserDriver()

    with _serve_sandbox_ats(confirm_success=False) as (apply_url, _posts):
        result = await execute_real_submit(
            event,
            target_url=apply_url,
            storage=storage,
            driver=driver,
            controls=controls,
            approval_secret=TEST_SECRET,
            enable_real_submit=True,
            per_application_confirmed=True,
        )

    assert result.submit_clicked is True
    assert result.status == ApplicationStatus.FAILED
    assert result.verification is not None
    assert result.verification.verified is False
    assert result.dashboard_alert is not None
    assert result.dashboard_alert.severity == "HIGH"
    assert result.screenshot_blob_url is not None
    assert controls.today_count("tanishka") == 0

    app_rec = await storage.application_repo.get("tanishka", event.job_id)
    assert app_rec is not None
    assert app_rec.status == ApplicationStatus.FAILED


@pytest.mark.unit
async def test_kill_switch_engaged_mid_run_halts_before_submit_click() -> None:
    """Engaging global kill switch mid-run halts execution BEFORE clicking submit."""
    storage = await _prepare_approved(job_slug="sandbox-killswitch")
    event = (await storage.approval_queue.list_events())[0]
    controls = WorkerSafetyControls(daily_application_cap=5)

    async def _trip_kill_switch_before_submit() -> None:
        controls.activate_kill_switch("Operator emergency halt mid-run")

    driver = LocalSandboxBrowserDriver(before_submit_hook=_trip_kill_switch_before_submit)

    with (
        _serve_sandbox_ats(confirm_success=True) as (apply_url, posts),
        pytest.raises(KillSwitchEngagedError, match="Operator emergency halt"),
    ):
        await execute_real_submit(
            event,
            target_url=apply_url,
            storage=storage,
            driver=driver,
            controls=controls,
            approval_secret=TEST_SECRET,
            enable_real_submit=True,
            per_application_confirmed=True,
        )

    assert driver.submit_clicked is False
    assert posts == []
    app_rec = await storage.application_repo.get("tanishka", event.job_id)
    assert app_rec is not None
    assert app_rec.status != ApplicationStatus.APPLIED


@pytest.mark.unit
async def test_daily_application_cap_blocks_excess_submissions() -> None:
    """Daily cap prevents submitting more than `daily_application_cap` applications per day."""
    storage1 = await _prepare_approved(job_slug="cap-job-1")
    storage2 = await _prepare_approved(job_slug="cap-job-2")
    event1 = (await storage1.approval_queue.list_events())[0]
    event2 = (await storage2.approval_queue.list_events())[0]

    controls = WorkerSafetyControls(daily_application_cap=1)

    with _serve_sandbox_ats(confirm_success=True) as (apply_url, posts):
        first = await execute_real_submit(
            event1,
            target_url=apply_url,
            storage=storage1,
            driver=LocalSandboxBrowserDriver(),
            controls=controls,
            approval_secret=TEST_SECRET,
            enable_real_submit=True,
            per_application_confirmed=True,
        )
        assert first.status == ApplicationStatus.APPLIED
        assert len(posts) == 1

        driver2 = LocalSandboxBrowserDriver()
        with pytest.raises(DailyCapExceededError, match="Daily application cap"):
            await execute_real_submit(
                event2,
                target_url=apply_url,
                storage=storage2,
                driver=driver2,
                controls=controls,
                approval_secret=TEST_SECRET,
                enable_real_submit=True,
                per_application_confirmed=True,
            )
        assert driver2.submit_clicked is False
        assert len(posts) == 1


@pytest.mark.unit
async def test_cli_submit_sandbox_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    """`submit-sandbox` CLI subcommand runs sandbox verified submission end-to-end."""
    code = await async_main(
        [
            "submit-sandbox",
            "tests/fixtures/jobs/valid_job.html",
            "--user-id",
            "cli-tester",
            "--enable-real-submit",
            "--confirm",
            "--mock",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "=== S11 Playwright Worker (Sandbox Real Submit) ===" in out
    assert "[Worker Status]    APPLIED" in out
    assert "[Submit Clicked]   True" in out
    assert "[Verified]         True" in out
