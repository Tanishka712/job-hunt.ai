"""S8 Orchestration DAG: S3 -> (S5 || S4 || S6) -> S7 -> HITL checkpoint & signed approval."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from app.agents.company_research.graph import run_company_research
from app.agents.company_research.schemas import CompanyBrief, CompanyResearchRequest
from app.agents.email.graph import create_initial_email
from app.agents.email.schemas import EmailDraft, EmailHandoff
from app.agents.email.state import build_email_session_id
from app.agents.job_finder.graph import run_job_finder
from app.agents.job_finder.schemas import JobIngestRequest, JobIngestStatus, JobSpec
from app.agents.networker.graph import normalize_contact_key, run_networker
from app.agents.networker.schemas import ContactList, NetworkerRequest
from app.agents.resume.graph import create_initial_resume
from app.agents.resume.schemas import ResumeArtifact
from app.agents.resume.state import build_resume_session_id
from app.core.container import StorageContainer
from app.core.observability import (
    RunTrace,
    SpanRecord,
    emit_structured_log,
    estimate_cost_usd,
    estimate_tokens_from_text,
    model_for_role,
)
from app.graphs.events import DAGProgressEvent
from app.graphs.schemas import (
    ApprovalResult,
    ApprovedSelection,
    DAGRunCheckpoint,
    DAGRunRequest,
    DAGStatus,
)
from app.guardrails.approval import (
    ApprovalInvalidError,
    ApprovalPayload,
    NonceReplayError,
    StaleVersionError,
    sign_approval_payload,
    verify_approval_payload_hmac,
)
from app.guardrails.risk import create_approval_token
from app.ports.llm import AgentRole, LLMClient
from app.ports.queue import ApprovalQueueEvent
from app.ports.storage import ApplicationRecord, ApplicationStatus

BranchRunner = Callable[..., Awaitable[Any]]
ProgressCallback = Callable[[DAGProgressEvent], Awaitable[None]]
WORKER_TOOL_NAME = "submit_application"
_DAG_LOGGER = logging.getLogger("mint.dag")


def _build_email_handoff(
    *,
    job_id: str,
    job_spec: JobSpec,
    sender_name: str,
    contact_list: ContactList | None,
    resume_artifact: ResumeArtifact | None,
    company_brief: CompanyBrief | None,
) -> EmailHandoff:
    """Assemble typed read-only EmailHandoff from completed upstream DAG artifacts."""
    # Pick highest-ranked uncontacted contact (or graceful fallback if Networker failed)
    contact_name = "Hiring Team"
    contact_role_title = f"Engineering Leadership at {job_spec.company}"
    contact_role = "hiring_manager"
    contact_id = normalize_contact_key("Hiring Team", job_spec.company)

    if contact_list and contact_list.contacts:
        preferred = next(
            (c for c in contact_list.contacts if not c.previously_contacted),
            contact_list.contacts[0],
        )
        contact_name = preferred.name
        contact_role_title = preferred.role_title
        contact_role = preferred.contact_role.value
        contact_id = preferred.contact_id

    resume_summary = (
        resume_artifact.summary
        if resume_artifact is not None
        else f"Experienced engineer applying for {job_spec.title}."
    )
    resume_highlights = (
        [b.text for b in resume_artifact.draft.bullets[:3]]
        if resume_artifact is not None
        else [f"Skills aligned with {', '.join(job_spec.required_skills[:4])}"]
    )

    company_brief_summary = ""
    company_highlights: list[str] = []
    if company_brief is not None:
        company_brief_summary = company_brief.summary
        for claim in (
            *company_brief.tech_stack[:2],
            *company_brief.recent_news[:1],
            *company_brief.culture_notes[:1],
        ):
            company_highlights.append(claim.claim)

    return EmailHandoff(
        job_id=job_id,
        job_title=job_spec.title,
        company=job_spec.company,
        contact_id=contact_id,
        contact_name=contact_name,
        contact_role_title=contact_role_title,
        contact_role=contact_role,
        resume_summary=resume_summary,
        resume_highlights=resume_highlights,
        company_brief_summary=company_brief_summary,
        company_highlights=company_highlights,
        sender_name=sender_name,
    )


async def run_application_dag(
    request: DAGRunRequest,
    *,
    llm: LLMClient,
    storage: StorageContainer,
    networker_runner: BranchRunner | None = None,
    resume_runner: BranchRunner | None = None,
    company_research_runner: BranchRunner | None = None,
    email_runner: BranchRunner | None = None,
    on_event: ProgressCallback | None = None,
) -> DAGRunCheckpoint:
    """Execute S3 -> parallel (S5 || S4 || S6) -> S7 and checkpoint at HITL gate."""
    thread_id = f"thread-{uuid.uuid4().hex[:12]}"
    run_started_at = datetime.now(UTC).isoformat()
    run_t0 = time.perf_counter()
    progress_events: list[DAGProgressEvent] = []
    spans: list[SpanRecord] = []

    def _add_span(
        *,
        stage: str,
        status: str,
        duration_ms: float,
        role: AgentRole,
        input_hint: str,
        output_hint: str,
    ) -> None:
        model = model_for_role(role)
        p_tok = estimate_tokens_from_text(input_hint)
        c_tok = estimate_tokens_from_text(output_hint)
        cost = estimate_cost_usd(model, prompt_tokens=p_tok, completion_tokens=c_tok)
        spans.append(
            SpanRecord(
                stage=stage,
                status=status,
                duration_ms=round(max(0.0, duration_ms), 3),
                model=model,
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
                estimated_cost_usd=cost,
            )
        )

    def _finalize_trace(*, job_id_val: str, status_val: DAGStatus) -> None:
        total_ms = round((time.perf_counter() - run_t0) * 1000.0, 3)
        total_toks = sum(s.prompt_tokens + s.completion_tokens for s in spans)
        total_cost = round(sum(s.estimated_cost_usd for s in spans), 8)
        trace = RunTrace(
            thread_id=thread_id,
            user_id=request.user_id,
            job_id=job_id_val,
            status=status_val.value,
            started_at=run_started_at,
            finished_at=datetime.now(UTC).isoformat(),
            total_duration_ms=total_ms,
            spans=spans,
            total_tokens=total_toks,
            total_estimated_cost_usd=total_cost,
        )
        storage.trace_store.record(trace)
        emit_structured_log(
            _DAG_LOGGER,
            "dag_run_completed",
            thread_id=thread_id,
            user_id=request.user_id,
            job_id=job_id_val,
            status=status_val.value,
            total_duration_ms=total_ms,
            total_tokens=total_toks,
            total_estimated_cost_usd=total_cost,
        )

    async def _emit(
        stage: str,
        status: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        evt = DAGProgressEvent(
            seq=len(progress_events) + 1,
            thread_id=thread_id,
            stage=stage,
            status=status,
            message=message,
            timestamp=datetime.now(UTC).isoformat(),
            data=data or {},
        )
        progress_events.append(evt)
        if on_event is not None:
            await on_event(evt)

    await _emit("dag_started", "running", f"Starting application DAG for {request.url}")
    await _emit("job_finder_started", "running", "Ingesting and scoring job posting (S3)")

    # 1. Stage S3 — Job Finder
    s3_t0 = time.perf_counter()
    job_result = await run_job_finder(
        JobIngestRequest(
            url=request.url,
            user_id=request.user_id,
            raw_html_override=request.raw_html_override,
            user_api_key=request.user_api_key,
        ),
        llm=llm,
        storage=storage,
    )
    s3_ms = (time.perf_counter() - s3_t0) * 1000.0
    _add_span(
        stage="job_finder",
        status=job_result.status.value.lower(),
        duration_ms=s3_ms,
        role=AgentRole.LIGHTWEIGHT_PARSER,
        input_hint=request.raw_html_override or request.url,
        output_hint=job_result.job_spec.model_dump_json() if job_result.job_spec else "",
    )

    if job_result.status != JobIngestStatus.PARSED or job_result.job_spec is None:
        terminal_status = {
            JobIngestStatus.DUPLICATE: DAGStatus.DUPLICATE,
            JobIngestStatus.NON_JOB: DAGStatus.REJECTED_NON_JOB,
        }.get(job_result.status, DAGStatus.FAILED)

        await _emit(
            "job_finder_completed",
            terminal_status.value.lower(),
            f"Job Finder terminated early with status {terminal_status.value}",
            {"job_status": job_result.status.value},
        )
        early_job_id = job_result.job_id or f"job-failed-{thread_id[-6:]}"
        early_cp = DAGRunCheckpoint(
            thread_id=thread_id,
            user_id=request.user_id,
            job_id=early_job_id,
            status=terminal_status,
            job_result=job_result,
            job_spec=job_result.job_spec,
            progress_events=progress_events,
        )
        await storage.thread_store.put_checkpoint(thread_id, early_cp.model_dump(mode="json"))
        _finalize_trace(job_id_val=early_job_id, status_val=terminal_status)
        return early_cp

    job_spec = job_result.job_spec
    job_id = job_result.job_id
    branch_errors: dict[str, str] = {}

    await _emit(
        "job_finder_completed",
        "completed",
        f"Parsed '{job_spec.title}' at {job_spec.company} (Match: {job_result.match_score}%)",
        {"job_id": job_id, "match_score": job_result.match_score},
    )

    # 2. Stage S4 || S5 || S6 — Parallel fan-out with fault isolation
    await _emit(
        "parallel_branches_started",
        "running",
        "Running Networker (S5), Resume Customizer (S4), and Company Research (S6) in parallel",
    )
    net_fn = networker_runner or run_networker
    res_fn = resume_runner or create_initial_resume
    co_fn = company_research_runner or run_company_research

    par_t0 = time.perf_counter()
    net_coro = net_fn(
        NetworkerRequest(
            user_id=request.user_id,
            job_spec=job_spec,
            top_n=request.top_n_contacts,
            user_api_key=request.user_api_key,
        ),
        llm=llm,
        storage=storage,
        job_id=job_id,
    )
    res_coro = res_fn(
        user_id=request.user_id,
        job_id=job_id,
        job_spec=job_spec,
        llm=llm,
        storage=storage,
        pinned_instructions=request.resume_pinned_instructions,
        user_api_key=request.user_api_key,
    )
    co_coro = co_fn(
        CompanyResearchRequest(
            company=job_spec.company,
            role_context=job_spec.title,
            user_api_key=request.user_api_key,
        ),
        llm=llm,
        storage=storage,
    )

    net_out, res_out, co_out = await asyncio.gather(
        net_coro,
        res_coro,
        co_coro,
        return_exceptions=True,
    )
    par_ms = (time.perf_counter() - par_t0) * 1000.0

    contact_list: ContactList | None = None
    resume_artifact: ResumeArtifact | None = None
    company_brief: CompanyBrief | None = None

    if isinstance(net_out, BaseException):
        branch_errors["networker"] = str(net_out)
        await _emit("networker_failed", "failed", f"Networker degraded: {net_out}")
        _add_span(
            stage="networker",
            status="failed",
            duration_ms=par_ms,
            role=AgentRole.PEOPLE_RANKER,
            input_hint=job_spec.company,
            output_hint="",
        )
    else:
        contact_list = net_out
        await _emit(
            "networker_completed",
            "completed",
            f"Discovered {contact_list.total_found} contacts",
            {"total_found": contact_list.total_found},
        )
        _add_span(
            stage="networker",
            status="completed",
            duration_ms=par_ms,
            role=AgentRole.PEOPLE_RANKER,
            input_hint=job_spec.model_dump_json(),
            output_hint=contact_list.model_dump_json(),
        )

    if isinstance(res_out, BaseException):
        branch_errors["resume"] = str(res_out)
        await _emit("resume_failed", "failed", f"Resume Customizer degraded: {res_out}")
        _add_span(
            stage="resume",
            status="failed",
            duration_ms=par_ms,
            role=AgentRole.ANALYTICAL_REASONER,
            input_hint=job_spec.title,
            output_hint="",
        )
    else:
        resume_artifact = res_out
        await _emit(
            "resume_completed",
            "completed",
            f"Generated verified resume v{resume_artifact.version}",
            {"version": resume_artifact.version},
        )
        _add_span(
            stage="resume",
            status="completed",
            duration_ms=par_ms,
            role=AgentRole.ANALYTICAL_REASONER,
            input_hint=job_spec.model_dump_json(),
            output_hint=resume_artifact.draft.model_dump_json(),
        )

    if isinstance(co_out, BaseException):
        branch_errors["company_research"] = str(co_out)
        await _emit(
            "company_research_failed",
            "failed",
            f"Company Research degraded: {co_out}",
        )
        _add_span(
            stage="company_research",
            status="failed",
            duration_ms=par_ms,
            role=AgentRole.SEARCH_SYNTHESIZER,
            input_hint=job_spec.company,
            output_hint="",
        )
    else:
        company_brief = co_out
        await _emit(
            "company_research_completed",
            "completed",
            f"Company brief ready ({company_brief.status.value})",
            {"sources": len(company_brief.source_urls)},
        )
        _add_span(
            stage="company_research",
            status="completed",
            duration_ms=par_ms,
            role=AgentRole.SEARCH_SYNTHESIZER,
            input_hint=f"{job_spec.company} {job_spec.title}",
            output_hint=company_brief.model_dump_json(),
        )

    # 3. Stage S7 — Email Customizer (consumes read-only EmailHandoff)
    await _emit("email_started", "running", "Drafting personalized outreach email (S7)")
    profile = await storage.profile_repo.get(request.user_id)
    sender_name = profile.full_name if profile else "MINT Candidate"
    handoff = _build_email_handoff(
        job_id=job_id,
        job_spec=job_spec,
        sender_name=sender_name,
        contact_list=contact_list,
        resume_artifact=resume_artifact,
        company_brief=company_brief,
    )

    email_draft: EmailDraft | None = None
    em_fn = email_runner or create_initial_email
    s7_t0 = time.perf_counter()
    try:
        email_draft = await em_fn(
            user_id=request.user_id,
            handoff=handoff,
            llm=llm,
            storage=storage,
            pinned_instructions=request.email_pinned_instructions,
            user_api_key=request.user_api_key,
        )
        s7_ms = (time.perf_counter() - s7_t0) * 1000.0
        await _emit(
            "email_completed",
            "completed",
            f"Drafted outreach email v{email_draft.version} "
            f"({email_draft.verifier_report.word_count} words)",
            {"version": email_draft.version, "contact_id": handoff.contact_id},
        )
        _add_span(
            stage="email",
            status="completed",
            duration_ms=s7_ms,
            role=AgentRole.COPYWRITER,
            input_hint=handoff.model_dump_json(),
            output_hint=f"{email_draft.subject}\n{email_draft.body}",
        )
    except Exception as exc:
        s7_ms = (time.perf_counter() - s7_t0) * 1000.0
        branch_errors["email"] = str(exc)
        await _emit("email_failed", "failed", f"Email Customizer degraded: {exc}")
        _add_span(
            stage="email",
            status="failed",
            duration_ms=s7_ms,
            role=AgentRole.COPYWRITER,
            input_hint=handoff.model_dump_json(),
            output_hint="",
        )

    # 4. Stage HITL Gate — Persist AWAITING_APPROVAL checkpoint & ApplicationRecord
    await _emit(
        "awaiting_approval",
        "paused",
        "Paused at HITL approval gate. Review artifacts and sign approval to continue.",
        {"job_id": job_id, "contact_id": handoff.contact_id},
    )

    checkpoint = DAGRunCheckpoint(
        thread_id=thread_id,
        user_id=request.user_id,
        job_id=job_id,
        status=DAGStatus.AWAITING_APPROVAL,
        job_result=job_result,
        job_spec=job_spec,
        contact_list=contact_list,
        resume_artifact=resume_artifact,
        company_brief=company_brief,
        email_draft=email_draft,
        selected_contact_id=handoff.contact_id,
        branch_errors=branch_errors,
        progress_events=progress_events,
    )
    await storage.thread_store.put_checkpoint(thread_id, checkpoint.model_dump(mode="json"))

    await storage.application_repo.upsert(
        ApplicationRecord(
            user_id=request.user_id,
            job_id=job_id,
            company=job_spec.company,
            role_title=job_spec.title,
            status=ApplicationStatus.AWAITING_APPROVAL,
            match_score=job_result.match_score,
        )
    )
    _finalize_trace(job_id_val=job_id, status_val=DAGStatus.AWAITING_APPROVAL)
    return checkpoint


async def issue_approval_challenge(
    *,
    thread_id: str,
    contact_id: str,
    resume_version: int,
    email_version: int,
    storage: StorageContainer,
    approval_secret: str = "default-dev-approval-secret",
) -> ApprovalPayload:
    """Issue a fresh server-signed ApprovalPayload for the UI without exposing the secret."""
    checkpoint = await get_dag_thread(thread_id, storage=storage)
    if checkpoint is None:
        raise ValueError(f"DAG thread '{thread_id}' not found.")
    nonce = f"hitl-{uuid.uuid4().hex[:12]}"
    return sign_approval_payload(
        secret_key=approval_secret,
        thread_id=checkpoint.thread_id,
        user_id=checkpoint.user_id,
        job_id=checkpoint.job_id,
        contact_id=contact_id,
        resume_version=resume_version,
        email_version=email_version,
        nonce=nonce,
    )


async def get_dag_thread(
    thread_id: str,
    *,
    storage: StorageContainer,
) -> DAGRunCheckpoint | None:
    """Reload a persisted DAG checkpoint from `ThreadStore` (survives process restart)."""
    raw = await storage.thread_store.get_checkpoint(thread_id)
    if raw is None:
        return None
    return DAGRunCheckpoint.model_validate(raw)


async def _current_active_version(
    *,
    session_id: str,
    fallback_version: int | None,
    storage: StorageContainer,
) -> int | None:
    state = await storage.agent_session_store.get_state(session_id)
    if state is not None and isinstance(state.get("current_version"), int):
        return int(state["current_version"])
    return fallback_version


async def approve_dag_thread(
    payload: ApprovalPayload,
    *,
    storage: StorageContainer,
    approval_secret: str = "default-dev-approval-secret",
) -> ApprovalResult:
    """Verify HMAC-signed HITL approval, check version freshness & idempotency, publish event."""
    # 1. Cryptographic HMAC signature verification
    verify_approval_payload_hmac(payload, secret_key=approval_secret)

    # 2. Load checkpoint from ThreadStore
    checkpoint = await get_dag_thread(payload.thread_id, storage=storage)
    if checkpoint is None:
        raise ValueError(f"DAG thread '{payload.thread_id}' not found.")

    if payload.user_id != checkpoint.user_id or payload.job_id != checkpoint.job_id:
        raise ApprovalInvalidError(
            "Approval payload user_id/job_id does not match the persisted thread checkpoint."
        )

    # 3. Idempotency check vs Nonce replay check
    if checkpoint.status == DAGStatus.APPROVED and checkpoint.approved_selection is not None:
        sel = checkpoint.approved_selection
        same_selection = (
            sel.contact_id == payload.contact_id
            and sel.resume_version == payload.resume_version
            and sel.email_version == payload.email_version
        )
        if same_selection and checkpoint.approved_event is not None:
            return ApprovalResult(
                thread_id=checkpoint.thread_id,
                status=DAGStatus.APPROVED,
                already_approved=True,
                event=checkpoint.approved_event,
            )
        if payload.nonce in checkpoint.used_nonces:
            raise NonceReplayError(
                f"Nonce '{payload.nonce}' was already consumed for a different approval selection."
            )
        raise ApprovalInvalidError(
            f"Thread '{checkpoint.thread_id}' is already approved for a different version set."
        )

    if checkpoint.status != DAGStatus.AWAITING_APPROVAL:
        raise ApprovalInvalidError(
            f"Thread '{checkpoint.thread_id}' is in status '{checkpoint.status.value}', "
            "not AWAITING_APPROVAL."
        )

    if payload.nonce in checkpoint.used_nonces:
        raise NonceReplayError(f"Nonce '{payload.nonce}' has already been used.")

    # 4. Version freshness check against live AgentSessionStore (reject stale versions)
    resume_session = build_resume_session_id(payload.user_id, payload.job_id)
    email_session = build_email_session_id(payload.user_id, payload.job_id, payload.contact_id)

    current_resume_v = await _current_active_version(
        session_id=resume_session,
        fallback_version=(
            checkpoint.resume_artifact.version if checkpoint.resume_artifact else None
        ),
        storage=storage,
    )
    current_email_v = await _current_active_version(
        session_id=email_session,
        fallback_version=checkpoint.email_draft.version if checkpoint.email_draft else None,
        storage=storage,
    )

    if current_resume_v is None or payload.resume_version != current_resume_v:
        raise StaleVersionError(
            f"Stale resume_version v{payload.resume_version}; "
            f"current active version is v{current_resume_v}."
        )
    if current_email_v is None or payload.email_version != current_email_v:
        raise StaleVersionError(
            f"Stale email_version v{payload.email_version}; "
            f"current active version is v{current_email_v}."
        )

    # 5. Mint cryptographic ApprovalToken and publish exactly one queue event
    approval_token = create_approval_token(
        secret_key=approval_secret,
        user_id=payload.user_id,
        job_id=payload.job_id,
        contact_id=payload.contact_id,
        resume_version=payload.resume_version,
        email_version=payload.email_version,
        tool_name=WORKER_TOOL_NAME,
        nonce=payload.nonce,
    )
    event = ApprovalQueueEvent(
        event_id=f"evt-{uuid.uuid4().hex[:12]}",
        thread_id=checkpoint.thread_id,
        user_id=payload.user_id,
        job_id=payload.job_id,
        contact_id=payload.contact_id,
        resume_version=payload.resume_version,
        email_version=payload.email_version,
        approval_token=approval_token,
        approved_at=datetime.now(UTC).isoformat(),
    )
    await storage.approval_queue.publish(event)

    # 6. Persist APPROVED checkpoint & ApplicationRecord
    updated_checkpoint = checkpoint.model_copy(
        update={
            "status": DAGStatus.APPROVED,
            "approved_selection": ApprovedSelection(
                contact_id=payload.contact_id,
                resume_version=payload.resume_version,
                email_version=payload.email_version,
                event_id=event.event_id,
                nonce=payload.nonce,
            ),
            "approved_event": event,
            "used_nonces": [*checkpoint.used_nonces, payload.nonce],
        }
    )
    await storage.thread_store.put_checkpoint(
        checkpoint.thread_id,
        updated_checkpoint.model_dump(mode="json"),
    )

    existing_app = await storage.application_repo.get(payload.user_id, payload.job_id)
    if existing_app is not None:
        await storage.application_repo.upsert(
            existing_app.model_copy(update={"status": ApplicationStatus.APPROVED})
        )

    return ApprovalResult(
        thread_id=checkpoint.thread_id,
        status=DAGStatus.APPROVED,
        already_approved=False,
        event=event,
    )
