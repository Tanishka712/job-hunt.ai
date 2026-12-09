# Step S12: Hardening, Observability, Load Test, Backup/Restore Drill & Runbook

## Goal
Harden the complete MINT multi-agent system for reliable operation by adding PII-redacted structured JSON logging, per-run trace spans and cost-per-run estimation (`RunTrace`), declarative retention policy verification, a concurrent DAG load test, a checksummed Cosmos/storage backup & restore drill, observability API endpoints (`/metrics/runs`), CLI diagnostics (`load-test`, `backup-drill`), and a production operations runbook (`docs/runbook.md`).

## Risk Level
- **`R0`–`R2` (Observability & Hardening)**: Read/write internal telemetry and backup snapshots only. Zero new external side effects.

## Capabilities Added
1. **Structured Logging, Traces & Cost-per-Run** (`src/app/core/observability.py`, `src/app/api/observability.py`):
   - `emit_structured_log`: single-line JSON log output with mandatory `shield()` redaction on every field.
   - `RunTrace` & `SpanRecord`: records per-stage latency (`duration_ms`), token usage, and estimated USD cost per run across all 5 agents in `run_application_dag`.
   - `InMemoryTraceStore` wired into `StorageContainer` + FastAPI endpoints `GET /metrics/runs` and `GET /metrics/runs/{thread_id}`.
2. **Retention Policy Registry & Verification** (`src/app/core/retention.py`):
   - Declares TTL/retention rules for `job_hashes` (30d), `global_jobs` (30d), `company_briefs` (7d), `screenshots` (14d), `agent_sessions` (90d), and `applications` (365d), plus `verify_storage_retention_config(storage)`.
3. **Checksummed Backup & Restore Drill** (`src/app/core/backup.py`):
   - `export_storage_backup` (SHA-256 signed JSON snapshot of profiles, applications, thread checkpoints, and agent sessions).
   - `restore_storage_backup` (verifies SHA-256 integrity, rejects tampered snapshots with `BackupIntegrityError`, restores idempotently into a clean container).
4. **Operations Runbook** (`docs/runbook.md`):
   - Incident triage, emergency kill switch, rollback, Groq 429 handling, CAPTCHA manual fallback, backup/restore drill, and student-credit cost controls.
5. **CLI Diagnostics** (`src/app/cli.py`):
   - `python -m app.cli load-test [--concurrency 10] [--user-id tanishka] [--mock]`
   - `python -m app.cli backup-drill [--user-id tanishka] [--mock]`

## Acceptance Tests
1. **Concurrent DAG Load Test & Cost-per-Run (`tests/unit/test_hardening_and_observability.py`)**:
   - Executes 15 concurrent DAG runs via `asyncio.gather`; asserts 15/15 reach `AWAITING_APPROVAL` with zero cross-thread corruption and every run records a `RunTrace` with duration, tokens, and `total_estimated_cost_usd` retrievable from `GET /metrics/runs` and `GET /metrics/runs/{thread_id}`.
2. **Backup & Restore Drill + Tamper Detection**:
   - Exports populated storage, verifies tampered snapshot raises `BackupIntegrityError`, restores valid snapshot into a fresh container, and confirms exact parity of profile, application, thread checkpoint, and agent sessions.
3. **Retention Policy Compliance**:
   - `verify_storage_retention_config(storage)` passes for compliant containers and flags misconfigured TTLs.
4. **Observability Log Hygiene (`tests/safety/test_observability_safety.py`)**:
   - `emit_structured_log` strips seeded API keys, tokens, emails, and phones from captured JSON logs (zero raw secrets).
5. **CLI Subcommands & OpenAPI Contract**:
   - `load-test` and `backup-drill` CLI subcommands exit `0` with metrics/drill summary; `docs/openapi.json` matches live app.

## Out of Scope
- External APM SaaS integrations (Application Insights / OpenTelemetry OTLP exporter can subscribe directly to `emit_structured_log` & `TraceStore` when Azure is provisioned).
