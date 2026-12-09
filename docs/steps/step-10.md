# Step S10: Playwright Worker — Dry Run (`R3`, Submit Physically Disabled)

## Goal
Build the `S10` application worker (`src/app/workers/`) that consumes verified `ApprovalQueueEvent` items from `ApprovalQueue`, validates the cryptographic `ApprovalToken`, downloads the approved tailored PDF via a short-lived read-only (`sp=r`) SAS URL, opens the target ATS application form, maps and fills non-secret profile fields + uploads the tailored PDF, **never clicks submit**, uploads a verification or failure screenshot to Blob Storage (`screenshots`), and records `DRY_RUN_OK` or `DRY_RUN_FAILED` in `ApplicationRepo`.

## Risk Level
- **`R3` (Dry Run — Submit Disabled)**: Interacts with an external browser target (`BrowserDriver` port with `LocalFixtureBrowserDriver` + `PlaywrightBrowserDriver`), strictly gated by `require_valid_approval` (`ApprovalToken`). The submit click is **physically absent** in `S10` and `Settings.enable_real_submit` defaults to `False`.

## Capabilities & Ports Added
1. **Browser Port & Adapters**:
   - `BrowserDriver` protocol (`src/app/ports/browser.py`, zero external SDK imports).
   - `LocalFixtureBrowserDriver` (`src/app/adapters/browser/fixture_driver.py`) — real HTTP fetch + HTML form parsing + CSS selector validation + valid PNG screenshot generation + `submit_clicked` audit counter.
   - `PlaywrightBrowserDriver` (`src/app/adapters/browser/playwright_driver.py`) — lazy-imported Playwright Chromium adapter for Azure Container Apps Jobs.
2. **ATS Selector Mapper** (`src/app/workers/selectors.py`):
   - Maps standard ATS field selectors (`full_name`, `email`, `phone`, `location`, `linkedin_url`, `resume_file`, `cover_note`) against loaded HTML; raises `SelectorNotFoundError` when required fields are missing.
3. **Dry-Run Worker** (`src/app/workers/dry_run.py`, `src/app/workers/schemas.py`):
   - `execute_dry_run` & `consume_approval_queue_dry_run`:
     - Verifies `ApprovalToken` (`ApprovalRequiredError` if missing/forged).
     - Enforces `enable_real_submit == False` (zero submit clicks).
     - Downloads approved resume PDF via short-lived read-only SAS (`SASExpiredError` when expired).
     - Detects CAPTCHA / anti-bot widgets and falls back gracefully (`manual_fallback_required=True`, zero bypass).
     - Uploads valid PNG screenshots (`screenshots/{user_id}/{job_id}/dry_run_ok.png` or `dry_run_failed.png`) to `BlobStore`.
     - Updates `ApplicationRepo` to `DRY_RUN_OK` or `DRY_RUN_FAILED`.
4. **CLI Subcommand** (`src/app/cli.py`):
   - `python -m app.cli dry-run <job_target> [--form-file ...] [--user-id tanishka] [--mock]` — runs DAG → HITL approve → serves local fixture ATS form → executes S10 dry-run worker end-to-end.

## Acceptance Tests
1. **Local Served Fixture Form End-to-End (`tests/unit/test_dry_run_worker.py`)**:
   - Serves `tests/fixtures/forms/sample_ats_form.html` on an ephemeral `localhost` HTTP server inside the test.
   - Worker downloads tailored PDF via SAS, fills all profile fields, uploads PDF, saves PNG screenshot to `screenshots` container, reports `DRY_RUN_OK`, and `driver.submit_clicked is False`.
2. **Selector-Mapping & Failure Screenshot Tests**:
   - Unit tests for selector matching across Greenhouse/Lever/generic HTML forms.
   - Running against `tests/fixtures/forms/broken_form.html` fails cleanly with `DRY_RUN_FAILED` AND saves a failure PNG screenshot to `BlobStore`.
3. **CAPTCHA Graceful Fallback**:
   - Running against `tests/fixtures/forms/captcha_form.html` returns `DRY_RUN_FAILED`, `manual_fallback_required=True`, saves screenshot, and does not attempt bypass.
4. **SAS Download Works Then Expires**:
   - Valid short-lived read-only SAS downloads the exact tailored PDF bytes; advancing `FakeClock` past TTL causes `SASExpiredError` and `DRY_RUN_FAILED`.
5. **Safety Checks (`tests/safety/test_dry_run_safety.py`)**:
   - `Settings().enable_real_submit is False`.
   - AST inspection of `src/app/workers/dry_run.py` confirms no submit-clicking call exists.
   - Invoking `execute_dry_run` with a forged or missing `ApprovalToken` raises `ApprovalRequiredError` before opening any browser.
6. **CLI Subcommand**:
   - `python -m app.cli dry-run tests/fixtures/jobs/valid_job.html --user-id tanishka --mock` runs cleanly and prints `DRY_RUN_OK` and `Submit Clicked: False`.

## Out of Scope
- Clicking Submit / real application submission (`S11`).
- Daily application cap and global kill switch (`S11`).
