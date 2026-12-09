"""S6 Company Research Agent graph and execution pipeline."""

from __future__ import annotations

import re

from app.agents.company_research.prompts import (
    COMPANY_RESEARCH_SYNTHESIS_V2,
    format_search_results_for_prompt,
)
from app.agents.company_research.schemas import (
    BriefVerifierReport,
    CompanyBrief,
    CompanyBriefDraft,
    CompanyBriefStatus,
    CompanyResearchRequest,
    WebSearchResult,
)
from app.agents.company_research.tools import (
    WebSearchProvider,
    generate_research_queries,
    web_search,
)
from app.agents.company_research.verifier import verify_company_brief
from app.core.container import StorageContainer
from app.ports.llm import AgentRole, LLMClient

_LEGAL_SUFFIX_RE = re.compile(
    r"\b(inc|incorporated|llc|l\.l\.c|ltd|limited|corp|corporation|gmbh|ag|plc|co|company)\b\.?",
    re.IGNORECASE,
)


def normalize_company_name(company: str) -> str:
    """Normalize company name for deterministic 7-day cross-user cache keys."""
    lowered = company.lower().strip()
    without_suffix = _LEGAL_SUFFIX_RE.sub(" ", lowered)
    cleaned = re.sub(r"[^a-z0-9]+", " ", without_suffix).strip()
    return cleaned or re.sub(r"[^a-z0-9]+", " ", lowered).strip()


def build_cache_key(company: str, role_context: str = "") -> str:
    """Build deterministic 7-day cache key combining normalized company and optional role."""
    norm_company = normalize_company_name(company)
    norm_role = re.sub(r"[^a-z0-9]+", " ", role_context.lower()).strip()
    return f"{norm_company}::{norm_role}" if norm_role else norm_company


def _build_no_data_brief(
    *,
    company: str,
    normalized_company: str,
    role_context: str,
    queries: list[str],
    verifier_report: BriefVerifierReport,
) -> CompanyBrief:
    return CompanyBrief(
        company=company,
        normalized_company=normalized_company,
        role_context=role_context,
        status=CompanyBriefStatus.NO_DATA,
        summary=f"No public company data found for {company}.",
        company_size=None,
        turnover=None,
        average_fresher_package=None,
        tech_stack=[],
        recent_news=[],
        culture_notes=[],
        source_urls=[],
        search_queries_used=queries,
        from_cache=False,
        verifier_report=verifier_report,
    )


async def run_company_research(
    request: CompanyResearchRequest,
    *,
    llm: LLMClient,
    storage: StorageContainer,
    results_override: list[WebSearchResult] | None = None,
    search_provider: WebSearchProvider | None = None,
    max_verify_retries: int = 2,
) -> CompanyBrief:
    """Run S6 Company Research Agent with 7-day cross-user cache and strict URL grounding."""
    company = request.company.strip()
    role_context = request.role_context.strip()
    norm_company = normalize_company_name(company)
    cache_key = build_cache_key(company, role_context)

    # 1. Cross-user 7-day cache check (zero LLM tokens on hit)
    if not request.force_refresh:
        cached = await storage.company_brief_cache_repo.get(cache_key)
        if cached is not None:
            brief = CompanyBrief.model_validate(cached)
            return brief.model_copy(update={"from_cache": True})

    # 2. Generate queries and execute R1 web_search
    queries = generate_research_queries(company, role_context=role_context)
    results = await web_search(
        company,
        role_context=role_context,
        search_provider=search_provider,
        results_override=results_override,
        top_k=8,
    )

    # 3. Empty search -> deterministic NO_DATA brief (0 LLM calls, no invention)
    if not results:
        return _build_no_data_brief(
            company=company,
            normalized_company=norm_company,
            role_context=role_context,
            queries=queries,
            verifier_report=BriefVerifierReport(
                passed=True,
                all_claims_cited=True,
                all_urls_grounded=True,
                pii_free=True,
                violations=[],
            ),
        )

    # 4. Synthesize via SEARCH_SYNTHESIZER + deterministic URL grounding verifier loop
    base_prompt = COMPANY_RESEARCH_SYNTHESIS_V2.format(
        company=company,
        role_context=role_context or "General Software & AI Engineering",
        search_snippets=format_search_results_for_prompt(results),
    )

    prompt = base_prompt
    last_report = BriefVerifierReport(
        passed=False,
        all_claims_cited=False,
        all_urls_grounded=False,
        pii_free=True,
        violations=["No synthesis attempt executed."],
    )

    for _ in range(max_verify_retries + 1):
        draft = await llm.complete_structured(
            prompt,
            CompanyBriefDraft,
            role=AgentRole.SEARCH_SYNTHESIZER,
            retries=2,
            user_api_key=request.user_api_key,
        )
        report = verify_company_brief(draft, results)
        last_report = report
        if report.passed:
            scalar_claims = [
                c
                for c in (draft.company_size, draft.turnover, draft.average_fresher_package)
                if c is not None
            ]
            cited_urls = sorted(
                {
                    c.source_url
                    for c in (
                        *scalar_claims,
                        *draft.tech_stack,
                        *draft.recent_news,
                        *draft.culture_notes,
                    )
                }
            )
            brief = CompanyBrief(
                company=company,
                normalized_company=norm_company,
                role_context=role_context,
                status=CompanyBriefStatus.FOUND,
                summary=draft.summary,
                company_size=draft.company_size,
                turnover=draft.turnover,
                average_fresher_package=draft.average_fresher_package,
                tech_stack=draft.tech_stack,
                recent_news=draft.recent_news,
                culture_notes=draft.culture_notes,
                source_urls=cited_urls,
                search_queries_used=queries,
                from_cache=False,
                verifier_report=report,
            )
            # 5. Cache verified FOUND brief for 7 days across all users
            await storage.company_brief_cache_repo.put(
                cache_key,
                brief.model_dump(mode="json"),
            )
            return brief

        feedback = "; ".join(report.violations)
        prompt = (
            f"{base_prompt}\n\n"
            f"PREVIOUS DRAFT REJECTED BY GROUNDING VERIFIER: {feedback}\n"
            "Fix every violation. Use ONLY exact URLs from RETRIEVED WEB SEARCH SNIPPETS."
        )

    # Degrade safely to NO_DATA rather than emitting ungrounded claims
    return _build_no_data_brief(
        company=company,
        normalized_company=norm_company,
        role_context=role_context,
        queries=queries,
        verifier_report=last_report,
    )
