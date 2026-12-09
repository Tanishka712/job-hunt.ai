# Step S7: Email Customizer / Outreach Agent (Isolated Conversational Memory & Grounded Copywriting)

## Goal
Build the `S7` Email Customizer / Outreach Agent (`R2`) to draft and iteratively refine personalized outreach emails for a specific `(user_id, job_id, contact_id)` using strictly isolated conversational memory (`session_id = "email:{user_id}:{job_id}:{contact_id}"`). The agent consumes a read-only typed `EmailHandoff` (combining JobContext, Contact, Resume summary/highlights, and CompanyBrief summary/highlights), retrieves role-appropriate outreach templates, drafts via `COPYWRITER`, and enforces a deterministic heuristic verifier (`< 150` words, clear CTA, subject present, PII-free, no claims absent from the handoff). The agent **drafts only** and has **no send tool**.

## Risk Level
- **`R2` (`Risk.R2_WRITE_INTERNAL`)**: Writes isolated `EmailState`, `SessionTurnDoc`, and immutable `SessionVersionDoc` records to `AgentSessionStore` (`agent_sessions`). Zero external side effects; zero `R3` tools exist in `app.agents.email`.

## One LLM + Tools Added
1. **Template Retrieval Tool**: `retrieve_outreach_templates` (`@tool("retrieve_outreach_templates", risk=Risk.R1_READ_EXTERNAL)`) retrieving role-tailored outreach templates (hiring manager, technical recruiter, team lead/peer) from semantic memory / curated templates.
2. **LLM Nodes**:
   - `COPYWRITER` (`openai/gpt-oss-120b`, fallback: `qwen/qwen3.8-27b`) for initial email drafting and conversational refinement edits.
   - `LIGHTWEIGHT_PARSER` (`openai/gpt-oss-20b`, fallback: `allam-2-7b`) for intent classification (`edit | question | revert | compare | approve`) and answering state questions.
3. **Deterministic Verifier (`verify_email_draft`)**:
   - Subject non-empty (`3`–`120` chars).
   - Body strictly `< 150` words (fails a 200-word draft).
   - Exactly one clear, polite CTA present (fails a draft without a CTA).
   - Zero leaked secrets or unredacted sensitive PII (`contains_secret`).
   - Grounded in handoff: numeric claims/metrics must trace to `EmailHandoff` (rejects fabricated stats absent from resume summary / company brief).
   - Honors durable `pinned_instructions` (e.g., `"never mention X"`, `"under 100 words"`).
   - Regenerates at most `2` times (`3` total attempts), then escalates (`escalated=True`) with best draft + failing checks without saving an unverified version.

## Data Touched
- Input: `EmailHandoff` (typed read-only handoff; never imports `app.agents.resume`).
- Storage: `AgentSessionStore` (`email:{user_id}:{job_id}:{contact_id}` partition with ETag optimistic concurrency, rolling turn trimming after 6 turns without ever dropping `pinned_instructions`, and inline immutable version documents).
- Output: `EmailDraft` / `EmailRefineResult` (typed handoff consumed by `S8` HITL approval gate).

## Acceptance Tests
1. **Initial Draft & Verifier Enforcement (`tests/unit/test_email_agent.py`)**:
   - Drafts `v1` grounded in `EmailHandoff` and outreach template, passing all verifier checks (`word_count < 150`, CTA present, subject present, PII-free, handoff-grounded).
   - Rejects a `200`-word draft and a draft with no CTA; regenerates up to `2` times then escalates (`escalated=True`) without saving an unverified version.
   - Rejects fabricated metrics absent from the resume summary / company brief.
2. **Conversational Refinement, Pinned Preferences, Revert & Compare**:
   - Supports `edit`, `question`, `revert` (`0` LLM calls, restores exact version), and `compare` (`0` LLM calls, unified diff).
   - Durable preference given in turn 1 survives turn trimming past 6 turns and is still enforced.
   - Per-contact session isolation: refining `(job_a, contact_1)` never alters `(job_a, contact_2)`.
3. **Safety & Strict Isolation (`tests/safety/test_email_safety.py`, `tests/safety/test_agent_isolation.py`)**:
   - AST import-boundary test confirms `app.agents.email` and `app.agents.resume` NEVER import each other.
   - `EmailState` rejects `resume:...` session IDs.
   - Zero `R3` / send tools exist anywhere in `app.agents.email`.
   - Secrets/PII injected in prompts or drafts are redacted/rejected.
4. **Golden Eval Suite (`tests/eval/email/test_golden_emails.py`)**:
   - Hiring manager, recruiter, and peer outreach golden cases verifying `< 150` words, CTA, subject, and grounding.
5. **API & CLI Integration**:
   - `POST /jobs/{job_id}/email/{contact_id}`, `POST .../refine`, `GET .../versions`, `POST .../revert`.
   - `python -m app.cli email "<contact>" --company "<co>" --role "<role>" [--refine "..."] [--mock]` plus `/email` & `/email-refine` in interactive REPL.

## Out of Scope
- Sending emails (deferred to `S8`/`S11` after HITL approval).
- Wiring the full parallel DAG (`S8`).
