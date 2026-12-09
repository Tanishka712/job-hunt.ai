"""Typed schemas for S10 Playwright Dry-Run Worker."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.ports.storage import ApplicationStatus


class FormSelectorMapping(BaseModel):
    """Resolved CSS selectors for an ATS application form."""

    full_name: str
    email: str
    resume_file: str
    phone: str | None = None
    location: str | None = None
    linkedin_url: str | None = None
    cover_note: str | None = None


class DryRunResult(BaseModel):
    """Structured execution report produced by the S10 dry-run worker."""

    event_id: str
    user_id: str
    job_id: str
    target_url: str
    status: ApplicationStatus
    submit_clicked: bool = False
    manual_fallback_required: bool = False
    sas_url_used: str = ""
    uploaded_pdf_bytes: int = 0
    filled_fields: dict[str, str] = Field(default_factory=dict)
    screenshot_blob_url: str | None = None
    error_reason: str | None = None


class SubmissionVerification(BaseModel):
    """Post-submit verification result checking confirmation text and resulting URL."""

    verified: bool
    confirmation_text: str = ""
    final_url: str = ""
    reason: str = ""


class DashboardAlert(BaseModel):
    """Structured operator/user alert surfaced when a submission is unverified or halted."""

    severity: str = "HIGH"
    code: str
    message: str
    screenshot_blob_url: str | None = None


class RealSubmitResult(BaseModel):
    """Structured execution report produced by the S11 real-submit worker."""

    event_id: str
    user_id: str
    job_id: str
    target_url: str
    status: ApplicationStatus
    submit_clicked: bool = False
    manual_fallback_required: bool = False
    sas_url_used: str = ""
    uploaded_pdf_bytes: int = 0
    filled_fields: dict[str, str] = Field(default_factory=dict)
    screenshot_blob_url: str | None = None
    verification: SubmissionVerification | None = None
    dashboard_alert: DashboardAlert | None = None
    error_reason: str | None = None
