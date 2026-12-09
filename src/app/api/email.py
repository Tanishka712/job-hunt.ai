"""FastAPI endpoints for S7 Email Customizer / Outreach Agent (`/jobs/{job_id}/email/*`)."""

from fastapi import APIRouter, HTTPException, Request

from app.adapters.llm.groq_adapter import MissingAPIKeyError, RateLimitExceededError
from app.agents.email.graph import (
    create_initial_email,
    list_email_versions,
    refine_email,
    revert_email_version,
)
from app.agents.email.schemas import (
    CreateEmailRequest,
    EmailDraft,
    EmailRefineResult,
    RefineEmailRequest,
    RevertEmailRequest,
)
from app.core.container import StorageContainer
from app.ports.llm import LLMClient

router = APIRouter(prefix="/jobs/{job_id}/email/{contact_id}", tags=["email"])


def _get_storage(request: Request) -> StorageContainer:
    storage: StorageContainer = request.app.state.storage
    return storage


def _get_llm(request: Request) -> LLMClient:
    llm: LLMClient = request.app.state.llm
    return llm


@router.post("", response_model=EmailDraft)
async def create_email_endpoint(
    job_id: str,
    contact_id: str,
    payload: CreateEmailRequest,
    request: Request,
) -> EmailDraft:
    """Create initial outreach email draft (version 1) for `(user_id, job_id, contact_id)`."""
    handoff = payload.handoff.model_copy(update={"job_id": job_id, "contact_id": contact_id})
    try:
        return await create_initial_email(
            user_id=payload.user_id,
            handoff=handoff,
            llm=_get_llm(request),
            storage=_get_storage(request),
            pinned_instructions=payload.pinned_instructions,
            user_api_key=payload.user_api_key,
        )
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        raise HTTPException(
            status_code=429 if isinstance(exc, RateLimitExceededError) else 401,
            detail={"message": str(exc), "ui_action": exc.ui_action},
        ) from exc


@router.post("/refine", response_model=EmailRefineResult)
async def refine_email_endpoint(
    job_id: str,
    contact_id: str,
    payload: RefineEmailRequest,
    request: Request,
) -> EmailRefineResult:
    """Run one conversational refinement turn (edit, question, revert, compare, approve)."""
    try:
        return await refine_email(
            user_id=payload.user_id,
            job_id=job_id,
            contact_id=contact_id,
            message=payload.message,
            llm=_get_llm(request),
            storage=_get_storage(request),
            user_api_key=payload.user_api_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RateLimitExceededError, MissingAPIKeyError) as exc:
        raise HTTPException(
            status_code=429 if isinstance(exc, RateLimitExceededError) else 401,
            detail={"message": str(exc), "ui_action": exc.ui_action},
        ) from exc


@router.get("/versions", response_model=list[EmailDraft])
async def list_email_versions_endpoint(
    job_id: str,
    contact_id: str,
    request: Request,
    user_id: str = "default-user",
) -> list[EmailDraft]:
    """Return all saved `EmailDraft` versions for `(user_id, job_id, contact_id)`."""
    return await list_email_versions(
        user_id=user_id,
        job_id=job_id,
        contact_id=contact_id,
        storage=_get_storage(request),
    )


@router.post("/revert", response_model=EmailRefineResult)
async def revert_email_endpoint(
    job_id: str,
    contact_id: str,
    payload: RevertEmailRequest,
    request: Request,
) -> EmailRefineResult:
    """Revert the active email draft for `(user_id, job_id, contact_id)` to a previous version."""
    try:
        return await revert_email_version(
            user_id=payload.user_id,
            job_id=job_id,
            contact_id=contact_id,
            target_version=payload.version,
            storage=_get_storage(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
