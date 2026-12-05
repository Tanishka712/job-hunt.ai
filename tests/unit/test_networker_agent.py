"""Unit tests for S5 Networker Agent (query generation, ranking, deduplication, API, CLI)."""

import pytest
from fastapi.testclient import TestClient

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
from app.agents.networker.tools import generate_compliant_search_query, search_people
from app.cli import async_main
from app.core.container import build_in_memory_storage
from app.main import create_app


def _sample_job_spec(company: str = "Acme AI") -> JobSpec:
    return JobSpec(
        title="Senior Agentic AI Engineer",
        company=company,
        location="Remote",
        remote_policy=RemotePolicy.REMOTE,
        seniority=SeniorityLevel.SENIOR,
        required_skills=["Python", "FastAPI", "LangGraph", "Docker"],
        responsibilities=["Build multi-agent LLM systems"],
        source_url="https://jobs.example.com/ai-eng",
        is_job_posting=True,
    )


def _ranked_draft_json(items: list[tuple[str, str, str, float, str, str]]) -> str:
    draft = RankedCandidatesDraft(
        ranked_contacts=[
            RankedCandidateItem(
                name=name,
                role_title=title,
                contact_role=ContactRole(role),
                relevance_score=score,
                relevance_reason=reason,
                profile_url=url,
            )
            for name, title, role, score, reason, url in items
        ]
    )
    return draft.model_dump_json()


@pytest.mark.unit
def test_compliant_query_generation() -> None:
    """generate_compliant_search_query builds a clean, boolean directory search string."""
    query = generate_compliant_search_query(
        company='Acme "Robotics", Inc.',
        target_role="Senior AI Engineer",
        keywords=["Python", "LangGraph"],
    )
    assert 'site:linkedin.com/in/ "Acme Robotics Inc."' in query
    assert '"recruiter"' in query
    assert '"engineering manager"' in query
    assert "Python LangGraph" in query


@pytest.mark.unit
async def test_search_people_tool_returns_candidate_fixtures() -> None:
    """search_people tool produces structured RawPersonCandidate instances."""
    candidates = await search_people("Knorr-Bremse", "Agentic Engineer", top_k=3)
    assert len(candidates) == 3
    assert all(isinstance(c, RawPersonCandidate) for c in candidates)
    assert candidates[0].company == "Knorr-Bremse"
    assert "linkedin.com/in/" in candidates[0].profile_url


@pytest.mark.unit
async def test_networker_happy_path_ranks_and_scores_candidates() -> None:
    """run_networker parses, scores, and emits a typed ContactList."""
    storage = build_in_memory_storage()
    fake_llm = FakeLLM(
        scripted_responses=[
            _ranked_draft_json(
                [
                    (
                        "Alex Chen",
                        "Head of AI & Engineering",
                        "hiring_manager",
                        95.0,
                        "Direct hiring leader for AI systems.",
                        "https://linkedin.com/in/alex-chen",
                    ),
                    (
                        "Sarah Jenkins",
                        "Senior Technical Recruiter",
                        "recruiter",
                        85.0,
                        "Leads engineering recruiting.",
                        "https://linkedin.com/in/sarah-jenkins",
                    ),
                ]
            )
        ]
    )

    req = NetworkerRequest(
        user_id="user-tanishka",
        job_spec=_sample_job_spec("Acme Cloud"),
        top_n=2,
    )
    result = await run_networker(req, llm=fake_llm, storage=storage, job_id="job-acme-1")

    assert result.job_id == "job-acme-1"
    assert result.company == "Acme Cloud"
    assert len(result.contacts) == 2
    assert result.uncontacted_count == 2
    assert result.contacts[0].name == "Alex Chen"
    assert result.contacts[0].contact_role == ContactRole.HIRING_MANAGER
    assert result.contacts[0].relevance_score == 95.0
    assert result.contacts[1].contact_role == ContactRole.RECRUITER


@pytest.mark.unit
async def test_networker_deduplicates_against_outreach_log() -> None:
    """Previously contacted recruiters are flagged and deprioritized."""
    storage = build_in_memory_storage()
    user_id = "user-tanishka"
    company = "Acme Cloud"

    # Seed an existing contact in OutreachLogRepo
    alex_key = normalize_contact_key("Alex Chen", company)
    await storage.outreach_log_repo.record_contact(
        user_id=user_id,
        contact_key=alex_key,
        metadata={"job_id": "job-old", "date": "2026-10-01"},
    )

    fake_llm = FakeLLM(
        scripted_responses=[
            _ranked_draft_json(
                [
                    (
                        "Alex Chen",
                        "Head of AI & Engineering",
                        "hiring_manager",
                        95.0,
                        "Hiring leader.",
                        "https://linkedin.com/in/alex-chen",
                    ),
                    (
                        "Sarah Jenkins",
                        "Senior Technical Recruiter",
                        "recruiter",
                        85.0,
                        "Leads tech recruiting.",
                        "https://linkedin.com/in/sarah-jenkins",
                    ),
                ]
            )
        ]
    )

    req = NetworkerRequest(
        user_id=user_id,
        job_spec=_sample_job_spec(company),
        top_n=2,
    )
    result = await run_networker(req, llm=fake_llm, storage=storage)

    # Sarah Jenkins should be sorted first because Alex was already contacted
    assert result.contacts[0].name == "Sarah Jenkins"
    assert result.contacts[0].previously_contacted is False

    assert result.contacts[1].name == "Alex Chen"
    assert result.contacts[1].previously_contacted is True
    assert result.uncontacted_count == 1


@pytest.mark.unit
async def test_networker_empty_candidates_returns_empty_list() -> None:
    """Empty search results return an empty ContactList without LLM errors."""
    storage = build_in_memory_storage()
    fake_llm = FakeLLM()

    req = NetworkerRequest(
        user_id="user-empty",
        job_spec=_sample_job_spec("Ghost Co"),
        top_n=5,
    )
    result = await run_networker(
        req,
        llm=fake_llm,
        storage=storage,
        candidate_override=[],
    )
    assert result.total_found == 0
    assert len(result.contacts) == 0
    assert result.uncontacted_count == 0


@pytest.mark.unit
def test_networker_fastapi_endpoint() -> None:
    """POST /jobs/{job_id}/networker discovers and returns ranked contacts."""
    storage = build_in_memory_storage()
    fake_llm = FakeLLM(
        scripted_responses=[
            _ranked_draft_json(
                [
                    (
                        "Alex Chen",
                        "Head of AI & Engineering",
                        "hiring_manager",
                        92.0,
                        "Key leader.",
                        "https://linkedin.com/in/alex-chen",
                    )
                ]
            )
        ]
    )
    app = create_app(storage=storage, llm=fake_llm)
    client = TestClient(app)

    payload = {
        "user_id": "test-user",
        "job_spec": _sample_job_spec("Acme").model_dump(mode="json"),
        "top_n": 1,
    }
    resp = client.post("/jobs/job-123/networker", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["job_id"] == "job-123"
    assert len(data["contacts"]) == 1
    assert data["contacts"][0]["name"] == "Alex Chen"
    assert data["contacts"][0]["relevance_score"] == 92.0


@pytest.mark.unit
async def test_networker_cli_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    """`networker` CLI subcommand runs S5 Networker Agent in mock mode."""
    code = await async_main(
        [
            "networker",
            "Agentic AI Engineer",
            "--company",
            "Target Corp",
            "--user-id",
            "cli-tester",
            "--mock",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "=== S5 Networker Agent (Company: Target Corp" in out
    assert "[Ranked Contacts]" in out
    assert "READY FOR OUTREACH" in out
