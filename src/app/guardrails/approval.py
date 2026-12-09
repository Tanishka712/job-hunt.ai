"""HMAC-signed HITL approval payload verification and typed errors for S8."""

from __future__ import annotations

import hashlib
import hmac

from pydantic import BaseModel, Field


class ApprovalInvalidError(PermissionError):
    """Raised when an HITL approval payload has an invalid HMAC or mismatched identity."""


class StaleVersionError(ValueError):
    """Raised when an approval names an outdated resume_version or email_version."""


class NonceReplayError(ValueError):
    """Raised when an already-used nonce is replayed for a different approval selection."""


class ApprovalPayload(BaseModel):
    """HMAC-signed HITL approval payload naming exact approved artifact versions."""

    thread_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    job_id: str = Field(min_length=1)
    contact_id: str = Field(min_length=1)
    resume_version: int = Field(ge=1)
    email_version: int = Field(ge=1)
    nonce: str = Field(min_length=1)
    hmac: str = Field(min_length=16)


def _canonical_approval_bytes(
    *,
    thread_id: str,
    user_id: str,
    job_id: str,
    contact_id: str,
    resume_version: int,
    email_version: int,
    nonce: str,
) -> bytes:
    raw = f"{thread_id}:{user_id}:{job_id}:{contact_id}:v{resume_version}:v{email_version}:{nonce}"
    return raw.encode("utf-8")


def sign_approval_payload(
    *,
    secret_key: str,
    thread_id: str,
    user_id: str,
    job_id: str,
    contact_id: str,
    resume_version: int,
    email_version: int,
    nonce: str,
) -> ApprovalPayload:
    """Create an HMAC-SHA256 signed ApprovalPayload for `POST /approve`."""
    msg = _canonical_approval_bytes(
        thread_id=thread_id,
        user_id=user_id,
        job_id=job_id,
        contact_id=contact_id,
        resume_version=resume_version,
        email_version=email_version,
        nonce=nonce,
    )
    signature = hmac.new(secret_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return ApprovalPayload(
        thread_id=thread_id,
        user_id=user_id,
        job_id=job_id,
        contact_id=contact_id,
        resume_version=resume_version,
        email_version=email_version,
        nonce=nonce,
        hmac=signature,
    )


def verify_approval_payload_hmac(
    payload: ApprovalPayload,
    *,
    secret_key: str,
) -> None:
    """Verify `payload.hmac` using constant-time comparison; raise ApprovalInvalidError if bad."""
    msg = _canonical_approval_bytes(
        thread_id=payload.thread_id,
        user_id=payload.user_id,
        job_id=payload.job_id,
        contact_id=payload.contact_id,
        resume_version=payload.resume_version,
        email_version=payload.email_version,
        nonce=payload.nonce,
    )
    expected = hmac.new(secret_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(payload.hmac, expected):
        raise ApprovalInvalidError("Invalid HMAC signature on approval payload.")
