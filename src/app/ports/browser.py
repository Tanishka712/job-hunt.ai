"""Browser automation port protocol (zero external SDK imports)."""

from __future__ import annotations

from typing import Protocol


class BrowserDriver(Protocol):
    """Port abstracting Playwright / local fixture browser automation (dry-run safe)."""

    async def open(self, url: str) -> None:
        """Navigate to the target application URL."""
        ...

    async def get_html(self) -> str:
        """Return the loaded page HTML."""
        ...

    async def fill(self, selector: str, value: str) -> None:
        """Fill an input or textarea matching `selector`."""
        ...

    async def upload_file(self, selector: str, filename: str, content: bytes) -> None:
        """Attach a file (e.g. tailored resume PDF) to a file input matching `selector`."""
        ...

    async def screenshot(self) -> bytes:
        """Capture a PNG screenshot of the current page state."""
        ...

    async def has_captcha(self) -> bool:
        """Return True if CAPTCHA or anti-bot verification widgets are detected."""
        ...

    async def close(self) -> None:
        """Release browser resources cleanly."""
        ...


class SubmitCapableBrowserDriver(BrowserDriver, Protocol):
    """Extended browser port used exclusively by S11 real-submit executor."""

    async def current_url(self) -> str:
        """Return the current page URL after navigation or form submission."""
        ...

    async def click_submit(self, selector: str) -> None:
        """Click the submit control matching `selector` and await navigation/response."""
        ...
