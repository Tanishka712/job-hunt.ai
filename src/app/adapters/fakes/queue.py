"""In-memory fake implementation of the `ApprovalQueue` port."""

from __future__ import annotations

from app.ports.queue import ApprovalQueueEvent


class InMemoryApprovalQueue:
    """In-memory approval queue used for local runs and CI tests."""

    def __init__(self) -> None:
        self._events: list[ApprovalQueueEvent] = []

    async def publish(self, event: ApprovalQueueEvent) -> None:
        """Append event to in-memory queue."""
        self._events.append(event)

    async def list_events(self) -> list[ApprovalQueueEvent]:
        """Return shallow copy of published approval events."""
        return list(self._events)
