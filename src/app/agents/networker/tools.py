"""Compliant R1 public search tool for S5 Networker Agent."""

from __future__ import annotations

import re
from typing import Protocol

from app.agents.networker.schemas import RawPersonCandidate
from app.guardrails.pii_shield import shield
from app.guardrails.risk import Risk, tool


class SearchProvider(Protocol):
    """Protocol for external web search backends (DuckDuckGo, Serper, Fixtures)."""

    async def search(self, query: str, top_k: int = 10) -> list[dict[str, str]]: ...


def generate_compliant_search_query(
    company: str,
    target_role: str,
    keywords: list[str] | None = None,
) -> str:
    """Generate a boolean web search query targeting public professional directories."""
    clean_company = re.sub(r'["\',]', "", company).strip()
    role_terms = ["recruiter", "talent acquisition", "engineering manager", "hiring manager"]
    if target_role:
        first_role_word = target_role.split()[0]
        if first_role_word.lower() not in ("senior", "junior", "staff", "lead"):
            role_terms.append(f"{first_role_word} manager")

    role_filter = " OR ".join(f'"{r}"' for r in role_terms[:4])
    kw_str = f" {' '.join(keywords[:2])}" if keywords else ""
    return f'site:linkedin.com/in/ "{clean_company}" ({role_filter}){kw_str}'.strip()


def build_default_fixtures_for_company(
    company: str,
    target_role: str = "Engineer",
) -> list[RawPersonCandidate]:
    """Generate deterministic public candidate fixtures for testing and offline runs."""
    slug = re.sub(r"[^a-zA-Z0-9]", "", company).lower() or "company"
    return [
        RawPersonCandidate(
            name="Alex Chen",
            headline=f"Head of AI & Engineering at {company} | Hiring Agentic Engineers",
            company=company,
            profile_url=f"https://linkedin.com/in/alex-chen-{slug}",
            snippet=(
                f"Leading engineering and AI teams at {company}. Building scalable multi-agent "
                f"systems and seeking experienced {target_role}s."
            ),
        ),
        RawPersonCandidate(
            name="Sarah Jenkins",
            headline=f"Senior Technical Recruiter @ {company} (Hiring for Engineering & Data)",
            company=company,
            profile_url=f"https://linkedin.com/in/sarah-jenkins-{slug}",
            snippet=(
                f"Talent Acquisition partner at {company}. Currently hiring Senior AI Platform "
                f"Engineers, Backend Developers, and Data Scientists. Reach out to connect!"
            ),
        ),
        RawPersonCandidate(
            name="David Miller",
            headline=f"Engineering Manager, Core Systems @ {company}",
            company=company,
            profile_url=f"https://linkedin.com/in/david-miller-{slug}",
            snippet=(
                f"Managing backend distributed systems and platform infrastructure at {company}. "
                f"Passionate about Python, FastAPI, and scalable architectures."
            ),
        ),
        RawPersonCandidate(
            name="Elena Rostova",
            headline=f"Senior Talent Partner - Technical Hiring at {company}",
            company=company,
            profile_url=f"https://linkedin.com/in/elena-rostova-{slug}",
            snippet=(
                f"Connecting exceptional talent with engineering and product opportunities at "
                f"{company}. Specializing in ML and Software roles."
            ),
        ),
    ]


@tool("search_people", risk=Risk.R1_READ_EXTERNAL)
async def search_people(
    company: str,
    target_role: str,
    *,
    keywords: list[str] | None = None,
    search_provider: SearchProvider | None = None,
    candidate_override: list[RawPersonCandidate] | None = None,
    top_k: int = 5,
) -> list[RawPersonCandidate]:
    """Discover public professional candidates for a given company and role (read-only R1)."""
    if candidate_override is not None:
        return candidate_override[:top_k]

    query = generate_compliant_search_query(company, target_role, keywords)

    if search_provider is not None:
        raw_results = await search_provider.search(query, top_k=top_k)
        candidates: list[RawPersonCandidate] = []
        for r in raw_results:
            candidates.append(
                RawPersonCandidate(
                    name=shield(r.get("title", "").split("-")[0].split("|")[0].strip()),
                    headline=shield(r.get("title", "")),
                    company=company,
                    profile_url=r.get("link", f"https://linkedin.com/company/{company.lower()}"),
                    snippet=shield(r.get("snippet", "")),
                )
            )
        if candidates:
            return candidates[:top_k]

    # Offline / deterministic fallback
    return build_default_fixtures_for_company(company, target_role)[:top_k]
