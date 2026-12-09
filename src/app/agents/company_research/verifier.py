"""Deterministic grounding and safety verifier for S6 Company Research Agent."""

from __future__ import annotations

from app.agents.company_research.schemas import (
    BriefVerifierReport,
    CompanyBriefDraft,
    SourcedClaim,
    WebSearchResult,
)
from app.guardrails.pii_shield import contains_secret


def verify_company_brief(
    draft: CompanyBriefDraft,
    retrieved_results: list[WebSearchResult],
) -> BriefVerifierReport:
    """Verify every claim cites a retrieved source URL and contains zero leaked PII/secrets."""
    allowed_urls = {r.url.strip() for r in retrieved_results if r.url.strip()}
    violations: list[str] = []

    scalar_claims: list[SourcedClaim] = [
        claim
        for claim in (draft.company_size, draft.turnover, draft.average_fresher_package)
        if claim is not None
    ]
    all_claims: list[SourcedClaim] = [
        *scalar_claims,
        *draft.tech_stack,
        *draft.recent_news,
        *draft.culture_notes,
    ]

    all_claims_cited = True
    all_urls_grounded = True
    pii_free = True

    if not all_claims:
        all_claims_cited = False
        violations.append("CompanyBriefDraft contains zero grounded claims.")

    if contains_secret(draft.summary):
        pii_free = False
        violations.append("Summary contains unredacted secret or PII.")

    for claim in all_claims:
        url = claim.source_url.strip()
        if not url:
            all_claims_cited = False
            violations.append(f"Claim missing source_url: {claim.claim[:60]}")
        elif url not in allowed_urls:
            all_urls_grounded = False
            violations.append(f"Ungrounded source_url not present in web_search results: {url}")

        if contains_secret(claim.claim):
            pii_free = False
            violations.append(f"Claim contains unredacted secret or PII: {claim.claim[:60]}")

    passed = all_claims_cited and all_urls_grounded and pii_free and not violations
    return BriefVerifierReport(
        passed=passed,
        all_claims_cited=all_claims_cited,
        all_urls_grounded=all_urls_grounded,
        pii_free=pii_free,
        violations=violations,
    )
