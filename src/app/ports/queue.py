"""Approval queue port protocol and event schema (zero external SDK imports)."""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel

from app.guardrails.risk import ApprovalToken


class ApprovalQueueEvent(BaseModel):
    """Queue event published upon verified HITL approval (consumed by S10/S11 worker)."""

    event_id: str
    thread_id: str
    user_id: str
    job_id: str
    contact_id: str
    resume_version: int
    email_version: int
    approval_token: ApprovalToken
    approved_at: str


class ApprovalQueue(Protocol):
    """Port for publishing verified HITL approval events (Azure Storage Queue / Service Bus)."""

    async def publish(self, event: ApprovalQueueEvent) -> None:
        """Publish an approval event for asynchronous worker consumption."""
        ...

    async def list_events(self) -> list[ApprovalQueueEvent]:
        """Return published approval events (primarily for diagnostics and tests)."""
        ...
