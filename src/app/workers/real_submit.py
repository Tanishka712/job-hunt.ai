"""S11 Playwright Worker — Real Submit (5-gate safety, post-submit verification, kill switch)."""

from __future__ import annotations

from app.core.container import StorageContainer
from app.graphs.dag import WORKER_TOOL_NAME
from app.guardrails.risk import Risk, tool
from app.ports.browser import SubmitCapableBrowserDriver
from app.ports.queue import ApprovalQueueEvent
from app.ports.storage import ApplicationStatus
from app.workers.controls import (
    DailyCapExceededError,
    KillSwitchEngagedError,
    WorkerSafetyControls,
)
from app.workers.dry_run import (
    RealSubmitDisabledError,
    _download_resume_via_sas,
    _record_status,
)
from app.workers.schemas import DashboardAlert, RealSubmitResult
from app.workers.selectors import resolve_form_selectors, resolve_submit_selector
from app.workers.verifier import verify_submission_confirmation


class ConfirmationRequiredError(PermissionError):
    """Raised when per-application human confirmation is missing for a real submission."""


@tool(WORKER_TOOL_NAME, risk=Risk.R3_SIDE_EFFECT)
async def _submit_application_r3(
    driver: SubmitCapableBrowserDriver,
    submit_selector: str,
) -> tuple[str, str]:
    """R3 tool: click submit ONLY after ApprovalToken verification and return (html, final_url)."""
    await driver.click_submit(submit_selector)
    html = await driver.get_html()
    final_url = await driver.current_url()
    return html, final_url


async def execute_real_submit(
    event: ApprovalQueueEvent,
    *,
    target_url: str,
    storage: StorageContainer,
    driver: SubmitCapableBrowserDriver,
    controls: WorkerSafetyControls,
    approval_secret: str = "default-dev-approval-secret",
    enable_real_submit: bool = False,
    per_application_confirmed: bool = False,
    sas_ttl_seconds: int = 300,
) -> RealSubmitResult:
    """Execute a real ATS submission behind 5 safety gates and post-submit verification."""
    # Gate 1: Global feature flag
    if not enable_real_submit:
        raise RealSubmitDisabledError(
            "Real submission is disabled (`enable_real_submit=False`). Use dry-run first."
        )

    # Gate 2: Explicit per-application confirmation
    if not per_application_confirmed:
        raise ConfirmationRequiredError(
            f"Per-application confirmation is required before submitting job '{event.job_id}'."
        )

    # Gate 3: Pre-run global kill switch & daily cap
    controls.assert_not_killed()
    controls.assert_under_daily_cap(event.user_id)

    # Gate 4: Validate ApprovalToken BEFORE opening any browser (also enforced inside R3 tool)
    from app.guardrails.risk import require_valid_approval

    require_valid_approval(
        event.approval_token,
        expected_tool_name=WORKER_TOOL_NAME,
        secret_key=approval_secret,
    )

    sas_url = ""
    uploaded_pdf_bytes = 0
    filled_fields: dict[str, str] = {}
    screenshot_url: str | None = None

    try:
        # Download tailored PDF via short-lived read-only SAS URL
        sas_url, pdf_bytes = await _download_resume_via_sas(
            storage.blob_store,
            user_id=event.user_id,
            job_id=event.job_id,
            resume_version=event.resume_version,
            sas_ttl_seconds=sas_ttl_seconds,
        )
        uploaded_pdf_bytes = len(pdf_bytes)

        profile = await storage.profile_repo.get(event.user_id)
        if profile is None:
            raise ValueError(f"User profile '{event.user_id}' not found.")

        await driver.open(target_url)

        # Anti-bot / CAPTCHA check: NEVER bypass, fall back gracefully to manual
        if await driver.has_captcha():
            png = await driver.screenshot()
            screenshot_url = await storage.blob_store.upload_bytes(
                "screenshots",
                f"{event.user_id}/{event.job_id}/submit_captcha.png",
                png,
                "image/png",
            )
            await _record_status(
                storage,
                user_id=event.user_id,
                job_id=event.job_id,
                status=ApplicationStatus.FAILED,
            )
            alert = DashboardAlert(
                severity="MEDIUM",
                code="CAPTCHA_MANUAL_FALLBACK",
                message="CAPTCHA detected — ready to submit manually with prepared materials.",
                screenshot_blob_url=screenshot_url,
            )
            return RealSubmitResult(
                event_id=event.event_id,
                user_id=event.user_id,
                job_id=event.job_id,
                target_url=target_url,
                status=ApplicationStatus.FAILED,
                submit_clicked=False,
                manual_fallback_required=True,
                sas_url_used=sas_url,
                uploaded_pdf_bytes=uploaded_pdf_bytes,
                filled_fields=filled_fields,
                screenshot_blob_url=screenshot_url,
                dashboard_alert=alert,
                error_reason=alert.message,
            )

        # Resolve selectors and fill form
        html = await driver.get_html()
        mapping = resolve_form_selectors(html)
        submit_selector = resolve_submit_selector(html)

        await driver.fill(mapping.full_name, profile.full_name)
        filled_fields["full_name"] = profile.full_name
        await driver.fill(mapping.email, profile.email)
        filled_fields["email"] = profile.email

        if mapping.phone and profile.phone:
            await driver.fill(mapping.phone, profile.phone)
            filled_fields["phone"] = profile.phone
        if mapping.location and profile.location:
            await driver.fill(mapping.location, profile.location)
            filled_fields["location"] = profile.location

        linkedin = next((lnk for lnk in profile.links if "linkedin" in lnk.lower()), "")
        if mapping.linkedin_url and linkedin:
            await driver.fill(mapping.linkedin_url, linkedin)
            filled_fields["linkedin_url"] = linkedin

        if mapping.cover_note:
            note = (
                f"Tailored application for job {event.job_id} "
                f"(resume v{event.resume_version}, outreach v{event.email_version})."
            )
            await driver.fill(mapping.cover_note, note)
            filled_fields["cover_note"] = note

        pdf_filename = f"resume_v{event.resume_version}.pdf"
        await driver.upload_file(mapping.resume_file, pdf_filename, pdf_bytes)
        filled_fields["resume_file"] = pdf_filename

        # Optional pre-submit hook (lets tests engage kill switch mid-run)
        pre_hook = getattr(driver, "run_before_submit_hook", None)
        if callable(pre_hook):
            await pre_hook()

        # Gate 5 (mid-run): Re-check global kill switch & daily cap RIGHT BEFORE clicking submit!
        controls.assert_not_killed()
        controls.assert_under_daily_cap(event.user_id)

        # Invoke R3 submit tool (verifies ApprovalToken via @tool decorator)
        post_html, final_url = await _submit_application_r3(
            driver,
            submit_selector,
            approval=event.approval_token,
            approval_secret=approval_secret,
        )

        # Post-execution verification loop
        verification = verify_submission_confirmation(post_html, final_url)
        if verification.verified:
            ok_png = await driver.screenshot()
            screenshot_url = await storage.blob_store.upload_bytes(
                "screenshots",
                f"{event.user_id}/{event.job_id}/submit_confirmed.png",
                ok_png,
                "image/png",
            )
            controls.record_verified_submission(event.user_id)
            await _record_status(
                storage,
                user_id=event.user_id,
                job_id=event.job_id,
                status=ApplicationStatus.APPLIED,
            )
            return RealSubmitResult(
                event_id=event.event_id,
                user_id=event.user_id,
                job_id=event.job_id,
                target_url=target_url,
                status=ApplicationStatus.APPLIED,
                submit_clicked=True,
                manual_fallback_required=False,
                sas_url_used=sas_url,
                uploaded_pdf_bytes=uploaded_pdf_bytes,
                filled_fields=filled_fields,
                screenshot_blob_url=screenshot_url,
                verification=verification,
            )

        # Unverified post-submit: NEVER write APPLIED; save screenshot + emit DashboardAlert
        fail_png = await driver.screenshot()
        screenshot_url = await storage.blob_store.upload_bytes(
            "screenshots",
            f"{event.user_id}/{event.job_id}/submit_unverified.png",
            fail_png,
            "image/png",
        )
        await _record_status(
            storage,
            user_id=event.user_id,
            job_id=event.job_id,
            status=ApplicationStatus.FAILED,
        )
        alert = DashboardAlert(
            severity="HIGH",
            code="SUBMISSION_UNVERIFIED",
            message=verification.reason,
            screenshot_blob_url=screenshot_url,
        )
        return RealSubmitResult(
            event_id=event.event_id,
            user_id=event.user_id,
            job_id=event.job_id,
            target_url=target_url,
            status=ApplicationStatus.FAILED,
            submit_clicked=True,
            manual_fallback_required=True,
            sas_url_used=sas_url,
            uploaded_pdf_bytes=uploaded_pdf_bytes,
            filled_fields=filled_fields,
            screenshot_blob_url=screenshot_url,
            verification=verification,
            dashboard_alert=alert,
            error_reason=verification.reason,
        )

    except (KillSwitchEngagedError, DailyCapExceededError):
        await _record_status(
            storage,
            user_id=event.user_id,
            job_id=event.job_id,
            status=ApplicationStatus.FAILED,
        )
        raise
    finally:
        await driver.close()
