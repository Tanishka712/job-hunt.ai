# Step S9: API Contract Freeze, SSE Live Progress, Strict CORS & HITL Dashboard UI

## Goal
Freeze the OpenAPI contract (`docs/openapi.json`), add Server-Sent Events (**SSE**) live progress streaming for full DAG runs (`POST /runs/stream` and `GET /runs/{thread_id}/events`), lock down strict CORS to the configured Azure Static Web Apps (**SWA**) origin, add a backend-only approval challenge endpoint (`POST /runs/{thread_id}/approval-challenge`) so HMAC secrets never touch the browser, and build the interactive **HITL Dashboard UI** (`web/`) ready for Azure Static Web Apps deployment.

## Risk Level
- **`R2` (`Risk.R2_WRITE_INTERNAL`)**: Read/write to internal storage (`ThreadStore`, `AgentSessionStore`, `ApprovalQueue`) and static UI assets. Zero external side effects; zero `R3` tool invocations.

## Capabilities Added
1. **Frozen OpenAPI Contract (`docs/openapi.json` + `src/app/core/openapi.py`)**:
   - Deterministic OpenAPI schema export + contract test ensuring no unintended breaking drift across all S0–S9 endpoints.
2. **Ordered SSE Progress Streaming (`src/app/graphs/events.py`, `src/app/api/dag.py`)**:
   - `DAGProgressEvent` (`seq`, `stage`, `status`, `message`, `timestamp`, `data`) recorded on `DAGRunCheckpoint.progress_events` and streamed as `text/event-stream` via:
     - `POST /runs/stream` — live real-time SSE frames as `S3 → (S5 ‖ S4 ‖ S6) → S7 → AWAITING_APPROVAL` execute.
     - `GET /runs/{thread_id}/events` — deterministic SSE replay of ordered events for any persisted thread.
3. **Strict CORS (`src/app/main.py`, `src/app/core/settings.py`)**:
   - `ALLOWED_ORIGINS` setting restricts `CORSMiddleware` strictly to configured local/SWA origins (never `*`).
4. **Server-Side Approval Challenge (`POST /runs/{thread_id}/approval-challenge`)**:
   - Mints a fresh HMAC-signed `ApprovalPayload` bound to the exact `(contact_id, resume_version, email_version)` reviewed in the UI without ever exposing `APPROVAL_HMAC_SECRET` to the browser.
5. **Interactive HITL Dashboard UI (`web/`)**:
   - `web/index.html`, `web/styles.css`, `web/app.js`, `web/staticwebapp.config.json` (Azure Static Web Apps ready).
   - Features: live SSE progress stepper, Job + Company Research brief (with size, turnover, fresher package & grounded source links), ranked Contacts, isolated **Resume Refine Chat** (S4) & **Email Refine Chat** (S7) with version switcher/revert/compare, and sticky HITL Approval bar.
6. **CLI Subcommands (`src/app/cli.py`)**:
   - `python -m app.cli stream <target> [--user-id tanishka] [--mock]` — streams live SSE progress events to terminal.
   - `python -m app.cli openapi [--output docs/openapi.json]` — prints/exports the frozen OpenAPI contract.

## Acceptance Tests
1. **OpenAPI Contract Tests (`tests/contract/test_openapi_contract.py`)**:
   - Live `create_app().openapi()` matches frozen `docs/openapi.json` exactly.
   - Every core endpoint (`/health`, `/jobs/ingest`, `/jobs/{job_id}/resume*`, `/jobs/{job_id}/networker`, `/jobs/{job_id}/research`, `/jobs/{job_id}/email/{contact_id}*`, `/runs`, `/runs/stream`, `/runs/{thread_id}/events`, `/runs/{thread_id}/approval-challenge`, `/approve`) is present with typed response schemas.
2. **SSE Ordering & Strict CORS (`tests/unit/test_sse_and_cors.py`)**:
   - `POST /runs/stream` and `GET /runs/{thread_id}/events` return `text/event-stream` with strictly monotonic `seq` ordering starting with `dag_started` and ending with `awaiting_approval`.
   - CORS allows configured SWA origin and denies untrusted origins (`https://evil.attacker.com` receives no `Access-Control-Allow-Origin`).
   - `POST /runs/{thread_id}/approval-challenge` produces a signed payload accepted by `POST /approve` (and still rejected if stale).
   - CLI `stream` and `openapi` subcommands exit `0`.
3. **End-to-End UI + API Flow (`tests/e2e/test_dashboard_e2e.py`)**:
   - Verifies static dashboard files (`web/index.html`, `web/app.js`, `web/styles.css`, `web/staticwebapp.config.json`) load cleanly, contain no embedded secrets, and executes the complete dashboard workflow against the API (`stream → refine resume v2 → refine email v2 → stale v1 rejected → challenge → approve v2/v2 → idempotent re-approve`).

## Out of Scope
- Playwright worker consuming `ApprovalQueue` (deferred to `S10` dry run and `S11` real submit).
