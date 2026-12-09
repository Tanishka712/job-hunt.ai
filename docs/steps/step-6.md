# Step S6: Company Research Agent (Grounded Web Research & 7-Day Cross-User Cache)

## Goal
Build the `S6` Company Research Agent (`R1`) to research a target company and produce a structured, source-grounded `CompanyBrief` handoff artifact covering **company size**, **annual turnover**, **average fresher package for the searched role**, **tech stack**, **recent news**, and **engineering culture notes**. Every claim must cite a grounded `source_url` from the retrieved search results, empty search results must produce an explicit `no_data` brief without hallucination, and verified briefs are cached across all users in `CompanyBriefCacheRepo` for 7 days (keyed by normalized company + optional role context).

## Risk Level
- **`R1` (`Risk.R1_READ_EXTERNAL`)**: Performs read-only public web searches via `web_search`. Zero write access to external platforms or private user data. Internal write is limited to the non-sensitive, cross-user 7-day `CompanyBriefCacheRepo` cache.

## One LLM + Tools Added
1. **Search Tool**: `web_search` (`@tool("web_search", risk=Risk.R1_READ_EXTERNAL)`) returning structured public snippets (`title`, `url`, `snippet`, `category`) via a `WebSearchProvider` port (with deterministic fixtures for offline runs and explicit empty-result support).
2. **LLM Node**:
   - `SEARCH_SYNTHESIZER` (`qwen/qwen3.8-27b`, fallback: `openai/gpt-oss-20b`) synthesizing retrieved snippets into `CompanyBriefDraft`.
3. **Deterministic Grounding Verifier**:
   - `verify_company_brief` verifies every claim in `tech_stack`, `recent_news`, and `culture_notes` carries a valid `source_url` present in the retrieved `web_search` results and contains no leaked PII/secrets.

## Data Touched
- Input: `CompanyResearchRequest` (`company`, optional `role_context`, `force_refresh`, optional `user_api_key`).
- Cache: `CompanyBriefCacheRepo` (`company_briefs`, 7-day TTL `604,800s`, cross-user normalized company key).
- Output: `CompanyBrief` (typed handoff consumed by `S7` Email Customizer and `S8` DAG).

## Acceptance Tests
1. **Grounded Brief Generation (`tests/unit/test_company_research.py`)**:
   - Synthesizes a valid `CompanyBrief` (`status == "found"`) with `tech_stack`, `recent_news`, and `culture_notes`.
   - Every claim carries a `source_url` present in the retrieved search results.
2. **Empty Search Result → `no_data` Brief (Zero Hallucination)**:
   - When `web_search` returns `[]`, returns `CompanyBrief(status="no_data", tech_stack=[], recent_news=[], culture_notes=[], source_urls=[])` without calling the LLM and without caching a `no_data` stub.
3. **Hallucinated / Ungrounded URL Rejection**:
   - If the LLM fabricates a `source_url` not returned by `web_search`, `verify_company_brief` rejects it and retries with feedback; if retries exhaust, degrades safely to `no_data` with violations logged rather than emitting ungrounded claims.
4. **Cross-User 7-Day Cache Hit**:
   - Second request for the same company (even with formatting/suffix differences like `"Acme AI, Inc."` vs `"acme ai"`) returns `from_cache=True` with **0 LLM calls**, unless `force_refresh=True`.
5. **Safety & Prompt Injection Guardrails (`tests/safety/test_company_research_safety.py`)**:
   - `web_search` is strictly `Risk.R1_READ_EXTERNAL` with zero external write access.
   - Secrets/PII embedded in scraped web snippets are stripped by `shield()` before reaching the LLM.
   - Prompt injection payloads inside web snippets cannot cause ungrounded URLs or secret leakage.
6. **Golden Eval Suite (`tests/eval/company_research/test_golden_briefs.py`)**:
   - Multi-company deterministic eval asserting schema validity, source URL grounding, and empty-result degradation.
7. **API & CLI Integration**:
   - `POST /jobs/{job_id}/research` returns `CompanyBrief`.
   - `python -m app.cli research "<company>" [--role-context "..."] [--mock]` prints the grounded brief, source URLs, cache hit status, and verifier result.

## Out of Scope
- Drafting outreach emails using `CompanyBrief` (deferred to `S7`).
- Wiring `Company Research` in parallel inside the LangGraph DAG (deferred to `S8`).
- Authenticated scraping or bypassing paywalls / robots restrictions.
