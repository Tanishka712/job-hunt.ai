"""Read-only template retrieval tool for S7 Email Customizer Agent (draft-only, zero R3 tools)."""

from __future__ import annotations

from app.agents.email.schemas import OutreachTemplate
from app.guardrails.risk import Risk, tool

_CURATED_TEMPLATES: tuple[OutreachTemplate, ...] = (
    OutreachTemplate(
        template_id="tpl-hiring-manager-v1",
        name="Hiring Manager — Technical Value & Specific Hook",
        target_roles=["hiring_manager", "team_lead"],
        structure_guidance=(
            "1) Concise personalized hook citing one verified company highlight; "
            "2) 1-2 sentences tying a verified technical achievement from the resume summary "
            "directly to the open role; "
            "3) Single low-friction 15-minute chat CTA."
        ),
        example_cta="Would you be open to a quick 15-minute chat next week?",
    ),
    OutreachTemplate(
        template_id="tpl-recruiter-v1",
        name="Technical Recruiter — Direct Role Fit & Fast Screening",
        target_roles=["recruiter"],
        structure_guidance=(
            "1) Clear mention of the exact target role and team; "
            "2) 2 concise verified highlights matching key required skills; "
            "3) Single clear CTA asking about the hiring timeline or a brief intro call."
        ),
        example_cta="Would you be open to a brief 10-minute intro call about the role?",
    ),
    OutreachTemplate(
        template_id="tpl-peer-v1",
        name="Peer / Engineer — Technical Curiosity & Referral Ask",
        target_roles=["peer", "team_member"],
        structure_guidance=(
            "1) Genuine technical reference to the team's architecture or recent launch; "
            "2) Brief mention of relevant hands-on experience from the resume summary; "
            "3) Polite single CTA asking for a quick perspective on the team."
        ),
        example_cta="Would you be open to sharing a quick 10-minute perspective on the team?",
    ),
)


@tool("retrieve_outreach_templates", risk=Risk.R1_READ_EXTERNAL)
async def retrieve_outreach_templates(
    contact_role: str,
    *,
    top_k: int = 2,
) -> list[OutreachTemplate]:
    """Retrieve outreach templates matching the recipient's contact role (read-only R1)."""
    normalized = contact_role.strip().lower()
    ranked = sorted(
        _CURATED_TEMPLATES,
        key=lambda t: (normalized in t.target_roles, t.template_id),
        reverse=True,
    )
    return ranked[: max(1, top_k)]
