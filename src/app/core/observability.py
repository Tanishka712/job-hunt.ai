"""S12 Observability: PII-redacted structured JSON logging, run traces, and cost-per-run."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from app.guardrails.pii_shield import shield
from app.ports.llm import ROLE_MODEL_ROUTES, AgentRole

# Transparent per-1M-token USD cost rates (Groq published/estimated reference rates)
_MODEL_USD_PER_1M_TOKENS: dict[str, tuple[float, float]] = {
    "openai/gpt-oss-20b": (0.10, 0.30),
    "openai/gpt-oss-120b": (0.15, 0.60),
    "allam-2-7b": (0.05, 0.15),
    "qwen/qwen3.8-27b": (0.12, 0.36),
}
_DEFAULT_RATES = (0.10, 0.30)


def estimate_cost_usd(
    model: str,
    *,
    prompt_tokens: int,
    completion_tokens: int,
) -> float:
    """Compute estimated USD cost for a single LLM stage."""
    in_rate, out_rate = _MODEL_USD_PER_1M_TOKENS.get(model, _DEFAULT_RATES)
    cost = (prompt_tokens / 1_000_000.0) * in_rate + (completion_tokens / 1_000_000.0) * out_rate
    return round(cost, 8)


def estimate_tokens_from_text(text: str) -> int:
    """Fast deterministic token approximation (~4 chars/token, minimum 1 when non-empty)."""
    if not text:
        return 0
    return max(1, len(text) // 4)


def model_for_role(role: AgentRole) -> str:
    """Return primary Groq model name configured for `role`."""
    return ROLE_MODEL_ROUTES[role].primary


def _redact_value(val: Any) -> Any:
    if isinstance(val, str):
        return shield(val)
    if isinstance(val, dict):
        return {str(k): _redact_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_redact_value(item) for item in val]
    return val


def emit_structured_log(
    logger: logging.Logger,
    event: str,
    *,
    level: int = logging.INFO,
    **fields: Any,
) -> dict[str, Any]:
    """Emit a single-line PII/secret-redacted JSON log entry."""
    payload: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat(),
        "event": event,
    }
    for k, v in fields.items():
        payload[k] = _redact_value(v)
    logger.log(level, json.dumps(payload, sort_keys=True, default=str))
    return payload


class SpanRecord(BaseModel):
    """Single stage timing, token usage, and estimated cost inside a DAG RunTrace."""

    stage: str
    status: str
    duration_ms: float = Field(ge=0.0)
    model: str = ""
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)


class RunTrace(BaseModel):
    """Complete execution trace and cost breakdown for one DAG thread."""

    trace_id: str = Field(default_factory=lambda: f"trace-{uuid.uuid4().hex[:12]}")
    thread_id: str
    user_id: str
    job_id: str
    status: str
    started_at: str
    finished_at: str
    total_duration_ms: float = Field(ge=0.0)
    spans: list[SpanRecord] = Field(default_factory=list)
    total_tokens: int = Field(default=0, ge=0)
    total_estimated_cost_usd: float = Field(default=0.0, ge=0.0)


class RunsMetricsSummary(BaseModel):
    """Aggregate telemetry summary returned by `GET /metrics/runs`."""

    total_runs: int
    avg_duration_ms: float
    total_tokens: int
    total_estimated_cost_usd: float
    recent_traces: list[RunTrace] = Field(default_factory=list)


class InMemoryTraceStore:
    """In-memory trace registry storing per-run latency and cost metrics."""

    def __init__(self, *, max_traces: int = 500) -> None:
        self._max_traces = max_traces
        self._traces: dict[str, RunTrace] = {}
        self._order: list[str] = []

    def record(self, trace: RunTrace) -> None:
        """Persist a RunTrace keyed by thread_id."""
        if trace.thread_id not in self._traces:
            self._order.append(trace.thread_id)
        self._traces[trace.thread_id] = trace
        if len(self._order) > self._max_traces:
            evicted = self._order.pop(0)
            self._traces.pop(evicted, None)

    def get(self, thread_id: str) -> RunTrace | None:
        """Return RunTrace for `thread_id` if present."""
        return self._traces.get(thread_id)

    def list_recent(self, limit: int = 50) -> list[RunTrace]:
        """Return most recent RunTraces (newest first)."""
        recent_ids = list(reversed(self._order[-limit:]))
        return [self._traces[tid] for tid in recent_ids if tid in self._traces]

    def summary(self, limit: int = 20) -> RunsMetricsSummary:
        """Compute aggregate run count, average duration, tokens, and USD cost."""
        all_traces = [self._traces[tid] for tid in self._order if tid in self._traces]
        total_runs = len(all_traces)
        total_dur = sum(t.total_duration_ms for t in all_traces)
        total_tokens = sum(t.total_tokens for t in all_traces)
        total_cost = round(sum(t.total_estimated_cost_usd for t in all_traces), 8)
        avg_dur = round(total_dur / total_runs, 2) if total_runs else 0.0
        return RunsMetricsSummary(
            total_runs=total_runs,
            avg_duration_ms=avg_dur,
            total_tokens=total_tokens,
            total_estimated_cost_usd=total_cost,
            recent_traces=self.list_recent(limit=limit),
        )
