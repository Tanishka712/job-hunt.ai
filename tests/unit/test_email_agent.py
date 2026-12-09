"""Unit tests for S7 Email Customizer / Outreach Agent (drafting, verifier, memory, API, CLI)."""

import json

import pytest
from fastapi.testclient import TestClient

from app.adapters.fakes.llm import FakeLLM
from app.agents.email.graph import (
    compare_email_versions,
    create_initial_email,
    list_email_versions,
    refine_email,
    revert_email_version,
)
from app.agents.email.schemas import (
    EmailDraftContent,
    EmailHandoff,
    EmailRefinementIntent,
)
from app.agents.email.tools import retrieve_outreach_templates
from app.agents.email.verifier import verify_email_draft
from app.cli import async_main
from app.core.container import build_in_memory_storage
from app.main import create_app


def _sample_handoff(
    *,
    contact_id: str = "alexchen:acmeai",
    contact_name: str = "Alex Chen",
    contact_role: str = "hiring_manager",
    company: str = "Acme AI",
) -> EmailHandoff:
    return EmailHandoff(
        job_id="job-acme-1",
        job_title="Senior Agentic AI Engineer",
        company=company,
        contact_id=contact_id,
        contact_name=contact_name,
        contact_role_title="Head of AI & Engineering",
        contact_role=contact_role,
        resume_summary=(
            "Agentic AI Engineer who built stateful LangGraph workflows and a WhatsApp AI CRM "
            "serving 10+ active users with deterministic verification guardrails."
        ),
        resume_highlights=[
            "Built a WhatsApp AI CRM for construction teams (10+ active users) with LangGraph.",
            "Engineered Agentic AI automation pipelines with FastAPI and Python at Knorr-Bremse.",
        ],
        company_brief_summary=(
            f"{company} builds multi-agent enterprise automation on Python, FastAPI, and LangGraph."
        ),
        company_highlights=[
            "Runs Python, FastAPI, LangGraph, and Kubernetes on Azure Container Apps.",
            "Raised $45M Series B in 2026 to scale enterprise AI automation.",
        ],
        sender_name="Tanishka Nagawade",
    )


def _draft_json(subject: str, body: str) -> str:
    return EmailDraftContent(subject=subject, body=body).model_dump_json()


def _intent_json(
    intent: str = "edit",
    pinned: str | None = None,
    target_version: int | None = None,
    compare_from: int | None = None,
) -> str:
    return json.dumps(
        {
            "intent": intent,
            "pinned_instruction_to_add": pinned,
            "target_version": target_version,
            "compare_from_version": compare_from,
        }
    )


_GOOD_BODY_V1 = (
    "Hi Alex,\n\n"
    "Congrats on Acme AI's $45M Series B and your work scaling Python and LangGraph systems. "
    "I recently built a stateful LangGraph WhatsApp AI CRM serving 10+ active users and "
    "engineered agentic AI automation pipelines with FastAPI at Knorr-Bremse.\n\n"
    "I'd love to contribute to your Senior Agentic AI Engineer role. "
    "Would you be open to a quick 15-minute chat next week?\n\n"
    "Best,\nTanishka Nagawade"
)

_GOOD_BODY_V2 = (
    "Hi Alex,\n\n"
    "Excited by Acme AI's LangGraph platform and recent $45M Series B. "
    "I built a production LangGraph WhatsApp AI CRM for 10+ active users "
    "using FastAPI and Python.\n\n"
    "Are you open to a brief 10-minute call this week about the "
    "Senior Agentic AI Engineer role?\n\n"
    "Best,\nTanishka Nagawade"
)


@pytest.mark.unit
async def test_retrieve_outreach_templates_matches_contact_role() -> None:
    """retrieve_outreach_templates returns role-appropriate templates."""
    hm_templates = await retrieve_outreach_templates("hiring_manager", top_k=2)
    assert len(hm_templates) >= 1
    assert any("hiring_manager" in t.target_roles for t in hm_templates)

    rec_templates = await retrieve_outreach_templates("recruiter", top_k=2)
    assert len(rec_templates) >= 1
    assert any("recruiter" in t.target_roles for t in rec_templates)


@pytest.mark.unit
def test_verifier_fails_200_word_draft_and_draft_without_cta() -> None:
    """Verifier rejects a 200-word email and a draft lacking a clear CTA."""
    handoff = _sample_handoff()

    long_body = ("Hi Alex, I love building Python and LangGraph agents at scale. " * 25).strip()
    long_body += " Would you be open to a quick chat?"
    assert len(long_body.split()) >= 200
    long_report = verify_email_draft(
        EmailDraftContent(subject="Senior Agentic AI Engineer", body=long_body),
        handoff=handoff,
    )
    assert long_report.passed is False
    assert long_report.word_count_ok is False
    assert long_report.word_count >= 200

    no_cta_body = (
        "Hi Alex,\n\n"
        "I saw Acme AI's work with Python and LangGraph. "
        "I built a LangGraph WhatsApp AI CRM for 10+ active users with FastAPI.\n\n"
        "Regards,\nTanishka Nagawade"
    )
    no_cta_report = verify_email_draft(
        EmailDraftContent(subject="Senior Agentic AI Engineer", body=no_cta_body),
        handoff=handoff,
    )
    assert no_cta_report.passed is False
    assert no_cta_report.has_clear_cta is False


@pytest.mark.unit
def test_verifier_rejects_fabricated_claims_absent_from_handoff() -> None:
    """Verifier rejects numeric metrics absent from the resume summary and company brief."""
    handoff = _sample_handoff()
    fabricated_body = (
        "Hi Alex,\n\n"
        "I scaled a distributed platform to 500000+ users with 99.99% uptime and raised $99M. "
        "Would you be open to a quick chat?\n\n"
        "Best,\nTanishka Nagawade"
    )
    report = verify_email_draft(
        EmailDraftContent(subject="AI Engineer Application", body=fabricated_body),
        handoff=handoff,
    )
    assert report.passed is False
    assert report.grounded_in_handoff is False
    assert any("500000+" in v or "$99M" in v for v in report.violations)


@pytest.mark.unit
async def test_create_initial_email_happy_path_saves_v1() -> None:
    """create_initial_email drafts v1, verifies it, and persists inline version history."""
    storage = build_in_memory_storage()
    fake_llm = FakeLLM(
        scripted_responses=[_draft_json("Agentic AI Engineer — Acme AI", _GOOD_BODY_V1)]
    )

    draft = await create_initial_email(
        user_id="tanishka",
        handoff=_sample_handoff(),
        llm=fake_llm,
        storage=storage,
        pinned_instructions=["Keep tone warm and direct"],
    )

    assert draft.version == 1
    assert draft.escalated is False
    assert draft.verifier_report.passed is True
    assert draft.verifier_report.word_count < 150
    assert draft.verifier_report.has_clear_cta is True
    assert draft.contact_id == "alexchen:acmeai"

    versions = await list_email_versions(
        user_id="tanishka",
        job_id="job-acme-1",
        contact_id="alexchen:acmeai",
        storage=storage,
    )
    assert len(versions) == 1
    assert versions[0].body == _GOOD_BODY_V1


@pytest.mark.unit
async def test_email_regenerates_at_most_twice_then_escalates_without_saving() -> None:
    """Draft failing verifier regenerates up to 2x (3 calls) then escalates with version=0."""
    storage = build_in_memory_storage()
    bad_body = "Hi Alex, I am interested in Acme AI. Best, Tanishka."  # Missing CTA
    bad_json = _draft_json("Hello", bad_body)
    fake_llm = FakeLLM(scripted_responses=[bad_json, bad_json, bad_json])

    result = await create_initial_email(
        user_id="tanishka",
        handoff=_sample_handoff(),
        llm=fake_llm,
        storage=storage,
    )

    assert len(fake_llm.calls) == 3
    assert result.escalated is True
    assert result.version == 0
    assert result.verifier_report.passed is False
    assert result.verifier_report.has_clear_cta is False

    versions = await list_email_versions(
        user_id="tanishka",
        job_id="job-acme-1",
        contact_id="alexchen:acmeai",
        storage=storage,
    )
    assert versions == []


@pytest.mark.unit
async def test_email_refinement_pinned_instructions_revert_compare_and_isolation() -> None:
    """Refinement enforces pinned rules, supports revert/compare, and isolates contacts."""
    storage = build_in_memory_storage()
    handoff_a = _sample_handoff(contact_id="contact-a", contact_name="Alex Chen")
    handoff_b = _sample_handoff(contact_id="contact-b", contact_name="Sarah Jenkins")

    fake_llm = FakeLLM(
        scripted_responses=[
            # Initial v1 for contact-a
            _draft_json("Agentic AI Engineer — Acme AI", _GOOD_BODY_V1),
            # Initial v1 for contact-b
            _draft_json(
                "Recruiter Note — Acme AI",
                _GOOD_BODY_V1.replace("Hi Alex", "Hi Sarah"),
            ),
            # Turn 1 on contact-a: add durable pinned instruction + edit to v2
            _intent_json(intent="edit", pinned="Never mention Knorr-Bremse"),
            _draft_json("Agentic AI Engineer — Quick Intro", _GOOD_BODY_V2),
            # Turn 2: question (no new version)
            _intent_json(intent="question"),
            "Version 2 is 45 words and focuses on your LangGraph CRM.",
            # Turn 3: compare v1 and v2 (0 extra generation calls)
            _intent_json(intent="compare", target_version=2, compare_from=1),
            # Turn 4: revert to v1 (0 extra generation calls)
            _intent_json(intent="revert", target_version=1),
        ]
    )

    v1_a = await create_initial_email(
        user_id="tanishka", handoff=handoff_a, llm=fake_llm, storage=storage
    )
    v1_b = await create_initial_email(
        user_id="tanishka", handoff=handoff_b, llm=fake_llm, storage=storage
    )
    assert v1_a.version == 1
    assert v1_b.version == 1

    # Turn 1 edit on contact-a
    r1 = await refine_email(
        user_id="tanishka",
        job_id="job-acme-1",
        contact_id="contact-a",
        message="Make it shorter and never mention Knorr-Bremse",
        llm=fake_llm,
        storage=storage,
    )
    assert r1.intent == EmailRefinementIntent.EDIT
    assert r1.current_version == 2
    assert r1.draft is not None
    assert "Knorr-Bremse" not in r1.draft.body

    # Turn 2 question does not bump version
    r2 = await refine_email(
        user_id="tanishka",
        job_id="job-acme-1",
        contact_id="contact-a",
        message="How many words is this draft?",
        llm=fake_llm,
        storage=storage,
    )
    assert r2.intent == EmailRefinementIntent.QUESTION
    assert r2.current_version == 2

    # Turn 3 compare produces unified diff
    r3 = await refine_email(
        user_id="tanishka",
        job_id="job-acme-1",
        contact_id="contact-a",
        message="Compare v1 and v2",
        llm=fake_llm,
        storage=storage,
    )
    assert r3.intent == EmailRefinementIntent.COMPARE
    assert r3.diff_text is not None
    assert "--- v1" in r3.diff_text and "+++ v2" in r3.diff_text

    # Turn 4 revert restores v1 verbatim
    r4 = await refine_email(
        user_id="tanishka",
        job_id="job-acme-1",
        contact_id="contact-a",
        message="Revert to v1",
        llm=fake_llm,
        storage=storage,
    )
    assert r4.intent == EmailRefinementIntent.REVERT
    assert r4.current_version == 1
    assert r4.draft is not None
    assert r4.draft.body == v1_a.body

    # Direct compare helper works
    direct_diff = await compare_email_versions(
        user_id="tanishka",
        job_id="job-acme-1",
        contact_id="contact-a",
        from_version=1,
        to_version=2,
        storage=storage,
    )
    assert "Knorr-Bremse" in direct_diff

    # Direct revert helper works
    reverted = await revert_email_version(
        user_id="tanishka",
        job_id="job-acme-1",
        contact_id="contact-a",
        target_version=2,
        storage=storage,
    )
    assert reverted.current_version == 2

    # Contact-b session is completely untouched by edits on contact-a
    versions_b = await list_email_versions(
        user_id="tanishka",
        job_id="job-acme-1",
        contact_id="contact-b",
        storage=storage,
    )
    assert len(versions_b) == 1
    assert "Hi Sarah" in versions_b[0].body


@pytest.mark.unit
def test_email_fastapi_endpoints() -> None:
    """FastAPI `/jobs/{job_id}/email/{contact_id}/*` endpoints create, refine, list, and revert."""
    storage = build_in_memory_storage()
    fake_llm = FakeLLM(
        scripted_responses=[
            _draft_json("Agentic AI Engineer — Acme AI", _GOOD_BODY_V1),
            _intent_json(intent="edit"),
            _draft_json("Agentic AI Engineer — Shorter", _GOOD_BODY_V2),
        ]
    )
    app = create_app(storage=storage, llm=fake_llm)
    client = TestClient(app)

    handoff = _sample_handoff()
    create_resp = client.post(
        "/jobs/job-acme-1/email/alexchen:acmeai",
        json={"user_id": "tanishka", "handoff": handoff.model_dump(mode="json")},
    )
    assert create_resp.status_code == 200
    assert create_resp.json()["version"] == 1

    refine_resp = client.post(
        "/jobs/job-acme-1/email/alexchen:acmeai/refine",
        json={"user_id": "tanishka", "message": "Make it more concise"},
    )
    assert refine_resp.status_code == 200
    assert refine_resp.json()["current_version"] == 2

    versions_resp = client.get(
        "/jobs/job-acme-1/email/alexchen:acmeai/versions",
        params={"user_id": "tanishka"},
    )
    assert versions_resp.status_code == 200
    assert len(versions_resp.json()) == 2

    revert_resp = client.post(
        "/jobs/job-acme-1/email/alexchen:acmeai/revert",
        json={"user_id": "tanishka", "version": 1},
    )
    assert revert_resp.status_code == 200
    assert revert_resp.json()["current_version"] == 1


@pytest.mark.unit
async def test_email_cli_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    """`email` CLI subcommand drafts v1 and optionally refines to v2 in mock mode."""
    code = await async_main(
        [
            "email",
            "Alex Chen",
            "--company",
            "Knorr-Bremse",
            "--role",
            "Agentic AI Platform Engineer",
            "--user-id",
            "cli-tester",
            "--refine",
            "Make it warmer and more concise",
            "--mock",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "=== S7 Email Customizer Agent" in out
    assert "[Version]          v1" in out
    assert "[Verifier Passed]  True" in out
    assert "[Active Version]   v2" in out
