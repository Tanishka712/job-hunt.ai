"""Typed Server-Sent Events (SSE) progress models and wire formatter for S9."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field


class DAGProgressEvent(BaseModel):
    """Single ordered lifecycle event emitted during an S8/S9 DAG execution."""

    seq: int = Field(ge=1)
    thread_id: str
    stage: str
    status: str
    message: str
    timestamp: str
    data: dict[str, Any] = Field(default_factory=dict)


def format_sse_frame(event_name: str, payload: dict[str, Any]) -> str:
    """Format a single Server-Sent Event frame according to the WHATWG SSE spec."""
    encoded = json.dumps(payload, separators=(",", ":"))
    return f"event: {event_name}\ndata: {encoded}\n\n"
