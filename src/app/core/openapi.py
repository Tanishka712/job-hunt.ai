"""Deterministic OpenAPI contract exporter for S9 contract testing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI


def export_openapi_schema(app: FastAPI) -> dict[str, Any]:
    """Return a clean, deterministic copy of the FastAPI OpenAPI 3.x specification."""
    schema = app.openapi()
    serialized = json.dumps(schema, sort_keys=True)
    result: dict[str, Any] = json.loads(serialized)
    return result


def write_openapi_schema(app: FastAPI, output_path: Path) -> Path:
    """Write the frozen OpenAPI specification to `output_path` with sorted keys."""
    schema = export_openapi_schema(app)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return output_path
