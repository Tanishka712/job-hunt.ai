"""Deterministic FakeLLM adapter for offline agent and guardrail tests."""

import json
import re
from dataclasses import dataclass
from typing import TypeVar

from pydantic import BaseModel

from app.guardrails.pii_shield import shield
from app.guardrails.validator import call_structured
from app.ports.llm import AgentRole, get_role_system_prompt

T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class RecordedLLMCall:
    """Record of a single completion call received by FakeLLM."""

    prompt: str
    system_prompt: str
    role: AgentRole
    json_mode: bool


class FakeLLM:
    """Scripted deterministic LLM implementation for fast unit and eval tests."""

    def __init__(
        self,
        scripted_responses: list[str] | None = None,
        role_responses: dict[AgentRole, str] | None = None,
    ) -> None:
        self._queue: list[str] = list(scripted_responses or [])
        self._role_responses: dict[AgentRole, str] = dict(role_responses or {})
        self.calls: list[RecordedLLMCall] = []

    async def complete(
        self,
        prompt: str,
        *,
        role: AgentRole = AgentRole.LIGHTWEIGHT_PARSER,
        json_mode: bool = False,
        system_prompt: str | None = None,
        user_api_key: str | None = None,
    ) -> str:
        _ = user_api_key
        safe_prompt = shield(prompt)
        resolved_sys = shield(get_role_system_prompt(role, system_prompt))
        self.calls.append(
            RecordedLLMCall(
                prompt=safe_prompt,
                system_prompt=resolved_sys,
                role=role,
                json_mode=json_mode,
            )
        )
        if self._queue:
            return self._queue.pop(0)
        if role in self._role_responses:
            return self._role_responses[role]
        return '{"status": "ok"}'

    async def complete_structured(
        self,
        prompt: str,
        schema: type[T],
        *,
        role: AgentRole = AgentRole.LIGHTWEIGHT_PARSER,
        retries: int = 2,
        system_prompt: str | None = None,
        user_api_key: str | None = None,
    ) -> T:
        _ = user_api_key
        return await call_structured(
            self,
            prompt,
            schema,
            role=role,
            retries=retries,
            system_prompt=system_prompt,
        )


class MockAgentLLM:
    """Intelligent offline mock LLM for testing workflows without live Groq network calls."""

    def __init__(self) -> None:
        self.calls: list[RecordedLLMCall] = []

    async def complete(
        self,
        prompt: str,
        *,
        role: AgentRole = AgentRole.LIGHTWEIGHT_PARSER,
        json_mode: bool = False,
        system_prompt: str | None = None,
        user_api_key: str | None = None,
    ) -> str:
        _ = user_api_key
        safe_prompt = shield(prompt)
        resolved_sys = shield(get_role_system_prompt(role, system_prompt))
        self.calls.append(
            RecordedLLMCall(
                prompt=safe_prompt,
                system_prompt=resolved_sys,
                role=role,
                json_mode=json_mode,
            )
        )

        # 1. IntentClassification
        if '"intent"' in prompt and '"pinned_instruction_to_add"' in prompt:
            pinned = None
            m = re.search(
                r"(?:never\s+mention|do\s+not\s+mention|don't\s+mention)\s+([a-zA-Z0-9_\-]+)",
                prompt,
                re.IGNORECASE,
            )
            if m:
                pinned = m.group(0)
            return json.dumps(
                {
                    "intent": "edit",
                    "pinned_instruction_to_add": pinned,
                    "target_version": None,
                    "compare_from_version": None,
                }
            )

        # 2. ResumeDraftContent
        if '"professional_summary"' in prompt and '"bullets"' in prompt:
            chunk_matches = re.findall(r"- ID:\s*([^\s|]+).*?Text:\s*(.+)$", prompt, re.MULTILINE)
            bullets = []
            skills = {"Python", "FastAPI", "LangGraph"}
            for cid, content in chunk_matches[:4]:
                clean_text = content.strip()
                if len(clean_text) > 160:
                    clean_text = clean_text[:157] + "..."
                bullets.append({"text": clean_text, "source_chunk_ids": [cid]})
                for kw in (
                    "LangGraph",
                    "FastAPI",
                    "Python",
                    "Supabase",
                    "PyTorch",
                    "Docker",
                    "SQL",
                ):
                    if kw.lower() in content.lower():
                        skills.add(kw)

            if not bullets:
                bullets = [
                    {
                        "text": "Engineered agentic AI systems with deterministic verification.",
                        "source_chunk_ids": ["tanishka-knorr-agentic"],
                    }
                ]

            return json.dumps(
                {
                    "professional_summary": (
                        "Agentic AI Engineer specialized in stateful multi-agent workflows, "
                        "deterministic verification guardrails, and production AI systems."
                    ),
                    "bullets": bullets,
                    "highlighted_skills": sorted(skills),
                }
            )

        # 3. JobSpec / CLIJobPreview
        if (
            '"required_skills"' in prompt
            and '"company"' in prompt
            and '"ranked_contacts"' not in prompt
        ):
            return json.dumps(
                {
                    "title": "Senior AI Platform Engineer",
                    "company": "Target AI Corp",
                    "location": "Remote",
                    "remote_policy": "REMOTE",
                    "seniority": "SENIOR",
                    "required_skills": ["Python", "FastAPI", "LangGraph", "Docker"],
                    "nice_to_have_skills": ["Supabase", "Azure"],
                    "responsibilities": ["Build production multi-agent AI systems"],
                    "source_url": "https://example.com/jobs/123",
                    "is_job_posting": True,
                    "summary": "Engineering role for building agentic AI pipelines.",
                }
            )

        # 4. RankedCandidatesDraft (S5 Networker)
        if '"ranked_contacts"' in prompt or "DISCOVERED CANDIDATE SNIPPETS" in prompt:
            cand_pattern = (
                r"- Name:\s*([^\n]+)\n- Headline:\s*([^\n]+)\n"
                r"(?:- Company:[^\n]+\n)?- URL:\s*([^\n]+)"
            )
            cand_matches = re.findall(cand_pattern, prompt)
            ranked_items = []
            for idx, (name, headline, url) in enumerate(cand_matches, start=1):
                clean_name = name.strip()
                clean_head = headline.strip()
                clean_url = url.strip()
                is_mgr = any(
                    w in clean_head.lower() for w in ("head", "vp", "director", "manager", "lead")
                )
                is_rec = any(
                    w in clean_head.lower() for w in ("recruiter", "talent", "acquisition")
                )
                c_role = "hiring_manager" if is_mgr else ("recruiter" if is_rec else "team_lead")
                score = 92.0 - (idx * 3.0) if is_mgr else (82.0 - (idx * 2.0) if is_rec else 65.0)
                ranked_items.append(
                    {
                        "name": clean_name,
                        "role_title": clean_head.split("@")[0].split("|")[0].strip(),
                        "contact_role": c_role,
                        "relevance_score": max(score, 50.0),
                        "relevance_reason": f"Key {c_role.replace('_', ' ')}: {clean_head}",
                        "profile_url": clean_url,
                    }
                )
            if not ranked_items:
                ranked_items = [
                    {
                        "name": "Alex Chen",
                        "role_title": "Head of AI & Engineering",
                        "contact_role": "hiring_manager",
                        "relevance_score": 95.0,
                        "relevance_reason": "Direct engineering leader overseeing AI systems.",
                        "profile_url": "https://linkedin.com/in/alex-chen",
                    }
                ]
            return json.dumps({"ranked_contacts": ranked_items})

        return (
            "Mock completion: analytical reasoning step completed successfully "
            "without live network."
        )

    async def complete_structured(
        self,
        prompt: str,
        schema: type[T],
        *,
        role: AgentRole = AgentRole.LIGHTWEIGHT_PARSER,
        retries: int = 2,
        system_prompt: str | None = None,
        user_api_key: str | None = None,
    ) -> T:
        _ = user_api_key
        return await call_structured(
            self,
            prompt,
            schema,
            role=role,
            retries=retries,
            system_prompt=system_prompt,
        )
