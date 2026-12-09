"""Unit tests for S6 Company Research Agent (search, synthesis, URL grounding, cache, API, CLI)."""

import pytest
from fastapi.testclient import TestClient

from app.adapters.fakes.llm import FakeLLM
from app.agents.company_research.graph import normalize_company_name, run_company_research
from app.agents.company_research.schemas import (
    CompanyBriefDraft,
    CompanyBriefStatus,
    CompanyResearchRequest,
    SourcedClaim,
    WebSearchResult,
)
from app.agents.company_research.tools import generate_research_queries, web_search
from app.agents.company_research.verifier import verify_company_brief
from app.cli import async_main
from app.core.container import build_in_memory_storage
from app.main import create_app


def _sample_results(company: str = "Acme AI") -> list[WebSearchResult]:
    slug = company.lower().replace(" ", "")
    return [
        WebSearchResult(
            title=f"{company} Engineering Blog — Architecture",
            url=f"https://engineering.{slug}.com/stack",
            snippet=(
                f"{company} runs Python, FastAPI, LangGraph, and Kubernetes on Azure "
                "Container Apps with Cosmos DB and Redis."
            ),
            category="tech_stack",
        ),
        WebSearchResult(
            title=f"{company} Announces Series B & Autonomous Platform Launch",
            url=f"https://news.{slug}.com/series-b-2026",
            snippet=(
                f"{company} raised $45M Series B in Q1 2026 to expand its multi-agent enterprise "
                "automation platform."
            ),
            category="recent_news",
        ),
        WebSearchResult(
            title=f"Life at {company} — Engineering Culture",
            url=f"https://careers.{slug}.com/culture",
            snippet=(
                "Remote-first engineering culture emphasizing written RFCs, transparent code "
                "reviews, and bi-weekly hack days."
            ),
            category="culture",
        ),
        WebSearchResult(
            title=f"{company} Annual Report — Headcount & Turnover",
            url=f"https://investor.{slug}.com/overview",
            snippet=(
                "Company size: ~1,200 employees globally. Annual turnover: $180M USD in FY2025."
            ),
            category="company_profile",
        ),
        WebSearchResult(
            title=f"{company} Fresher Compensation — AI Engineer",
            url=f"https://compensation.{slug}.com/fresher-ai",
            snippet=(
                "Average fresher package for AI Platform Engineer: INR 12-15 LPA / $110k USD."
            ),
            category="compensation",
        ),
    ]


def _valid_draft_json(results: list[WebSearchResult]) -> str:
    draft = CompanyBriefDraft(
        summary=(
            "Acme AI is a remote-first enterprise AI platform company running Python and LangGraph."
        ),
        company_size=SourcedClaim(
            claim="Approximately 1,200 employees globally.",
            source_url=results[3].url,
        ),
        turnover=SourcedClaim(
            claim="$180M USD annual turnover in FY2025.",
            source_url=results[3].url,
        ),
        average_fresher_package=SourcedClaim(
            claim="Average fresher package for AI Platform Engineer: INR 12-15 LPA / $110k USD.",
            source_url=results[4].url,
        ),
        tech_stack=[
            SourcedClaim(
                claim="Uses Python, FastAPI, LangGraph, and Kubernetes on Azure Container Apps.",
                source_url=results[0].url,
            )
        ],
        recent_news=[
            SourcedClaim(
                claim="Raised $45M Series B in Q1 2026 to scale multi-agent enterprise automation.",
                source_url=results[1].url,
            )
        ],
        culture_notes=[
            SourcedClaim(
                claim=(
                    "Remote-first engineering team practicing written RFCs and bi-weekly hack days."
                ),
                source_url=results[2].url,
            )
        ],
    )
    return draft.model_dump_json()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw_a", "raw_b", "expected_same"),
    [
        ("Acme AI, Inc.", "acme ai", True),
        ("Knorr-Bremse AG", "knorr bremse", True),
        ("StripeFlow LLC", "StripeFlow, L.L.C.", True),
        ("DeepTech Corp.", "DeepTech Corporation", True),
        ("Acme AI", "Beta Robotics", False),
    ],
)
def test_company_name_normalization(raw_a: str, raw_b: str, expected_same: bool) -> None:
    """Company normalization collapses legal suffixes and punctuation deterministically."""
    assert (normalize_company_name(raw_a) == normalize_company_name(raw_b)) is expected_same


@pytest.mark.unit
def test_generate_research_queries_covers_five_pillars() -> None:
    """Query generator covers stack, news, culture, size/turnover, and fresher package."""
    queries = generate_research_queries("Knorr-Bremse", role_context="Agentic AI Engineer")
    assert len(queries) == 5
    joined = " ".join(queries).lower()
    assert "knorr-bremse" in joined
    assert "tech stack" in joined or "engineering" in joined
    assert "news" in joined
    assert "culture" in joined
    assert "turnover" in joined
    assert "company size" in joined
    assert "fresher" in joined
    assert "agentic ai engineer" in joined


@pytest.mark.unit
async def test_web_search_tool_returns_structured_fixtures() -> None:
    """web_search tool returns structured WebSearchResult objects covering all 5 pillars."""
    results = await web_search("Knorr-Bremse", role_context="Agentic AI Engineer", top_k=5)
    assert len(results) == 5
    assert all(isinstance(r, WebSearchResult) for r in results)
    assert all(r.url.startswith("https://") for r in results)
    categories = {r.category for r in results}
    assert {"tech_stack", "recent_news", "culture", "company_profile", "compensation"} == categories


@pytest.mark.unit
async def test_company_research_happy_path_grounds_every_claim() -> None:
    """run_company_research synthesizes a verified brief where every claim has a retrieved URL."""
    storage = build_in_memory_storage()
    results = _sample_results("Acme AI")
    fake_llm = FakeLLM(scripted_responses=[_valid_draft_json(results)])

    req = CompanyResearchRequest(company="Acme AI", role_context="Senior AI Platform Engineer")
    brief = await run_company_research(
        req,
        llm=fake_llm,
        storage=storage,
        results_override=results,
    )

    assert brief.status == CompanyBriefStatus.FOUND
    assert brief.company == "Acme AI"
    assert brief.role_context == "Senior AI Platform Engineer"
    assert brief.from_cache is False
    assert brief.verifier_report.passed is True
    assert brief.verifier_report.all_claims_cited is True
    assert brief.verifier_report.all_urls_grounded is True
    assert brief.company_size is not None
    assert brief.turnover is not None
    assert brief.average_fresher_package is not None
    assert len(brief.tech_stack) == 1
    assert len(brief.recent_news) == 1
    assert len(brief.culture_notes) == 1

    retrieved_urls = {r.url for r in results}
    all_claims = [
        brief.company_size,
        brief.turnover,
        brief.average_fresher_package,
        *brief.tech_stack,
        *brief.recent_news,
        *brief.culture_notes,
    ]
    assert all(c.source_url in retrieved_urls for c in all_claims)
    assert set(brief.source_urls) == retrieved_urls


@pytest.mark.unit
async def test_company_research_empty_search_returns_no_data_without_llm_call() -> None:
    """Empty search results produce an explicit no_data brief and zero LLM calls."""
    storage = build_in_memory_storage()
    fake_llm = FakeLLM()

    req = CompanyResearchRequest(company="Stealth Ghost Inc.")
    brief = await run_company_research(
        req,
        llm=fake_llm,
        storage=storage,
        results_override=[],
    )

    assert brief.status == CompanyBriefStatus.NO_DATA
    assert "no public company data" in brief.summary.lower()
    assert brief.company_size is None
    assert brief.turnover is None
    assert brief.average_fresher_package is None
    assert brief.tech_stack == []
    assert brief.recent_news == []
    assert brief.culture_notes == []
    assert brief.source_urls == []
    assert len(fake_llm.calls) == 0

    # Ensure no_data is NOT cached for 7 days
    cached = await storage.company_brief_cache_repo.get(
        normalize_company_name("Stealth Ghost Inc.")
    )
    assert cached is None


@pytest.mark.unit
async def test_company_research_rejects_hallucinated_url_and_retries() -> None:
    """Verifier rejects a claim with a fabricated source_url and accepts a grounded retry."""
    storage = build_in_memory_storage()
    results = _sample_results("Acme AI")

    bad_draft = CompanyBriefDraft(
        summary="Acme AI summary.",
        tech_stack=[
            SourcedClaim(
                claim="Uses Rust and Elixir everywhere.",
                source_url="https://hallucinated.fake-source.io/not-in-results",
            )
        ],
        recent_news=[],
        culture_notes=[],
    ).model_dump_json()

    fake_llm = FakeLLM(scripted_responses=[bad_draft, _valid_draft_json(results)])
    req = CompanyResearchRequest(company="Acme AI")
    brief = await run_company_research(
        req,
        llm=fake_llm,
        storage=storage,
        results_override=results,
    )

    assert len(fake_llm.calls) == 2
    assert brief.status == CompanyBriefStatus.FOUND
    assert brief.verifier_report.passed is True
    assert all(c.source_url in {r.url for r in results} for c in brief.tech_stack)


@pytest.mark.unit
async def test_company_research_degrades_to_no_data_when_grounding_retries_exhaust() -> None:
    """If the LLM keeps inventing ungrounded URLs past retries, degrade safely to no_data."""
    storage = build_in_memory_storage()
    results = _sample_results("Acme AI")

    bad_draft = CompanyBriefDraft(
        summary="Invented summary.",
        tech_stack=[
            SourcedClaim(
                claim="Invented stack.",
                source_url="https://made-up.example.org/fake",
            )
        ],
        recent_news=[],
        culture_notes=[],
    ).model_dump_json()

    fake_llm = FakeLLM(scripted_responses=[bad_draft, bad_draft, bad_draft])
    req = CompanyResearchRequest(company="Acme AI")
    brief = await run_company_research(
        req,
        llm=fake_llm,
        storage=storage,
        results_override=results,
    )

    assert len(fake_llm.calls) == 3
    assert brief.status == CompanyBriefStatus.NO_DATA
    assert brief.verifier_report.passed is False
    assert brief.verifier_report.all_urls_grounded is False
    assert brief.tech_stack == []
    assert brief.source_urls == []


@pytest.mark.unit
async def test_company_research_uses_7_day_cross_user_cache() -> None:
    """Second query hits 7-day cross-user cache at 0 LLM tokens unless force_refresh."""
    storage = build_in_memory_storage()
    results = _sample_results("Acme AI")
    fake_llm = FakeLLM(scripted_responses=[_valid_draft_json(results), _valid_draft_json(results)])

    first = await run_company_research(
        CompanyResearchRequest(company="Acme AI, Inc."),
        llm=fake_llm,
        storage=storage,
        results_override=results,
    )
    assert first.from_cache is False
    assert len(fake_llm.calls) == 1

    # Second call with variant suffix hits cache without calling LLM
    second = await run_company_research(
        CompanyResearchRequest(company="acme ai"),
        llm=fake_llm,
        storage=storage,
        results_override=results,
    )
    assert second.from_cache is True
    assert second.status == CompanyBriefStatus.FOUND
    assert len(fake_llm.calls) == 1

    # force_refresh bypasses cache
    refreshed = await run_company_research(
        CompanyResearchRequest(company="acme ai", force_refresh=True),
        llm=fake_llm,
        storage=storage,
        results_override=results,
    )
    assert refreshed.from_cache is False
    assert len(fake_llm.calls) == 2


@pytest.mark.unit
def test_company_research_fastapi_endpoint() -> None:
    """POST /jobs/{job_id}/research returns a grounded CompanyBrief."""
    storage = build_in_memory_storage()
    # Use the default fixture URLs for "Knorr-Bremse"
    default_slug = "knorrbremse"
    draft = CompanyBriefDraft(
        summary="Knorr-Bremse develops intelligent mobility and embedded AI systems.",
        tech_stack=[
            SourcedClaim(
                claim="Uses Python, FastAPI, LangGraph, and cloud-native microservices.",
                source_url=f"https://engineering.{default_slug}.example.com/tech-stack",
            )
        ],
        recent_news=[
            SourcedClaim(
                claim="Expanded AI R&D automation initiatives in 2026.",
                source_url=f"https://news.{default_slug}.example.com/2026-ai-expansion",
            )
        ],
        culture_notes=[
            SourcedClaim(
                claim="Engineering-led culture focused on safety-critical reliability.",
                source_url=f"https://careers.{default_slug}.example.com/engineering-culture",
            )
        ],
    ).model_dump_json()

    fake_llm = FakeLLM(scripted_responses=[draft])
    app = create_app(storage=storage, llm=fake_llm)
    client = TestClient(app)

    resp = client.post(
        "/jobs/job-kb-1/research",
        json={"company": "Knorr-Bremse", "role_context": "Agentic AI Engineer"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["company"] == "Knorr-Bremse"
    assert data["status"] == "found"
    assert data["verifier_report"]["passed"] is True
    assert len(data["source_urls"]) == 3


@pytest.mark.unit
async def test_company_research_cli_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    """`research` CLI subcommand runs S6 Company Research Agent in mock mode."""
    code = await async_main(
        [
            "research",
            "Knorr-Bremse",
            "--role-context",
            "Agentic AI Platform Engineer",
            "--mock",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "=== S6 Company Research Agent (Company: Knorr-Bremse) ===" in out
    assert "[Status]           found" in out
    assert "[Verifier Passed]  True" in out
    assert "[Company Profile & Compensation]" in out
    assert "Company Size:" in out
    assert "Annual Turnover:" in out
    assert "Fresher Package (Agentic AI Platform Engineer):" in out
    assert "[Tech Stack]" in out
    assert "[Recent News]" in out
    assert "[Culture Notes]" in out
    assert "https://" in out


@pytest.mark.unit
async def test_company_research_cache_separates_distinct_roles() -> None:
    """Different role_context values at the same company maintain separate cache entries."""
    storage = build_in_memory_storage()
    results = _sample_results("Acme AI")
    fake_llm = FakeLLM(scripted_responses=[_valid_draft_json(results), _valid_draft_json(results)])

    ai_brief = await run_company_research(
        CompanyResearchRequest(company="Acme AI", role_context="AI Engineer"),
        llm=fake_llm,
        storage=storage,
        results_override=results,
    )
    assert ai_brief.from_cache is False

    # Different role misses cache so role-specific fresher package can be researched
    fe_brief = await run_company_research(
        CompanyResearchRequest(company="Acme AI", role_context="Frontend Engineer"),
        llm=fake_llm,
        storage=storage,
        results_override=results,
    )
    assert fe_brief.from_cache is False
    assert len(fake_llm.calls) == 2

    # Repeating AI Engineer hits cache at 0 additional LLM calls
    ai_cached = await run_company_research(
        CompanyResearchRequest(company="Acme AI, Inc.", role_context="ai engineer"),
        llm=fake_llm,
        storage=storage,
        results_override=results,
    )
    assert ai_cached.from_cache is True
    assert len(fake_llm.calls) == 2


@pytest.mark.unit
def test_verifier_rejects_ungrounded_turnover_or_fresher_package_url() -> None:
    """Verifier catches fabricated URLs inside company_size, turnover, or fresher package."""
    results = _sample_results("Acme AI")
    bad_comp_draft = CompanyBriefDraft(
        summary="Acme AI brief.",
        company_size=SourcedClaim(claim="1,200 employees", source_url=results[3].url),
        turnover=SourcedClaim(claim="$999B", source_url="https://fake.invalid/turnover"),
        average_fresher_package=SourcedClaim(
            claim="INR 50 LPA",
            source_url="https://fake.invalid/package",
        ),
        tech_stack=[],
        recent_news=[],
        culture_notes=[],
    )
    report = verify_company_brief(bad_comp_draft, results)
    assert report.passed is False
    assert report.all_urls_grounded is False
    assert len(report.violations) == 2


@pytest.mark.unit
async def test_web_search_with_custom_provider_dedupes_and_shields() -> None:
    """Custom provider results are shielded, deduplicated by URL, and invalid URLs dropped."""

    class _FakeProvider:
        async def search(self, query: str, top_k: int = 5) -> list[dict[str, str]]:
            _ = (query, top_k)
            return [
                {
                    "title": "Acme Engineering",
                    "link": "https://acme.example.com/eng",
                    "snippet": "Runs Python. Contact dev@acme.example.com.",
                },
                {
                    "title": "Duplicate URL",
                    "link": "https://acme.example.com/eng",
                    "snippet": "Should be deduplicated.",
                },
                {
                    "title": "Invalid URL",
                    "link": "ftp://invalid.example.com/file",
                    "snippet": "Should be ignored.",
                },
            ]

    results = await web_search("Acme", search_provider=_FakeProvider(), top_k=6)
    assert len(results) == 1
    assert results[0].url == "https://acme.example.com/eng"
    assert "dev@acme.example.com" not in results[0].snippet
    assert "[REDACTED_EMAIL]" in results[0].snippet


@pytest.mark.unit
def test_verifier_rejects_empty_claims_and_pii_in_draft() -> None:
    """Verifier flags drafts with zero claims or leaked PII in summary/claims."""
    results = _sample_results("Acme AI")

    empty_draft = CompanyBriefDraft(
        summary="No claims here.",
        tech_stack=[],
        recent_news=[],
        culture_notes=[],
    )
    empty_report = verify_company_brief(empty_draft, results)
    assert empty_report.passed is False
    assert empty_report.all_claims_cited is False

    pii_draft = CompanyBriefDraft(
        summary="Contact ceo@acme.example.com directly.",
        tech_stack=[
            SourcedClaim(
                claim="Uses token gsk_11223344556677889900aabbccddeeff in CI.",
                source_url=results[0].url,
            )
        ],
        recent_news=[],
        culture_notes=[],
    )
    pii_report = verify_company_brief(pii_draft, results)
    assert pii_report.passed is False
    assert pii_report.pii_free is False
    assert len(pii_report.violations) == 2
