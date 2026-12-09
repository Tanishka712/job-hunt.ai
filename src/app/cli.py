"""Interactive CLI for testing MINT LLM gateway, guardrails, and agents."""

import argparse
import asyncio
import hashlib
import json
import sys
import threading
import time
from collections.abc import Sequence
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pydantic import BaseModel, Field

from app.adapters.browser.fixture_driver import LocalFixtureBrowserDriver
from app.adapters.browser.sandbox_driver import LocalSandboxBrowserDriver
from app.adapters.fakes.llm import MockAgentLLM
from app.adapters.llm.groq_adapter import (
    GroqAdapter,
    GroqAdapterError,
    MissingAPIKeyError,
    RateLimitExceededError,
)
from app.agents.company_research.graph import run_company_research
from app.agents.company_research.schemas import CompanyResearchRequest
from app.agents.email.graph import create_initial_email, refine_email
from app.agents.email.schemas import EmailHandoff
from app.agents.email.state import build_email_session_id
from app.agents.job_finder.graph import run_job_finder
from app.agents.job_finder.schemas import JobIngestRequest, JobSpec, RemotePolicy, SeniorityLevel
from app.agents.networker.graph import run_networker
from app.agents.networker.schemas import NetworkerRequest
from app.agents.resume.graph import create_initial_resume, refine_resume
from app.agents.resume.state import build_resume_session_id
from app.core.backup import export_storage_backup, restore_storage_backup
from app.core.container import StorageContainer, build_in_memory_storage
from app.core.openapi import export_openapi_schema, write_openapi_schema
from app.core.retention import verify_storage_retention_config
from app.core.seed import seed_user_data
from app.core.settings import get_settings
from app.graphs.dag import approve_dag_thread, run_application_dag
from app.graphs.events import DAGProgressEvent
from app.graphs.schemas import DAGRunRequest, DAGStatus
from app.guardrails.approval import sign_approval_payload
from app.guardrails.pii_shield import contains_secret, shield
from app.ports.llm import (
    ROLE_MODEL_ROUTES,
    AgentRole,
    LLMClient,
    get_role_system_prompt,
)
from app.workers.controls import WorkerSafetyControls
from app.workers.dry_run import consume_approval_queue_dry_run
from app.workers.real_submit import execute_real_submit


class CLIJobPreview(BaseModel):
    """Structured schema for testing S2 structured extraction from the CLI."""

    title: str
    company: str
    location: str = "Remote / Unspecified"
    required_skills: list[str] = Field(default_factory=list)
    summary: str = ""


def _build_default_llm(user_api_key: str | None = None) -> GroqAdapter:
    settings = get_settings()
    key = (user_api_key or "").strip() or settings.active_groq_api_key()
    return GroqAdapter(default_api_key=key)


def _print_roles() -> None:
    print("\n=== MINT Role-Based Multi-Model Routes on Groq ===")
    print(f"{'AgentRole':<22} | {'Primary Model':<25} | {'Fallback Model':<25}")
    print("-" * 78)
    for role, route in ROLE_MODEL_ROUTES.items():
        print(f"{role.value:<22} | {route.primary:<25} | {route.fallback:<25}")
    print()


def _print_system_prompt(role: AgentRole) -> None:
    print(f"\n=== System Prompt for {role.value} ===")
    print(get_role_system_prompt(role))
    print()


def _print_shield(text: str) -> None:
    redacted = shield(text)
    print("\n=== PII & Credential Shield ===")
    print(f"Had secret/PII : {contains_secret(text)}")
    print(f"Redacted output: {redacted}\n")


async def _run_prompt(
    llm: LLMClient,
    text: str,
    role: AgentRole,
) -> int:
    route = ROLE_MODEL_ROUTES[role]
    safe_preview = shield(text)
    print(f"\n[Role]     {role.value} (Primary: {route.primary} | Fallback: {route.fallback})")
    print(f"[Shielded] {safe_preview}")
    try:
        reply = await llm.complete(text, role=role)
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        print(f"\n[UI Action: {exc.ui_action}] {exc}", file=sys.stderr)
        return 2
    except GroqAdapterError as exc:
        print(f"\n[Groq API Connection Error] {exc}", file=sys.stderr)
        print("Tip: Run offline with `--mock` to test without live Groq calls.", file=sys.stderr)
        return 2
    print(f"\n[Response]\n{reply}\n")
    return 0


async def _run_extract(
    llm: LLMClient,
    text: str,
    role: AgentRole,
) -> int:
    route = ROLE_MODEL_ROUTES[role]
    safe_preview = shield(text)
    print(f"\n[Role]     {role.value} (Primary: {route.primary} | Fallback: {route.fallback})")
    print(f"[Shielded] {safe_preview}")
    try:
        parsed = await llm.complete_structured(text, CLIJobPreview, role=role, retries=2)
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        print(f"\n[UI Action: {exc.ui_action}] {exc}", file=sys.stderr)
        return 2
    except GroqAdapterError as exc:
        print(f"\n[Groq API Connection Error] {exc}", file=sys.stderr)
        print("Tip: Run offline with `--mock` to test without live Groq calls.", file=sys.stderr)
        return 2
    print("\n[Validated Pydantic JSON Output]")
    print(json.dumps(parsed.model_dump(), indent=2))
    print()
    return 0


async def _run_job_finder_cli(
    llm: LLMClient,
    storage: StorageContainer,
    target: str,
    *,
    user_id: str = "cli-user",
) -> int:
    """Run S3 Job Finder on a URL, local HTML file path, or raw job description snippet."""
    raw_input = target.strip()
    url = raw_input
    raw_html_override: str | None = None

    candidate_path = Path(raw_input)
    if not raw_input.startswith(("http://", "https://")):
        if candidate_path.is_file():
            raw_html_override = candidate_path.read_text(encoding="utf-8")
            url = f"https://local.fixture/{candidate_path.name}"
        else:
            raw_html_override = f"<div>{raw_input}</div>"
            digest = hashlib.sha256(raw_input.encode("utf-8")).hexdigest()[:10]
            url = f"https://cli.inline/{digest}"

    print(f"\n=== S3 Job Finder Agent (User: {user_id}) ===")
    print(f"[Source] {url}")
    try:
        result = await run_job_finder(
            JobIngestRequest(
                url=url,
                user_id=user_id,
                raw_html_override=raw_html_override,
            ),
            llm=llm,
            storage=storage,
        )
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        print(f"\n[UI Action: {exc.ui_action}] {exc}", file=sys.stderr)
        return 2
    except GroqAdapterError as exc:
        print(f"\n[Groq API Connection Error] {exc}", file=sys.stderr)
        print("Tip: Run offline with `--mock` to test without live Groq calls.", file=sys.stderr)
        return 2

    print(f"[Status]           {result.status.value}")
    print(f"[Job ID / Hash]    {result.job_id} ({result.job_hash or 'n/a'})")
    print(f"[Global Cache Hit] {result.from_global_cache}")
    print(f"[CV Match Score]   {result.match_score}% (Qualified: {result.qualified_for_tailoring})")
    if result.error_reason:
        print(f"[Reason]           {result.error_reason}")
    if result.job_spec is not None:
        print("\n[JobSpec Handoff]")
        print(json.dumps(result.job_spec.model_dump(mode="json"), indent=2))
    print()
    return 0


async def _run_resume_cli(
    llm: LLMClient,
    storage: StorageContainer,
    job_text: str,
    *,
    user_id: str = "cli-user",
    job_id: str = "job-cli",
    refine_message: str | None = None,
) -> int:
    """Run S4 Resume Customizer Agent to draft v1 (and optionally refine to v2)."""
    spec = JobSpec(
        title=job_text[:80],
        company="CLI Target Co",
        location="Remote",
        remote_policy=RemotePolicy.REMOTE,
        seniority=SeniorityLevel.SENIOR,
        required_skills=["Python", "FastAPI", "LangGraph", "Azure Cosmos DB", "Docker"],
        responsibilities=[job_text],
        source_url="https://cli.local/job",
        is_job_posting=True,
    )
    print(f"\n=== S4 Resume Customizer Agent (Session: resume:{user_id}:{job_id}) ===")
    try:
        artifact = await create_initial_resume(
            user_id=user_id,
            job_id=job_id,
            job_spec=spec,
            llm=llm,
            storage=storage,
            pinned_instructions=["Keep to one page"],
        )
        print(f"[Version]          v{artifact.version}")
        print(f"[Verifier Passed]  {artifact.verifier_report.passed}")
        print(f"[Cited Chunks]     {artifact.source_chunk_ids}")
        print(f"[PDF Blob URI]     {artifact.blob_url}")
        print("\n[Tailored Draft]")
        print(json.dumps(artifact.draft.model_dump(mode="json"), indent=2))

        if refine_message:
            print(f"\n--- Refining Resume: '{refine_message}' ---")
            ref_res = await refine_resume(
                user_id=user_id,
                job_id=job_id,
                message=refine_message,
                llm=llm,
                storage=storage,
            )
            print(f"[Intent]           {ref_res.intent.value}")
            print(f"[Active Version]   v{ref_res.current_version}")
            print(f"[Reply]            {ref_res.reply}")
            if ref_res.diff_text:
                print(f"\n[Diff]\n{ref_res.diff_text}")
            elif ref_res.artifact:
                print("\n[Updated Draft]")
                print(json.dumps(ref_res.artifact.draft.model_dump(mode="json"), indent=2))
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        print(f"\n[UI Action: {exc.ui_action}] {exc}", file=sys.stderr)
        return 2
    except GroqAdapterError as exc:
        print(f"\n[Groq API Connection Error] {exc}", file=sys.stderr)
        print("Tip: Run offline with `--mock` to test without live Groq calls.", file=sys.stderr)
        return 2
    print()
    return 0


async def _run_networker_cli(
    llm: LLMClient,
    storage: StorageContainer,
    target: str,
    *,
    user_id: str = "cli-user",
    company: str = "Acme AI",
    top_n: int = 4,
) -> int:
    """Run S5 Networker Agent to discover, rank, and deduplicate relevant contacts."""
    spec = JobSpec(
        title=target[:80],
        company=company,
        location="Remote",
        remote_policy=RemotePolicy.REMOTE,
        seniority=SeniorityLevel.SENIOR,
        required_skills=["Python", "FastAPI", "LangGraph", "Docker"],
        responsibilities=[f"Engineering role for {target}"],
        source_url="https://cli.local/job",
        is_job_posting=True,
    )
    print(f"\n=== S5 Networker Agent (Company: {spec.company} | Role: {spec.title}) ===")
    try:
        contact_list = await run_networker(
            NetworkerRequest(
                user_id=user_id,
                job_spec=spec,
                top_n=top_n,
            ),
            llm=llm,
            storage=storage,
        )
        print(f"[Search Query]     {contact_list.search_query_used}")
        print(
            f"[Total Discovered] {contact_list.total_found} "
            f"(Uncontacted: {contact_list.uncontacted_count})"
        )
        print("\n[Ranked Contacts]")
        for idx, c in enumerate(contact_list.contacts, start=1):
            status = "ALREADY CONTACTED" if c.previously_contacted else "READY FOR OUTREACH"
            print(
                f"  {idx}. {c.name} ({c.contact_role.value.upper()}) — "
                f"Score: {c.relevance_score:.1f}% [{status}]"
            )
            print(f"     Title:   {c.role_title}")
            print(f"     URL:     {c.profile_url}")
            print(f"     Reason:  {c.relevance_reason}")
            print()
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        print(f"\n[UI Action: {exc.ui_action}] {exc}", file=sys.stderr)
        return 2
    except GroqAdapterError as exc:
        print(f"\n[Groq API Connection Error] {exc}", file=sys.stderr)
        print("Tip: Run offline with `--mock` to test without live Groq calls.", file=sys.stderr)
        return 2
    return 0


async def _run_company_research_cli(
    llm: LLMClient,
    storage: StorageContainer,
    company: str,
    *,
    role_context: str = "",
    force_refresh: bool = False,
) -> int:
    """Run S6 Company Research Agent to generate a source-grounded CompanyBrief."""
    print(f"\n=== S6 Company Research Agent (Company: {company}) ===")
    try:
        brief = await run_company_research(
            CompanyResearchRequest(
                company=company,
                role_context=role_context,
                force_refresh=force_refresh,
            ),
            llm=llm,
            storage=storage,
        )
        print(f"[Status]           {brief.status.value}")
        print(f"[Normalized Key]   {brief.normalized_company}")
        if brief.role_context:
            print(f"[Role Context]     {brief.role_context}")
        print(f"[7-Day Cache Hit]  {brief.from_cache}")
        print(f"[Verifier Passed]  {brief.verifier_report.passed}")
        print(f"[Summary]          {brief.summary}")

        print("\n[Company Profile & Compensation]")
        if brief.company_size:
            print(f"  - Company Size:     {brief.company_size.claim}")
            print(f"    Source:           {brief.company_size.source_url}")
        else:
            print("  - Company Size:     (not found in public sources)")
        if brief.turnover:
            print(f"  - Annual Turnover:  {brief.turnover.claim}")
            print(f"    Source:           {brief.turnover.source_url}")
        else:
            print("  - Annual Turnover:  (not found in public sources)")
        role_lbl = brief.role_context or "Searched Role"
        if brief.average_fresher_package:
            print(f"  - Fresher Package ({role_lbl}): {brief.average_fresher_package.claim}")
            print(f"    Source:           {brief.average_fresher_package.source_url}")
        else:
            print(f"  - Fresher Package ({role_lbl}): (not found in public sources)")

        print("\n[Tech Stack]")
        if brief.tech_stack:
            for item in brief.tech_stack:
                print(f"  - {item.claim}")
                print(f"    Source: {item.source_url}")
        else:
            print("  (none)")

        print("\n[Recent News]")
        if brief.recent_news:
            for item in brief.recent_news:
                print(f"  - {item.claim}")
                print(f"    Source: {item.source_url}")
        else:
            print("  (none)")

        print("\n[Culture Notes]")
        if brief.culture_notes:
            for item in brief.culture_notes:
                print(f"  - {item.claim}")
                print(f"    Source: {item.source_url}")
        else:
            print("  (none)")

        print(f"\n[Grounded Sources] {len(brief.source_urls)}")
        for url in brief.source_urls:
            print(f"  * {url}")
        print()
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        print(f"\n[UI Action: {exc.ui_action}] {exc}", file=sys.stderr)
        return 2
    except GroqAdapterError as exc:
        print(f"\n[Groq API Connection Error] {exc}", file=sys.stderr)
        print("Tip: Run offline with `--mock` to test without live Groq calls.", file=sys.stderr)
        return 2
    return 0


async def _run_email_cli(
    llm: LLMClient,
    storage: StorageContainer,
    contact_name: str,
    *,
    company: str = "Knorr-Bremse",
    role: str = "Agentic AI Platform Engineer",
    contact_role: str = "hiring_manager",
    user_id: str = "cli-user",
    job_id: str = "job-cli",
    refine_message: str | None = None,
) -> int:
    """Run S7 Email Customizer Agent to draft v1 (and optionally refine)."""
    profile = await storage.profile_repo.get(user_id)
    sender_name = profile.full_name if profile else "MINT Candidate"
    chunks = await storage.vector_store.search(user_id, f"{role} Python FastAPI LangGraph", top_k=3)
    highlights = [c.content[:180] for c in chunks] or [
        "Built stateful multi-agent workflows with Python, FastAPI, and LangGraph."
    ]
    contact_id = f"{contact_name.lower().replace(' ', '')}:{company.lower().replace(' ', '')}"
    handoff = EmailHandoff(
        job_id=job_id,
        job_title=role,
        company=company,
        contact_id=contact_id,
        contact_name=contact_name,
        contact_role_title=contact_role.replace("_", " ").title(),
        contact_role=contact_role,
        resume_summary=highlights[0],
        resume_highlights=highlights,
        company_brief_summary=(
            f"{company} builds cloud-native AI and engineering systems with Python and LangGraph."
        ),
        company_highlights=[
            f"{company} uses Python, FastAPI, LangGraph, and Docker in production."
        ],
        sender_name=sender_name,
    )

    print(f"\n=== S7 Email Customizer Agent (Session: email:{user_id}:{job_id}:{contact_id}) ===")
    try:
        draft = await create_initial_email(
            user_id=user_id,
            handoff=handoff,
            llm=llm,
            storage=storage,
        )
        print(f"[Version]          v{draft.version}")
        print(f"[Template Used]    {draft.template_id_used}")
        print(f"[Word Count]       {draft.verifier_report.word_count} / 149 max")
        print(f"[Verifier Passed]  {draft.verifier_report.passed} (Escalated: {draft.escalated})")
        print(f"[Subject]          {draft.subject}")
        print(f"\n[Email Body]\n{draft.body}")
        if draft.verifier_report.violations:
            print(f"\n[Violations]       {draft.verifier_report.violations}")

        if refine_message and draft.version >= 1:
            print(f"\n--- Refining Email: '{refine_message}' ---")
            res = await refine_email(
                user_id=user_id,
                job_id=job_id,
                contact_id=contact_id,
                message=refine_message,
                llm=llm,
                storage=storage,
            )
            print(f"[Intent]           {res.intent.value}")
            print(f"[Active Version]   v{res.current_version}")
            print(f"[Reply]            {res.reply}")
            if res.diff_text:
                print(f"\n[Diff]\n{res.diff_text}")
            elif res.draft:
                print(f"[Word Count]       {res.draft.verifier_report.word_count} / 149 max")
                print(f"[Subject]          {res.draft.subject}")
                print(f"\n[Updated Body]\n{res.draft.body}")
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        print(f"\n[UI Action: {exc.ui_action}] {exc}", file=sys.stderr)
        return 2
    except GroqAdapterError as exc:
        print(f"\n[Groq API Connection Error] {exc}", file=sys.stderr)
        print("Tip: Run offline with `--mock` to test without live Groq calls.", file=sys.stderr)
        return 2
    print()
    return 0


async def _run_dag_cli(
    llm: LLMClient,
    storage: StorageContainer,
    target: str,
    *,
    user_id: str = "cli-user",
    approve_demo: bool = False,
) -> int:
    """Run S8 Full Application DAG (S3 -> [S4||S5||S6] -> S7 -> HITL checkpoint)."""
    raw_input = target.strip()
    url = raw_input
    raw_html_override: str | None = None

    candidate_path = Path(raw_input)
    if not raw_input.startswith(("http://", "https://")):
        if candidate_path.is_file():
            raw_html_override = candidate_path.read_text(encoding="utf-8")
            url = f"https://local.fixture/{candidate_path.name}"
        else:
            raw_html_override = f"<div>{raw_input}</div>"
            digest = hashlib.sha256(raw_input.encode("utf-8")).hexdigest()[:10]
            url = f"https://cli.inline/{digest}"

    print("\n=== S8 Full Application DAG ===")
    print(f"[Source]           {url}")
    print(f"[User]             {user_id}")
    try:
        cp = await run_application_dag(
            DAGRunRequest(
                user_id=user_id,
                url=url,
                raw_html_override=raw_html_override,
            ),
            llm=llm,
            storage=storage,
        )
        print(f"[Thread ID]        {cp.thread_id}")
        print(f"[Job ID]           {cp.job_id}")
        print(f"[DAG Status]       {cp.status.value}")
        if cp.job_result is not None:
            print(
                f"[S3 Job Finder]    {cp.job_result.status.value} "
                f"(Match: {cp.job_result.match_score}%)"
            )
        if cp.contact_list is not None:
            print(
                f"[S5 Networker]     {cp.contact_list.total_found} contacts "
                f"(Selected: {cp.selected_contact_id})"
            )
        if cp.resume_artifact is not None:
            print(
                f"[S4 Resume]        v{cp.resume_artifact.version} "
                f"(Verified: {cp.resume_artifact.verifier_report.passed})"
            )
        if cp.company_brief is not None:
            print(
                f"[S6 Research]      {cp.company_brief.status.value} "
                f"(Sources: {len(cp.company_brief.source_urls)})"
            )
        if cp.email_draft is not None:
            print(
                f"[S7 Email]         v{cp.email_draft.version} "
                f"({cp.email_draft.verifier_report.word_count} words, "
                f"Verified: {cp.email_draft.verifier_report.passed})"
            )
        if cp.branch_errors:
            print(f"[Branch Errors]    {cp.branch_errors}")

        if (
            approve_demo
            and cp.status == DAGStatus.AWAITING_APPROVAL
            and cp.resume_artifact is not None
            and cp.email_draft is not None
            and cp.email_draft.version >= 1
        ):
            secret = get_settings().approval_hmac_secret
            signed = sign_approval_payload(
                secret_key=secret,
                thread_id=cp.thread_id,
                user_id=user_id,
                job_id=cp.job_id,
                contact_id=cp.selected_contact_id,
                resume_version=cp.resume_artifact.version,
                email_version=cp.email_draft.version,
                nonce=f"cli-nonce-{cp.thread_id[-6:]}",
            )
            res1 = await approve_dag_thread(signed, storage=storage, approval_secret=secret)
            res2 = await approve_dag_thread(signed, storage=storage, approval_secret=secret)
            queued = await storage.approval_queue.list_events()
            print(f"\n[HITL Approval]    {res1.status.value} (Event: {res1.event.event_id})")
            print(f"[Signed Token]     tool={res1.event.approval_token.tool_name}")
            print(
                f"[Idempotency]      already_approved={res2.already_approved} "
                f"(Queued Events: {len(queued)})"
            )
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        print(f"\n[UI Action: {exc.ui_action}] {exc}", file=sys.stderr)
        return 2
    except GroqAdapterError as exc:
        print(f"\n[Groq API Connection Error] {exc}", file=sys.stderr)
        print("Tip: Run offline with `--mock` to test without live Groq calls.", file=sys.stderr)
        return 2
    print()
    return 0


async def _run_stream_cli(
    llm: LLMClient,
    storage: StorageContainer,
    target: str,
    *,
    user_id: str = "cli-user",
) -> int:
    """Stream live ordered S9 SSE DAG progress events to the terminal."""
    raw_input = target.strip()
    url = raw_input
    raw_html_override: str | None = None

    candidate_path = Path(raw_input)
    if not raw_input.startswith(("http://", "https://")):
        if candidate_path.is_file():
            raw_html_override = candidate_path.read_text(encoding="utf-8")
            url = f"https://local.fixture/{candidate_path.name}"
        else:
            raw_html_override = f"<div>{raw_input}</div>"
            digest = hashlib.sha256(raw_input.encode("utf-8")).hexdigest()[:10]
            url = f"https://cli.inline/{digest}"

    print("\n=== S9 Live SSE DAG Stream ===")
    print(f"[Source] {url} | [User] {user_id}\n")

    async def _print_event(evt: DAGProgressEvent) -> None:
        print(f"  [#{evt.seq:02d}] {evt.stage:<28} ({evt.status}) — {evt.message}")

    try:
        cp = await run_application_dag(
            DAGRunRequest(
                user_id=user_id,
                url=url,
                raw_html_override=raw_html_override,
            ),
            llm=llm,
            storage=storage,
            on_event=_print_event,
        )
        print(f"\n[Checkpoint] thread_id={cp.thread_id} status={cp.status.value}\n")
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        print(f"\n[UI Action: {exc.ui_action}] {exc}", file=sys.stderr)
        return 2
    except GroqAdapterError as exc:
        print(f"\n[Groq API Connection Error] {exc}", file=sys.stderr)
        print("Tip: Run offline with `--mock` to test without live Groq calls.", file=sys.stderr)
        return 2
    return 0


class _QuietFormHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        _ = (format, args)


async def _run_dry_run_cli(
    llm: LLMClient,
    storage: StorageContainer,
    target: str,
    *,
    form_file: str = "tests/fixtures/forms/sample_ats_form.html",
    user_id: str = "cli-user",
) -> int:
    """Run S8 DAG -> HITL Approve -> S10 Playwright Worker (Dry Run, submit disabled)."""
    form_path = Path(form_file).resolve()
    if not form_path.is_file():
        print(f"Error: fixture form file not found: {form_file}", file=sys.stderr)
        return 1

    raw_input = target.strip()
    url = raw_input
    raw_html_override: str | None = None
    candidate_path = Path(raw_input)
    if not raw_input.startswith(("http://", "https://")):
        if candidate_path.is_file():
            raw_html_override = candidate_path.read_text(encoding="utf-8")
            url = f"https://local.fixture/{candidate_path.name}"
        else:
            raw_html_override = f"<div>{raw_input}</div>"
            digest = hashlib.sha256(raw_input.encode("utf-8")).hexdigest()[:10]
            url = f"https://cli.inline/{digest}"

    print("\n=== S10 Playwright Worker (Dry Run) ===")
    try:
        cp = await run_application_dag(
            DAGRunRequest(user_id=user_id, url=url, raw_html_override=raw_html_override),
            llm=llm,
            storage=storage,
        )
        if (
            cp.status != DAGStatus.AWAITING_APPROVAL
            or cp.resume_artifact is None
            or cp.email_draft is None
        ):
            print(f"[DAG Status]       {cp.status.value} (cannot proceed to worker)")
            return 1

        secret = get_settings().approval_hmac_secret
        signed = sign_approval_payload(
            secret_key=secret,
            thread_id=cp.thread_id,
            user_id=user_id,
            job_id=cp.job_id,
            contact_id=cp.selected_contact_id,
            resume_version=cp.resume_artifact.version,
            email_version=cp.email_draft.version,
            nonce=f"dryrun-{cp.thread_id[-6:]}",
        )
        await approve_dag_thread(signed, storage=storage, approval_secret=secret)

        handler = partial(_QuietFormHandler, directory=str(form_path.parent))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = server.server_address[1]
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()
        try:
            served_url = f"http://127.0.0.1:{port}/{form_path.name}"
            results = await consume_approval_queue_dry_run(
                storage=storage,
                driver_factory=LocalFixtureBrowserDriver,
                target_url_override=served_url,
                approval_secret=secret,
            )
        finally:
            server.shutdown()
            server.server_close()

        for res in results:
            print(f"[Target Form]      {res.target_url}")
            print(f"[Worker Status]    {res.status.value}")
            print(f"[Submit Clicked]   {res.submit_clicked}")
            print(f"[Manual Fallback]  {res.manual_fallback_required}")
            print(f"[PDF Uploaded]     {res.uploaded_pdf_bytes} bytes via read-only SAS")
            print(f"[Filled Fields]    {', '.join(sorted(res.filled_fields.keys()))}")
            print(f"[Screenshot URI]   {res.screenshot_blob_url}")
            if res.error_reason:
                print(f"[Error Reason]     {res.error_reason}")
        print()
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        print(f"\n[UI Action: {exc.ui_action}] {exc}", file=sys.stderr)
        return 2
    except GroqAdapterError as exc:
        print(f"\n[Groq API Connection Error] {exc}", file=sys.stderr)
        print("Tip: Run offline with `--mock` to test without live Groq calls.", file=sys.stderr)
        return 2
    return 0


async def _run_submit_sandbox_cli(
    llm: LLMClient,
    storage: StorageContainer,
    target: str,
    *,
    form_file: str = "tests/fixtures/forms/sample_ats_form.html",
    user_id: str = "cli-user",
    enable_real_submit: bool = False,
    confirm: bool = False,
    simulate_unverified: bool = False,
) -> int:
    """Run S11 Real-Submit Worker against a local HTTP sandbox ATS server."""
    form_path = Path(form_file).resolve()
    if not form_path.is_file():
        print(f"Error: fixture form file not found: {form_file}", file=sys.stderr)
        return 1
    form_html = form_path.read_text(encoding="utf-8")

    raw_input = target.strip()
    url = raw_input
    raw_html_override: str | None = None
    candidate_path = Path(raw_input)
    if not raw_input.startswith(("http://", "https://")):
        if candidate_path.is_file():
            raw_html_override = candidate_path.read_text(encoding="utf-8")
            url = f"https://local.fixture/{candidate_path.name}"
        else:
            raw_html_override = f"<div>{raw_input}</div>"
            digest = hashlib.sha256(raw_input.encode("utf-8")).hexdigest()[:10]
            url = f"https://cli.inline/{digest}"

    print("\n=== S11 Playwright Worker (Sandbox Real Submit) ===")
    try:
        cp = await run_application_dag(
            DAGRunRequest(user_id=user_id, url=url, raw_html_override=raw_html_override),
            llm=llm,
            storage=storage,
        )
        if (
            cp.status != DAGStatus.AWAITING_APPROVAL
            or cp.resume_artifact is None
            or cp.email_draft is None
        ):
            print(f"[DAG Status]       {cp.status.value} (cannot proceed)")
            return 1

        secret = get_settings().approval_hmac_secret
        signed = sign_approval_payload(
            secret_key=secret,
            thread_id=cp.thread_id,
            user_id=user_id,
            job_id=cp.job_id,
            contact_id=cp.selected_contact_id,
            resume_version=cp.resume_artifact.version,
            email_version=cp.email_draft.version,
            nonce=f"sbx-{cp.thread_id[-6:]}",
        )
        approve_res = await approve_dag_thread(signed, storage=storage, approval_secret=secret)

        class _CLISandboxHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                _ = (format, args)

            def do_GET(self) -> None:
                if self.path.startswith("/confirmation"):
                    body = (
                        b"<html><body><h1>Thank you for applying!</h1>"
                        b"<p>Application received. Confirmation ID: SBX-CLI-2026</p></body></html>"
                    )
                else:
                    body = form_html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                if simulate_unverified:
                    body = (
                        "<html><body><h1>Something went wrong</h1>"
                        "<p>Submission failed — please try again.</p></body></html>"
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(303)
                    self.send_header("Location", "/confirmation")
                    self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), _CLISandboxHandler)
        port = server.server_address[1]
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()
        controls = WorkerSafetyControls(daily_application_cap=get_settings().daily_application_cap)
        try:
            res = await execute_real_submit(
                approve_res.event,
                target_url=f"http://127.0.0.1:{port}/apply",
                storage=storage,
                driver=LocalSandboxBrowserDriver(),
                controls=controls,
                approval_secret=secret,
                enable_real_submit=enable_real_submit,
                per_application_confirmed=confirm,
            )
        finally:
            server.shutdown()
            server.server_close()

        print(f"[Worker Status]    {res.status.value}")
        print(f"[Submit Clicked]   {res.submit_clicked}")
        if res.verification is not None:
            print(f"[Verified]         {res.verification.verified}")
            print(f"[Final URL]        {res.verification.final_url}")
            if res.verification.confirmation_text:
                print(f"[Confirmation]     {res.verification.confirmation_text}")
        if res.dashboard_alert is not None:
            print(
                f"[Dashboard Alert]  [{res.dashboard_alert.severity}] "
                f"{res.dashboard_alert.code}: {res.dashboard_alert.message}"
            )
        print(
            f"[Daily Cap Used]   {controls.today_count(user_id)} / {controls.daily_application_cap}"
        )
        print(f"[Screenshot URI]   {res.screenshot_blob_url}\n")
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        print(f"\n[UI Action: {exc.ui_action}] {exc}", file=sys.stderr)
        return 2
    except GroqAdapterError as exc:
        print(f"\n[Groq API Connection Error] {exc}", file=sys.stderr)
        print("Tip: Run offline with `--mock` to test without live Groq calls.", file=sys.stderr)
        return 2
    except PermissionError as exc:
        print(f"\n[Safety Gate Blocked] {exc}\n", file=sys.stderr)
        return 3
    return 0


async def _run_load_test_cli(
    llm: LLMClient,
    *,
    concurrency: int = 10,
    user_id: str = "cli-load",
) -> int:
    """Run S12 concurrent DAG load test and report throughput, latency, and cost-per-run."""
    fixture_html = Path("tests/fixtures/jobs/valid_job.html").read_text(encoding="utf-8")
    t0 = time.perf_counter()

    async def _one(idx: int) -> tuple[bool, float, float, int]:
        st = build_in_memory_storage()
        uid = f"{user_id}-{idx}"
        await seed_user_data(
            user_id=uid,
            profile_repo=st.profile_repo,
            blob_store=st.blob_store,
            vector_store=st.vector_store,
        )
        cp = await run_application_dag(
            DAGRunRequest(
                user_id=uid,
                url=f"https://load.local/job-{idx}",
                raw_html_override=fixture_html,
            ),
            llm=llm,
            storage=st,
        )
        tr = st.trace_store.get(cp.thread_id)
        ok = cp.status == DAGStatus.AWAITING_APPROVAL and tr is not None
        return (
            ok,
            tr.total_duration_ms if tr else 0.0,
            tr.total_estimated_cost_usd if tr else 0.0,
            tr.total_tokens if tr else 0,
        )

    outcomes = await asyncio.gather(*(_one(i) for i in range(max(1, concurrency))))
    wall_ms = (time.perf_counter() - t0) * 1000.0
    ok_count = sum(1 for ok, _, _, _ in outcomes if ok)
    durations = sorted(d for _, d, _, _ in outcomes)
    avg_cost = sum(c for _, _, c, _ in outcomes) / len(outcomes)
    avg_tokens = sum(t for _, _, _, t in outcomes) // len(outcomes)
    p95 = durations[min(len(durations) - 1, int(len(durations) * 0.95))]

    print("\n=== S12 DAG Concurrent Load Test ===")
    print(f"[Concurrency]      {concurrency}")
    print(f"[Success Rate]     {ok_count} / {concurrency}")
    print(f"[Wall Time]        {wall_ms:.1f} ms")
    print(f"[P95 Run Latency]  {p95:.2f} ms")
    print(f"[Avg Tokens / Run] {avg_tokens}")
    print(f"[Avg Cost / Run]   ${avg_cost:.6f} USD\n")
    return 0 if ok_count == concurrency else 1


async def _run_backup_drill_cli(
    llm: LLMClient,
    storage: StorageContainer,
    *,
    user_id: str = "cli-drill",
) -> int:
    """Run S12 checksummed backup export, clean-container restore, and retention check."""
    fixture_html = Path("tests/fixtures/jobs/valid_job.html").read_text(encoding="utf-8")
    cp = await run_application_dag(
        DAGRunRequest(
            user_id=user_id,
            url="https://drill.local/job-backup",
            raw_html_override=fixture_html,
        ),
        llm=llm,
        storage=storage,
    )
    resume_sid = build_resume_session_id(user_id, cp.job_id)
    email_sid = build_email_session_id(user_id, cp.job_id, cp.selected_contact_id)

    snapshot = await export_storage_backup(
        storage,
        user_ids=[user_id],
        thread_ids=[cp.thread_id],
        session_ids=[resume_sid, email_sid],
    )
    dst = build_in_memory_storage()
    report = await restore_storage_backup(snapshot, dst)
    restored_cp = await dst.thread_store.get_checkpoint(cp.thread_id)
    retention = verify_storage_retention_config(dst)
    parity_ok = restored_cp is not None and restored_cp.get("job_id") == cp.job_id

    print("\n=== S12 Storage Backup & Restore Drill ===")
    print(f"[SHA-256 Checksum] {snapshot.sha256_checksum[:24]}...")
    print(f"[Checksum Valid]   {report.verified_checksum}")
    print(
        f"[Restored Counts]  profiles={report.restored_profiles}, "
        f"apps={report.restored_applications}, threads={report.restored_threads}, "
        f"sessions={report.restored_sessions}"
    )
    print(f"[Retention Audit]  compliant={retention.compliant}")
    print(f"[Restore Parity]   {'PASS' if parity_ok else 'FAIL'}\n")
    return 0 if (parity_ok and retention.compliant) else 1


async def _run_interactive(
    llm: LLMClient,
    storage: StorageContainer,
    initial_role: AgentRole,
) -> int:
    current_role = initial_role
    print("\n=== MINT Interactive Agent CLI ===")
    print("Commands:")
    print("  /roles                  List all AgentRoles and Groq models")
    print("  /role <role_name>       Switch active AgentRole (e.g. /role analytical_reasoner)")
    print("  /system                 Show the active AgentRole's system prompt")
    print("  /shield <text>          Test PII/credential redaction locally")
    print("  /extract <job_text>     Run S2 structured Pydantic job preview")
    print("  /job <url|file|text>    Run S3 Job Finder (scrape + JobSpec + CV score + dedupe)")
    print("  /resume <job_text>      Run S4 Resume Customizer (draft v1 from CV chunks + PDF)")
    print("  /resume-refine <msg>    Refine active S4 Resume (edit / question / revert / compare)")
    print("  /networker <co> | <role> Run S5 Networker (discover + rank + dedupe contacts)")
    print("  /research <co> | <role> Run S6 Company Research (size, turnover, fresher pkg, stack)")
    print("  /email <name> | <co> | <role> Run S7 Email Customizer (draft v1, <150 words, CTA)")
    print("  /email-refine <msg>     Refine active S7 Email (edit / question / revert / compare)")
    print("  /run <url|file|text>    Run S8 Full DAG (S3 -> [S4||S5||S6] -> S7 -> HITL gate)")
    print("  /quit                   Exit interactive session")
    active_email_contact_id = "alexchen:knorr-bremse"
    print(f"\nActive role: {current_role.value} ({ROLE_MODEL_ROUTES[current_role].primary})")
    print(f"System prompt: {get_role_system_prompt(current_role)}")

    while True:
        try:
            line = input(f"\nmint ({current_role.value})> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            return 0

        if not line:
            continue
        if line in ("/quit", "/exit", "exit", "quit"):
            print("Exiting.")
            return 0
        if line == "/roles":
            _print_roles()
            continue
        if line == "/system":
            _print_system_prompt(current_role)
            continue
        if line.startswith("/role "):
            target = line.split(" ", 1)[1].strip()
            try:
                current_role = AgentRole(target)
                print(
                    f"Switched to {current_role.value} "
                    f"(Primary: {ROLE_MODEL_ROUTES[current_role].primary})"
                )
                print(f"System prompt: {get_role_system_prompt(current_role)}")
            except ValueError:
                valid = ", ".join(r.value for r in AgentRole)
                print(f"Unknown role '{target}'. Valid roles: {valid}")
            continue
        if line.startswith("/shield "):
            _print_shield(line.split(" ", 1)[1])
            continue
        if line.startswith("/extract "):
            await _run_extract(llm, line.split(" ", 1)[1], current_role)
            continue
        if line.startswith("/job "):
            await _run_job_finder_cli(llm, storage, line.split(" ", 1)[1])
            continue
        if line.startswith("/resume "):
            await _run_resume_cli(llm, storage, line.split(" ", 1)[1])
            continue
        if line.startswith("/resume-refine "):
            msg = line.split(" ", 1)[1]
            res = await refine_resume(
                user_id="cli-user",
                job_id="job-cli",
                message=msg,
                llm=llm,
                storage=storage,
            )
            print(f"\n[Intent: {res.intent.value} | Active Version: v{res.current_version}]")
            print(res.reply)
            if res.diff_text:
                print(f"\n{res.diff_text}\n")
            elif res.artifact:
                print(json.dumps(res.artifact.draft.model_dump(mode="json"), indent=2))
            continue
        if line.startswith("/networker "):
            raw_arg = line.split(" ", 1)[1].strip()
            if "|" in raw_arg:
                comp_part, role_part = [p.strip() for p in raw_arg.split("|", 1)]
            else:
                comp_part, role_part = raw_arg, "Senior AI Engineer"
            await _run_networker_cli(llm, storage, role_part, company=comp_part)
            continue
        if line.startswith("/research "):
            raw_arg = line.split(" ", 1)[1].strip()
            if "|" in raw_arg:
                comp_part, role_part = [p.strip() for p in raw_arg.split("|", 1)]
            else:
                comp_part, role_part = raw_arg, ""
            await _run_company_research_cli(llm, storage, comp_part, role_context=role_part)
            continue
        if line.startswith("/email "):
            parts = [p.strip() for p in line.split(" ", 1)[1].split("|")]
            c_name = parts[0] if parts and parts[0] else "Alex Chen"
            c_comp = parts[1] if len(parts) > 1 and parts[1] else "Knorr-Bremse"
            c_role = parts[2] if len(parts) > 2 and parts[2] else "Agentic AI Platform Engineer"
            active_email_contact_id = (
                f"{c_name.lower().replace(' ', '')}:{c_comp.lower().replace(' ', '')}"
            )
            await _run_email_cli(llm, storage, c_name, company=c_comp, role=c_role)
            continue
        if line.startswith("/email-refine "):
            msg = line.split(" ", 1)[1]
            res_email = await refine_email(
                user_id="cli-user",
                job_id="job-cli",
                contact_id=active_email_contact_id,
                message=msg,
                llm=llm,
                storage=storage,
            )
            print(
                f"\n[Intent: {res_email.intent.value} | "
                f"Active Version: v{res_email.current_version}]"
            )
            print(res_email.reply)
            if res_email.diff_text:
                print(f"\n{res_email.diff_text}\n")
            elif res_email.draft:
                print(f"Subject: {res_email.draft.subject}\n\n{res_email.draft.body}\n")
            continue
        if line.startswith("/run "):
            await _run_dag_cli(llm, storage, line.split(" ", 1)[1].strip())
            continue

        await _run_prompt(llm, line, current_role)


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="MINT Job Hunt AI — CLI for testing guardrails, LLM roles, and agents.",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="Optional BYOK Groq API key override for this command.",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Run offline in mock mode without calling live Groq APIs.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("roles", help="Show AgentRole -> Groq model routing table.")

    shield_p = sub.add_parser("shield", help="Test PII & secret redaction on a string.")
    shield_p.add_argument("text", help="Input string containing emails/phones/secrets.")

    role_choices = [r.value for r in AgentRole]

    prompt_p = sub.add_parser("prompt", help="Send a prompt through shield() to a Groq role.")
    prompt_p.add_argument("text", help="Prompt text to send.")
    prompt_p.add_argument(
        "--role",
        default=AgentRole.LIGHTWEIGHT_PARSER.value,
        choices=role_choices,
        help="AgentRole bucket to route to.",
    )

    extract_p = sub.add_parser(
        "extract",
        help="Extract a validated Pydantic CLIJobPreview object from raw job text.",
    )
    extract_p.add_argument("text", help="Raw job posting text.")
    extract_p.add_argument(
        "--role",
        default=AgentRole.LIGHTWEIGHT_PARSER.value,
        choices=role_choices,
        help="AgentRole bucket to route to.",
    )

    jf_p = sub.add_parser(
        "job-finder",
        help="Run the S3 Job Finder Agent on a URL, HTML fixture path, or raw job snippet.",
    )
    jf_p.add_argument("target", help="Job URL, local HTML file path, or raw job description text.")
    jf_p.add_argument(
        "--user-id",
        default="cli-user",
        help="User ID to score and deduplicate against.",
    )
    jf_p.add_argument(
        "--mock",
        dest="sub_mock",
        action="store_true",
        default=False,
        help="Run offline in mock mode without calling live Groq APIs.",
    )

    res_p = sub.add_parser(
        "resume",
        help="Run the S4 Resume Customizer Agent to draft (and optionally refine) a resume.",
    )
    res_p.add_argument("job_text", help="Target job title/description to tailor the CV for.")
    res_p.add_argument(
        "--refine",
        default=None,
        help="Optional conversational refinement message to apply on top of v1.",
    )
    res_p.add_argument("--user-id", default="cli-user", help="User ID.")
    res_p.add_argument(
        "--resume-file",
        default=None,
        help="Path to resume docx to seed before customizing.",
    )
    res_p.add_argument(
        "--mock",
        dest="sub_mock",
        action="store_true",
        default=False,
        help="Run offline in mock mode without calling live Groq APIs.",
    )

    seed_p = sub.add_parser(
        "seed-resume",
        help="Parse and seed a DOCX resume into the profile and vector store.",
    )
    seed_p.add_argument(
        "--file",
        default="Tanishka_Nagawade_Resume_Updated.docx",
        help="Path to the resume DOCX file.",
    )
    seed_p.add_argument("--user-id", default="tanishka", help="Target user ID.")

    net_p = sub.add_parser(
        "networker",
        help="Run the S5 Networker Agent to discover and rank recruiters/hiring managers.",
    )
    net_p.add_argument("target", help="Job title or target focus area.")
    net_p.add_argument("--company", default="Acme AI", help="Company name to search contacts at.")
    net_p.add_argument("--top-n", type=int, default=4, help="Number of contacts to return.")
    net_p.add_argument("--user-id", default="cli-user", help="User ID.")
    net_p.add_argument(
        "--mock",
        dest="sub_mock",
        action="store_true",
        default=False,
        help="Run offline in mock mode without calling live Groq APIs.",
    )

    res_co_p = sub.add_parser(
        "research",
        help="Run the S6 Company Research Agent to generate a source-grounded CompanyBrief.",
    )
    res_co_p.add_argument("company", help="Target company name to research.")
    res_co_p.add_argument(
        "--role-context",
        default="",
        help="Optional target role context to focus engineering research.",
    )
    res_co_p.add_argument(
        "--force-refresh",
        action="store_true",
        default=False,
        help="Bypass the 7-day cross-user CompanyBrief cache.",
    )
    res_co_p.add_argument(
        "--mock",
        dest="sub_mock",
        action="store_true",
        default=False,
        help="Run offline in mock mode without calling live Groq APIs.",
    )

    email_p = sub.add_parser(
        "email",
        help="Run the S7 Email Customizer Agent to draft and refine an outreach email.",
    )
    email_p.add_argument("contact_name", help="Target recipient full name (e.g. 'Alex Chen').")
    email_p.add_argument("--company", default="Knorr-Bremse", help="Target company name.")
    email_p.add_argument(
        "--role",
        default="Agentic AI Platform Engineer",
        help="Target job title.",
    )
    email_p.add_argument(
        "--contact-role",
        default="hiring_manager",
        choices=["hiring_manager", "recruiter", "team_lead", "peer"],
        help="Recipient role category for outreach template matching.",
    )
    email_p.add_argument(
        "--refine",
        default=None,
        help="Optional conversational refinement message to apply on top of v1.",
    )
    email_p.add_argument("--user-id", default="cli-user", help="User ID.")
    email_p.add_argument(
        "--mock",
        dest="sub_mock",
        action="store_true",
        default=False,
        help="Run offline in mock mode without calling live Groq APIs.",
    )

    run_p = sub.add_parser(
        "run",
        help="Run the S8 Full Application DAG (S3 -> [S4||S5||S6] -> S7 -> HITL gate).",
    )
    run_p.add_argument("target", help="Job URL, local HTML fixture path, or raw job text.")
    run_p.add_argument("--user-id", default="cli-user", help="User ID.")
    run_p.add_argument(
        "--approve-demo",
        action="store_true",
        default=False,
        help="Sign an HMAC approval payload and verify idempotent HITL approval.",
    )
    run_p.add_argument(
        "--mock",
        dest="sub_mock",
        action="store_true",
        default=False,
        help="Run offline in mock mode without calling live Groq APIs.",
    )

    stream_p = sub.add_parser(
        "stream",
        help="Stream live ordered S9 SSE DAG progress events to the terminal.",
    )
    stream_p.add_argument("target", help="Job URL, local HTML fixture path, or raw job text.")
    stream_p.add_argument("--user-id", default="cli-user", help="User ID.")
    stream_p.add_argument(
        "--mock",
        dest="sub_mock",
        action="store_true",
        default=False,
        help="Run offline in mock mode without calling live Groq APIs.",
    )

    oa_p = sub.add_parser(
        "openapi",
        help="Print or write the frozen S9 OpenAPI 3.x specification JSON.",
    )
    oa_p.add_argument(
        "--output",
        default=None,
        help="Optional file path to write frozen OpenAPI JSON (e.g. docs/openapi.json).",
    )

    dr_p = sub.add_parser(
        "dry-run",
        help="Run S10 Playwright Worker (Dry Run, submit disabled) on a local ATS fixture form.",
    )
    dr_p.add_argument("target", help="Job URL, local HTML fixture path, or raw job text.")
    dr_p.add_argument(
        "--form-file",
        default="tests/fixtures/forms/sample_ats_form.html",
        help="Path to local HTML ATS form fixture to serve and fill.",
    )
    dr_p.add_argument("--user-id", default="cli-user", help="User ID.")
    dr_p.add_argument(
        "--mock",
        dest="sub_mock",
        action="store_true",
        default=False,
        help="Run offline in mock mode without calling live Groq APIs.",
    )

    sbx_p = sub.add_parser(
        "submit-sandbox",
        help="Run S11 Real-Submit Worker against a local HTTP sandbox ATS server.",
    )
    sbx_p.add_argument("target", help="Job URL, local HTML fixture path, or raw job text.")
    sbx_p.add_argument(
        "--form-file",
        default="tests/fixtures/forms/sample_ats_form.html",
        help="Path to local HTML ATS form fixture served by the sandbox.",
    )
    sbx_p.add_argument("--user-id", default="cli-user", help="User ID.")
    sbx_p.add_argument(
        "--enable-real-submit",
        action="store_true",
        default=False,
        help="Explicitly enable real submit feature flag for this sandbox run.",
    )
    sbx_p.add_argument(
        "--confirm",
        action="store_true",
        default=False,
        help="Explicit per-application human confirmation.",
    )
    sbx_p.add_argument(
        "--simulate-unverified",
        action="store_true",
        default=False,
        help="Make the sandbox return an error page to verify FAILED + DashboardAlert.",
    )
    sbx_p.add_argument(
        "--mock",
        dest="sub_mock",
        action="store_true",
        default=False,
        help="Run offline in mock mode without calling live Groq APIs.",
    )

    lt_p = sub.add_parser(
        "load-test",
        help="Run S12 concurrent DAG load test and print latency & cost-per-run.",
    )
    lt_p.add_argument("--concurrency", type=int, default=10, help="Number of concurrent DAG runs.")
    lt_p.add_argument("--user-id", default="cli-load", help="Base user ID prefix.")
    lt_p.add_argument(
        "--mock",
        dest="sub_mock",
        action="store_true",
        default=False,
        help="Run offline in mock mode without calling live Groq APIs.",
    )

    bd_p = sub.add_parser(
        "backup-drill",
        help="Run S12 checksummed Cosmos/storage backup, clean restore, and retention audit.",
    )
    bd_p.add_argument("--user-id", default="cli-drill", help="User ID for drill.")
    bd_p.add_argument(
        "--mock",
        dest="sub_mock",
        action="store_true",
        default=False,
        help="Run offline in mock mode without calling live Groq APIs.",
    )

    inter_p = sub.add_parser("interactive", help="Start an interactive REPL session.")
    inter_p.add_argument(
        "--role",
        default=AgentRole.LIGHTWEIGHT_PARSER.value,
        choices=role_choices,
        help="Initial AgentRole bucket.",
    )
    return parser


async def async_main(
    argv: Sequence[str] | None = None,
    *,
    llm_override: LLMClient | None = None,
    storage_override: StorageContainer | None = None,
) -> int:
    """Async entrypoint for CLI execution and unit testing."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "roles":
        _print_roles()
        return 0

    if args.command == "shield":
        _print_shield(args.text)
        return 0

    if args.command == "openapi":
        from app.main import create_app

        app_instance = create_app(
            storage=build_in_memory_storage(),
            llm=MockAgentLLM(),
        )
        if args.output:
            written = write_openapi_schema(app_instance, Path(args.output))
            print(f"Wrote frozen OpenAPI specification to {written}")
        else:
            print(json.dumps(export_openapi_schema(app_instance), indent=2, sort_keys=True))
        return 0

    llm: LLMClient
    if getattr(args, "mock", False) or getattr(args, "sub_mock", False):
        llm = MockAgentLLM()
    else:
        llm = llm_override or _build_default_llm(args.api_key)
    storage = storage_override or build_in_memory_storage()

    if args.command == "seed-resume":
        target_file = Path(args.file)
        if not target_file.is_file():
            print(f"Error: file not found: {args.file}", file=sys.stderr)
            return 1
        uri = await seed_user_data(
            user_id=args.user_id,
            profile_repo=storage.profile_repo,
            blob_store=storage.blob_store,
            vector_store=storage.vector_store,
            resume_path=target_file,
        )
        profile = await storage.profile_repo.get(args.user_id)
        chunks = await storage.vector_store.search(args.user_id, "AI Python Agentic", top_k=20)
        print("\n[Seeded Core Resume Successfully]")
        print(f"User ID:        {args.user_id}")
        print(f"Candidate Name: {profile.full_name if profile else 'Unknown'}")
        print(f"Email:          {profile.email if profile else 'Unknown'}")
        print(f"Phone:          {profile.phone if profile else 'Unknown'}")
        print(f"Location:       {profile.location if profile else 'Unknown'}")
        print(f"Master Blob:    {uri}")
        print(f"Total Chunks:   {len(chunks)}\n")
        return 0

    active_user_id = getattr(args, "user_id", "cli-user")
    cli_resume_path = getattr(args, "resume_file", None)
    settings = get_settings()
    if cli_resume_path is None and (
        active_user_id == "tanishka"
        or (Path(settings.core_resume_path).is_file() and active_user_id != "cli-user")
    ):
        cli_resume_path = settings.core_resume_path

    await seed_user_data(
        user_id=active_user_id,
        profile_repo=storage.profile_repo,
        blob_store=storage.blob_store,
        vector_store=storage.vector_store,
        resume_path=cli_resume_path,
    )

    if args.command == "job-finder":
        return await _run_job_finder_cli(llm, storage, args.target, user_id=args.user_id)

    if args.command == "resume":
        return await _run_resume_cli(
            llm,
            storage,
            args.job_text,
            user_id=args.user_id,
            refine_message=args.refine,
        )

    if args.command == "networker":
        return await _run_networker_cli(
            llm,
            storage,
            args.target,
            user_id=args.user_id,
            company=args.company,
            top_n=args.top_n,
        )

    if args.command == "research":
        return await _run_company_research_cli(
            llm,
            storage,
            args.company,
            role_context=args.role_context,
            force_refresh=args.force_refresh,
        )

    if args.command == "email":
        return await _run_email_cli(
            llm,
            storage,
            args.contact_name,
            company=args.company,
            role=args.role,
            contact_role=args.contact_role,
            user_id=args.user_id,
            refine_message=args.refine,
        )

    if args.command == "run":
        return await _run_dag_cli(
            llm,
            storage,
            args.target,
            user_id=args.user_id,
            approve_demo=args.approve_demo,
        )

    if args.command == "stream":
        return await _run_stream_cli(
            llm,
            storage,
            args.target,
            user_id=args.user_id,
        )

    if args.command == "dry-run":
        return await _run_dry_run_cli(
            llm,
            storage,
            args.target,
            form_file=args.form_file,
            user_id=args.user_id,
        )

    if args.command == "submit-sandbox":
        return await _run_submit_sandbox_cli(
            llm,
            storage,
            args.target,
            form_file=args.form_file,
            user_id=args.user_id,
            enable_real_submit=args.enable_real_submit,
            confirm=args.confirm,
            simulate_unverified=args.simulate_unverified,
        )

    if args.command == "load-test":
        return await _run_load_test_cli(
            llm,
            concurrency=args.concurrency,
            user_id=args.user_id,
        )

    if args.command == "backup-drill":
        return await _run_backup_drill_cli(
            llm,
            storage,
            user_id=args.user_id,
        )

    role = AgentRole(args.role)

    if args.command == "prompt":
        return await _run_prompt(llm, args.text, role)

    if args.command == "extract":
        return await _run_extract(llm, args.text, role)

    if args.command == "interactive":
        return await _run_interactive(llm, storage, role)

    return 1


def main() -> None:
    """Synchronous console_scripts entrypoint."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(asyncio.run(async_main()))


if __name__ == "__main__":
    main()
