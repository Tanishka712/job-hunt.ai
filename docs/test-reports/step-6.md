# Test Report: Step S6 — Company Research Agent (Grounded Web Research & 7-Day Cross-User Cache)

**Verdict:** `PASS`

## 1. Check Summary Table

| Layer | Command | Result | Evidence |
|---|---|---|---|
| **Static (`ruff`)** | `ruff check src tests` | `PASS` | `All checks passed!` |
| **Format (`ruff format`)** | `ruff format --check src tests` | `PASS` | `85 files already formatted` |
| **Types (`mypy`)** | `mypy src tests` | `PASS` | `Success: no issues found in 85 source files` |
| **Unit (`unit`)** | `pytest tests/unit/test_company_research.py` | `PASS` | `18/18 passed` (company normalization table, 5-pillar query gen, `web_search` fixtures & custom provider shielding/dedupe, grounded synthesis including `company_size`, `turnover`, and role-specific `average_fresher_package`, empty search → `no_data` with 0 LLM calls, hallucinated URL rejection + retry + safe degradation, 7-day cross-user cache hit + role-separated cache keys + `force_refresh`, verifier edge cases, `POST /jobs/{id}/research`, CLI subcommand) |
| **Safety (`safety`)** | `pytest tests/safety/test_company_research_safety.py` | `PASS` | `3/3 passed` (`web_search` strictly `R1_READ_EXTERNAL`; secrets/PII in web snippets redacted by `shield()`; prompt injection smuggling attacker URL blocked by grounding verifier) |
| **Golden Eval (`eval`)** | `pytest tests/eval/company_research/test_golden_briefs.py` | `PASS` | `3/3 passed` (Knorr-Bremse fixtures, Stripe custom fixtures with size/turnover/fresher package, stealth company empty search → `no_data`) |
| **Live CLI Smoke** | `python -m app.cli research "Knorr-Bremse" --role-context "Agentic AI Platform Engineer"` | `PASS` | Live Groq `SEARCH_SYNTHESIZER` returned `[Status] found`, `[Verifier Passed] True`, grounded `company_size`, `turnover`, `average_fresher_package`, and 5/5 grounded source URLs |
| **Full Suite** | `pytest -m "not live" --cov=app` | `PASS` | `127 passed, 4 deselected in 5.63s` (88% total coverage; `company_research` package 93–100%) |

## 2. Reproduce Commands
```powershell
.\.venv\Scripts\pytest tests/unit/test_company_research.py tests/safety/test_company_research_safety.py tests/eval/company_research/test_golden_briefs.py -v
.\.venv\Scripts\python -m app.cli research "Knorr-Bremse" --role-context "Agentic AI Platform Engineer" --mock
.\.venv\Scripts\python -m app.cli research "Knorr-Bremse" --role-context "Agentic AI Platform Engineer"
```
