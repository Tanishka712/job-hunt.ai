"""Prompts for S5 Networker Agent candidate ranking and evaluation."""

from app.agents.networker.schemas import RawPersonCandidate

NETWORKER_RANKING_V1 = """You are an expert talent scout and executive recruiter.
Evaluate and rank the following discovered candidates for relevance to the target job opportunity.

TARGET JOB OPPORTUNITY:
- Title: {job_title}
- Company: {company}
- Seniority: {seniority}
- Required Skills: {required_skills}

DISCOVERED CANDIDATE SNIPPETS:
{candidate_snippets}

RANKING INSTRUCTIONS:
1. Classify each candidate's `contact_role` into one of:
   `"hiring_manager"`, `"recruiter"`, `"team_lead"`, `"peer"`, `"other"`.
2. Score their `relevance_score` on a scale from 0.0 to 100.0:
   - 85.0 - 100.0: Direct Hiring Managers / Tech Leaders (Head of AI, VP, Director).
   - 75.0 - 89.0: Technical Recruiters / Talent Acquisition dedicated to engineering or AI.
   - 60.0 - 74.0: General Recruiters or Team Leads in related areas.
   - < 50.0: Unrelated roles or external agency recruiters.
3. Provide a concise `relevance_reason` explaining why this person is a valuable contact.
4. Copy the candidate's exact `name` and `profile_url` from the provided snippets.

Return a valid JSON instance matching the RankedCandidatesDraft schema.
"""


def format_candidates_for_prompt(candidates: list[RawPersonCandidate]) -> str:
    """Format raw candidate snippets for the LLM ranking prompt."""
    if not candidates:
        return "(No candidates discovered)"

    blocks: list[str] = []
    for idx, c in enumerate(candidates, start=1):
        blocks.append(
            f"Candidate #{idx}:\n"
            f"- Name: {c.name}\n"
            f"- Headline: {c.headline}\n"
            f"- Company: {c.company}\n"
            f"- URL: {c.profile_url}\n"
            f"- Snippet: {c.snippet}\n"
        )
    return "\n".join(blocks)
