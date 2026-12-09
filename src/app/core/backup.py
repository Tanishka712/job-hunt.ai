"""S12 Checksummed Cosmos / storage backup and restore drill utilities."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from app.core.container import StorageContainer
from app.ports.storage import (
    ApplicationRecord,
    SessionTurnDoc,
    SessionVersionDoc,
    UserProfile,
)


class BackupIntegrityError(ValueError):
    """Raised when a backup snapshot fails SHA-256 integrity verification during restore."""


class SessionBackupBundle(BaseModel):
    """Complete backup of one isolated `agent_sessions` partition."""

    session_id: str
    state: dict[str, Any] | None = None
    turns: list[SessionTurnDoc] = Field(default_factory=list)
    versions: list[SessionVersionDoc] = Field(default_factory=list)


class StorageBackupPayload(BaseModel):
    """Deterministic data payload protected by the snapshot SHA-256 checksum."""

    profiles: list[UserProfile] = Field(default_factory=list)
    applications: list[ApplicationRecord] = Field(default_factory=list)
    threads: dict[str, dict[str, Any]] = Field(default_factory=dict)
    sessions: list[SessionBackupBundle] = Field(default_factory=list)


class StorageBackupSnapshot(BaseModel):
    """Versioned, SHA-256 checksummed storage backup artifact (zero credentials/secrets)."""

    format_version: str = "1.0"
    created_at: str
    sha256_checksum: str
    payload: StorageBackupPayload


class RestoreDrillReport(BaseModel):
    """Audit report produced by a backup/restore drill."""

    verified_checksum: bool
    restored_profiles: int
    restored_applications: int
    restored_threads: int
    restored_sessions: int


def _compute_payload_sha256(payload: StorageBackupPayload) -> str:
    canonical = json.dumps(payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def export_storage_backup(
    storage: StorageContainer,
    *,
    user_ids: list[str],
    thread_ids: list[str] | None = None,
    session_ids: list[str] | None = None,
) -> StorageBackupSnapshot:
    """Export non-secret profiles, applications, checkpoints, and sessions with SHA-256 checksum."""
    profiles: list[UserProfile] = []
    applications: list[ApplicationRecord] = []
    threads: dict[str, dict[str, Any]] = {}
    sessions: list[SessionBackupBundle] = []

    for uid in user_ids:
        prof = await storage.profile_repo.get(uid)
        if prof is not None:
            profiles.append(prof)
        apps = await storage.application_repo.list_by_user(uid)
        applications.extend(apps)

    for tid in thread_ids or []:
        cp = await storage.thread_store.get_checkpoint(tid)
        if cp is not None:
            threads[tid] = cp

    for sid in session_ids or []:
        state = await storage.agent_session_store.get_state(sid)
        turns = await storage.agent_session_store.list_turns(sid)
        versions = await storage.agent_session_store.list_versions(sid)
        if state is not None or turns or versions:
            sessions.append(
                SessionBackupBundle(
                    session_id=sid,
                    state=state,
                    turns=turns,
                    versions=versions,
                )
            )

    payload = StorageBackupPayload(
        profiles=profiles,
        applications=applications,
        threads=threads,
        sessions=sessions,
    )
    checksum = _compute_payload_sha256(payload)
    return StorageBackupSnapshot(
        created_at=datetime.now(UTC).isoformat(),
        sha256_checksum=checksum,
        payload=payload,
    )


async def restore_storage_backup(
    snapshot: StorageBackupSnapshot,
    target_storage: StorageContainer,
) -> RestoreDrillReport:
    """Verify SHA-256 checksum and restore all records into `target_storage`."""
    expected = _compute_payload_sha256(snapshot.payload)
    if snapshot.sha256_checksum != expected:
        raise BackupIntegrityError(
            "Backup snapshot SHA-256 checksum mismatch — aborting restore to prevent corruption."
        )

    for profile in snapshot.payload.profiles:
        await target_storage.profile_repo.upsert(profile)

    for record in snapshot.payload.applications:
        await target_storage.application_repo.upsert(record)

    for tid, checkpoint in snapshot.payload.threads.items():
        await target_storage.thread_store.put_checkpoint(tid, checkpoint)

    for bundle in snapshot.payload.sessions:
        if bundle.state is not None:
            await target_storage.agent_session_store.put_state(bundle.session_id, bundle.state)
        for turn in bundle.turns:
            await target_storage.agent_session_store.append_turn(turn)
        for ver in bundle.versions:
            await target_storage.agent_session_store.save_version(ver)

    return RestoreDrillReport(
        verified_checksum=True,
        restored_profiles=len(snapshot.payload.profiles),
        restored_applications=len(snapshot.payload.applications),
        restored_threads=len(snapshot.payload.threads),
        restored_sessions=len(snapshot.payload.sessions),
    )
