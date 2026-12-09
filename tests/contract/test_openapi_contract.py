"""Contract tests verifying frozen OpenAPI specification matches the live FastAPI app."""

import json
from pathlib import Path

import pytest

from app.adapters.fakes.llm import MockAgentLLM
from app.core.container import build_in_memory_storage
from app.core.openapi import export_openapi_schema
from app.main import create_app

FROZEN_OPENAPI_PATH = Path("docs/openapi.json")

REQUIRED_PATHS = {
    "/health": {"get"},
    "/version": {"get"},
    "/jobs/ingest": {"post"},
    "/jobs/{job_id}/resume": {"post"},
    "/jobs/{job_id}/resume/refine": {"post"},
    "/jobs/{job_id}/resume/versions": {"get"},
    "/jobs/{job_id}/resume/revert": {"post"},
    "/jobs/{job_id}/networker": {"post"},
    "/jobs/{job_id}/research": {"post"},
    "/jobs/{job_id}/email/{contact_id}": {"post"},
    "/jobs/{job_id}/email/{contact_id}/refine": {"post"},
    "/jobs/{job_id}/email/{contact_id}/versions": {"get"},
    "/jobs/{job_id}/email/{contact_id}/revert": {"post"},
    "/runs": {"post"},
    "/runs/stream": {"post"},
    "/runs/{thread_id}": {"get"},
    "/runs/{thread_id}/events": {"get"},
    "/runs/{thread_id}/approval-challenge": {"post"},
    "/approve": {"post"},
}


@pytest.mark.contract
def test_frozen_openapi_spec_matches_live_app() -> None:
    """Frozen docs/openapi.json must match live FastAPI schema without unintended drift."""
    assert FROZEN_OPENAPI_PATH.is_file(), "Missing frozen OpenAPI spec at docs/openapi.json"
    frozen = json.loads(FROZEN_OPENAPI_PATH.read_text(encoding="utf-8"))

    app = create_app(storage=build_in_memory_storage(), llm=MockAgentLLM())
    live = export_openapi_schema(app)

    assert live == frozen, (
        "Live OpenAPI schema drifted from frozen docs/openapi.json. "
        "Re-export with `python -m app.cli openapi --output docs/openapi.json` if intentional."
    )


@pytest.mark.contract
def test_openapi_spec_declares_all_required_s0_to_s9_routes() -> None:
    """Every S0-S9 route and HTTP method must be documented in the OpenAPI spec."""
    app = create_app(storage=build_in_memory_storage(), llm=MockAgentLLM())
    schema = export_openapi_schema(app)
    paths = schema.get("paths", {})

    for path, methods in REQUIRED_PATHS.items():
        assert path in paths, f"Missing route '{path}' in OpenAPI spec"
        for method in methods:
            assert method in paths[path], f"Missing method '{method.upper()}' for '{path}'"
            operation = paths[path][method]
            assert "200" in operation.get("responses", {}), (
                f"Route '{method.upper()} {path}' missing 200 response schema"
            )
