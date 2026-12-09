"""Production Playwright Chromium BrowserDriver adapter (lazy import, dry-run safe)."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

_CAPTCHA_SELECTORS = (
    ".g-recaptcha",
    "iframe[src*='recaptcha']",
    ".h-captcha",
    "iframe[src*='hcaptcha']",
    ".cf-turnstile",
)


class PlaywrightBrowserDriver:
    """Headless Chromium driver backed by `playwright.async_api` (S10 dry-run: no submit)."""

    def __init__(self, *, headless: bool = True) -> None:
        self._headless = headless
        self._playwright: Any = None
        self._browser: Any = None
        self._page: Any = None
        self._temp_files: list[Path] = []
        self.submit_clicked: bool = False

    async def _ensure_page(self) -> Any:
        if self._page is not None:
            return self._page
        try:
            from playwright.async_api import async_playwright  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "Playwright is not installed. Run `pip install playwright && "
                "playwright install chromium` to use PlaywrightBrowserDriver."
            ) from exc

        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(headless=self._headless)
        self._page = await self._browser.new_page()
        return self._page

    async def open(self, url: str) -> None:
        """Navigate Chromium to `url`."""
        page = await self._ensure_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=30_000)

    async def get_html(self) -> str:
        """Return rendered DOM HTML."""
        page = await self._ensure_page()
        content: str = await page.content()
        return content

    async def fill(self, selector: str, value: str) -> None:
        """Fill input or textarea matching `selector`."""
        page = await self._ensure_page()
        await page.fill(selector, value, timeout=10_000)

    async def upload_file(self, selector: str, filename: str, content: bytes) -> None:
        """Write PDF bytes to a temp file and attach it to the file input."""
        page = await self._ensure_page()
        tmp_dir = Path(tempfile.mkdtemp(prefix="mint-resume-"))
        pdf_path = tmp_dir / filename
        pdf_path.write_bytes(content)
        self._temp_files.append(pdf_path)
        await page.set_input_files(selector, str(pdf_path), timeout=10_000)

    async def screenshot(self) -> bytes:
        """Capture full-page PNG screenshot bytes."""
        page = await self._ensure_page()
        data: bytes = await page.screenshot(full_page=True, type="png")
        return data

    async def has_captcha(self) -> bool:
        """Check whether any CAPTCHA / anti-bot widget is present on the page."""
        page = await self._ensure_page()
        for sel in _CAPTCHA_SELECTORS:
            if await page.locator(sel).count() > 0:
                return True
        return False

    async def close(self) -> None:
        """Close Chromium, stop Playwright, and clean up temporary PDF files."""
        if self._browser is not None:
            await self._browser.close()
        if self._playwright is not None:
            await self._playwright.stop()
        for path in self._temp_files:
            path.unlink(missing_ok=True)
        self._temp_files.clear()
        self._page = None
        self._browser = None
        self._playwright = None


class PlaywrightSubmitDriver(PlaywrightBrowserDriver):
    """Submit-capable Playwright Chromium adapter used exclusively by S11 when enabled."""

    async def current_url(self) -> str:
        """Return the active Chromium page URL."""
        page = await self._ensure_page()
        return str(page.url)

    async def click_submit(self, selector: str) -> None:
        """Click the verified submit selector and wait for post-submit network settle."""
        page = await self._ensure_page()
        await page.click(selector, timeout=10_000)
        self.submit_clicked = True
        await page.wait_for_load_state("domcontentloaded", timeout=15_000)
