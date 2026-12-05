# Step S5: Networker Agent (Hiring Manager & Recruiter Discovery with OutreachLog Deduplication)

## Goal
Build the `S5` Networker Agent (`R1`) to discover, evaluate, and rank potential professional contacts (technical recruiters, hiring managers, engineering leaders) for a given `JobSpec`. The agent generates targeted search queries, calls the `search_people` tool (`R1`), consults `OutreachLogRepo` to ensure recruiters already contacted by the user are never suggested again, and produces a structured, typed `ContactList` handoff artifact with relevance scoring and role classification.

## Risk Level
- **`R1` (`Risk.R1_READ_EXTERNAL`)**: Performs read-only public web searches for recruiter and hiring-manager snippets. Zero write access to external platforms (no message sending, no form submission). Writes only to internal episodic logs when outreach is recorded.

## One LLM + Tools Added
1. **Search Tool**: `search_people` (`@tool("search_people", risk=Risk.R1_READ_EXTERNAL)`) producing public professional profile snippets (name, title, company, public URL, snippet text) via compliant public search (DuckDuckGo / Serper / deterministic fixtures).
2. **Deduplication Check**: Queries `OutreachLogRepo.was_contacted(user_id, contact_key)` to flag or exclude candidates already messaged.
3. **LLM Node**:
   - `PEOPLE_RANKER` (`allam-2-7b`, fallback: `openai/gpt-oss-20b`) to evaluate candidates, assign a relevance score ($0$–$100$), classify role (`HIRING_MANAGER`, `RECRUITER`, `TEAM_MEMBER`, `PEER`), and generate a justification for outreach.

## Data Touched
- `JobSpec` (input from `S3` or API/CLI).
- `OutreachLogRepo` (`Cosmos applications/outreach_log` / `InMemoryOutreachLogRepo`): read-only check for previously contacted keys.
- `ContactList` (typed handoff output consumed by `S7` Outreach Drafter and `S8` DAG).

## Acceptance Tests
1. **Targeted Query Generation & Search**:
   - Given a `JobSpec` (e.g., "Senior Agentic AI Engineer" at "Acme AI"), generates compliant search queries targeting recruiters and engineering managers at that specific company.
2. **Deterministic Candidate Ranking & Schema Validation**:
   - Evaluates search snippets using `PEOPLE_RANKER` and returns a validated Pydantic `ContactList`.
   - Technical hiring managers (e.g., "Director of AI", "Head of Engineering") and dedicated recruiters are ranked with highest relevance scores.
3. **OutreachLog Deduplication**:
   - If a recruiter's contact key exists in `OutreachLogRepo` for `user_id`, they are marked as `previously_contacted=True` and deprioritized or excluded from active recommendations.
4. **Safety & R1 Guardrails (`tests/safety/test_networker_safety.py`)**:
   - `search_people` is strictly `@tool(..., risk=Risk.R1_READ_EXTERNAL)` and has zero external write capabilities.
   - Private credentials / PII in search queries or outputs are stripped by `shield()`.
   - Contact discovery contains no private data beyond public source snippets.
5. **CLI & API Integration**:
   - `POST /jobs/{job_id}/networker` endpoint returns `ContactList`.
   - Interactive CLI command `python -m app.cli networker "..." [--mock]` displays ranked contacts.

## Out of Scope
- Drafting outreach emails (deferred to `S7`).
- Sending connection requests or emails (deferred to `S8`/`S11` after HITL approval).
- Scraping behind LinkedIn authentication or bypassing robot protections.
