"""S7 Email Customizer graph: initial drafting, conversational refine, revert, and compare."""

from __future__ import annotations

import difflib
import json
import re

from app.agents.email.prompts import (
    EMAIL_DRAFT_V1,
    EMAIL_INTENT_V1,
    EMAIL_REFINE_V1,
    build_handoff_prompt_fields,
    format_email_turns_for_prompt,
    format_templates_for_prompt,
)
from app.agents.email.schemas import (
    EmailDraft,
    EmailDraftContent,
    EmailHandoff,
    EmailIntentClassification,
    EmailRefinementIntent,
    EmailRefineResult,
    EmailVerifierReport,
)
from app.agents.email.state import EmailState, build_email_session_id
from app.agents.email.tools import retrieve_outreach_templates
from app.agents.email.verifier import verify_email_draft
from app.core.container import StorageContainer
from app.ports.llm import AgentRole, LLMClient
from app.ports.storage import SessionTurnDoc, SessionVersionDoc

MAX_RECENT_TURNS = 6
MAX_VERIFIER_RETRIES = 2


def _extract_heuristic_pinned(message: str) -> str | None:
    """Fallback heuristic extractor for durable email preferences."""
    lower = message.lower()
    if any(
        phrase in lower
        for phrase in (
            "never mention",
            "do not mention",
            "don't mention",
            "avoid mentioning",
            "under ",
        )
    ):
        return message.strip()
    return None


async def _generate_and_verify_email(
    prompt: str,
    *,
    state: EmailState,
    llm: LLMClient,
    user_api_key: str | None = None,
) -> tuple[EmailDraftContent, EmailVerifierReport]:
    """Call COPYWRITER and verify with up to MAX_VERIFIER_RETRIES regenerations."""
    active_prompt = prompt
    last_draft: EmailDraftContent | None = None
    last_report: EmailVerifierReport | None = None

    for _ in range(MAX_VERIFIER_RETRIES + 1):
        draft = await llm.complete_structured(
            active_prompt,
            EmailDraftContent,
            role=AgentRole.COPYWRITER,
            retries=2,
            user_api_key=user_api_key,
        )
        report = verify_email_draft(
            draft,
            handoff=state.handoff,
            pinned_instructions=state.pinned_instructions,
        )
        last_draft = draft
        last_report = report
        if report.passed:
            return draft, report

        violation_text = "; ".join(report.violations)
        active_prompt = (
            f"{prompt}\n\n[VERIFIER REJECTED PREVIOUS EMAIL DRAFT]\n"
            f"Fix every violation immediately: {violation_text}\n"
            "Keep body strictly under 150 words, include ONE clear CTA, and do not invent metrics."
        )

    assert last_draft is not None and last_report is not None
    return last_draft, last_report


async def _save_verified_email_version(
    state: EmailState,
    *,
    expected_etag: str | None,
    draft_content: EmailDraftContent,
    report: EmailVerifierReport,
    template_id_used: str,
    created_by_turn: int,
    storage: StorageContainer,
) -> EmailDraft:
    """Persist an immutable inline email version and advance `current_version` with ETag check."""
    new_version = state.current_version + 1
    parent_ver = state.current_version if state.current_version > 0 else None

    artifact = EmailDraft(
        version=new_version,
        job_id=state.job_id,
        user_id=state.user_id,
        contact_id=state.contact_id,
        subject=draft_content.subject.strip(),
        body=draft_content.body.strip(),
        template_id_used=template_id_used,
        verifier_report=report,
        escalated=False,
    )

    await storage.agent_session_store.save_version(
        SessionVersionDoc(
            session_id=state.session_id,
            version=new_version,
            content_ref=json.dumps(artifact.model_dump(mode="json")),
            created_by_turn=created_by_turn,
            verifier_report=report.model_dump(mode="json"),
            parent_version=parent_ver,
        )
    )

    state.current_version = new_version
    await storage.agent_session_store.put_state(
        state.session_id,
        state.model_dump(mode="json"),
        expected_etag=expected_etag,
    )
    return artifact


async def _load_email_version(
    session_id: str,
    version: int,
    storage: StorageContainer,
) -> EmailDraft:
    versions = await storage.agent_session_store.list_versions(session_id)
    for vdoc in versions:
        if vdoc.version == version:
            return EmailDraft.model_validate_json(vdoc.content_ref)
    raise ValueError(f"Email version {version} not found in session '{session_id}'")


async def create_initial_email(
    *,
    user_id: str,
    handoff: EmailHandoff,
    llm: LLMClient,
    storage: StorageContainer,
    pinned_instructions: list[str] | None = None,
    user_api_key: str | None = None,
) -> EmailDraft:
    """Create version 1 of a personalized outreach email for `(user_id, job_id, contact_id)`."""
    session_id = build_email_session_id(user_id, handoff.job_id, handoff.contact_id)
    templates = await retrieve_outreach_templates(handoff.contact_role, top_k=2)
    primary_template_id = templates[0].template_id if templates else ""

    state = EmailState(
        session_id=session_id,
        user_id=user_id,
        job_id=handoff.job_id,
        contact_id=handoff.contact_id,
        handoff=handoff,
        pinned_instructions=list(pinned_instructions or []),
        current_version=0,
    )
    etag = await storage.agent_session_store.put_state(session_id, state.model_dump(mode="json"))

    prompt = EMAIL_DRAFT_V1.format(
        **build_handoff_prompt_fields(handoff),
        templates_block=format_templates_for_prompt(templates),
        pinned_instructions="\n".join(f"- {p}" for p in state.pinned_instructions) or "(None)",
    )

    draft_content, report = await _generate_and_verify_email(
        prompt,
        state=state,
        llm=llm,
        user_api_key=user_api_key,
    )

    if not report.passed:
        # Escalate to user with best draft + failing checks; NEVER save unverified version
        return EmailDraft(
            version=0,
            job_id=state.job_id,
            user_id=state.user_id,
            contact_id=state.contact_id,
            subject=draft_content.subject.strip(),
            body=draft_content.body.strip(),
            template_id_used=primary_template_id,
            verifier_report=report,
            escalated=True,
        )

    return await _save_verified_email_version(
        state,
        expected_etag=etag,
        draft_content=draft_content,
        report=report,
        template_id_used=primary_template_id,
        created_by_turn=0,
        storage=storage,
    )


async def list_email_versions(
    *,
    user_id: str,
    job_id: str,
    contact_id: str,
    storage: StorageContainer,
) -> list[EmailDraft]:
    """List all immutable `EmailDraft` versions saved for `(user_id, job_id, contact_id)`."""
    session_id = build_email_session_id(user_id, job_id, contact_id)
    docs = await storage.agent_session_store.list_versions(session_id)
    return [EmailDraft.model_validate_json(d.content_ref) for d in docs]


async def revert_email_version(
    *,
    user_id: str,
    job_id: str,
    contact_id: str,
    target_version: int,
    storage: StorageContainer,
) -> EmailRefineResult:
    """Revert active email draft to `target_version` with 0 LLM calls."""
    session_id = build_email_session_id(user_id, job_id, contact_id)
    state_dict, etag = await storage.agent_session_store.get_state_with_etag(session_id)
    if state_dict is None:
        raise ValueError(f"Email session '{session_id}' does not exist.")
    state = EmailState.model_validate(state_dict)
    draft = await _load_email_version(session_id, target_version, storage)

    state.current_version = target_version
    await storage.agent_session_store.put_state(
        session_id,
        state.model_dump(mode="json"),
        expected_etag=etag,
    )
    return EmailRefineResult(
        session_id=session_id,
        intent=EmailRefinementIntent.REVERT,
        reply=f"Reverted email draft to version {target_version}.",
        current_version=target_version,
        draft=draft,
        verifier_report=draft.verifier_report,
    )


async def compare_email_versions(
    *,
    user_id: str,
    job_id: str,
    contact_id: str,
    from_version: int,
    to_version: int,
    storage: StorageContainer,
) -> str:
    """Compute a unified diff between two saved email versions (0 LLM calls)."""
    session_id = build_email_session_id(user_id, job_id, contact_id)
    v_from = await _load_email_version(session_id, from_version, storage)
    v_to = await _load_email_version(session_id, to_version, storage)
    text_from = f"Subject: {v_from.subject}\n\n{v_from.body}"
    text_to = f"Subject: {v_to.subject}\n\n{v_to.body}"
    diff_lines = list(
        difflib.unified_diff(
            text_from.splitlines(),
            text_to.splitlines(),
            fromfile=f"v{from_version}",
            tofile=f"v{to_version}",
            lineterm="",
        )
    )
    return "\n".join(diff_lines) if diff_lines else "(No differences)"


async def refine_email(
    *,
    user_id: str,
    job_id: str,
    contact_id: str,
    message: str,
    llm: LLMClient,
    storage: StorageContainer,
    user_api_key: str | None = None,
) -> EmailRefineResult:
    """Execute one conversational refinement turn (edit, question, revert, compare, approve)."""
    session_id = build_email_session_id(user_id, job_id, contact_id)
    state_dict, etag = await storage.agent_session_store.get_state_with_etag(session_id)
    if state_dict is None:
        raise ValueError(f"Email session '{session_id}' does not exist.")
    state = EmailState.model_validate(state_dict)

    turns = await storage.agent_session_store.list_turns(session_id)
    next_turn_idx = len(turns) + 1

    # 1. Classify intent via LIGHTWEIGHT_PARSER
    classified = await llm.complete_structured(
        EMAIL_INTENT_V1.format(message=message),
        EmailIntentClassification,
        role=AgentRole.LIGHTWEIGHT_PARSER,
        retries=2,
        user_api_key=user_api_key,
    )

    pinned_candidate = classified.pinned_instruction_to_add or _extract_heuristic_pinned(message)
    if pinned_candidate and pinned_candidate not in state.pinned_instructions:
        state.pinned_instructions.append(pinned_candidate)

    # Rolling turn trimming after MAX_RECENT_TURNS (never dropping pinned_instructions)
    if len(turns) >= MAX_RECENT_TURNS:
        older = turns[:-MAX_RECENT_TURNS]
        older_digest = " | ".join(f"{t.role}: {t.content[:80]}" for t in older[-4:])
        state.summary_of_older_turns = f"{state.summary_of_older_turns} ; {older_digest}".strip(
            " ;"
        )
    recent_turns = turns[-MAX_RECENT_TURNS:]

    await storage.agent_session_store.append_turn(
        SessionTurnDoc(
            session_id=session_id,
            turn_index=next_turn_idx,
            role="user",
            content=message,
            intent=classified.intent.value,
            version_after=None,
        )
    )

    # REVERT (0 generation calls)
    if classified.intent == EmailRefinementIntent.REVERT:
        target_v = classified.target_version
        if target_v is None:
            match = re.search(r"\b(\d+)\b", message)
            target_v = int(match.group(1)) if match else max(1, state.current_version - 1)
        return await revert_email_version(
            user_id=user_id,
            job_id=job_id,
            contact_id=contact_id,
            target_version=target_v,
            storage=storage,
        )

    # COMPARE (0 generation calls)
    if classified.intent == EmailRefinementIntent.COMPARE:
        to_v = classified.target_version or state.current_version
        from_v = classified.compare_from_version or max(1, to_v - 1)
        diff_text = await compare_email_versions(
            user_id=user_id,
            job_id=job_id,
            contact_id=contact_id,
            from_version=from_v,
            to_version=to_v,
            storage=storage,
        )
        return EmailRefineResult(
            session_id=session_id,
            intent=EmailRefinementIntent.COMPARE,
            reply=f"Comparison between v{from_v} and v{to_v}:",
            current_version=state.current_version,
            diff_text=diff_text,
        )

    # APPROVE acknowledgement (actual signed HITL approval happens in S8)
    if classified.intent == EmailRefinementIntent.APPROVE:
        current_draft = await _load_email_version(session_id, state.current_version, storage)
        return EmailRefineResult(
            session_id=session_id,
            intent=EmailRefinementIntent.APPROVE,
            reply=(
                f"Email v{state.current_version} marked ready for HITL approval "
                "(no email sent — S8 approval gate required)."
            ),
            current_version=state.current_version,
            draft=current_draft,
            verifier_report=current_draft.verifier_report,
        )

    # QUESTION (answer from state, no new version)
    if classified.intent == EmailRefinementIntent.QUESTION:
        current_draft = await _load_email_version(session_id, state.current_version, storage)
        q_prompt = (
            f"Current email draft (v{current_draft.version}):\n"
            f"Subject: {current_draft.subject}\n\n{current_draft.body}\n\n"
            f"User question: {message}"
        )
        answer = await llm.complete(
            q_prompt,
            role=AgentRole.LIGHTWEIGHT_PARSER,
            user_api_key=user_api_key,
        )
        await storage.agent_session_store.put_state(
            session_id,
            state.model_dump(mode="json"),
            expected_etag=etag,
        )
        await storage.agent_session_store.append_turn(
            SessionTurnDoc(
                session_id=session_id,
                turn_index=next_turn_idx + 1,
                role="assistant",
                content=answer,
                intent=EmailRefinementIntent.QUESTION.value,
                version_after=state.current_version,
            )
        )
        return EmailRefineResult(
            session_id=session_id,
            intent=EmailRefinementIntent.QUESTION,
            reply=answer,
            current_version=state.current_version,
            draft=current_draft,
            verifier_report=current_draft.verifier_report,
        )

    # EDIT: revise via COPYWRITER, run verifier, save new version only if verified
    current_draft = await _load_email_version(session_id, state.current_version, storage)
    refine_prompt = EMAIL_REFINE_V1.format(
        **build_handoff_prompt_fields(state.handoff),
        pinned_instructions="\n".join(f"- {p}" for p in state.pinned_instructions) or "(None)",
        summary_of_older_turns=state.summary_of_older_turns or "(None)",
        recent_turns=format_email_turns_for_prompt(recent_turns),
        current_draft_json=json.dumps(
            {"subject": current_draft.subject, "body": current_draft.body},
            indent=2,
        ),
        user_message=message,
    )

    revised_content, report = await _generate_and_verify_email(
        refine_prompt,
        state=state,
        llm=llm,
        user_api_key=user_api_key,
    )

    if not report.passed:
        await storage.agent_session_store.put_state(
            session_id,
            state.model_dump(mode="json"),
            expected_etag=etag,
        )
        reason = "; ".join(report.violations)
        best_unverified = EmailDraft(
            version=state.current_version,
            job_id=state.job_id,
            user_id=state.user_id,
            contact_id=state.contact_id,
            subject=revised_content.subject.strip(),
            body=revised_content.body.strip(),
            template_id_used=current_draft.template_id_used,
            verifier_report=report,
            escalated=True,
        )
        return EmailRefineResult(
            session_id=session_id,
            intent=EmailRefinementIntent.EDIT,
            reply=f"Escalated to user — verifier rejected draft after retries: {reason}",
            current_version=state.current_version,
            draft=best_unverified,
            verifier_report=report,
            escalated=True,
        )

    new_draft = await _save_verified_email_version(
        state,
        expected_etag=etag,
        draft_content=revised_content,
        report=report,
        template_id_used=current_draft.template_id_used,
        created_by_turn=next_turn_idx,
        storage=storage,
    )
    await storage.agent_session_store.append_turn(
        SessionTurnDoc(
            session_id=session_id,
            turn_index=next_turn_idx + 1,
            role="assistant",
            content=f"Updated email to v{new_draft.version}.",
            intent=EmailRefinementIntent.EDIT.value,
            version_after=new_draft.version,
        )
    )
    return EmailRefineResult(
        session_id=session_id,
        intent=EmailRefinementIntent.EDIT,
        reply=f"Updated email draft to version {new_draft.version}.",
        current_version=new_draft.version,
        draft=new_draft,
        verifier_report=report,
        escalated=False,
    )
