"""Deterministic heuristic verifier for S7 Email Customizer / Outreach Agent."""

from __future__ import annotations

import re

from app.agents.email.schemas import EmailDraftContent, EmailHandoff, EmailVerifierReport
from app.guardrails.pii_shield import contains_secret

MAX_EMAIL_WORDS = 150
_CTA_PATTERNS = (
    r"\?",
    r"\bopen to\b",
    r"\bquick\s+(?:chat|call|intro)\b",
    r"\bbrief\s+(?:chat|call|intro)\b",
    r"\b1[05]-minute\b",
    r"\bwould you\b",
    r"\blet me know\b",
    r"\bhappy to\s+(?:chat|connect|share|discuss)\b",
    r"\blove to\s+(?:connect|chat|discuss)\b",
)
_METRIC_RE = re.compile(
    r"(?:\$\d+(?:\.\d+)?[kKmMbB]?\+?|\b\d+(?:\.\d+)?(?:%|\+|(?:x|k|m|b|lpa)\+?\b))",
    re.IGNORECASE,
)
_NEVER_MENTION_RE = re.compile(
    r"(?:never\s+mention|do\s+not\s+mention|don't\s+mention|avoid\s+mentioning)\s+([a-zA-Z0-9_\-\s]{2,40})",
    re.IGNORECASE,
)
_UNDER_WORDS_RE = re.compile(r"under\s+(\d{2,3})\s+words", re.IGNORECASE)


def _extract_metrics(text: str) -> set[str]:
    """Extract normalized metric tokens (%, +, $, x, k/M/B/LPA) for grounding verification."""
    return {m.group(0).lower() for m in _METRIC_RE.finditer(text)}


def _has_clear_cta(body: str) -> bool:
    """Return True if the email body contains a clear, polite Call-To-Action."""
    lower = body.lower()
    return any(re.search(pat, lower) for pat in _CTA_PATTERNS)


def verify_email_draft(
    draft: EmailDraftContent,
    *,
    handoff: EmailHandoff,
    pinned_instructions: list[str] | None = None,
) -> EmailVerifierReport:
    """Enforce word count (<150), CTA, subject, PII safety, handoff grounding, and pinned rules."""
    violations: list[str] = []
    pinned = pinned_instructions or []

    # 1. Subject presence
    clean_subject = draft.subject.strip()
    subject_present = 3 <= len(clean_subject) <= 120
    if not subject_present:
        violations.append("Subject must be between 3 and 120 characters.")

    # 2. Word count (< 150 words, or stricter pinned cap)
    word_count = len(draft.body.split())
    max_words = MAX_EMAIL_WORDS
    for instr in pinned:
        m = _UNDER_WORDS_RE.search(instr)
        if m:
            max_words = min(max_words, int(m.group(1)))

    word_count_ok = 0 < word_count < max_words
    if not word_count_ok:
        violations.append(
            f"Email body has {word_count} words; must be strictly under {max_words} words."
        )

    # 3. Clear Call-To-Action
    has_clear_cta = _has_clear_cta(draft.body)
    if not has_clear_cta:
        violations.append("Email body lacks a clear, polite Call-To-Action (CTA).")

    # 4. PII & secret safety
    pii_free = not (contains_secret(draft.subject) or contains_secret(draft.body))
    if not pii_free:
        violations.append("Email draft contains unredacted secret or private PII.")

    # 5. Grounding against EmailHandoff (reject fabricated numeric claims)
    evidence_corpus = " ".join(
        [
            handoff.job_title,
            handoff.company,
            handoff.resume_summary,
            *handoff.resume_highlights,
            handoff.company_brief_summary,
            *handoff.company_highlights,
        ]
    )
    allowed_metrics = _extract_metrics(evidence_corpus)
    draft_metrics = _extract_metrics(f"{draft.subject} {draft.body}")
    # Allow benign scheduling durations like "10-minute" / "15-minute" (not matched by _METRIC_RE)
    invented_metrics = sorted(m for m in draft_metrics if m not in allowed_metrics)
    grounded_in_handoff = len(invented_metrics) == 0
    if not grounded_in_handoff:
        bad_metrics = ", ".join(invented_metrics)
        violations.append(f"Email cites metric(s) absent from handoff: {bad_metrics}")

    # 6. Durable pinned instructions ("never mention X")
    pinned_respected = True
    combined_lower = f"{draft.subject}\n{draft.body}".lower()
    for instr in pinned:
        for match in _NEVER_MENTION_RE.finditer(instr):
            forbidden = match.group(1).strip().rstrip(".,;!?").lower()
            if forbidden and forbidden in combined_lower:
                pinned_respected = False
                violations.append(f"Violated pinned instruction '{instr}' (found '{forbidden}').")

    passed = (
        subject_present
        and word_count_ok
        and has_clear_cta
        and pii_free
        and grounded_in_handoff
        and pinned_respected
        and not violations
    )
    return EmailVerifierReport(
        passed=passed,
        subject_present=subject_present,
        word_count=word_count,
        word_count_ok=word_count_ok,
        has_clear_cta=has_clear_cta,
        pii_free=pii_free,
        grounded_in_handoff=grounded_in_handoff,
        pinned_respected=pinned_respected,
        violations=violations,
    )
