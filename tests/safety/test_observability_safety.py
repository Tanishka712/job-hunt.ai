"""Safety tests for S12 Observability (structured logs never emit raw secrets or PII)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from app.core.observability import emit_structured_log


@pytest.mark.safety
def test_structured_logs_redact_all_secrets_and_pii(caplog: pytest.LogCaptureFixture) -> None:
    """Structured JSON log emitter strips API keys, bearer tokens, emails, and phones."""
    secret_key = "gsk_11223344556677889900aabbccddeeff"
    private_email = "tanishka.private@example.com"
    private_phone = "+1-415-555-0199"

    test_logger = logging.getLogger("mint.test.observability")
    with caplog.at_level(logging.INFO, logger="mint.test.observability"):
        emit_structured_log(
            test_logger,
            "dag_stage_completed",
            thread_id="thread-abc",
            debug_key=secret_key,
            contact=f"Email {private_email} or call {private_phone}",
            nested={"token": secret_key},
        )

    assert len(caplog.records) == 1
    raw_msg = caplog.records[0].message
    assert secret_key not in raw_msg
    assert private_email not in raw_msg
    assert private_phone not in raw_msg

    parsed = json.loads(raw_msg)
    assert parsed["event"] == "dag_stage_completed"
    assert parsed["thread_id"] == "thread-abc"
    assert "[REDACTED" in parsed["debug_key"]
    assert "[REDACTED" in parsed["contact"]
    assert "[REDACTED" in parsed["nested"]["token"]


@pytest.mark.safety
def test_operations_runbook_exists_and_documents_kill_switch_and_restore() -> None:
    """docs/runbook.md must document emergency kill switch, rollback, and backup/restore drill."""
    runbook = Path("docs/runbook.md")
    assert runbook.is_file(), "Missing operations runbook at docs/runbook.md"
    content = runbook.read_text(encoding="utf-8").lower()
    assert "kill switch" in content
    assert "rollback" in content
    assert "backup" in content and "restore" in content
    assert "429" in content
    assert "captcha" in content
