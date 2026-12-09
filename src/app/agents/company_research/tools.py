"""Read-only R1 `web_search` tool for S6 Company Research Agent."""

from __future__ import annotations

import re
from typing import Protocol

from app.agents.company_research.schemas import WebSearchResult
from app.guardrails.pii_shield import shield
from app.guardrails.risk import Risk, tool


class WebSearchProvider(Protocol):
    """Protocol for pluggable public web search backends (DuckDuckGo, Serper, Brave)."""

    async def search(self, query: str, top_k: int = 5) -> list[dict[str, str]]: ...


def generate_research_queries(company: str, role_context: str = "") -> list[str]:
    """Generate focused read-only queries (tech, news, culture, size/turnover, fresher package)."""
    clean_company = re.sub(r'["\',]', "", company).strip()
    clean_role = re.sub(r'["\',]', "", role_context).strip()
    role_hint = f" {clean_role}" if clean_role else ""
    role_label = clean_role or "Software Engineer"
    return [
        f'"{clean_company}" engineering blog tech stack architecture{role_hint}',
        f'"{clean_company}" recent news product launch 2025 2026',
        f'"{clean_company}" engineering culture values careers',
        f'"{clean_company}" company size employee count annual revenue turnover',
        f'"{clean_company}" "{role_label}" average fresher salary package entry level compensation',
    ]


def build_default_research_fixtures(
    company: str,
    role_context: str = "",
) -> list[WebSearchResult]:
    """Deterministic public-style fixtures for offline runs and local CLI testing."""
    slug = re.sub(r"[^a-zA-Z0-9]", "", company).lower() or "company"
    role_label = role_context.strip() or "Software Engineer"
    role_slug = re.sub(r"[^a-z0-9]+", "-", role_label.lower()).strip("-") or "engineer"
    role_note = f" supporting {role_label} teams"
    return [
        WebSearchResult(
            title=f"{company} Engineering — Production Architecture & Tech Stack",
            url=f"https://engineering.{slug}.example.com/tech-stack",
            snippet=(
                f"{company} engineering teams build services with Python, FastAPI, LangGraph, "
                f"Docker, and cloud-native microservices{role_note}."
            ),
            category="tech_stack",
        ),
        WebSearchResult(
            title=f"{company} Newsroom — 2026 AI & Platform Expansion",
            url=f"https://news.{slug}.example.com/2026-ai-expansion",
            snippet=(
                f"In 2026, {company} announced expanded investment in applied AI automation, "
                "developer productivity platforms, and cloud reliability."
            ),
            category="recent_news",
        ),
        WebSearchResult(
            title=f"Careers at {company} — Engineering Culture & Practices",
            url=f"https://careers.{slug}.example.com/engineering-culture",
            snippet=(
                f"{company} emphasizes engineering rigor, safety-critical testing, collaborative "
                "design reviews, and continuous learning."
            ),
            category="culture",
        ),
        WebSearchResult(
            title=f"{company} Company Overview — Headcount & Annual Turnover",
            url=f"https://investor.{slug}.example.com/annual-report-2025",
            snippet=(
                "Company size: ~10,000+ employees worldwide across engineering and R&D hubs. "
                "Annual turnover: ~$2.4B USD reported in the FY2025 annual filing."
            ),
            category="company_profile",
        ),
        WebSearchResult(
            title=f"{company} {role_label} Fresher Compensation Benchmarks",
            url=f"https://compensation.{slug}.example.com/fresher-{role_slug}",
            snippet=(
                f"Reported average fresher package for {role_label} at {company}: "
                "INR 8-12 LPA (India) / $95,000-$115,000 USD (US) total base compensation."
            ),
            category="compensation",
        ),
    ]


@tool("web_search", risk=Risk.R1_READ_EXTERNAL)
async def web_search(
    company: str,
    *,
    role_context: str = "",
    search_provider: WebSearchProvider | None = None,
    results_override: list[WebSearchResult] | None = None,
    top_k: int = 8,
) -> list[WebSearchResult]:
    """Search public web sources for company profile, compensation, stack, news, and culture."""
    if results_override is not None:
        return [
            WebSearchResult(
                title=shield(r.title),
                url=r.url.strip(),
                snippet=shield(r.snippet),
                category=r.category,
            )
            for r in results_override[:top_k]
        ]

    if search_provider is not None:
        queries = generate_research_queries(company, role_context=role_context)
        categories = [
            "tech_stack",
            "recent_news",
            "culture",
            "company_profile",
            "compensation",
        ]
        per_query_k = max(1, top_k // len(queries))
        collected: list[WebSearchResult] = []
        seen_urls: set[str] = set()
        for query, category in zip(queries, categories, strict=False):
            raw_items = await search_provider.search(query, top_k=per_query_k)
            for item in raw_items:
                url = item.get("link", item.get("url", "")).strip()
                if not url.startswith(("http://", "https://")) or url in seen_urls:
                    continue
                seen_urls.add(url)
                collected.append(
                    WebSearchResult(
                        title=shield(item.get("title", "").strip() or f"{company} Source"),
                        url=url,
                        snippet=shield(item.get("snippet", "").strip()),
                        category=category,
                    )
                )
        return collected[:top_k]

    # Deterministic offline fallback when no live search provider is wired
    return build_default_research_fixtures(company, role_context=role_context)[:top_k]
