"""FastAPI entrypoint for MINT Job Hunt AI."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.adapters.llm.groq_adapter import GroqAdapter
from app.api.company_research import router as company_research_router
from app.api.dag import router as dag_router
from app.api.email import router as email_router
from app.api.jobs import router as jobs_router
from app.api.networker import router as networker_router
from app.api.observability import router as observability_router
from app.api.resume import router as resume_router
from app.api.worker_controls import router as worker_controls_router
from app.core.container import StorageContainer, build_in_memory_storage
from app.core.seed import seed_user_data
from app.core.settings import get_settings
from app.ports.llm import LLMClient
from app.workers.controls import WorkerSafetyControls


def create_app(
    *,
    storage: StorageContainer | None = None,
    llm: LLMClient | None = None,
    allowed_origins: list[str] | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    settings = get_settings()
    resolved_storage = storage or build_in_memory_storage()
    auto_seed = storage is None

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if auto_seed:
            resume_file = Path(settings.core_resume_path)
            await seed_user_data(
                user_id=settings.default_user_id,
                profile_repo=resolved_storage.profile_repo,
                blob_store=resolved_storage.blob_store,
                vector_store=resolved_storage.vector_store,
                resume_path=resume_file if resume_file.is_file() else None,
            )
        yield

    application = FastAPI(title="MINT Job Hunt AI", version="0.1.0", lifespan=_lifespan)
    origins = allowed_origins if allowed_origins is not None else settings.cors_origins()
    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )
    application.state.storage = resolved_storage
    application.state.llm = llm or GroqAdapter(default_api_key=settings.active_groq_api_key())
    application.state.worker_controls = WorkerSafetyControls(
        daily_application_cap=settings.daily_application_cap,
        kill_switch_active=settings.worker_kill_switch,
    )

    @application.get("/health")
    async def health() -> dict[str, str]:
        """Return service liveness status."""
        return {"status": "ok"}

    @application.get("/version")
    async def version() -> dict[str, str]:
        """Return deployed git SHA and environment name."""
        curr = get_settings()
        return {
            "git_sha": curr.git_sha,
            "environment": curr.environment,
        }

    application.include_router(jobs_router)
    application.include_router(resume_router)
    application.include_router(networker_router)
    application.include_router(company_research_router)
    application.include_router(email_router)
    application.include_router(dag_router)
    application.include_router(worker_controls_router)
    application.include_router(observability_router)
    return application


app = create_app()
