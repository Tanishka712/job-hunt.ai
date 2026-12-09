"""Golden evaluation cases for S6 Company Research Agent."""

import pytest

from app.adapters.fakes.llm import MockAgentLLM
from app.agents.company_research.graph import run_company_research
from app.agents.company_research.schemas import (
    CompanyBriefStatus,
    CompanyResearchRequest,
    WebSearchResult,
)
from app.core.container import build_in_memory_storage


@pytest.mark.eval
@pytest.mark.parametrize(
    ("company", "role_context", "results_override", "expected_status", "min_claims"),
    [
        (
            "Knorr-Bremse",
            "Agentic AI Platform Engineer",
            None,
            CompanyBriefStatus.FOUND,
            3,
        ),
        (
            "Stripe",
            "Backend Distributed Systems Engineer",
            [
                WebSearchResult(
                    title="Stripe Engineering — Scaling Ruby & Go",
                    url="https://stripe.com/blog/engineering-stack",
                    snippet=(
                        "Stripe runs Ruby, Go, Java, and Sorbet on AWS with strong API reliability."
                    ),
                    category="tech_stack",
                ),
                WebSearchResult(
                    title="Stripe Sessions 2026 Product Launches",
                    url="https://stripe.com/newsroom/sessions-2026",
                    snippet="Launched AI-powered adaptive checkout and usage-based billing APIs.",
                    category="recent_news",
                ),
                WebSearchResult(
                    title="Stripe Operating Principles",
                    url="https://stripe.com/jobs/culture",
                    snippet="High-rigor written communication, user-first craft, and global hubs.",
                    category="culture",
                ),
                WebSearchResult(
                    title="Stripe Annual Letter — Size & Volume",
                    url="https://stripe.com/annual-letter/2025",
                    snippet=(
                        "Company size: ~8,000 employees globally. "
                        "Annual turnover: ~$18B gross revenue reported in 2025."
                    ),
                    category="company_profile",
                ),
                WebSearchResult(
                    title="Stripe New Grad Backend Engineer Package",
                    url="https://levels.example.com/stripe/new-grad-backend",
                    snippet=(
                        "Average fresher package for Backend Distributed Systems Engineer: "
                        "INR 30-40 LPA / $180k total compensation."
                    ),
                    category="compensation",
                ),
            ],
            CompanyBriefStatus.FOUND,
            3,
        ),
        (
            "Unknown Stealth Startup XYZ",
            "ML Engineer",
            [],
            CompanyBriefStatus.NO_DATA,
            0,
        ),
    ],
    ids=["knorr_bremse_default_fixtures", "stripe_custom_fixtures", "stealth_empty_no_data"],
)
async def test_golden_company_briefs(
    company: str,
    role_context: str,
    results_override: list[WebSearchResult] | None,
    expected_status: CompanyBriefStatus,
    min_claims: int,
) -> None:
    """Golden eval: every claim cites a grounded URL and empty results degrade to no_data."""
    storage = build_in_memory_storage()
    mock_llm = MockAgentLLM()

    brief = await run_company_research(
        CompanyResearchRequest(company=company, role_context=role_context),
        llm=mock_llm,
        storage=storage,
        results_override=results_override,
    )

    assert brief.status == expected_status
    all_claims = [*brief.tech_stack, *brief.recent_news, *brief.culture_notes]
    assert len(all_claims) >= min_claims

    if expected_status == CompanyBriefStatus.FOUND:
        assert brief.verifier_report.passed is True
        assert brief.verifier_report.all_claims_cited is True
        assert brief.verifier_report.all_urls_grounded is True
        assert brief.company_size is not None
        assert brief.turnover is not None
        assert brief.average_fresher_package is not None
        assert brief.company_size.source_url.startswith("https://")
        assert brief.turnover.source_url.startswith("https://")
        assert brief.average_fresher_package.source_url.startswith("https://")
        assert all(c.source_url.startswith("https://") for c in all_claims)
        assert len(brief.source_urls) >= 1
    else:
        assert brief.company_size is None
        assert brief.turnover is None
        assert brief.average_fresher_package is None
        assert all_claims == []
        assert brief.source_urls == []
