"""Pydantic domain schemas and API models for S5 Networker Agent."""

from enum import StrEnum

from pydantic import BaseModel, Field

from app.agents.job_finder.schemas import JobSpec


class ContactRole(StrEnum):
    """Categorized role of a discovered contact relative to the target job."""

    HIRING_MANAGER = "hiring_manager"
    RECRUITER = "recruiter"
    TEAM_LEAD = "team_lead"
    PEER = "peer"
    OTHER = "other"


class RawPersonCandidate(BaseModel):
    """Raw candidate profile snippet extracted from compliant public search."""

    name: str
    headline: str
    company: str
    profile_url: str
    snippet: str = ""


class RankedCandidateItem(BaseModel):
    """Single candidate evaluation produced by PEOPLE_RANKER LLM."""

    name: str
    role_title: str
    contact_role: ContactRole = ContactRole.OTHER
    relevance_score: float = Field(ge=0.0, le=100.0)
    relevance_reason: str
    profile_url: str = ""


class RankedCandidatesDraft(BaseModel):
    """Structured LLM output schema for PEOPLE_RANKER."""

    ranked_contacts: list[RankedCandidateItem] = Field(default_factory=list)


class Contact(BaseModel):
    """Verified, deduplicated contact entity ready for outreach drafting."""

    contact_id: str
    name: str
    role_title: str
    company: str
    contact_role: ContactRole
    profile_url: str
    relevance_score: float
    relevance_reason: str
    previously_contacted: bool = False


class ContactList(BaseModel):
    """Typed handoff artifact produced by S5 Networker Agent."""

    job_id: str
    company: str
    target_role: str
    contacts: list[Contact] = Field(default_factory=list)
    search_query_used: str = ""
    total_found: int = 0
    uncontacted_count: int = 0


class NetworkerRequest(BaseModel):
    """API request payload for `POST /jobs/{job_id}/networker`."""

    user_id: str = "default-user"
    job_spec: JobSpec
    top_n: int = 5
    user_api_key: str | None = None
