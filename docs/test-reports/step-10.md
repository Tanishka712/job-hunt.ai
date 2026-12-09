# Test Report: Step S10 — Playwright Worker: Dry Run (`R3`, Submit Physically Disabled)

**Verdict:** `PASS`

## 1. Check Summary Table

| Layer | Command | Result | Evidence |
|---|---|---|---|
| **Static (`ruff`)** | `ruff check src tests` | `PASS` | `All checks passed!` |
| **Format (`ruff format`)** | `ruff format --check src tests` | `PASS` | `120 files already formatted` |
| **Types (`mypy`)** | `mypy src tests` | `PASS` | `Success: no issues found in 120 source files` |
| **Unit (`unit`)** | `pytest tests/unit/test_dry_run_worker.py` | `PASS` | `7/7 passed` (ATS selector resolution + missing selector error; served local fixture form autofill + read-only SAS PDF download + valid PNG screenshot + `submit_clicked=False`; broken form saves failure PNG screenshot & reports `DRY_RUN_FAILED`; CAPTCHA form never bypassed & sets `manual_fallback_required=True`; expired SAS raises `SASExpiredError` → `DRY_RUN_FAILED`; queue consumer processes events; CLI `dry-run` subcommand) |
| **Safety (`safety`)** | `pytest tests/safety/test_dry_run_safety.py` | `PASS` | `3/3 passed` (`Settings().enable_real_submit is False` & AST check confirms zero submit click calls in `dry_run.py`; forged `ApprovalToken` blocked before opening any browser; passing `enable_real_submit=True` raises `RealSubmitDisabledError`) |
| **CLI Dry-Run Smoke** | `python -m app.cli dry-run tests/fixtures/jobs/valid_job.html --user-id tanishka --mock` | `PASS` | `[Worker Status] DRY_RUN_OK`, `[Submit Clicked] False`, `1277` bytes PDF uploaded via read-only SAS, 7 fields filled, PNG screenshot uploaded |
| **Full Suite** | `pytest -m "not live" --cov=app` | `PASS` | `168 passed, 4 deselected in 16.87s` (87% total coverage; `workers/dry_run.py` 91%, `workers/selectors.py` 89%, `ports/browser.py` 100%) |

## 2. Reproduce Commands
```powershell
.\.venv\Scripts\pytest tests/unit/test_dry_run_worker.py tests/safety/test_dry_run_safety.py -v
.\.venv\Scripts\python -m app.cli dry-run tests/fixtures/jobs/valid_job.html --user-id tanishka --mock
.\.venv\Scripts\python -m app.cli dry-run tests/fixtures/jobs/valid_job.html --form-file tests/fixtures/forms/captcha_form.html --user-id tanishka --mock
```
