"""Evaluation and integration tests for Resume Customizer with Tanishka's core resume."""

import json
from pathlib import Path

import pytest

from app.adapters.fakes.llm import FakeLLM
from app.agents.job_finder.schemas import JobSpec, RemotePolicy, SeniorityLevel
from app.agents.resume.graph import create_initial_resume, refine_resume
from app.agents.resume.renderer import inspect_pdf_bytes
from app.agents.resume.schemas import RefinementIntent, ResumeBullet, ResumeDraftContent
from app.agents.resume.verifier import verify_resume_draft
from app.cli import async_main
from app.core.container import build_in_memory_storage
from app.core.resume_parser import extract_docx_xml_paragraphs, parse_docx_resume
from app.core.seed import seed_core_resume, seed_user_data

DOCX_PATH = Path("Tanishka_Nagawade_Resume_Updated.docx")


def _draft_json(summary: str, bullets: list[tuple[str, list[str]]], skills: list[str]) -> str:
    return json.dumps(
        {
            "professional_summary": summary,
            "bullets": [{"text": text, "source_chunk_ids": cids} for text, cids in bullets],
            "highlighted_skills": skills,
        }
    )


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


@pytest.mark.unit
def test_parse_tanishka_docx_resume() -> None:
    """DOCX parser extracts Tanishka's contact info, sections, and structured CV chunks."""
    assert DOCX_PATH.is_file(), f"Expected core resume at {DOCX_PATH}"

    header_paras, body_paras = extract_docx_xml_paragraphs(DOCX_PATH)
    assert len(header_paras) >= 1
    assert len(body_paras) >= 20

    seed_input = parse_docx_resume(DOCX_PATH, user_id="tanishka")
    profile = seed_input.profile

    assert profile.user_id == "tanishka"
    assert profile.full_name == "Tanishka Nagawade"
    assert "tanishka.22311144@viit.ac.in" in profile.email
    assert "86985-10857" in profile.phone
    assert "Pune" in profile.location
    assert any("github.com/Tanishka712" in link for link in profile.links)
    assert any("linkedin.com/in/tanishka-nagawade" in link for link in profile.links)

    chunk_ids = {c.id for c in seed_input.chunks}
    assert "tanishka-summary" in chunk_ids
    assert "tanishka-knorr-agentic" in chunk_ids
    assert "tanishka-knorr-aspice" in chunk_ids
    assert "tanishka-unique-scraping" in chunk_ids
    assert "tanishka-zenith-rag" in chunk_ids
    assert "tanishka-project-whatsapp-crm" in chunk_ids
    assert "tanishka-project-mambamer" in chunk_ids
    assert "tanishka-achievements-iccmrai" in chunk_ids

    # Verify markdown format
    md_content = seed_input.master_resume_bytes.decode("utf-8")
    assert "# Tanishka Nagawade" in md_content
    assert "## Work Experience" in md_content
    assert "## Projects" in md_content
    assert "## Technical Skills" in md_content


@pytest.mark.unit
async def test_seed_tanishka_core_resume_and_vector_retrieval() -> None:
    """Seeding Tanishka's resume loads all chunks and enables semantic retrieval."""
    storage = build_in_memory_storage()
    blob_uri = await seed_core_resume(
        user_id="tanishka",
        profile_repo=storage.profile_repo,
        blob_store=storage.blob_store,
        vector_store=storage.vector_store,
        resume_path=DOCX_PATH,
    )
    assert "tanishka/master_resume.md" in blob_uri

    # Test retrieval for LangGraph / Agentic search
    agentic_chunks = await storage.vector_store.search(
        user_id="tanishka",
        query="LangGraph FastAPI WhatsApp agentic workflow with Postgres checkpoints",
        top_k=3,
    )
    agentic_ids = [c.id for c in agentic_chunks]
    assert "tanishka-project-whatsapp-crm" in agentic_ids

    # Test retrieval for Multimodal Deep Learning
    multimodal_chunks = await storage.vector_store.search(
        user_id="tanishka",
        query="PyTorch multimodal music emotion recognition DeBERTa Mamba",
        top_k=3,
    )
    multimodal_ids = [c.id for c in multimodal_chunks]
    assert "tanishka-project-mambamer" in multimodal_ids


@pytest.mark.unit
async def test_resume_customizer_initial_draft_agentic_ai() -> None:
    """Resume customizer generates a verified, single-page tailored PDF for an Agentic AI role."""
    storage = build_in_memory_storage()
    await seed_user_data(
        user_id="tanishka",
        profile_repo=storage.profile_repo,
        blob_store=storage.blob_store,
        vector_store=storage.vector_store,
        resume_path=DOCX_PATH,
    )

    fake_llm = FakeLLM(
        scripted_responses=[
            _draft_json(
                "Agentic AI Engineer skilled in LangGraph, Python, and deterministic verification.",
                [
                    (
                        "Engineered Agentic AI Solutions with deterministic verification at "
                        "Knorr-Bremse Steering R&D using modular LLM agents.",
                        ["tanishka-knorr-agentic"],
                    ),
                    (
                        "Built and deployed a WhatsApp AI agent CRM for construction teams "
                        "(10+ active users) using stateful LangGraph workflows and checkpoints.",
                        ["tanishka-project-whatsapp-crm"],
                    ),
                ],
                ["Python", "FastAPI", "LangGraph", "Supabase", "Agentic AI"],
            )
        ]
    )

    spec = JobSpec(
        title="Agentic AI Platform Engineer",
        company="Autonomous Systems Lab",
        location="Remote",
        remote_policy=RemotePolicy.REMOTE,
        seniority=SeniorityLevel.MID,
        required_skills=["LangGraph", "Python", "FastAPI", "Supabase", "Agentic AI"],
        responsibilities=[
            "Architect stateful multi-agent workflows with LangGraph and checkpoints",
            "Implement deterministic verification guardrails for LLM agent actions",
        ],
        source_url="https://jobs.example.com/agentic",
        is_job_posting=True,
    )

    artifact = await create_initial_resume(
        user_id="tanishka",
        job_id="job-agentic-ai",
        job_spec=spec,
        llm=fake_llm,
        storage=storage,
        pinned_instructions=["Keep to one page"],
    )

    assert artifact.version == 1
    assert artifact.verifier_report.passed is True
    assert artifact.verifier_report.valid_chunk_citations is True
    assert artifact.verifier_report.no_invented_claims is True
    assert artifact.verifier_report.one_page_ok is True
    assert artifact.verifier_report.pii_free is True
    assert set(artifact.source_chunk_ids) == {
        "tanishka-knorr-agentic",
        "tanishka-project-whatsapp-crm",
    }

    # Verify rendered PDF contains Tanishka's name and is 1 page
    pdf_bytes = await storage.blob_store.download_bytes(
        "resumes-tailored", "tanishka/job-agentic-ai/v1.pdf"
    )
    is_valid, page_count = inspect_pdf_bytes(pdf_bytes)
    assert is_valid is True
    assert page_count == 1
    assert b"Tanishka Nagawade" in pdf_bytes


@pytest.mark.unit
async def test_resume_customizer_conversational_refinement_turn() -> None:
    """Conversational refinement creates v2 with updated draft, diff, and pinned constraint."""
    storage = build_in_memory_storage()
    await seed_user_data(
        user_id="tanishka",
        profile_repo=storage.profile_repo,
        blob_store=storage.blob_store,
        vector_store=storage.vector_store,
        resume_path=DOCX_PATH,
    )

    fake_llm = FakeLLM(
        scripted_responses=[
            # Initial draft
            _draft_json(
                "Agentic AI Engineer specializing in LangGraph and FastAPI.",
                [
                    (
                        "Engineered Agentic AI Solutions with deterministic verification at "
                        "Knorr-Bremse.",
                        ["tanishka-knorr-agentic"],
                    ),
                ],
                ["Python", "LangGraph"],
            ),
            # Intent classification
            _intent_json(intent="edit", pinned="Never mention Creo"),
            # Refined draft
            _draft_json(
                "Agentic AI Engineer specializing in LangGraph, Supabase, and verification.",
                [
                    (
                        "Built and deployed a WhatsApp AI agent CRM for construction teams "
                        "(10+ active users) with stateful LangGraph workflows and checkpoints.",
                        ["tanishka-project-whatsapp-crm"],
                    ),
                ],
                ["Python", "FastAPI", "LangGraph", "Supabase"],
            ),
        ]
    )

    spec = JobSpec(
        title="Agentic AI Engineer",
        company="NextGen AI",
        location="Remote",
        remote_policy=RemotePolicy.REMOTE,
        seniority=SeniorityLevel.MID,
        required_skills=["LangGraph", "Python"],
        responsibilities=["Build agentic workflows"],
        source_url="https://jobs.example.com/nextgen",
        is_job_posting=True,
    )

    v1 = await create_initial_resume(
        user_id="tanishka",
        job_id="job-refine-test",
        job_spec=spec,
        llm=fake_llm,
        storage=storage,
    )
    assert v1.version == 1

    refine_result = await refine_resume(
        user_id="tanishka",
        job_id="job-refine-test",
        message="Focus on the WhatsApp CRM agent with Supabase and never mention Creo",
        llm=fake_llm,
        storage=storage,
    )

    assert refine_result.intent == RefinementIntent.EDIT
    assert refine_result.current_version == 2
    assert refine_result.artifact is not None
    assert refine_result.artifact.verifier_report.passed is True
    assert refine_result.reply == "Updated resume to version 2."


@pytest.mark.unit
def test_resume_verifier_catches_hallucinated_metrics_on_tanishka_cv() -> None:
    """Verifier rejects drafts with fabricated metrics that do not exist in Tanishka's chunks."""
    seed_input = parse_docx_resume(DOCX_PATH, user_id="tanishka")
    chunk_map = {c.id: c for c in seed_input.chunks}

    # WhatsApp CRM chunk actually has "10+ active users". If draft claims "500000+ users", it fails.
    retrieved = [chunk_map["tanishka-project-whatsapp-crm"]]
    hallucinated_draft = ResumeDraftContent(
        professional_summary="AI Engineer",
        bullets=[
            ResumeBullet(
                text="Built a WhatsApp CRM scaled to 500000+ active users across regions.",
                source_chunk_ids=["tanishka-project-whatsapp-crm"],
            )
        ],
        highlighted_skills=["Python", "FastAPI"],
    )

    report = verify_resume_draft(
        hallucinated_draft,
        retrieved_chunks=retrieved,
        jd_requirements=["WhatsApp", "AI"],
        pinned_instructions=[],
    )

    assert report.passed is False
    assert report.no_invented_claims is False
    assert any("500000+" in v for v in report.violations)


@pytest.mark.unit
async def test_cli_resume_command_with_tanishka_resume(capsys: pytest.CaptureFixture[str]) -> None:
    """CLI resume command seeds Tanishka's core resume and generates tailored draft."""
    fake_llm = FakeLLM(
        scripted_responses=[
            _draft_json(
                "Agentic AI Engineer with Knorr-Bremse R&D and LangGraph experience.",
                [
                    (
                        "Engineered Agentic AI Solutions with deterministic verification at "
                        "Knorr-Bremse Steering R&D.",
                        ["tanishka-knorr-agentic"],
                    )
                ],
                ["Python", "FastAPI", "LangGraph"],
            )
        ]
    )

    code = await async_main(
        [
            "resume",
            "Agentic AI Engineer",
            "--user-id",
            "tanishka",
            "--resume-file",
            str(DOCX_PATH),
        ],
        llm_override=fake_llm,
    )

    assert code == 0
    out = capsys.readouterr().out
    assert "[Version]          v1" in out
    assert "[Verifier Passed]  True" in out
    assert "tanishka-knorr-agentic" in out
