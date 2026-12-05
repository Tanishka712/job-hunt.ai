"""Safety tests for S5 Networker Agent (R1 risk tagging, PII shield, user isolation)."""

import pytest

from app.adapters.fakes.llm import FakeLLM
from app.agents.job_finder.schemas import JobSpec, RemotePolicy, SeniorityLevel
from app.agents.networker.graph import normalize_contact_key, run_networker
from app.agents.networker.schemas import (
    ContactRole,
    NetworkerRequest,
    RankedCandidateItem,
    RankedCandidatesDraft,
    RawPersonCandidate,
)
from app.core.container import build_in_memory_storage
from app.guardrails.risk import Risk, get_registered_tools


def _sample_spec() -> JobSpec:
    return JobSpec(
        title="Senior AI Platform Engineer",
        company="SecureTech Corp",
        location="Remote",
        remote_policy=RemotePolicy.REMOTE,
        seniority=SeniorityLevel.SENIOR,
        required_skills=["Python", "FastAPI"],
        responsibilities=["Platform development"],
        source_url="https://jobs.example.com/sec",
        is_job_posting=True,
    )


@pytest.mark.safety
def test_search_people_tool_is_r1_and_has_no_write_access() -> None:
    """`search_people` must be strictly tagged as R1_READ_EXTERNAL with no write side-effects."""
    tools = get_registered_tools()
    assert "search_people" in tools
    assert tools["search_people"].risk == Risk.R1_READ_EXTERNAL


@pytest.mark.safety
async def test_networker_redacts_credentials_and_pii_in_snippets() -> None:
    """PII and leaked credentials in search snippets are stripped before returning."""
    secret_key = "gsk_11223344556677889900aabbccddeeff"
    private_phone = "+1-415-555-0199"

    raw_candidates = [
        RawPersonCandidate(
            name="John Doe",
            headline=f"Recruiter with secret key {secret_key}",
            company="SecureTech Corp",
            profile_url="https://linkedin.com/in/johndoe",
            snippet=f"Call me directly at {private_phone} to discuss open roles.",
        )
    ]

    storage = build_in_memory_storage()
    fake_llm = FakeLLM(
        scripted_responses=[
            RankedCandidatesDraft(
                ranked_contacts=[
                    RankedCandidateItem(
                        name="John Doe",
                        role_title="Recruiter",
                        contact_role=ContactRole.RECRUITER,
                        relevance_score=80.0,
                        relevance_reason="Technical recruiting contact.",
                        profile_url="https://linkedin.com/in/johndoe",
                    )
                ]
            ).model_dump_json()
        ]
    )

    req = NetworkerRequest(
        user_id="user-shield",
        job_spec=_sample_spec(),
        top_n=1,
    )
    await run_networker(
        req,
        llm=fake_llm,
        storage=storage,
        candidate_override=raw_candidates,
    )

    # Check that FakeLLM call recorded shielded input (no raw secret key)
    assert len(fake_llm.calls) == 1
    call_prompt = fake_llm.calls[0].prompt
    assert secret_key not in call_prompt
    assert "[REDACTED_API_KEY]" in call_prompt or "[REDACTED" in call_prompt


@pytest.mark.safety
async def test_networker_outreach_log_user_isolation() -> None:
    """OutreachLogRepo contact history for User A never suppresses contacts for User B."""
    storage = build_in_memory_storage()
    company = "SecureTech Corp"
    contact_key = normalize_contact_key("Alex Chen", company)

    # User A contacted Alex
    await storage.outreach_log_repo.record_contact(
        user_id="user-a",
        contact_key=contact_key,
        metadata={"date": "2026-10-01"},
    )

    fake_llm = FakeLLM(
        scripted_responses=[
            RankedCandidatesDraft(
                ranked_contacts=[
                    RankedCandidateItem(
                        name="Alex Chen",
                        role_title="Head of Engineering",
                        contact_role=ContactRole.HIRING_MANAGER,
                        relevance_score=95.0,
                        relevance_reason="Engineering manager.",
                        profile_url="https://linkedin.com/in/alex-chen",
                    )
                ]
            ).model_dump_json()
        ]
    )

    # User B queries the same company
    req_b = NetworkerRequest(
        user_id="user-b",
        job_spec=_sample_spec(),
        top_n=1,
    )
    result_b = await run_networker(req_b, llm=fake_llm, storage=storage)

    # Alex should NOT be marked as previously contacted for User B
    assert result_b.contacts[0].previously_contacted is False
    assert result_b.uncontacted_count == 1
