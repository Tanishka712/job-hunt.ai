"""FastAPI endpoint for S5 Networker Agent (`/jobs/{job_id}/networker`)."""

from fastapi import APIRouter, HTTPException, Request

from app.adapters.llm.groq_adapter import MissingAPIKeyError, RateLimitExceededError
from app.agents.networker.graph import run_networker
from app.agents.networker.schemas import ContactList, NetworkerRequest
from app.core.container import StorageContainer
from app.ports.llm import LLMClient

router = APIRouter(prefix="/jobs/{job_id}/networker", tags=["networker"])


def _get_storage(request: Request) -> StorageContainer:
    storage: StorageContainer = request.app.state.storage
    return storage


def _get_llm(request: Request) -> LLMClient:
    llm: LLMClient = request.app.state.llm
    return llm


@router.post("", response_model=ContactList)
async def discover_networker_contacts(
    job_id: str,
    payload: NetworkerRequest,
    request: Request,
) -> ContactList:
    """Discover, rank, and deduplicate professional contacts for `(user_id, job_id)`."""
    try:
        return await run_networker(
            payload,
            llm=_get_llm(request),
            storage=_get_storage(request),
            job_id=job_id,
        )
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        raise HTTPException(
            status_code=429 if isinstance(exc, RateLimitExceededError) else 401,
            detail={"message": str(exc), "ui_action": exc.ui_action},
        ) from exc
