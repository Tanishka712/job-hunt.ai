"""Typed schemas for S6 Company Research Agent (`CompanyBrief` handoff)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field, field_validator


class CompanyBriefStatus(StrEnum):
    """Research outcome status for a CompanyBrief."""

    FOUND = "found"
    NO_DATA = "no_data"


class WebSearchResult(BaseModel):
    """Single read-only public web search snippet returned by `web_search` (R1)."""

    title: str
    url: str
    snippet: str
    category: str = "general"


class SourcedClaim(BaseModel):
    """Single factual claim grounded to a retrieved public source URL."""

    claim: str = Field(min_length=1)
    source_url: str = Field(min_length=8)

    @field_validator("source_url")
    @classmethod
    def _validate_http_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("source_url must start with http:// or https://")
        return cleaned


class CompanyBriefDraft(BaseModel):
    """Structured LLM synthesis output produced by `SEARCH_SYNTHESIZER`."""

    summary: str = Field(min_length=1)
    company_size: SourcedClaim | None = None
    turnover: SourcedClaim | None = None
    average_fresher_package: SourcedClaim | None = None
    tech_stack: list[SourcedClaim] = Field(default_factory=list)
    recent_news: list[SourcedClaim] = Field(default_factory=list)
    culture_notes: list[SourcedClaim] = Field(default_factory=list)


class BriefVerifierReport(BaseModel):
    """Deterministic grounding and safety verification report for a CompanyBrief."""

    passed: bool
    all_claims_cited: bool
    all_urls_grounded: bool
    pii_free: bool
    violations: list[str] = Field(default_factory=list)


class CompanyBrief(BaseModel):
    """Typed handoff produced by S6 Company Research Agent and consumed by S7 & S8."""

    company: str
    normalized_company: str
    role_context: str = ""
    status: CompanyBriefStatus
    summary: str
    company_size: SourcedClaim | None = None
    turnover: SourcedClaim | None = None
    average_fresher_package: SourcedClaim | None = None
    tech_stack: list[SourcedClaim] = Field(default_factory=list)
    recent_news: list[SourcedClaim] = Field(default_factory=list)
    culture_notes: list[SourcedClaim] = Field(default_factory=list)
    source_urls: list[str] = Field(default_factory=list)
    search_queries_used: list[str] = Field(default_factory=list)
    from_cache: bool = False
    verifier_report: BriefVerifierReport


class CompanyResearchRequest(BaseModel):
    """Input payload for running S6 Company Research Agent."""

    company: str = Field(min_length=1)
    role_context: str = ""
    force_refresh: bool = False
    user_api_key: str | None = None
