"""Safety tests for S10 Playwright Dry-Run Worker (submit disabled, R3 token enforcement)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.adapters.browser.fixture_driver import LocalFixtureBrowserDriver
from app.core.container import build_in_memory_storage
from app.core.settings import Settings
from app.guardrails.risk import ApprovalRequiredError, create_approval_token
from app.ports.queue import ApprovalQueueEvent
from app.workers.dry_run import RealSubmitDisabledError, execute_dry_run

DRY_RUN_MODULE = Path("src/app/workers/dry_run.py")


@pytest.mark.safety
def test_real_submit_feature_flag_is_off_by_default_and_submit_click_absent_in_s10() -> None:
    """S10 invariant: enable_real_submit defaults False and dry_run.py has no submit click calls."""
    assert Settings().enable_real_submit is False

    source = DRY_RUN_MODULE.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(DRY_RUN_MODULE))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert "click_submit" not in node.attr.lower()
            assert node.attr.lower() != "submit"


@pytest.mark.safety
async def test_dry_run_blocks_forged_approval_token_before_opening_browser() -> None:
    """Forged ApprovalToken raises ApprovalRequiredError before any browser navigation occurs."""
    storage = build_in_memory_storage()
    forged_token = create_approval_token(
        secret_key="wrong-attacker-secret",
        user_id="tanishka",
        job_id="job-1",
        contact_id="alex:acme",
        resume_version=1,
        email_version=1,
        tool_name="submit_application",
        nonce="forged-1",
    )
    event = ApprovalQueueEvent(
        event_id="evt-forged",
        thread_id="thread-1",
        user_id="tanishka",
        job_id="job-1",
        contact_id="alex:acme",
        resume_version=1,
        email_version=1,
        approval_token=forged_token,
        approved_at="2026-12-09T00:00:00+00:00",
    )
    driver = LocalFixtureBrowserDriver()

    with pytest.raises(ApprovalRequiredError, match="invalid HMAC"):
        await execute_dry_run(
            event,
            target_url="http://127.0.0.1:9/unreachable",
            storage=storage,
            driver=driver,
            approval_secret="default-dev-approval-secret",
        )
    assert driver.opened_urls == []


@pytest.mark.safety
async def test_dry_run_rejects_enable_real_submit_flag_in_s10() -> None:
    """Passing enable_real_submit=True into S10 dry-run raises RealSubmitDisabledError."""
    storage = build_in_memory_storage()
    valid_token = create_approval_token(
        secret_key="default-dev-approval-secret",
        user_id="tanishka",
        job_id="job-1",
        contact_id="alex:acme",
        resume_version=1,
        email_version=1,
        tool_name="submit_application",
        nonce="valid-1",
    )
    event = ApprovalQueueEvent(
        event_id="evt-1",
        thread_id="thread-1",
        user_id="tanishka",
        job_id="job-1",
        contact_id="alex:acme",
        resume_version=1,
        email_version=1,
        approval_token=valid_token,
        approved_at="2026-12-09T00:00:00+00:00",
    )
    with pytest.raises(RealSubmitDisabledError):
        await execute_dry_run(
            event,
            target_url="http://127.0.0.1:9/unreachable",
            storage=storage,
            driver=LocalFixtureBrowserDriver(),
            approval_secret="default-dev-approval-secret",
            enable_real_submit=True,
        )
