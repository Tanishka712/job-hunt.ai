"""Deterministic ATS form selector mapper for S10 Playwright Dry-Run Worker."""

from __future__ import annotations

from html.parser import HTMLParser

from app.workers.schemas import FormSelectorMapping


class SelectorNotFoundError(LookupError):
    """Raised when a required ATS form field selector cannot be resolved in the page HTML."""


_CANDIDATE_SELECTORS: dict[str, tuple[str, ...]] = {
    "full_name": (
        "#full_name",
        'input[name="full_name"]',
        'input[name="name"]',
        "#first_name",
    ),
    "email": (
        "#email",
        'input[name="email"]',
        'input[type="email"]',
    ),
    "resume_file": (
        "#resume",
        'input[name="resume"]',
        'input[type="file"]',
    ),
    "phone": (
        "#phone",
        'input[name="phone"]',
        'input[type="tel"]',
    ),
    "location": (
        "#location",
        'input[name="location"]',
    ),
    "linkedin_url": (
        "#linkedin",
        'input[name="linkedin"]',
        'input[name="urls[LinkedIn]"]',
    ),
    "cover_note": (
        "#cover_letter",
        'textarea[name="cover_letter"]',
        'textarea[name="note"]',
    ),
}


class _HTMLInputIndexer(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements: list[tuple[str, dict[str, str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("input", "textarea", "select"):
            self.elements.append((t, {k.lower(): (v or "") for k, v in attrs}))


def _selector_present(elements: list[tuple[str, dict[str, str]]], selector: str) -> bool:
    sel = selector.strip()
    for tag, attrs in elements:
        if sel.startswith("#") and attrs.get("id") == sel[1:]:
            return True
        if "[" in sel and sel.endswith("]"):
            prefix, bracket = sel.split("[", 1)
            if prefix and prefix.lower() != tag:
                continue
            inner = bracket[:-1]
            if "=" in inner:
                attr_name, attr_val = inner.split("=", 1)
                val = attr_val.strip().strip('"').strip("'")
                if attrs.get(attr_name.strip().lower()) == val:
                    return True
            elif inner.strip().lower() in attrs:
                return True
    return False


def _resolve_field(
    elements: list[tuple[str, dict[str, str]]],
    field_name: str,
    *,
    required: bool,
) -> str | None:
    for candidate in _CANDIDATE_SELECTORS[field_name]:
        if _selector_present(elements, candidate):
            return candidate
    if required:
        raise SelectorNotFoundError(
            f"Missing required form selector for '{field_name}' "
            f"(tried: {', '.join(_CANDIDATE_SELECTORS[field_name])})."
        )
    return None


def resolve_form_selectors(html: str) -> FormSelectorMapping:
    """Resolve required and optional ATS CSS selectors from raw form HTML."""
    indexer = _HTMLInputIndexer()
    indexer.feed(html)
    elements = indexer.elements

    full_name = _resolve_field(elements, "full_name", required=True)
    email = _resolve_field(elements, "email", required=True)
    resume_file = _resolve_field(elements, "resume_file", required=True)
    assert full_name is not None and email is not None and resume_file is not None

    return FormSelectorMapping(
        full_name=full_name,
        email=email,
        resume_file=resume_file,
        phone=_resolve_field(elements, "phone", required=False),
        location=_resolve_field(elements, "location", required=False),
        linkedin_url=_resolve_field(elements, "linkedin_url", required=False),
        cover_note=_resolve_field(elements, "cover_note", required=False),
    )


class _SubmitButtonIndexer(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements: list[tuple[str, dict[str, str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("button", "input"):
            self.elements.append((t, {k.lower(): (v or "") for k, v in attrs}))


_SUBMIT_CANDIDATES: tuple[str, ...] = (
    "#submit-btn",
    "#submit_app",
    'button[type="submit"]',
    'input[type="submit"]',
)


def resolve_submit_selector(html: str) -> str:
    """Resolve the form's submit button CSS selector or raise SelectorNotFoundError."""
    indexer = _SubmitButtonIndexer()
    indexer.feed(html)
    for candidate in _SUBMIT_CANDIDATES:
        if _selector_present(indexer.elements, candidate):
            return candidate
    raise SelectorNotFoundError("Missing submit button selector on application form.")
