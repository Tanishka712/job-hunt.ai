"""Typed schemas for S7 Email Customizer / Outreach Agent (zero Resume package imports)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class EmailRefinementIntent(StrEnum):
    """Intent classification for a conversational email refinement turn."""

    EDIT = "edit"
    QUESTION = "question"
    REVERT = "revert"
    COMPARE = "compare"
    APPROVE = "approve"


class OutreachTemplate(BaseModel):
    """Role-tailored outreach template retrieved from semantic memory."""

    template_id: str
    name: str
    target_roles: list[str]
    structure_guidance: str
    example_cta: str


class EmailHandoff(BaseModel):
    """Read-only typed handoff combining JobContext, Resume summary, Contact, and CompanyBrief."""

    job_id: str
    job_title: str
    company: str
    contact_id: str
    contact_name: str
    contact_role_title: str = ""
    contact_role: str = "hiring_manager"
    resume_summary: str
    resume_highlights: list[str] = Field(default_factory=list)
    company_brief_summary: str = ""
    company_highlights: list[str] = Field(default_factory=list)
    sender_name: str = "Candidate"


class EmailDraftContent(BaseModel):
    """Structured LLM copywriting output produced by `COPYWRITER`."""

    subject: str = Field(min_length=1)
    body: str = Field(min_length=1)


class EmailVerifierReport(BaseModel):
    """Deterministic heuristic verification report for an outreach email draft."""

    passed: bool
    subject_present: bool
    word_count: int
    word_count_ok: bool
    has_clear_cta: bool
    pii_free: bool
    grounded_in_handoff: bool
    pinned_respected: bool
    violations: list[str] = Field(default_factory=list)


class EmailDraft(BaseModel):
    """Typed handoff artifact produced by S7 Email Agent and consumed by S8 HITL gate."""

    version: int
    job_id: str
    user_id: str
    contact_id: str
    subject: str
    body: str
    template_id_used: str = ""
    verifier_report: EmailVerifierReport
    escalated: bool = False


class EmailIntentClassification(BaseModel):
    """Structured intent classification for an email refinement turn."""

    intent: EmailRefinementIntent
    pinned_instruction_to_add: str | None = None
    target_version: int | None = None
    compare_from_version: int | None = None


class EmailRefineResult(BaseModel):
    """Response payload for conversational email refinement, revert, or compare."""

    session_id: str
    intent: EmailRefinementIntent
    reply: str
    current_version: int
    draft: EmailDraft | None = None
    diff_text: str | None = None
    verifier_report: EmailVerifierReport | None = None
    escalated: bool = False


class CreateEmailRequest(BaseModel):
    """API request body for `POST /jobs/{job_id}/email/{contact_id}`."""

    user_id: str = "default-user"
    handoff: EmailHandoff
    pinned_instructions: list[str] = Field(default_factory=list)
    user_api_key: str | None = None


class RefineEmailRequest(BaseModel):
    """API request body for `POST /jobs/{job_id}/email/{contact_id}/refine`."""

    user_id: str = "default-user"
    message: str = Field(min_length=1)
    user_api_key: str | None = None


class RevertEmailRequest(BaseModel):
    """API request body for `POST /jobs/{job_id}/email/{contact_id}/revert`."""

    user_id: str = "default-user"
    version: int = Field(ge=1)
