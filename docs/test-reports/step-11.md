# Test Report: Step S11 — Playwright Worker: Real Submit (`R3`, Flagged + Verified + Kill Switch + Daily Cap)

**Verdict:** `PASS`

## 1. Check Summary Table

| Layer | Command | Result | Evidence |
|---|---|---|---|
| **Static (`ruff`)** | `ruff check src tests` | `PASS` | `All checks passed!` |
| **Format (`ruff format`)** | `ruff format --check src tests` | `PASS` | `127 files already formatted` |
| **Types (`mypy`)** | `mypy src tests` | `PASS` | `Success: no issues found in 127 source files` |
| **Contract (`contract`)** | `pytest tests/contract/test_openapi_contract.py` | `PASS` | `2/2 passed` (`docs/openapi.json` updated & matches live app including `/worker/controls` and `/worker/kill-switch`) |
| **Unit (`unit`)** | `pytest tests/unit/test_real_submit_worker.py` | `PASS` | `6/6 passed` (post-submit verification loop true/false/ambiguous; sandbox verified submit writes `APPLIED` + screenshot + increments daily cap; unverified post-submit writes `FAILED` + `submit_unverified.png` + `HIGH` `DashboardAlert`; mid-run kill switch halts BEFORE submit click; daily application cap blocks excess runs; CLI `submit-sandbox`) |
| **Safety (`safety`)** | `pytest tests/safety/test_real_submit_safety.py tests/safety/test_dry_run_safety.py` | `PASS` | `5/5 passed` (blocked when `enable_real_submit=False`, `per_application_confirmed=False`, or `ApprovalToken` forged; `POST /worker/kill-switch` toggles global controls; S10 dry-run still has zero submit calls) |
| **Sandbox CLI Smokes** | `python -m app.cli submit-sandbox ...` | `PASS` | Verified sandbox → `[Worker Status] APPLIED`, `[Verified] True`, `Daily Cap Used: 1 / 10`; `--simulate-unverified` → `[Worker Status] FAILED`, `[Dashboard Alert] [HIGH] SUBMISSION_UNVERIFIED`, `Daily Cap Used: 0 / 10` |
| **Full Suite** | `pytest -m "not live" --cov=app` | `PASS` | `176 passed, 4 deselected in 23.34s` (87% total coverage; `controls.py`, `verifier.py`, `worker_controls.py` 100%, `real_submit.py` 93%, `sandbox_driver.py` 98%) |

## 2. Reproduce Commands
```powershell
.\.venv\Scripts\pytest tests/unit/test_real_submit_worker.py tests/safety/test_real_submit_safety.py -v
.\.venv\Scripts\python -m app.cli submit-sandbox tests/fixtures/jobs/valid_job.html --user-id tanishka --enable-real-submit --confirm --mock
.\.venv\Scripts\python -m app.cli submit-sandbox tests/fixtures/jobs/valid_job.html --user-id tanishka --enable-real-submit --confirm --simulate-unverified --mock
```
