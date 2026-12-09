# MINT Job Hunt AI — Operations Runbook

This runbook documents day-2 operations, emergency safety controls, rollback, observability, and disaster recovery for the MINT Job Hunt AI multi-agent system.

---

## 1. System Architecture & Risk Ladder

| Stage | Component | Risk | External Side Effect |
|---|---|---|---|
| `S3` | Job Finder (`scrape_job`) | `R1` | Read-only HTTP fetch (`robots.txt` respected) |
| `S4` | Resume Customizer | `R2` | Writes tailored `.md`/`.pdf` to Blob + isolated session |
| `S5` | Networker (`search_people`) | `R1` | Read-only public search |
| `S6` | Company Research (`web_search`) | `R1` | Read-only public search + 7-day cross-user cache |
| `S7` | Email Customizer | `R2` | Draft-only (zero send tools) + isolated per-contact session |
| `S8`–`S9` | DAG + HITL Gate + SWA Dashboard | `R2` | HMAC-signed `/approve`, SSE progress, strict CORS |
| `S10` | Playwright Worker (Dry Run) | `R3` (no submit) | Fills form, uploads PDF via read-only SAS, never clicks submit |
| `S11` | Playwright Worker (Real Submit) | `R3` | 5-gate submission + confirmation verifier + kill switch + daily cap |

---

## 2. Emergency Procedures

### A. Engage Global Kill Switch (Immediate Halt)
To halt all queued and in-flight `S11` real submissions immediately:
```powershell
curl -X POST https://<api-host>/worker/kill-switch `
  -H "Content-Type: application/json" `
  -d '{"active": true, "reason": "Emergency operator halt"}'
```
Verify status:
```powershell
curl https://<api-host>/worker/controls
```
Mid-run workers check `WorkerSafetyControls.assert_not_killed()` immediately before `click_submit` and abort without submitting.

### B. Disable Real Submissions Globally
Set environment variable `ENABLE_REAL_SUBMIT=false` on the Container Apps Job / API revision and restart. All `execute_real_submit` calls immediately raise `RealSubmitDisabledError`.

### C. Container App Rollback
1. List active revisions: `az containerapp revision list -n <app> -g <rg> -o table`
2. Shift 100% traffic to the last known good revision:
   `az containerapp ingress traffic set -n <app> -g <rg> --revision-weight <prev-rev>=100`
3. Verify `GET /health` and `GET /version` report the rolled-back `git_sha`.

---

## 3. Incident Triage

| Symptom | Check | Action |
|---|---|---|
| **Groq `429` Rate Limit** | Response returns `ui_action: "CHANGE_API_KEY"` | User supplies personal BYOK key in dashboard topbar (session-only) or switches key in Key Vault; cheap fallback models auto-engage on transient model errors. |
| **CAPTCHA / Anti-Bot Detected** | `manual_fallback_required: true`, alert `CAPTCHA_MANUAL_FALLBACK` | **Never bypass CAPTCHAs.** Open the saved screenshot (`submit_captcha.png`), download the tailored PDF via dashboard, and submit manually. |
| **Unverified Post-Submit (`HIGH` Alert)** | `SUBMISSION_UNVERIFIED`, status `FAILED` (never `APPLIED`) | Inspect `submit_unverified.png` in Blob `screenshots` container to confirm whether the ATS accepted or rejected the form before retrying. |
| **Stale Version Approval (`409 STALE_VERSION`)** | User refined resume/email after opening approval dialog | Refresh versions in HITL dashboard and request a new `/approval-challenge` for the latest versions. |
| **OpenAPI Contract Drift in CI** | `test_openapi_contract.py` fails | Confirm whether API change is intentional; if yes, run `python -m app.cli openapi --output docs/openapi.json` and commit with updated contract tests. |

---

## 4. Observability & Cost-per-Run

- **Structured JSON Logs**: All logs pass through `emit_structured_log` + `shield()` so API keys, bearer tokens, emails, and phone numbers are never emitted.
- **Per-Run Traces & Cost**:
  - Aggregate metrics: `GET /metrics/runs`
  - Single thread trace & USD cost breakdown: `GET /metrics/runs/{thread_id}`
- **Local Load Test Benchmark**:
  ```powershell
  .\.venv\Scripts\python -m app.cli load-test --concurrency 10 --user-id tanishka --mock
  ```

---

## 5. Data Retention & Azure Student Credit Cost Controls

| Container | Retention / TTL | Mechanism |
|---|---|---|
| `job_hashes` | 30 days (`2,592,000s`) | Cosmos container `defaultTtl` |
| `global_jobs` | 30 days (`2,592,000s`) | Cosmos container `defaultTtl` (cross-user LLM cache) |
| `company_briefs` | 7 days (`604,800s`) | Cosmos container `defaultTtl` (cross-user research cache) |
| `screenshots` | 14 days (`1,209,600s`) | Blob lifecycle management delete rule |
| `agent_sessions` | 90 days | Scheduled archival job |
| `applications` | 365 days | Annual audit export + purge |

- Scale Azure Container Apps API `minReplicas: 0` when idle; run Playwright worker strictly as an on-demand Container Apps **Job**.
- Configure Azure Budget alerts at 50%, 75%, and 90% of the student credit.

---

## 6. Cosmos DB Backup & Restore Drill

Run the automated checksummed backup & clean-container restore drill before every major release:
```powershell
.\.venv\Scripts\python -m app.cli backup-drill --user-id tanishka --mock
```
Procedure:
1. Export non-secret profiles, applications, thread checkpoints, and isolated agent sessions via `export_storage_backup` (generates SHA-256 checksum).
2. Store encrypted backup JSON in a separate Azure Storage archive container (zero passwords/tokens — credentials live exclusively in Azure Key Vault).
3. Restore into a staging container via `restore_storage_backup` (automatically aborts with `BackupIntegrityError` on any checksum mismatch) and verify counts & parity.
