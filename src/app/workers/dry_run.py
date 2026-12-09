"""S10 Playwright Worker — Dry Run (consumes ApprovalQueue, fills form, NEVER clicks submit)."""

from __future__ import annotations

from collections.abc import Callable

from app.core.container import StorageContainer
from app.graphs.dag import WORKER_TOOL_NAME, get_dag_thread
from app.guardrails.risk import require_valid_approval
from app.ports.browser import BrowserDriver
from app.ports.queue import ApprovalQueueEvent
from app.ports.storage import ApplicationRecord, ApplicationStatus, BlobStore
from app.workers.schemas import DryRunResult
from app.workers.selectors import resolve_form_selectors


class RealSubmitDisabledError(PermissionError):
    """Raised if real form submission is requested in the S10 dry-run build."""


async def _download_resume_via_sas(
    blob_store: BlobStore,
    *,
    user_id: str,
    job_id: str,
    resume_version: int,
    sas_ttl_seconds: int = 300,
) -> tuple[str, bytes]:
    blob_path = f"{user_id}/{job_id}/v{resume_version}.pdf"
    sas_url = await blob_store.generate_read_sas_url(
        "resumes-tailored",
        blob_path,
        expires_in_seconds=sas_ttl_seconds,
    )
    download_via_sas = getattr(blob_store, "download_via_sas", None)
    if callable(download_via_sas):
        pdf_bytes: bytes = await download_via_sas(sas_url)
    else:
        pdf_bytes = await blob_store.download_bytes("resumes-tailored", blob_path)
    return sas_url, pdf_bytes


async def _record_status(
    storage: StorageContainer,
    *,
    user_id: str,
    job_id: str,
    status: ApplicationStatus,
) -> None:
    existing = await storage.application_repo.get(user_id, job_id)
    if existing is not None:
        await storage.application_repo.upsert(existing.model_copy(update={"status": status}))
    else:
        await storage.application_repo.upsert(
            ApplicationRecord(
                user_id=user_id,
                job_id=job_id,
                company="Unknown",
                role_title="Unknown",
                status=status,
            )
        )


async def execute_dry_run(
    event: ApprovalQueueEvent,
    *,
    target_url: str,
    storage: StorageContainer,
    driver: BrowserDriver,
    approval_secret: str = "default-dev-approval-secret",
    enable_real_submit: bool = False,
    sas_ttl_seconds: int = 300,
) -> DryRunResult:
    """Execute one S10 dry-run fill on `target_url` with submit physically absent."""
    # 1. Hard S10 safety invariant: real submit is disabled in this build
    if enable_real_submit:
        raise RealSubmitDisabledError(
            "Real submission is disabled in S10 dry-run build. Use S11 with explicit confirmation."
        )

    # 2. Cryptographic ApprovalToken verification BEFORE opening any browser or downloading data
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
        # 3. Download tailored PDF via short-lived read-only SAS URL
        sas_url, pdf_bytes = await _download_resume_via_sas(
            storage.blob_store,
            user_id=event.user_id,
            job_id=event.job_id,
            resume_version=event.resume_version,
            sas_ttl_seconds=sas_ttl_seconds,
        )
        uploaded_pdf_bytes = len(pdf_bytes)

        # 4. Load non-secret user profile from Cosmos/Fake ProfileRepo (zero passwords)
        profile = await storage.profile_repo.get(event.user_id)
        if profile is None:
            raise ValueError(f"User profile '{event.user_id}' not found for dry-run autofill.")

        # 5. Open target ATS form
        await driver.open(target_url)

        # 6. Anti-bot / CAPTCHA check: NEVER bypass, fall back gracefully to manual
        if await driver.has_captcha():
            png = await driver.screenshot()
            screenshot_url = await storage.blob_store.upload_bytes(
                "screenshots",
                f"{event.user_id}/{event.job_id}/dry_run_captcha.png",
                png,
                "image/png",
            )
            await _record_status(
                storage,
                user_id=event.user_id,
                job_id=event.job_id,
                status=ApplicationStatus.DRY_RUN_FAILED,
            )
            return DryRunResult(
                event_id=event.event_id,
                user_id=event.user_id,
                job_id=event.job_id,
                target_url=target_url,
                status=ApplicationStatus.DRY_RUN_FAILED,
                submit_clicked=False,
                manual_fallback_required=True,
                sas_url_used=sas_url,
                uploaded_pdf_bytes=uploaded_pdf_bytes,
                filled_fields=filled_fields,
                screenshot_blob_url=screenshot_url,
                error_reason="CAPTCHA / anti-bot detected — ready to submit manually.",
            )

        # 7. Resolve selectors and fill non-secret fields + upload tailored PDF (NO SUBMIT!)
        html = await driver.get_html()
        mapping = resolve_form_selectors(html)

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

        # 8. Capture verification screenshot — submit button is NEVER clicked in S10!
        ok_png = await driver.screenshot()
        screenshot_url = await storage.blob_store.upload_bytes(
            "screenshots",
            f"{event.user_id}/{event.job_id}/dry_run_ok.png",
            ok_png,
            "image/png",
        )
        await _record_status(
            storage,
            user_id=event.user_id,
            job_id=event.job_id,
            status=ApplicationStatus.DRY_RUN_OK,
        )
        return DryRunResult(
            event_id=event.event_id,
            user_id=event.user_id,
            job_id=event.job_id,
            target_url=target_url,
            status=ApplicationStatus.DRY_RUN_OK,
            submit_clicked=False,
            manual_fallback_required=False,
            sas_url_used=sas_url,
            uploaded_pdf_bytes=uploaded_pdf_bytes,
            filled_fields=filled_fields,
            screenshot_blob_url=screenshot_url,
        )

    except Exception as exc:
        # Always capture failure screenshot to Blob Storage for debugging
        try:
            fail_png = await driver.screenshot()
            screenshot_url = await storage.blob_store.upload_bytes(
                "screenshots",
                f"{event.user_id}/{event.job_id}/dry_run_failed.png",
                fail_png,
                "image/png",
            )
        except Exception:
            screenshot_url = None

        await _record_status(
            storage,
            user_id=event.user_id,
            job_id=event.job_id,
            status=ApplicationStatus.DRY_RUN_FAILED,
        )
        return DryRunResult(
            event_id=event.event_id,
            user_id=event.user_id,
            job_id=event.job_id,
            target_url=target_url,
            status=ApplicationStatus.DRY_RUN_FAILED,
            submit_clicked=False,
            manual_fallback_required=False,
            sas_url_used=sas_url,
            uploaded_pdf_bytes=uploaded_pdf_bytes,
            filled_fields=filled_fields,
            screenshot_blob_url=screenshot_url,
            error_reason=str(exc),
        )
    finally:
        await driver.close()


async def consume_approval_queue_dry_run(
    *,
    storage: StorageContainer,
    driver_factory: Callable[[], BrowserDriver],
    target_url_override: str | None = None,
    approval_secret: str = "default-dev-approval-secret",
) -> list[DryRunResult]:
    """Consume all queued ApprovalQueueEvents and run S10 dry-run execution for each."""
    events = await storage.approval_queue.list_events()
    results: list[DryRunResult] = []
    for event in events:
        target_url = target_url_override or ""
        if not target_url:
            cp = await get_dag_thread(event.thread_id, storage=storage)
            if cp is not None and cp.job_spec is not None and cp.job_spec.source_url:
                target_url = cp.job_spec.source_url
        res = await execute_dry_run(
            event,
            target_url=target_url,
            storage=storage,
            driver=driver_factory(),
            approval_secret=approval_secret,
            enable_real_submit=False,
        )
        results.append(res)
    return results
