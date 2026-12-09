"""Isolated state schema and session ID builder for S7 Email Customizer Agent."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from app.agents.email.schemas import EmailHandoff


def build_email_session_id(user_id: str, job_id: str, contact_id: str) -> str:
    """Construct the canonical isolated session ID for a `(user, job, contact)` email thread."""
    return f"email:{user_id}:{job_id}:{contact_id}"


class EmailState(BaseModel):
    """Persistent conversational state for S7 Email Agent (`agent_sessions`, /session_id).

    Messages live as per-turn documents (`SessionTurnDoc`), never inside this state document.
    """

    session_id: str
    user_id: str
    job_id: str
    contact_id: str
    handoff: EmailHandoff
    pinned_instructions: list[str] = Field(default_factory=list)
    current_version: int = 0
    summary_of_older_turns: str = ""

    @field_validator("session_id")
    @classmethod
    def _validate_email_session_prefix(cls, val: str) -> str:
        if not val.startswith("email:"):
            raise ValueError(f"EmailState session_id must start with 'email:', got '{val}'")
        return val
