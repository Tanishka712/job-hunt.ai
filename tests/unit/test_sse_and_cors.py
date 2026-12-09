"""Unit tests for S9 SSE progress ordering, strict CORS, approval challenge, and CLI."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.fakes.llm import MockAgentLLM
from app.cli import async_main
from app.core.container import build_in_memory_storage
from app.main import create_app

VALID_HTML = Path("tests/fixtures/jobs/valid_job.html").read_text(encoding="utf-8")


def _parse_sse_frames(raw_text: str) -> list[tuple[str, dict[str, object]]]:
    """Parse SSE text/event-stream payload into ordered `(event_name, json_data)` tuples."""
    frames: list[tuple[str, dict[str, object]]] = []
    event_name = "message"
    data_lines: list[str] = []
    for line in raw_text.splitlines():
        if line.startswith("event:"):
            event_name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())
        elif line == "" and data_lines:
            payload = json.loads("\n".join(data_lines))
            frames.append((event_name, payload))
            event_name = "message"
            data_lines = []
    if data_lines:
        frames.append((event_name, json.loads("\n".join(data_lines))))
    return frames


@pytest.mark.unit
def test_sse_stream_and_replay_preserve_strict_event_ordering() -> None:
    """POST /runs/stream and GET /runs/{thread_id}/events emit monotonically ordered SSE frames."""
    storage = build_in_memory_storage()
    app = create_app(storage=storage, llm=MockAgentLLM())
    client = TestClient(app)

    resp = client.post(
        "/runs/stream",
        json={
            "user_id": "tanishka",
            "url": "https://jobs.example.com/sse-order-test",
            "raw_html_override": VALID_HTML,
        },
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]

    frames = _parse_sse_frames(resp.text)
    progress_frames = [data for evt, data in frames if evt == "progress"]
    checkpoint_frames = [data for evt, data in frames if evt == "checkpoint"]

    assert len(progress_frames) >= 8
    assert len(checkpoint_frames) == 1

    seqs = [int(str(f["seq"])) for f in progress_frames]
    assert seqs == list(range(1, len(seqs) + 1)), f"Non-monotonic SSE seqs: {seqs}"

    stages = [str(f["stage"]) for f in progress_frames]
    assert stages[0] == "dag_started"
    assert "job_finder_completed" in stages
    assert "parallel_branches_started" in stages
    assert "email_completed" in stages
    assert stages[-1] == "awaiting_approval"

    # Replay via GET /runs/{thread_id}/events returns the exact same ordered sequence
    thread_id = str(checkpoint_frames[0]["thread_id"])
    replay_resp = client.get(f"/runs/{thread_id}/events")
    assert replay_resp.status_code == 200
    assert "text/event-stream" in replay_resp.headers["content-type"]

    replay_frames = _parse_sse_frames(replay_resp.text)
    replay_progress = [data for evt, data in replay_frames if evt == "progress"]
    assert [int(str(f["seq"])) for f in replay_progress] == seqs
    assert [str(f["stage"]) for f in replay_progress] == stages


@pytest.mark.unit
def test_cors_allows_configured_swa_origin_and_blocks_untrusted_origins() -> None:
    """CORS strictly permits only configured SWA/local origins and denies arbitrary origins."""
    swa_origin = "https://mint-job-hunt.azurestaticapps.net"
    app = create_app(
        storage=build_in_memory_storage(),
        llm=MockAgentLLM(),
        allowed_origins=[swa_origin, "http://localhost:3000"],
    )
    client = TestClient(app)

    # Allowed SWA origin receives explicit Access-Control-Allow-Origin
    ok_resp = client.options(
        "/runs",
        headers={
            "Origin": swa_origin,
            "Access-Control-Request-Method": "POST",
        },
    )
    assert ok_resp.status_code == 200
    assert ok_resp.headers.get("access-control-allow-origin") == swa_origin

    # Disallowed attacker origin receives NO Access-Control-Allow-Origin header
    bad_resp = client.options(
        "/runs",
        headers={
            "Origin": "https://evil.attacker.invalid",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert bad_resp.headers.get("access-control-allow-origin") is None


@pytest.mark.unit
def test_approval_challenge_signs_server_side_without_exposing_secret() -> None:
    """POST /runs/{thread_id}/approval-challenge returns a signed payload accepted by /approve."""
    storage = build_in_memory_storage()
    app = create_app(storage=storage, llm=MockAgentLLM())
    client = TestClient(app)

    run_data = client.post(
        "/runs",
        json={
            "user_id": "tanishka",
            "url": "https://jobs.example.com/challenge-test",
            "raw_html_override": VALID_HTML,
        },
    ).json()

    challenge_resp = client.post(
        f"/runs/{run_data['thread_id']}/approval-challenge",
        json={
            "contact_id": run_data["selected_contact_id"],
            "resume_version": run_data["resume_artifact"]["version"],
            "email_version": run_data["email_draft"]["version"],
        },
    )
    assert challenge_resp.status_code == 200
    signed_payload = challenge_resp.json()
    assert "hmac" in signed_payload
    assert "default-dev-approval-secret" not in json.dumps(signed_payload)

    approve_resp = client.post("/approve", json=signed_payload)
    assert approve_resp.status_code == 200
    assert approve_resp.json()["status"] == "APPROVED"


@pytest.mark.unit
async def test_cli_stream_and_openapi_subcommands(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """`stream` and `openapi` CLI subcommands run cleanly in offline mock mode."""
    code = await async_main(
        [
            "stream",
            "tests/fixtures/jobs/valid_job.html",
            "--user-id",
            "cli-tester",
            "--mock",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "=== S9 Live SSE DAG Stream ===" in out
    assert "dag_started" in out
    assert "awaiting_approval" in out

    out_file = tmp_path / "openapi.json"
    code2 = await async_main(["openapi", "--output", str(out_file)])
    assert code2 == 0
    parsed = json.loads(out_file.read_text(encoding="utf-8"))
    assert "/runs/stream" in parsed["paths"]
