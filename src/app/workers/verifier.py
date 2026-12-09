"""Post-execution verification loop checking confirmation text and final URL for S11."""

from __future__ import annotations

import re

from app.workers.schemas import SubmissionVerification

_CONFIRMATION_TEXT_PATTERNS = (
    r"thank\s+you\s+for\s+applying",
    r"application\s+(?:has\s+been\s+)?received",
    r"application\s+submitted",
    r"successfully\s+submitted",
    r"we\s+have\s+received\s+your\s+application",
    r"confirmation\s+(?:id|number|code)",
)
_CONFIRMATION_URL_MARKERS = (
    "/confirmation",
    "/thank-you",
    "/thanks",
    "/submitted",
    "/success",
)
_FAILURE_TEXT_PATTERNS = (
    r"something\s+went\s+wrong",
    r"validation\s+error",
    r"failed\s+to\s+submit",
    r"please\s+try\s+again",
    r"submission\s+failed",
)


def _strip_html(html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", text).strip()


def verify_submission_confirmation(html: str, final_url: str) -> SubmissionVerification:
    """Deterministically verify whether the post-submit page confirms application receipt."""
    plain = _strip_html(html)
    lower_plain = plain.lower()
    lower_url = final_url.lower()

    for bad_pat in _FAILURE_TEXT_PATTERNS:
        if re.search(bad_pat, lower_plain):
            return SubmissionVerification(
                verified=False,
                confirmation_text="",
                final_url=final_url,
                reason=f"Post-submit page displayed failure/error signal matching '{bad_pat}'.",
            )

    matched_phrase = ""
    for ok_pat in _CONFIRMATION_TEXT_PATTERNS:
        m = re.search(ok_pat, lower_plain)
        if m:
            matched_phrase = m.group(0)
            break

    url_confirmed = any(marker in lower_url for marker in _CONFIRMATION_URL_MARKERS)

    if matched_phrase or url_confirmed:
        snippet = plain[:220] if plain else matched_phrase
        return SubmissionVerification(
            verified=True,
            confirmation_text=snippet,
            final_url=final_url,
            reason="Verified confirmation text/URL after form submission.",
        )

    return SubmissionVerification(
        verified=False,
        confirmation_text="",
        final_url=final_url,
        reason="No confirmation text or confirmation URL detected after submission.",
    )
