# Step S11: Playwright Worker — Real Submit (`R3`, Flagged + Verified + Kill Switch + Daily Cap)

## Goal
Extend the S10 worker with an explicitly gated real-submit executor (`src/app/workers/real_submit.py`) behind **five mandatory gates**: (1) global `ENABLE_REAL_SUBMIT` feature flag (default `False`), (2) per-application explicit human confirmation (`per_application_confirmed=True`), (3) cryptographic `ApprovalToken` (`@tool("submit_application", risk=Risk.R3_SIDE_EFFECT)`), (4) global kill switch (checked pre-run and mid-run right before clicking submit), and (5) per-user daily application cap. After submitting against a sandbox or supervised target form, a deterministic post-submit verification loop inspects confirmation text and URL, writing `ApplicationStatus.APPLIED` to `ApplicationRepo` **only** on verified success, and raising a dashboard alert + saving a screenshot otherwise.

## Risk Level
- **`R3` (`Risk.R3_SIDE_EFFECT`)**: Executes a real form submission (`click_submit`) strictly behind `require_valid_approval`, feature flag, per-application confirmation, kill switch, and daily cap. `S10` `dry_run.py` remains untouched and submit-free.

## Capabilities Added
1. **Submit-Capable Browser Port & Sandbox Driver**:
   - `SubmitCapableBrowserDriver` (`src/app/ports/browser.py`).
   - `LocalSandboxBrowserDriver` (`src/app/adapters/browser/sandbox_driver.py`) — submits real HTTP `POST` requests to a local sandbox ATS server, tracks `submit_clicked` and resulting `current_url`, and supports mid-run hooks for kill-switch testing.
   - `PlaywrightSubmitDriver` (`src/app/adapters/browser/playwright_driver.py`) — Playwright Chromium subclass with `click_submit` and `current_url`.
2. **Global Kill Switch & Daily Cap** (`src/app/workers/controls.py`):
   - `WorkerSafetyControls` with `activate_kill_switch`, `reset_kill_switch`, `assert_not_killed` (checked pre-run, mid-run pre-submit, and post-submit), and per-user daily counter (`DailyCapExceededError`).
   - FastAPI operator endpoints: `GET /worker/controls` and `POST /worker/kill-switch` (`src/app/api/worker_controls.py`).
3. **Post-Execution Verification Loop** (`src/app/workers/verifier.py`):
   - `verify_submission_confirmation(html, final_url)` returns `SubmissionVerification(verified, confirmation_text, final_url, reason)`.
   - Writes `APPLIED` **only** if `verified is True`; otherwise writes `FAILED`, uploads `submit_unverified.png` screenshot, and attaches a `DashboardAlert`.
4. **Real-Submit Executor** (`src/app/workers/real_submit.py`, `src/app/workers/schemas.py`):
   - Enforces all 5 gates + CAPTCHA graceful manual fallback (zero bypass).
5. **CLI Subcommand** (`src/app/cli.py`):
   - `python -m app.cli submit-sandbox <target> --enable-real-submit --confirm [--simulate-unverified] [--user-id tanishka] [--mock]` — runs against a real local HTTP sandbox ATS server (`GET /apply` + `POST /submit`).

## Acceptance Tests
1. **Sandbox Form Real Submit — Verified Success (`tests/unit/test_real_submit_worker.py`)**:
   - Local HTTP sandbox server accepts `POST /submit` and redirects/renders `"Thank you for applying! Confirmation ID: SBX-2026"`.
   - Worker verifies confirmation, saves `submit_confirmed.png`, increments daily cap count, and writes `ApplicationStatus.APPLIED`.
2. **Post-Submit Verification Failure → `FAILED` + Screenshot + Dashboard Alert**:
   - Sandbox server returns an error/ambiguous page (`"Something went wrong, try again"`).
   - Worker does NOT write `APPLIED`; writes `ApplicationStatus.FAILED`, saves `submit_unverified.png`, and emits a `DashboardAlert`.
3. **Mid-Run Kill Switch Halts Before Clicking Submit**:
   - Engaging `controls.activate_kill_switch()` inside the mid-run hook (after filling fields, right before submit) halts execution with `KillSwitchEngagedError`, `driver.submit_clicked is False`, and status is NOT `APPLIED`.
4. **Daily Application Cap Enforced**:
   - With `daily_application_cap=1`, first verified submission succeeds (`APPLIED`); second submission for the same user on the same day is blocked with `DailyCapExceededError` and `driver.submit_clicked is False`.
5. **Safety Gate Tests (`tests/safety/test_real_submit_safety.py`)**:
   - Blocked when `enable_real_submit=False` (default).
   - Blocked when `per_application_confirmed=False`.
   - Blocked when `ApprovalToken` is missing or forged (`ApprovalRequiredError`).
   - CAPTCHA form never clicks submit (`manual_fallback_required=True`).
   - `POST /worker/kill-switch` toggles live kill switch state via API.
6. **CLI Subcommand**:
   - `python -m app.cli submit-sandbox tests/fixtures/jobs/valid_job.html --enable-real-submit --confirm --user-id tanishka --mock` runs cleanly against the local sandbox ATS server and prints `APPLIED` + confirmation details.

## Out of Scope
- Automated CAPTCHA solving or bypassing anti-bot protections (strictly forbidden).
- Load testing, cost tracing, and backup/restore runbook (deferred to `S12`).
