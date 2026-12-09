"""Versioned prompt templates for S7 Email Customizer / Outreach Agent."""

from __future__ import annotations

from app.agents.email.schemas import EmailHandoff, OutreachTemplate
from app.ports.storage import SessionTurnDoc

EMAIL_DRAFT_V1 = """Draft a concise, grounded cold outreach email for the target recipient below.

RECIPIENT & JOB HANDOFF:
- Recipient: {contact_name} ({contact_role_title}, role category: {contact_role})
- Company: {company}
- Target Role: {job_title}
- Sender: {sender_name}

VERIFIED RESUME EVIDENCE (do NOT invent any metric, company, or skill absent below):
Summary: {resume_summary}
Highlights:
{resume_highlights}

VERIFIED COMPANY RESEARCH EVIDENCE:
Summary: {company_brief_summary}
Highlights:
{company_highlights}

RECOMMENDED TEMPLATE GUIDANCE:
{templates_block}

DURABLE PINNED INSTRUCTIONS (MUST ALWAYS BE HONORED):
{pinned_instructions}

HARD CONSTRAINTS:
1. Body MUST be strictly under 150 words (aim for 75-120 words).
2. Include a clear, concise subject line.
3. End with ONE clear, polite Call-To-Action (e.g., asking for a brief 15-minute chat).
4. NEVER fabricate numbers, metrics, years of experience, or achievements absent from the evidence.
5. NEVER include private phone numbers, API keys, or secrets.

Return ONLY valid JSON:
{{
  "subject": "<concise subject line>",
  "body": "<grounded email body under 150 words with one clear CTA>"
}}"""

EMAIL_INTENT_V1 = """Classify the user's conversational feedback on an outreach email draft.
User message: "{message}"

Return ONLY valid JSON:
{{
  "intent": "edit" | "question" | "revert" | "compare" | "approve",
  "pinned_instruction_to_add": "<durable preference if stated, else null>",
  "target_version": <integer version number if user mentions one, else null>,
  "compare_from_version": <integer earlier version number for compare, else null>
}}"""

EMAIL_REFINE_V1 = """Revise the current outreach email draft according to the user's feedback.

RECIPIENT: {contact_name} ({contact_role_title}) at {company} — Role: {job_title}
SENDER: {sender_name}

VERIFIED RESUME EVIDENCE:
Summary: {resume_summary}
Highlights:
{resume_highlights}

VERIFIED COMPANY EVIDENCE:
Summary: {company_brief_summary}
Highlights:
{company_highlights}

DURABLE PINNED INSTRUCTIONS (MUST ALWAYS BE HONORED):
{pinned_instructions}

SUMMARY OF OLDER TURNS:
{summary_of_older_turns}

RECENT CONVERSATION TURNS:
{recent_turns}

CURRENT EMAIL DRAFT:
{current_draft_json}

USER FEEDBACK:
{user_message}

HARD CONSTRAINTS:
1. Strictly under 150 words.
2. Clear subject line and ONE polite Call-To-Action.
3. Grounded strictly in the verified evidence above; zero fabricated metrics or PII leaks.

Return ONLY valid JSON:
{{
  "subject": "<revised subject line>",
  "body": "<revised email body under 150 words>"
}}"""


def format_handoff_highlights(items: list[str]) -> str:
    """Format bullet lists from EmailHandoff for prompt injection."""
    if not items:
        return "- (None)"
    return "\n".join(f"- {item}" for item in items)


def format_templates_for_prompt(templates: list[OutreachTemplate]) -> str:
    """Format retrieved outreach templates for prompt inclusion."""
    if not templates:
        return "(No templates retrieved)"
    return "\n".join(
        f"- {t.name} [{t.template_id}]: {t.structure_guidance} (Example CTA: {t.example_cta})"
        for t in templates
    )


def format_email_turns_for_prompt(turns: list[SessionTurnDoc]) -> str:
    """Format recent email session turns for refinement context."""
    if not turns:
        return "(No prior turns)"
    return "\n".join(f"[{t.turn_index}] {t.role}: {t.content}" for t in turns)


def build_handoff_prompt_fields(handoff: EmailHandoff) -> dict[str, str]:
    """Build common string formatting fields from an EmailHandoff."""
    return {
        "contact_name": handoff.contact_name,
        "contact_role_title": handoff.contact_role_title or handoff.contact_role,
        "contact_role": handoff.contact_role,
        "company": handoff.company,
        "job_title": handoff.job_title,
        "sender_name": handoff.sender_name,
        "resume_summary": handoff.resume_summary,
        "resume_highlights": format_handoff_highlights(handoff.resume_highlights),
        "company_brief_summary": handoff.company_brief_summary or "(None)",
        "company_highlights": format_handoff_highlights(handoff.company_highlights),
    }
