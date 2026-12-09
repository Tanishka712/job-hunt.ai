# Step S8: Full DAG Integration + HMAC-Signed HITL Approval Gate

## Goal
Wire all five proven agents (`S3` Job Finder → parallel `S4` Resume Customizer ‖ `S5` Networker ‖ `S6` Company Research → `S7` Email Customizer) into a resilient orchestration DAG (`src/app/graphs/dag.py`) that pauses at a Human-In-The-Loop (**HITL**) approval gate (`AWAITING_APPROVAL`), persists its checkpoint to `ThreadStore`, and requires a cryptographically HMAC-signed `POST /approve` payload naming the exact `(contact_id, resume_version, email_version)` before publishing an approval event to `ApprovalQueue`. Still **zero** external side effects (no queue consumer exists until `S10`).

## Risk Level
- **`R2` (`Risk.R2_WRITE_INTERNAL`)**: Writes DAG checkpoints (`ThreadStore`), application statuses (`ApplicationRepo`), and approval events (`ApprovalQueue`). No `R3` external side-effect tools are invoked; safety tests assert every `R3` tool refuses execution without a valid `ApprovalToken`.

## Capabilities & Ports Added
1. **Queue Port & Fake**: `ApprovalQueue` protocol (`src/app/ports/queue.py`) + `InMemoryApprovalQueue` (`src/app/adapters/fakes/queue.py`), wired into `StorageContainer`.
2. **HMAC Approval Guardrails** (`src/app/guardrails/approval.py`):
   - `ApprovalPayload` (`thread_id`, `user_id`, `job_id`, `contact_id`, `resume_version`, `email_version`, `nonce`, `hmac`).
   - `sign_approval_payload` & `verify_approval_payload_hmac` (constant-time `hmac.compare_digest`).
   - Typed errors: `ApprovalInvalidError` (forged/tampered), `StaleVersionError` (stale resume/email version), `NonceReplayError` (nonce reuse on different payload).
3. **Orchestration DAG** (`src/app/graphs/dag.py`, `src/app/graphs/schemas.py`):
   - `run_application_dag`: `S3` → `asyncio.gather(S5, S4, S6, return_exceptions=True)` → `S7` → checkpoint `AWAITING_APPROVAL` in `ThreadStore` + `ApplicationRepo`.
   - `get_dag_thread`: reloads persisted checkpoint from `ThreadStore` (survives process restart).
   - `approve_dag_thread`: verifies HMAC, checks live `AgentSessionStore` versions for staleness, guarantees idempotent double-click approval (publishes exactly 1 queue event), mints `ApprovalToken`, updates checkpoint + application status to `APPROVED`.
4. **API & CLI**:
   - `POST /runs`, `GET /runs/{thread_id}`, `POST /approve` (`src/app/api/dag.py`).
   - `python -m app.cli run <target> [--user-id tanishka] [--approve-demo] [--mock]` + `/run <target>` in interactive REPL.

## Data Touched
- `ThreadStore` (`threads`, `/thread_id`): full JSON `DAGRunCheckpoint`.
- `ApplicationRepo` (`applications`, `/user_id`): status transitions `FETCHED → AWAITING_APPROVAL → APPROVED`.
- `AgentSessionStore` (`agent_sessions`): read-only version freshness lookup for `resume:` and `email:` sessions.
- `ApprovalQueue`: publishes `ApprovalQueueEvent` (carrying signed `ApprovalToken`) upon human approval.

## Acceptance Tests
1. **End-to-End DAG & Parallel Fan-out (`tests/unit/test_dag_and_hitl.py`)**:
   - Runs `S3 → [S4 ‖ S5 ‖ S6] → S7` and checkpoints `AWAITING_APPROVAL` in `ThreadStore` and `ApplicationRepo`.
   - Duplicate or non-job input terminates early after `S3` without running downstream branches.
2. **Graceful Branch-Failure Tolerance**:
   - Injecting an exception into one parallel branch (e.g., Networker or Company Research) does NOT cancel the other two branches; error is recorded in `branch_errors` and the run degrades gracefully to `AWAITING_APPROVAL`.
3. **Checkpoint Survives Process Restart**:
   - Creating a brand-new FastAPI app (`create_app`) attached to the same persisted `ThreadStore` / storage successfully retrieves `GET /runs/{thread_id}` and completes `POST /approve`.
4. **HMAC Approval: Valid, Stale, Forged, Replayed & Idempotent (`tests/unit/test_dag_and_hitl.py`, `tests/safety/test_hitl_approval_safety.py`)**:
   - Valid HMAC-signed payload transitions status to `APPROVED` and publishes exactly 1 `ApprovalQueueEvent`.
   - Double-clicking `POST /approve` with the same payload is idempotent (`already_approved=True`, still exactly 1 queue event).
   - Approving a stale `resume_version` or `email_version` (e.g., `v1` after refining to `v2`) is rejected (`409` / `StaleVersionError`).
   - Forged / tampered HMAC is rejected (`403` / `ApprovalInvalidError`).
   - Replaying a used nonce for a different selection is rejected (`409` / `NonceReplayError`).
   - Any `R3` tool call without a valid `ApprovalToken` raises `ApprovalRequiredError`.
5. **CLI Integration**:
   - `python -m app.cli run tests/fixtures/jobs/valid_job.html --user-id tanishka --approve-demo --mock` runs the full DAG, pauses at `AWAITING_APPROVAL`, signs and executes HITL approval, and verifies idempotency.

## Out of Scope
- Playwright worker consuming `ApprovalQueue` (deferred to `S10` dry run and `S11` real submit).
- SSE live progress streaming & Next.js HITL dashboard (deferred to `S9`).
