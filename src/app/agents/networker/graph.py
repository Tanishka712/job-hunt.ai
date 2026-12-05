"""S5 Networker Agent graph and execution pipeline."""

from __future__ import annotations

import re

from app.agents.networker.prompts import NETWORKER_RANKING_V1, format_candidates_for_prompt
from app.agents.networker.schemas import (
    Contact,
    ContactList,
    NetworkerRequest,
    RankedCandidatesDraft,
    RawPersonCandidate,
)
from app.agents.networker.tools import (
    SearchProvider,
    generate_compliant_search_query,
    search_people,
)
from app.core.container import StorageContainer
from app.ports.llm import AgentRole, LLMClient


def normalize_contact_key(name: str, company: str) -> str:
    """Produce deterministic contact key for OutreachLogRepo deduplication."""
    clean_name = re.sub(r"[^a-zA-Z0-9]", "", name).lower()
    clean_company = re.sub(r"[^a-zA-Z0-9]", "", company).lower()
    return f"{clean_name}:{clean_company}"


async def run_networker(
    request: NetworkerRequest,
    *,
    llm: LLMClient,
    storage: StorageContainer,
    candidate_override: list[RawPersonCandidate] | None = None,
    search_provider: SearchProvider | None = None,
    job_id: str = "job-default",
) -> ContactList:
    """Run S5 Networker Agent to discover, rank, and deduplicate professional contacts."""
    spec = request.job_spec
    query = generate_compliant_search_query(
        company=spec.company,
        target_role=spec.title,
        keywords=spec.required_skills,
    )

    # 1. Discover raw candidate snippets (R1)
    raw_candidates = await search_people(
        company=spec.company,
        target_role=spec.title,
        keywords=spec.required_skills,
        candidate_override=candidate_override,
        search_provider=search_provider,
        top_k=max(request.top_n * 2, 4),
    )

    if not raw_candidates:
        return ContactList(
            job_id=job_id,
            company=spec.company,
            target_role=spec.title,
            contacts=[],
            search_query_used=query,
            total_found=0,
            uncontacted_count=0,
        )

    # 2. Evaluate and rank candidates via PEOPLE_RANKER LLM
    prompt = NETWORKER_RANKING_V1.format(
        job_title=spec.title,
        company=spec.company,
        seniority=spec.seniority.value,
        required_skills=", ".join(spec.required_skills),
        candidate_snippets=format_candidates_for_prompt(raw_candidates),
    )

    draft = await llm.complete_structured(
        prompt,
        RankedCandidatesDraft,
        role=AgentRole.PEOPLE_RANKER,
        retries=2,
        user_api_key=request.user_api_key,
    )

    # Candidate URL and headline lookup
    url_map = {c.name.lower().strip(): c.profile_url for c in raw_candidates}

    # 3. Deduplicate against OutreachLogRepo
    contacts: list[Contact] = []
    for item in draft.ranked_contacts:
        key = normalize_contact_key(item.name, spec.company)
        already_contacted = await storage.outreach_log_repo.was_contacted(
            user_id=request.user_id,
            contact_key=key,
        )
        profile_url = item.profile_url or url_map.get(
            item.name.lower().strip(), f"https://linkedin.com/in/{key}"
        )
        contacts.append(
            Contact(
                contact_id=key,
                name=item.name,
                role_title=item.role_title,
                company=spec.company,
                contact_role=item.contact_role,
                profile_url=profile_url,
                relevance_score=item.relevance_score,
                relevance_reason=item.relevance_reason,
                previously_contacted=already_contacted,
            )
        )

    # Sort contacts: uncontacted first, then highest relevance score
    contacts.sort(
        key=lambda c: (
            not c.previously_contacted,
            c.relevance_score,
        ),
        reverse=True,
    )

    selected_contacts = contacts[: request.top_n]
    uncontacted_count = sum(1 for c in selected_contacts if not c.previously_contacted)

    return ContactList(
        job_id=job_id,
        company=spec.company,
        target_role=spec.title,
        contacts=selected_contacts,
        search_query_used=query,
        total_found=len(contacts),
        uncontacted_count=uncontacted_count,
    )
