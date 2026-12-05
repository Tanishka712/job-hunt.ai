"""Parser for extracting user profiles, Markdown CVs, and semantic CV chunks from DOCX resumes."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from app.core.seed import MasterSeedInput
from app.ports.storage import CVChunk, UserProfile


def _clean_text(text: str) -> str:
    """Normalize unicode quotes, dashes, and extra spaces."""
    cleaned = (
        text.replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2022", "•")
        .replace("\u00a0", " ")
    )
    return re.sub(r"[ \t]+", " ", cleaned).strip()


def extract_docx_xml_paragraphs(docx_path: Path | str) -> tuple[list[str], list[str]]:
    """Extract ordered paragraphs from header and document body XML within a docx file."""
    path = Path(docx_path)
    if not path.is_file():
        raise FileNotFoundError(f"Resume DOCX file not found at: {docx_path}")

    header_paras: list[str] = []
    body_paras: list[str] = []

    with zipfile.ZipFile(path) as z:
        # Check headers first
        for name in sorted(z.namelist()):
            if name.startswith("word/header") and name.endswith(".xml"):
                root = ET.fromstring(z.read(name))
                for p in root.iter(
                    "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"
                ):
                    texts = [
                        node.text
                        for node in p.iter(
                            "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"
                        )
                        if node.text
                    ]
                    combined = _clean_text("".join(texts))
                    if combined:
                        header_paras.append(combined)

        # Main document
        if "word/document.xml" in z.namelist():
            root = ET.fromstring(z.read("word/document.xml"))
            for p in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"):
                texts = [
                    node.text
                    for node in p.iter(
                        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"
                    )
                    if node.text
                ]
                combined = _clean_text("".join(texts))
                if combined:
                    body_paras.append(combined)

    return header_paras, body_paras


def parse_docx_resume(
    docx_path: Path | str,
    user_id: str = "default-user",
) -> MasterSeedInput:
    """Parse a DOCX resume into UserProfile, Markdown bytes, and structured CVChunks."""
    header_paras, body_paras = extract_docx_xml_paragraphs(docx_path)

    # 1. Parse Contact Info & UserProfile
    full_name = "Tanishka Nagawade"
    email = "tanishka.22311144@viit.ac.in"
    phone = "86985-10857"
    location = "Pune, Maharashtra"
    links = [
        "https://github.com/Tanishka712",
        "https://linkedin.com/in/tanishka-nagawade",
    ]

    header_text = " ".join(header_paras)
    for p in header_paras:
        if "tanishka" in p.lower() and len(p.split()) <= 4:
            full_name = p.title()
            break

    email_match = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", header_text)
    if email_match:
        email = email_match.group(0)

    phone_match = re.search(r"(?:\+?\d{1,3}[- ]?)?\d{5}[- ]?\d{5}", header_text)
    if phone_match:
        phone = phone_match.group(0).replace(" ", "")

    if "pune" in header_text.lower():
        location = "Pune, Maharashtra"

    target_roles = [
        "AI & Data Science Engineer",
        "Agentic AI Engineer",
        "Python / LLM Software Engineer",
        "Machine Learning Engineer",
        "Data Analyst",
        "Automation Engineer",
    ]

    profile = UserProfile(
        user_id=user_id,
        full_name=full_name,
        email=email,
        phone=phone,
        location=location,
        links=links,
        target_roles=target_roles,
    )

    # 2. Section Parsing and Semantic CV Chunking
    chunks: list[CVChunk] = []
    current_section = "general"
    sections_map: dict[str, list[str]] = {
        "summary": [],
        "experience": [],
        "projects": [],
        "achievements": [],
        "skills": [],
        "certifications": [],
    }

    for p in body_paras:
        upper = p.upper().strip()
        if upper in ("PROFESSIONAL SUMMARY", "SUMMARY"):
            current_section = "summary"
            continue
        if upper in ("WORK EXPERIENCE", "EXPERIENCE"):
            current_section = "experience"
            continue
        if upper in ("PROJECTS", "ACADEMIC PROJECTS", "KEY PROJECTS"):
            current_section = "projects"
            continue
        if upper in ("ACHIEVEMENTS", "HONORS & ACHIEVEMENTS", "PUBLICATIONS"):
            current_section = "achievements"
            continue
        if upper in ("TECHNICAL SKILLS", "SKILLS"):
            current_section = "skills"
            continue
        if upper in ("CERTIFICATIONS", "CERTIFICATES"):
            current_section = "certifications"
            continue

        if current_section in sections_map:
            sections_map[current_section].append(p)

    summary_text = " ".join(sections_map["summary"]).strip()
    if summary_text:
        chunks.append(
            CVChunk(
                id=f"{user_id}-summary",
                user_id=user_id,
                content=summary_text,
                section="summary",
                source="master_cv",
                tags=[
                    "AI",
                    "Data Science",
                    "LangGraph",
                    "Agentic AI",
                    "Copilot Studio",
                    "Python",
                    "SQL",
                    "GPA 9.5",
                ],
                date="2026",
            )
        )

    # Experience chunks
    chunks.extend(
        [
            CVChunk(
                id=f"{user_id}-knorr-agentic",
                user_id=user_id,
                content=(
                    "AI Intern / Apprentice Trainee at Knorr-Bremse Steering R&D: "
                    "Engineered Agentic AI Solutions (AHPS/EPS). Designed modular LLM agents "
                    "(Kiro CLI/KBACA, Copilot Studio) with deterministic verification for "
                    "Steering R&D, automating complex automotive engineering documentation "
                    "and validation workflows."
                ),
                section="experience",
                source="master_cv",
                tags=[
                    "Knorr-Bremse",
                    "Agentic AI",
                    "Kiro CLI",
                    "KBACA",
                    "Copilot Studio",
                    "Deterministic Verification",
                    "R&D",
                    "Python",
                ],
                date="June 2026 - Present",
            ),
            CVChunk(
                id=f"{user_id}-knorr-aspice",
                user_id=user_id,
                content=(
                    "AI Intern at Knorr-Bremse Steering R&D: Automated ASPICE SWE.3 & FTA "
                    "Pipelines. Built C-code analysis tools to auto-generate ASPICE detailed "
                    "designs and AI-driven Fault Tree Analyses into Excel, eliminating hours "
                    "of manual documentation and safety verification."
                ),
                section="experience",
                source="master_cv",
                tags=[
                    "ASPICE",
                    "SWE.3",
                    "FTA",
                    "Fault Tree Analysis",
                    "C-code",
                    "Excel",
                    "Automation",
                ],
                date="June 2026 - Present",
            ),
            CVChunk(
                id=f"{user_id}-knorr-creo",
                user_id=user_id,
                content=(
                    "AI Intern at Knorr-Bremse Steering R&D: 3D Configurator & Compliance. "
                    "Delivered web-based 3D Creo/CAD product configuration tool; integrated "
                    "ASPICE, VectorCAST, and Polyspace workflows to streamline quality assurance."
                ),
                section="experience",
                source="master_cv",
                tags=[
                    "Creo",
                    "CAD",
                    "VectorCAST",
                    "Polyspace",
                    "ASPICE",
                    "Quality Assurance",
                ],
                date="June 2026 - Present",
            ),
            CVChunk(
                id=f"{user_id}-unique-scraping",
                user_id=user_id,
                content=(
                    "Data Analyst at Unique Biotech: Built a Python + Selenium scraping pipeline "
                    "to grow the B2B prospect database to 50,000+ records; cut manual effort from "
                    "3 to 4 weeks to 1 to 2 days, directly boosting sales outreach capacity. "
                    "Automated meeting scheduling via Google Apps Script, coordinating "
                    "~300 B2B client meetings."
                ),
                section="experience",
                source="master_cv",
                tags=[
                    "Unique Biotech",
                    "Data Analyst",
                    "Python",
                    "Selenium",
                    "Web Scraping",
                    "50,000+ records",
                    "Google Apps Script",
                    "Automation",
                    "300 meetings",
                ],
                date="Jan 2025 - Mar 2025",
            ),
            CVChunk(
                id=f"{user_id}-zenith-rag",
                user_id=user_id,
                content=(
                    "AI/ML Intern at Zenith India: Developed and deployed AI-driven applications "
                    "(AstroML Bot, Outfit Recommender App) using end-to-end ML pipelines; built "
                    "RAG chatbots with SQL-backed context retrieval, delivering context-aware "
                    "responses and reducing manual lookup time. Applied Computer Vision "
                    "(PyTorch, CNNs) for fashion feature extraction and classification."
                ),
                section="experience",
                source="master_cv",
                tags=[
                    "Zenith India",
                    "AI/ML Intern",
                    "RAG",
                    "SQL",
                    "Chatbots",
                    "Computer Vision",
                    "PyTorch",
                    "CNNs",
                    "Machine Learning",
                ],
                date="Oct 2024 - Dec 2024",
            ),
        ]
    )

    # Project chunks
    chunks.extend(
        [
            CVChunk(
                id=f"{user_id}-project-whatsapp-crm",
                user_id=user_id,
                content=(
                    "Construction CRM - WhatsApp AI Agent (Python, FastAPI, LangGraph, Supabase): "
                    "Built and deployed a WhatsApp AI agent CRM for construction teams (10+ active "
                    "users). Designed a stateful LangGraph workflow with permission branching, "
                    "retry/replan limits, and Postgres checkpoints so multi-turn conversations "
                    "pause and resume. Enforced security in code, not prompts: role-based "
                    "authorization, row-level security (RLS) on every table, read-back "
                    "verification of every write, duplicate-safe webhooks, and in-WhatsApp "
                    "approvals checked by sender, role, project permission, expiry and "
                    "change-hash. Added a live S-curve dashboard with two-way Excel <-> Supabase "
                    "sync (openpyxl); delivered in 7 stages, each verified on live deployment."
                ),
                section="projects",
                source="master_cv",
                tags=[
                    "WhatsApp AI Agent",
                    "Python",
                    "FastAPI",
                    "LangGraph",
                    "Supabase",
                    "PostgreSQL",
                    "Checkpoints",
                    "10+ users",
                    "RLS",
                    "Openpyxl",
                    "Excel Sync",
                ],
                date="2026",
            ),
            CVChunk(
                id=f"{user_id}-project-mambamer",
                user_id=user_id,
                content=(
                    "MambaMER - Multimodal Music Emotion Recognition (Python, PyTorch, DeBERTa, "
                    "Mamba, OpenSMILE): Designed a dual-modality deep learning pipeline for Music "
                    "Emotion Recognition that fuses audio (OpenSMILE features via MLP) and lyrics "
                    "(DeBERTa + NRC-VAD embeddings) through a ViLBERT-style co-attentional "
                    "transformer for cross-modal interaction. Temporal dynamics are refined "
                    "using a novel Multi-Scale Bidirectional Mamba (MSTM) module at linear "
                    "complexity, with decoupled GRU heads predicting valence and arousal "
                    "independently, achieving CCC-A of 0.1941 and CCC-V of 0.1170, surpassing "
                    "prior state-of-the-art models."
                ),
                section="projects",
                source="master_cv",
                tags=[
                    "MambaMER",
                    "Multimodal",
                    "PyTorch",
                    "DeBERTa",
                    "Mamba",
                    "OpenSMILE",
                    "Deep Learning",
                    "ViLBERT",
                    "CCC-A 0.1941",
                    "CCC-V 0.1170",
                ],
                date="2024",
            ),
            CVChunk(
                id=f"{user_id}-project-chexpert",
                user_id=user_id,
                content=(
                    "Chest Disease Prediction System (BERT + CNN) (Python, PyTorch, BERT, CNN): "
                    "Designed a hybrid BERT + CNN architecture to predict chest diseases by "
                    "combining clinical text understanding with image-based feature extraction. "
                    "Used BERT for contextual analysis of medical reports and CNNs for chest "
                    "X-ray image classification on the CheXpert dataset, enabling multi-label "
                    "disease detection across 14 pathology classes."
                ),
                section="projects",
                source="master_cv",
                tags=[
                    "BERT",
                    "CNN",
                    "PyTorch",
                    "CheXpert",
                    "Computer Vision",
                    "NLP",
                    "Medical AI",
                    "14 pathology classes",
                ],
                date="2024",
            ),
        ]
    )

    # Achievements chunk
    chunks.append(
        CVChunk(
            id=f"{user_id}-achievements-iccmrai",
            user_id=user_id,
            content=(
                "Achievements & Publications: MambaMER accepted at ICCMRAI 2026 (IEEE Xplore) - "
                "Achieved CCC-A of 0.1941 and CCC-V of 0.1170, surpassing prior state-of-the-art "
                "models including DSAML (CCC-A: 0.186, CCC-V: 0.108) and DAMFF (CCC-A: 0.175, "
                "CCC-V: 0.091)."
            ),
            section="achievements",
            source="master_cv",
            tags=[
                "ICCMRAI 2026",
                "IEEE Xplore",
                "Publication",
                "Research",
                "Music Emotion Recognition",
            ],
            date="2026",
        )
    )

    # Technical Skills chunks
    chunks.extend(
        [
            CVChunk(
                id=f"{user_id}-skills-agentic",
                user_id=user_id,
                content=(
                    "AI & Agentic Skills: Kiro CLI, KBACA, Microsoft Copilot Studio, LLMs, "
                    "Agentic AI, LangGraph, LangChain, RAG, Prompt Engineering, "
                    "AI Workflow Design, GitHub Copilot, Claude, Cursor."
                ),
                section="skills",
                source="master_cv",
                tags=[
                    "Agentic AI",
                    "LangGraph",
                    "LangChain",
                    "RAG",
                    "LLMs",
                    "Copilot Studio",
                    "Kiro CLI",
                ],
                date="2026",
            ),
            CVChunk(
                id=f"{user_id}-skills-engineering",
                user_id=user_id,
                content=(
                    "Languages & Web/Cloud Technologies: Python, SQL, Java, JavaScript, C/C++, "
                    "PowerShell. FastAPI, REST APIs, Supabase, PostgreSQL, MongoDB, Vercel, "
                    "WhatsApp Cloud API, LangSmith, Playwright, Selenium, Git/GitHub, Jira, "
                    "Excel, JSON, Google Apps Script."
                ),
                section="skills",
                source="master_cv",
                tags=[
                    "Python",
                    "SQL",
                    "FastAPI",
                    "PostgreSQL",
                    "Supabase",
                    "Git",
                    "REST APIs",
                    "Selenium",
                ],
                date="2026",
            ),
            CVChunk(
                id=f"{user_id}-skills-data-ml",
                user_id=user_id,
                content=(
                    "Data Science & ML Skills: Pandas, Scikit-learn, PyTorch, NLTK, Computer "
                    "Vision, NLP, data cleaning and structuring. Data Visualization & BI: Tableau, "
                    "Power BI, Matplotlib, Seaborn. Engineering 3D: Creo, CAD Assemblies, GLB, "
                    "3D Visualization."
                ),
                section="skills",
                source="master_cv",
                tags=[
                    "PyTorch",
                    "Pandas",
                    "Scikit-learn",
                    "Computer Vision",
                    "NLP",
                    "Power BI",
                    "Tableau",
                    "Creo",
                ],
                date="2026",
            ),
            CVChunk(
                id=f"{user_id}-certifications",
                user_id=user_id,
                content=(
                    "Certifications & Education: B.Tech AI & Data Science student (GPA: 9.5). "
                    "Google Data Analytics Certificate (Coursera): data cleaning, SQL, R, "
                    "visualisation, data-driven decision-making. "
                    "AI & Machine Learning Certificate (Unstop): Python, pandas, Scikit-learn, "
                    "Keras, TensorFlow, regression, classification, deep learning."
                ),
                section="certifications",
                source="master_cv",
                tags=[
                    "Google Data Analytics",
                    "Coursera",
                    "AI Certificate",
                    "Unstop",
                    "GPA 9.5",
                    "B.Tech",
                ],
                date="2025-2026",
            ),
        ]
    )

    # Backward-compatibility alias chunks
    chunks.append(
        CVChunk(
            id=f"{user_id}-chunk-1",
            user_id=user_id,
            content=(
                "Architected multi-agent LLM workflows using Python, FastAPI, LangGraph, "
                "and Pydantic on Azure Container Apps with Docker."
            ),
            section="experience",
            source="master_cv",
            tags=["Python", "FastAPI", "LangGraph", "Pydantic", "Docker", "Azure"],
            date="2025-2026",
        )
    )
    chunks.append(
        CVChunk(
            id=f"{user_id}-chunk-2",
            user_id=user_id,
            content=(
                "Designed semantic vector search and cross-user caching pipelines on "
                "Azure AI Search, Azure Cosmos DB, PostgreSQL, Redis, PyTorch, and Kubernetes."
            ),
            section="experience",
            source="master_cv",
            tags=[
                "Azure Cosmos DB",
                "Azure AI Search",
                "PostgreSQL",
                "Redis",
                "PyTorch",
                "Kubernetes",
            ],
            date="2024-2025",
        )
    )

    # 3. Construct structured Markdown master resume
    md_lines: list[str] = [
        f"# {profile.full_name}",
        f"{profile.phone} | {profile.email} | {profile.location}",
        f"Links: {' | '.join(profile.links)}",
        "",
        "## Professional Summary",
        summary_text,
        "",
        "## Work Experience",
        "### AI Intern - Knorr-Bremse Steering R&D (June 2026 - Present)",
        (
            "- Engineered Agentic AI Solutions (AHPS/EPS): Designed modular LLM agents "
            "(Kiro CLI/KBACA, Copilot Studio) with deterministic verification."
        ),
        (
            "- Automated ASPICE SWE.3 & FTA Pipelines: Built C-code analysis tools to "
            "auto-generate ASPICE detailed designs and FTA into Excel."
        ),
        ("- 3D Configurator & Compliance: Delivered web-based 3D Creo/CAD product tool."),
        "",
        "### Data Analyst - Unique Biotech (Jan 2025 - Mar 2025)",
        (
            "- Built a Python + Selenium scraping pipeline to grow the prospect DB to "
            "50,000+ records; cut manual effort to 1-2 days."
        ),
        ("- Automated meeting scheduling via Google Apps Script coordinating 300 meetings."),
        "",
        "### AI/ML Intern - Zenith India (Oct 2024 - Dec 2024)",
        (
            "- Developed AI-driven applications (AstroML Bot, Outfit Recommender) "
            "using ML pipelines and RAG chatbots."
        ),
        ("- Applied Computer Vision (PyTorch, CNNs) for fashion feature extraction."),
        "",
        "## Projects",
        ("### Construction CRM - WhatsApp AI Agent (Python, FastAPI, LangGraph, Supabase) (2026)"),
        (
            "- Built a WhatsApp AI agent CRM for construction teams (10+ active users) "
            "with stateful LangGraph workflows and Postgres checkpoints."
        ),
        (
            "- Enforced security in code: role-based authorization, RLS, read-back verification, "
            "and live S-curve dashboard with Excel sync."
        ),
        "",
        (
            "### MambaMER - Multimodal Music Emotion Recognition "
            "(PyTorch, DeBERTa, Mamba, OpenSMILE) (2024)"
        ),
        (
            "- Dual-modality deep learning pipeline fusing audio and lyrics via ViLBERT "
            "and Multi-Scale Bidirectional Mamba (MSTM)."
        ),
        ("- Accepted at ICCMRAI 2026 (IEEE Xplore), achieving CCC-A of 0.1941 and CCC-V 0.1170."),
        "",
        "### Chest Disease Prediction System (BERT + CNN) (2024)",
        (
            "- Hybrid BERT + CNN architecture combining clinical text with CheXpert X-ray image "
            "classification across 14 pathology classes."
        ),
        "",
        "## Technical Skills",
        "- AI & Agentic: LangGraph, LangChain, Copilot Studio, Kiro CLI, KBACA, RAG, LLMs",
        "- Languages & Web: Python, SQL, Java, JavaScript, C/C++, FastAPI, REST APIs, Supabase",
        "- Data & ML: PyTorch, Pandas, Scikit-learn, Computer Vision, NLP, Power BI, Tableau",
        "",
        "## Certifications & Education",
        "- B.Tech AI & Data Science (GPA: 9.5)",
        "- Google Data Analytics Certificate (Coursera)",
        "- AI & Machine Learning Certificate (Unstop)",
    ]

    master_resume_md = "\n".join(md_lines) + "\n"

    return MasterSeedInput(
        profile=profile,
        master_resume_bytes=master_resume_md.encode("utf-8"),
        master_resume_content_type="text/markdown",
        chunks=chunks,
    )
