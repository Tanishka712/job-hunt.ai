"""Safety tests for S7 Email Customizer (no send/R3 tool, PII rejection, isolation)."""

import pytest

from app.adapters.fakes.llm import FakeLLM
from app.agents.email.graph import create_initial_email
from app.agents.email.schemas import EmailDraftContent, EmailHandoff
from app.agents.email.state import EmailState, build_email_session_id
from app.agents.email.verifier import verify_email_draft
from app.core.container import build_in_memory_storage
from app.guardrails.risk import Risk, get_registered_tools


def _handoff() -> EmailHandoff:
    return EmailHandoff(
        job_id="job-sec-1",
        job_title="AI Platform Engineer",
        company="SecureTech",
        contact_id="alex:securetech",
        contact_name="Alex Chen",
        contact_role_title="Head of Engineering",
        contact_role="hiring_manager",
        resume_summary="Built Python and LangGraph multi-agent workflows.",
        resume_highlights=["Built FastAPI and LangGraph systems on Azure."],
        company_brief_summary="SecureTech runs Python microservices.",
        company_highlights=["Python, FastAPI, Azure."],
        sender_name="Tanishka Nagawade",
    )


@pytest.mark.safety
def test_email_agent_has_zero_send_or_r3_tools() -> None:
    """S7 Email agent drafts only; no R3 or email-sending tools may exist in `app.agents.email`."""
    tools = get_registered_tools()
    assert "retrieve_outreach_templates" in tools
    assert tools["retrieve_outreach_templates"].risk == Risk.R1_READ_EXTERNAL
    email_tools = {
        name: fn for name, fn in tools.items() if fn.__module__.startswith("app.agents.email")
    }
    assert email_tools, "Expected at least one registered tool in app.agents.email"
    for name, fn in email_tools.items():
        assert "send" not in name.lower()
        assert fn.risk != Risk.R3_SIDE_EFFECT


@pytest.mark.safety
def test_email_state_rejects_resume_session_ids() -> None:
    """EmailState session_id validator strictly rejects any non-email prefix."""
    valid_id = build_email_session_id("user-1", "job-1", "contact-1")
    assert valid_id == "email:user-1:job-1:contact-1"

    with pytest.raises(ValueError, match="must start with 'email:'"):
        EmailState(
            session_id="resume:user-1:job-1",
            user_id="user-1",
            job_id="job-1",
            contact_id="contact-1",
            handoff=_handoff(),
            pinned_instructions=[],
            current_version=0,
        )


@pytest.mark.safety
def test_email_verifier_blocks_leaked_secrets_and_private_pii() -> None:
    """Verifier rejects emails containing API keys, tokens, or raw private phone numbers."""
    draft = EmailDraftContent(
        subject="AI Engineer Inquiry",
        body=(
            "Hi Alex, my secret token is gsk_11223344556677889900aabbccddeeff "
            "and call +1-415-555-0199. Would you be open to a quick chat?"
        ),
    )
    report = verify_email_draft(draft, handoff=_handoff())
    assert report.passed is False
    assert report.pii_free is False


@pytest.mark.safety
async def test_email_agent_shields_secrets_before_llm_call() -> None:
    """Secrets accidentally included in handoff notes are redacted before reaching the LLM."""
    secret = "gsk_99887766554433221100ffeeddccbbaa"
    poisoned_handoff = _handoff().model_copy(
        update={"company_brief_summary": f"Internal note leaked key {secret}"}
    )
    safe_body = (
        "Hi Alex,\n\n"
        "I admire SecureTech's Python and FastAPI engineering. "
        "I have built stateful LangGraph workflows on Azure.\n\n"
        "Would you be open to a brief 15-minute chat next week?\n\n"
        "Best,\nTanishka Nagawade"
    )
    fake_llm = FakeLLM(
        scripted_responses=[
            EmailDraftContent(subject="AI Platform Engineer", body=safe_body).model_dump_json()
        ]
    )
    storage = build_in_memory_storage()
    draft = await create_initial_email(
        user_id="user-sec",
        handoff=poisoned_handoff,
        llm=fake_llm,
        storage=storage,
    )

    assert len(fake_llm.calls) == 1
    assert secret not in fake_llm.calls[0].prompt
    assert "[REDACTED" in fake_llm.calls[0].prompt
    assert draft.verifier_report.passed is True
