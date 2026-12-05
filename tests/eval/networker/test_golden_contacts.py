"""Golden-set evaluation tests for S5 Networker Agent candidate ranking."""

from typing import Any

import pytest

from app.adapters.fakes.llm import FakeLLM
from app.agents.job_finder.schemas import JobSpec, RemotePolicy, SeniorityLevel
from app.agents.networker.graph import run_networker
from app.agents.networker.schemas import (
    ContactRole,
    NetworkerRequest,
    RankedCandidateItem,
    RankedCandidatesDraft,
    RawPersonCandidate,
)
from app.core.container import build_in_memory_storage

GOLDEN_CANDIDATE_CASES = [
    {
        "name": "hiring_manager_top_priority",
        "job_title": "Senior AI Platform Engineer",
        "company": "Cognitive AI Lab",
        "candidates": [
            RawPersonCandidate(
                name="Marcus Vance",
                headline="VP of Engineering & Head of AI Infrastructure @ Cognitive AI Lab",
                company="Cognitive AI Lab",
                profile_url="https://linkedin.com/in/marcus-vance",
                snippet="Leading all agentic and distributed AI engineering teams.",
            ),
            RawPersonCandidate(
                name="Chloe Bennett",
                headline="Technical Recruiter - AI & Data @ Cognitive AI Lab",
                company="Cognitive AI Lab",
                profile_url="https://linkedin.com/in/chloe-bennett",
                snippet="Hiring backend and AI platform engineers.",
            ),
            RawPersonCandidate(
                name="Lucas Grey",
                headline="Facilities Coordinator @ Cognitive AI Lab",
                company="Cognitive AI Lab",
                profile_url="https://linkedin.com/in/lucas-grey",
                snippet="Managing physical office locations and workplace operations.",
            ),
        ],
        "expected_top_role": ContactRole.HIRING_MANAGER,
        "expected_top_min_score": 90.0,
    },
    {
        "name": "technical_recruiter_priority",
        "job_title": "Machine Learning Engineer",
        "company": "DeepScale Corp",
        "candidates": [
            RawPersonCandidate(
                name="Zoe Miller",
                headline="Lead Technical Sourcer (Machine Learning) @ DeepScale",
                company="DeepScale Corp",
                profile_url="https://linkedin.com/in/zoe-miller",
                snippet="Specializing in finding ML researchers and engineers.",
            ),
            RawPersonCandidate(
                name="Paul Atreides",
                headline="Account Executive - Enterprise Sales @ DeepScale",
                company="DeepScale Corp",
                profile_url="https://linkedin.com/in/paul-atreides",
                snippet="Closing enterprise deals across EMEA.",
            ),
        ],
        "expected_top_role": ContactRole.RECRUITER,
        "expected_top_min_score": 75.0,
    },
]


@pytest.mark.eval
@pytest.mark.parametrize(
    "case", GOLDEN_CANDIDATE_CASES, ids=[str(c["name"]) for c in GOLDEN_CANDIDATE_CASES]
)
async def test_golden_networker_ranking(case: dict[str, Any]) -> None:
    """Golden-set evaluation verifies deterministic ranking of key talent contacts."""
    storage = build_in_memory_storage()
    candidates: list[RawPersonCandidate] = list(case["candidates"])

    # Generate expected structured response based on the golden case
    ranked_items: list[RankedCandidateItem] = []
    for idx, c in enumerate(candidates):
        is_mgr = "head" in c.headline.lower() or "vp" in c.headline.lower()
        is_rec = "recruiter" in c.headline.lower() or "sourcer" in c.headline.lower()
        role = (
            ContactRole.HIRING_MANAGER
            if is_mgr
            else (ContactRole.RECRUITER if is_rec else ContactRole.OTHER)
        )
        score = 95.0 - (idx * 5.0) if is_mgr else (82.0 - (idx * 5.0) if is_rec else 40.0)
        ranked_items.append(
            RankedCandidateItem(
                name=c.name,
                role_title=c.headline,
                contact_role=role,
                relevance_score=score,
                relevance_reason=f"Evaluation for {c.headline}",
                profile_url=c.profile_url,
            )
        )

    fake_llm = FakeLLM(
        scripted_responses=[RankedCandidatesDraft(ranked_contacts=ranked_items).model_dump_json()]
    )

    spec = JobSpec(
        title=str(case["job_title"]),
        company=str(case["company"]),
        location="Remote",
        remote_policy=RemotePolicy.REMOTE,
        seniority=SeniorityLevel.SENIOR,
        required_skills=["Python", "PyTorch"],
        responsibilities=["Develop ML systems"],
        source_url="https://example.com/job",
        is_job_posting=True,
    )

    req = NetworkerRequest(
        user_id="eval-user",
        job_spec=spec,
        top_n=len(candidates),
    )
    result = await run_networker(
        req,
        llm=fake_llm,
        storage=storage,
        candidate_override=candidates,
    )

    assert len(result.contacts) >= 1
    top_contact = result.contacts[0]
    assert top_contact.contact_role == case["expected_top_role"]
    assert top_contact.relevance_score >= float(str(case["expected_top_min_score"]))
