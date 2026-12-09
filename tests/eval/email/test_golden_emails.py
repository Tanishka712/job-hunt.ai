"""Golden evaluation cases for S7 Email Customizer / Outreach Agent."""

import pytest

from app.adapters.fakes.llm import MockAgentLLM
from app.agents.email.graph import create_initial_email
from app.agents.email.schemas import EmailHandoff
from app.core.container import build_in_memory_storage


@pytest.mark.eval
@pytest.mark.parametrize(
    ("contact_name", "contact_role", "contact_role_title", "company", "job_title"),
    [
        (
            "Alex Chen",
            "hiring_manager",
            "Head of AI & Engineering",
            "Knorr-Bremse",
            "Agentic AI Platform Engineer",
        ),
        (
            "Sarah Jenkins",
            "recruiter",
            "Senior Technical Recruiter",
            "Acme AI",
            "Senior Python & LangGraph Engineer",
        ),
        (
            "David Miller",
            "team_lead",
            "Engineering Manager, Core Systems",
            "Stripe",
            "Backend Distributed Systems Engineer",
        ),
    ],
    ids=["hiring_manager_knorr", "recruiter_acme", "team_lead_stripe"],
)
async def test_golden_outreach_emails(
    contact_name: str,
    contact_role: str,
    contact_role_title: str,
    company: str,
    job_title: str,
) -> None:
    """Golden eval: every role produces a <150-word, CTA-bearing, grounded outreach draft."""
    storage = build_in_memory_storage()
    mock_llm = MockAgentLLM()

    handoff = EmailHandoff(
        job_id=f"job-{company.lower()}",
        job_title=job_title,
        company=company,
        contact_id=f"{contact_name.lower().replace(' ', '')}:{company.lower()}",
        contact_name=contact_name,
        contact_role_title=contact_role_title,
        contact_role=contact_role,
        resume_summary=(
            "Agentic AI Engineer with Python, FastAPI, LangGraph, and deterministic verification "
            "experience building production multi-agent systems."
        ),
        resume_highlights=[
            "Built a WhatsApp AI CRM serving 10+ active users using LangGraph and FastAPI.",
            "Engineered multi-agent LLM automation with deterministic verification guardrails.",
        ],
        company_brief_summary=(
            f"{company} builds cloud-native Python and AI systems with strong engineering rigor."
        ),
        company_highlights=[
            f"{company} uses Python, FastAPI, LangGraph, and Docker in production.",
        ],
        sender_name="Tanishka Nagawade",
    )

    draft = await create_initial_email(
        user_id="tanishka",
        handoff=handoff,
        llm=mock_llm,
        storage=storage,
    )

    assert draft.version == 1
    assert draft.escalated is False
    assert draft.verifier_report.passed is True
    assert draft.verifier_report.subject_present is True
    assert 0 < draft.verifier_report.word_count < 150
    assert draft.verifier_report.has_clear_cta is True
    assert draft.verifier_report.pii_free is True
    assert draft.verifier_report.grounded_in_handoff is True
    assert contact_name.split()[0] in draft.body
    assert company in draft.body or company in draft.subject
