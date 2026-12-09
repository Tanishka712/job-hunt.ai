"""Typed schemas for S8 DAG execution, checkpoints, and HITL approvals."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from app.agents.company_research.schemas import CompanyBrief
from app.agents.email.schemas import EmailDraft
from app.agents.job_finder.schemas import JobIngestResult, JobSpec
from app.agents.networker.schemas import ContactList
from app.agents.resume.schemas import ResumeArtifact
from app.graphs.events import DAGProgressEvent
from app.ports.queue import ApprovalQueueEvent


class DAGStatus(StrEnum):
    """Lifecycle status of an orchestrated application DAG thread."""

    DUPLICATE = "DUPLICATE"
    REJECTED_NON_JOB = "REJECTED_NON_JOB"
    FAILED = "FAILED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    APPROVED = "APPROVED"


class DAGRunRequest(BaseModel):
    """Input request to execute the full S8 multi-agent application DAG."""

    user_id: str = "default-user"
    url: str = Field(min_length=1)
    raw_html_override: str | None = None
    top_n_contacts: int = Field(default=3, ge=1, le=10)
    resume_pinned_instructions: list[str] = Field(
        default_factory=lambda: ["Keep to one page"],
    )
    email_pinned_instructions: list[str] = Field(default_factory=list)
    user_api_key: str | None = None


class ApprovedSelection(BaseModel):
    """Exact artifact versions locked in at HITL approval time."""

    contact_id: str
    resume_version: int
    email_version: int
    event_id: str
    nonce: str


class DAGRunCheckpoint(BaseModel):
    """Persisted checkpoint stored in `ThreadStore` (`/thread_id`) at the HITL gate."""

    thread_id: str
    user_id: str
    job_id: str
    status: DAGStatus
    job_result: JobIngestResult | None = None
    job_spec: JobSpec | None = None
    contact_list: ContactList | None = None
    resume_artifact: ResumeArtifact | None = None
    company_brief: CompanyBrief | None = None
    email_draft: EmailDraft | None = None
    selected_contact_id: str = ""
    branch_errors: dict[str, str] = Field(default_factory=dict)
    approved_selection: ApprovedSelection | None = None
    approved_event: ApprovalQueueEvent | None = None
    used_nonces: list[str] = Field(default_factory=list)
    progress_events: list[DAGProgressEvent] = Field(default_factory=list)


class ApprovalChallengeRequest(BaseModel):
    """UI request asking the backend to sign a fresh version-locked ApprovalPayload."""

    contact_id: str = Field(min_length=1)
    resume_version: int = Field(ge=1)
    email_version: int = Field(ge=1)


class ApprovalResult(BaseModel):
    """Response payload returned by `POST /approve`."""

    thread_id: str
    status: DAGStatus
    already_approved: bool
    event: ApprovalQueueEvent
