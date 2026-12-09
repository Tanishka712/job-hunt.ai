"""Local HTTP fixture BrowserDriver for fast, deterministic S10 dry-run tests and CLI demos."""

from __future__ import annotations

import struct
import zlib
from html.parser import HTMLParser

import httpx

_CAPTCHA_MARKERS = (
    "g-recaptcha",
    "h-captcha",
    "cf-turnstile",
    "recaptcha/api.js",
    "captcha-container",
)


def _build_minimal_png(label: str) -> bytes:
    """Construct a valid 1x1 PNG image with a tEXt metadata chunk describing the dry-run state."""
    sig = b"\x89PNG\r\n\x1a\n"

    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    ihdr = _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    text_data = b"Comment\x00" + label.encode("ascii", errors="replace")[:200]
    text_chunk = _chunk(b"tEXt", text_data)
    raw_scanline = b"\x00\x20\x60\xb0"  # filter byte + 1 RGB pixel
    idat = _chunk(b"IDAT", zlib.compress(raw_scanline))
    iend = _chunk(b"IEND", b"")
    return sig + ihdr + text_chunk + idat + iend


class _FormFieldExtractor(HTMLParser):
    """Collect input/textarea/select elements and their attributes from served HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.elements: list[tuple[str, dict[str, str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l in ("input", "textarea", "select"):
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            self.elements.append((tag_l, attr_map))


def _matches_selector(tag: str, attrs: dict[str, str], selector: str) -> bool:
    sel = selector.strip()
    if sel.startswith("#"):
        return attrs.get("id") == sel[1:]
    if "[" in sel and sel.endswith("]"):
        prefix, bracket = sel.split("[", 1)
        if prefix and prefix.lower() != tag:
            return False
        inner = bracket[:-1]
        if "=" in inner:
            attr_name, attr_val = inner.split("=", 1)
            cleaned_val = attr_val.strip().strip('"').strip("'")
            return attrs.get(attr_name.strip().lower()) == cleaned_val
        return inner.strip().lower() in attrs
    return tag == sel.lower()


class LocalFixtureBrowserDriver:
    """Real-HTTP HTML form driver that validates selectors and never clicks submit."""

    def __init__(self) -> None:
        self.opened_urls: list[str] = []
        self.filled: dict[str, str] = {}
        self.uploaded_files: dict[str, tuple[str, bytes]] = {}
        self.submit_clicked: bool = False
        self._html: str = ""
        self._elements: list[tuple[str, dict[str, str]]] = []
        self._closed: bool = False

    async def open(self, url: str) -> None:
        """Fetch real HTML over HTTP from `url` and index all form elements."""
        self.opened_urls.append(url)
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            self._html = resp.text
        parser = _FormFieldExtractor()
        parser.feed(self._html)
        self._elements = parser.elements

    async def get_html(self) -> str:
        """Return loaded HTML string."""
        return self._html

    def _assert_selector_exists(self, selector: str) -> None:
        for tag, attrs in self._elements:
            if _matches_selector(tag, attrs, selector):
                return
        raise LookupError(f"Selector '{selector}' not found in loaded HTML.")

    async def fill(self, selector: str, value: str) -> None:
        """Validate selector exists on the loaded form and record the filled value."""
        self._assert_selector_exists(selector)
        self.filled[selector] = value

    async def upload_file(self, selector: str, filename: str, content: bytes) -> None:
        """Validate file input selector exists and record uploaded filename + PDF bytes."""
        self._assert_selector_exists(selector)
        self.uploaded_files[selector] = (filename, bytes(content))

    async def screenshot(self) -> bytes:
        """Return a valid PNG screenshot capturing filled field count and URL."""
        url = self.opened_urls[-1] if self.opened_urls else "about:blank"
        label = f"dry-run url={url} filled={len(self.filled)} files={len(self.uploaded_files)}"
        return _build_minimal_png(label)

    async def has_captcha(self) -> bool:
        """Detect known CAPTCHA / anti-bot markers in the loaded HTML."""
        lower = self._html.lower()
        return any(marker in lower for marker in _CAPTCHA_MARKERS)

    async def close(self) -> None:
        """Mark driver closed."""
        self._closed = True
