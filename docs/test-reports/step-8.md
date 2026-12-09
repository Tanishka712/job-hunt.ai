# Test Report: Step S8 — Full DAG Integration + HMAC-Signed HITL Approval Gate

**Verdict:** `PASS`

## 1. Check Summary Table

| Layer | Command | Result | Evidence |
|---|---|---|---|
| **Static (`ruff`)** | `ruff check src tests` | `PASS` | `All checks passed!` |
| **Format (`ruff format`)** | `ruff format --check src tests` | `PASS` | `105 files already formatted` |
| **Types (`mypy`)** | `mypy src tests` | `PASS` | `Success: no issues found in 105 source files` |
| **Unit (`unit`)** | `pytest tests/unit/test_dag_and_hitl.py` | `PASS` | `6/6 passed` (full S3→(S5‖S4‖S6)→S7 DAG to `AWAITING_APPROVAL`; early duplicate stop; graceful single-branch failure isolation without cancelling siblings; valid HMAC approval + idempotent double-click + stale version rejection + forged HMAC rejection + nonce replay rejection; checkpoint survival across simulated FastAPI process restart; CLI `run --approve-demo`) |
| **Safety (`safety`)** | `pytest tests/safety/test_hitl_approval_safety.py` | `PASS` | `2/2 passed` (`R3` tool blocked without valid `ApprovalToken`, token bound strictly to signed `tool_name`, `POST /approve` returns HTTP 403 and 0 queued events on forged HMAC) |
| **Live 5-Agent DAG CLI** | `python -m app.cli run tests/fixtures/jobs/valid_job.html --user-id tanishka --approve-demo` | `PASS` | Live Groq ran all 5 agents (`S3` PARSED 100% match, `S5` 14 contacts, `S4` Resume v1 Verified, `S6` Research found 5 sources, `S7` Email v1 102 words Verified), paused at `AWAITING_APPROVAL`, verified HMAC approval → `APPROVED`, and confirmed idempotency (`already_approved=True`, `Queued Events: 1`) |
| **Full Suite** | `pytest -m "not live" --cov=app` | `PASS` | `150 passed, 4 deselected in 7.69s` (88% total coverage; `approval.py` & `queue.py` 100%, `dag.py` 91%) |

## 2. Reproduce Commands
```powershell
.\.venv\Scripts\pytest tests/unit/test_dag_and_hitl.py tests/safety/test_hitl_approval_safety.py -v
.\.venv\Scripts\python -m app.cli run tests/fixtures/jobs/valid_job.html --user-id tanishka --approve-demo --mock
.\.venv\Scripts\python -m app.cli run tests/fixtures/jobs/valid_job.html --user-id tanishka --approve-demo
```
