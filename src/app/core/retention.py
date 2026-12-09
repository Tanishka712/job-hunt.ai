"""S12 Data retention policy registry and storage TTL compliance verifier."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.core.container import StorageContainer


class RetentionPolicy(BaseModel):
    """Declarative retention / TTL specification for a storage container."""

    container: str
    retention_days: int
    ttl_seconds: int
    enforcement: str
    rationale: str


RETENTION_POLICIES: dict[str, RetentionPolicy] = {
    "job_hashes": RetentionPolicy(
        container="job_hashes",
        retention_days=30,
        ttl_seconds=2_592_000,
        enforcement="cosmos_container_default_ttl",
        rationale="Prevent duplicate applications within 30 days and auto-expire stale hashes.",
    ),
    "global_jobs": RetentionPolicy(
        container="global_jobs",
        retention_days=30,
        ttl_seconds=2_592_000,
        enforcement="cosmos_container_default_ttl",
        rationale="Cross-user cache of parsed JobSpecs expires after 30 days.",
    ),
    "company_briefs": RetentionPolicy(
        container="company_briefs",
        retention_days=7,
        ttl_seconds=604_800,
        enforcement="cosmos_container_default_ttl",
        rationale="Keep researched company news, turnover, and fresher packages fresh weekly.",
    ),
    "screenshots": RetentionPolicy(
        container="screenshots",
        retention_days=14,
        ttl_seconds=1_209_600,
        enforcement="blob_lifecycle_management_policy",
        rationale="Purge dry-run and submission debugging screenshots after 14 days to cut cost.",
    ),
    "agent_sessions": RetentionPolicy(
        container="agent_sessions",
        retention_days=90,
        ttl_seconds=7_776_000,
        enforcement="scheduled_archival_job",
        rationale="Retain conversational refinement history and versions for 90 days.",
    ),
    "applications": RetentionPolicy(
        container="applications",
        retention_days=365,
        ttl_seconds=31_536_000,
        enforcement="annual_audit_export_then_purge",
        rationale="Preserve user application history and HITL audit log for 1 year.",
    ),
}


class RetentionAuditReport(BaseModel):
    """Result of auditing live storage container TTLs against RETENTION_POLICIES."""

    compliant: bool
    checked_containers: list[str] = Field(default_factory=list)
    violations: list[str] = Field(default_factory=list)


def verify_storage_retention_config(storage: StorageContainer) -> RetentionAuditReport:
    """Verify TTL-backed storage repos match declared S12 retention policies."""
    checked = ["job_hashes", "global_jobs", "company_briefs"]
    violations: list[str] = []

    checks = [
        ("job_hashes", storage.job_hash_repo.default_ttl_seconds),
        ("global_jobs", storage.global_job_cache_repo.default_ttl_seconds),
        ("company_briefs", storage.company_brief_cache_repo.default_ttl_seconds),
    ]
    for name, actual_ttl in checks:
        expected = RETENTION_POLICIES[name].ttl_seconds
        if actual_ttl != expected:
            violations.append(
                f"Container '{name}' TTL mismatch: actual={actual_ttl}s, expected={expected}s."
            )

    return RetentionAuditReport(
        compliant=len(violations) == 0,
        checked_containers=checked,
        violations=violations,
    )
