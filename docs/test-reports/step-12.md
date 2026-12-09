# Test Report: Step S12 — Hardening, Observability, Load Test, Backup/Restore Drill & Runbook

**Verdict:** `PASS`

## 1. Check Summary Table

| Layer | Command | Result | Evidence |
|---|---|---|---|
| **Static (`ruff`)** | `ruff check src tests` | `PASS` | `All checks passed!` |
| **Format (`ruff format`)** | `ruff format --check src tests` | `PASS` | `133 files already formatted` |
| **Types (`mypy`)** | `mypy src tests` | `PASS` | `Success: no issues found in 133 source files` |
| **Contract (`contract`)** | `pytest tests/contract/test_openapi_contract.py` | `PASS` | `2/2 passed` (`docs/openapi.json` matches live app including `/metrics/runs` and `/metrics/runs/{thread_id}`) |
| **Unit (`unit`)** | `pytest tests/unit/test_hardening_and_observability.py` | `PASS` | `5/5 passed` (15-way concurrent DAG load test with per-run traces & cost-per-run; `/metrics/runs` & `/metrics/runs/{thread_id}`; SHA-256 backup export + tamper detection + clean-container restore drill; storage TTL retention audit; CLI `load-test` & `backup-drill`) |
| **Safety (`safety`)** | `pytest tests/safety/test_observability_safety.py` | `PASS` | `2/2 passed` (structured JSON logs redact seeded API keys, emails, and phones; `docs/runbook.md` verified to cover kill switch, rollback, backup/restore, 429 handling, and CAPTCHA fallback) |
| **CLI Drills** | `python -m app.cli load-test` & `backup-drill` | `PASS` | Load test: `10/10` in `211.3ms`, `P95=172.15ms`, `2,305 avg tokens`, `\$0.000579/run`; Backup drill: SHA-256 valid, `Retention Audit: compliant=True`, `Restore Parity: PASS` |
| **Full Suite (`S0`–`S12`)** | `pytest -m "not live" --cov=app` | `PASS` | `183 passed, 4 deselected in 24.50s` (88% total coverage; `backup.py` 99%, `observability.py` 97%, `retention.py` 96%) |

## 2. Reproduce Commands
```powershell
.\.venv\Scripts\pytest tests/unit/test_hardening_and_observability.py tests/safety/test_observability_safety.py -v
.\.venv\Scripts\python -m app.cli load-test --concurrency 10 --user-id tanishka --mock
.\.venv\Scripts\python -m app.cli backup-drill --user-id tanishka --mock
```
