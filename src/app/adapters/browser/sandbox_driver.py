"""Local HTTP sandbox SubmitCapableBrowserDriver for S11 real-submit verification."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

from app.adapters.browser.fixture_driver import LocalFixtureBrowserDriver

BeforeSubmitHook = Callable[[], Awaitable[None]]


class _FormActionExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.form_action: str = ""
        self.has_submit_button: bool = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        amap = {k.lower(): (v or "") for k, v in attrs}
        if t == "form" and not self.form_action:
            self.form_action = amap.get("action", "")
        if (t == "button" and amap.get("type", "submit").lower() == "submit") or (
            t == "input" and amap.get("type", "").lower() == "submit"
        ):
            self.has_submit_button = True


class LocalSandboxBrowserDriver(LocalFixtureBrowserDriver):
    """Submits real HTTP POST requests to a local sandbox ATS server and tracks final URL."""

    def __init__(self, *, before_submit_hook: BeforeSubmitHook | None = None) -> None:
        super().__init__()
        self._current_url: str = ""
        self._before_submit_hook = before_submit_hook

    async def open(self, url: str) -> None:
        """Load form HTML and record initial current_url."""
        await super().open(url)
        self._current_url = url

    async def current_url(self) -> str:
        """Return the current page URL (updated after redirect/POST)."""
        return self._current_url

    async def run_before_submit_hook(self) -> None:
        """Execute optional pre-submit hook (used in S11 mid-run kill-switch tests)."""
        if self._before_submit_hook is not None:
            await self._before_submit_hook()

    async def click_submit(self, selector: str) -> None:
        """Submit filled fields + uploaded PDF via HTTP POST to the form's `action` endpoint."""
        _ = selector
        parser = _FormActionExtractor()
        parser.feed(self._html)
        if not parser.has_submit_button:
            raise LookupError("No submit button found on loaded form.")

        action_url = urljoin(self._current_url, parser.form_action or self._current_url)
        files = {
            sel: (fname, content, "application/pdf")
            for sel, (fname, content) in self.uploaded_files.items()
        }
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            resp = await client.post(action_url, data=self.filled, files=files or None)
            resp.raise_for_status()
            self.submit_clicked = True
            self._html = resp.text
            self._current_url = str(resp.url)
