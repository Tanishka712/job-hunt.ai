"""FastAPI endpoint for S6 Company Research Agent (`/jobs/{job_id}/research`)."""

from fastapi import APIRouter, HTTPException, Request

from app.adapters.llm.groq_adapter import MissingAPIKeyError, RateLimitExceededError
from app.agents.company_research.graph import run_company_research
from app.agents.company_research.schemas import CompanyBrief, CompanyResearchRequest
from app.core.container import StorageContainer
from app.ports.llm import LLMClient

router = APIRouter(prefix="/jobs/{job_id}/research", tags=["company_research"])


def _get_storage(request: Request) -> StorageContainer:
    storage: StorageContainer = request.app.state.storage
    return storage


def _get_llm(request: Request) -> LLMClient:
    llm: LLMClient = request.app.state.llm
    return llm


@router.post("", response_model=CompanyBrief)
async def research_company(
    job_id: str,
    payload: CompanyResearchRequest,
    request: Request,
) -> CompanyBrief:
    """Research a target company and return a source-grounded `CompanyBrief`."""
    _ = job_id
    try:
        return await run_company_research(
            payload,
            llm=_get_llm(request),
            storage=_get_storage(request),
        )
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        raise HTTPException(
            status_code=429 if isinstance(exc, RateLimitExceededError) else 401,
            detail={"message": str(exc), "ui_action": exc.ui_action},
        ) from exc
