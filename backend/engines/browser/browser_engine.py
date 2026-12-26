"""Phase 7: Browser Intelligence Engine (Playwright DOM + Trafilatura + Authorized Downloads)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

import httpx

from backend.config import BASE_DIR
from backend.security.policy import wrap_untrusted_content

# Store any Playwright browser artifacts on D: to protect C:
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(BASE_DIR / ".cache" / "ms-playwright"))


class BrowserEngine:
    """DOM-first browser automation using installed Chrome/Edge via Playwright."""

    def __init__(self) -> None:
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None

    async def _ensure_page(self) -> Any:
        if self._page is not None and not self._page.is_closed():
            return self._page
        from playwright.async_api import async_playwright

        if self._pw is None:
            self._pw = await async_playwright().start()
        if self._browser is None:
            # Prefer installed system Chrome or Edge so zero extra browser download is needed on C:
            for channel in ("chrome", "msedge", None):
                try:
                    kwargs: dict[str, Any] = {"headless": False}
                    if channel:
                        kwargs["channel"] = channel
                    self._browser = await self._pw.chromium.launch(**kwargs)
                    break
                except Exception:
                    continue
        if self._browser is None:
            raise RuntimeError("No Chromium/Chrome/Edge browser available for Playwright.")
        if self._context is None:
            self._context = await self._browser.new_context(accept_downloads=True)
        self._page = await self._context.new_page()
        return self._page

    async def navigate(self, url: str) -> dict[str, Any]:
        page = await self._ensure_page()
        target = url if url.startswith(("http://", "https://")) else f"https://{url}"
        await page.goto(target, wait_until="domcontentloaded", timeout=25000)
        title = await page.title()
        text = await page.inner_text("body")
        return {
            "status": "navigated",
            "url": page.url,
            "title": title,
            "content_preview": wrap_untrusted_content(page.url, text[:2000]),
        }

    async def inspect_dom(self, limit: int = 35) -> dict[str, Any]:
        page = await self._ensure_page()
        elements = await page.evaluate(
            """(limit) => {
                const items = [];
                const els = document.querySelectorAll('a, button, input, select, textarea, [role="button"]');
                for (const el of els) {
                    if (items.length >= limit) break;
                    const rect = el.getBoundingClientRect();
                    if (rect.width === 0 && rect.height === 0) continue;
                    items.push({
                        tag: el.tagName.toLowerCase(),
                        type: el.getAttribute('type') || '',
                        text: (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder') || '').trim().slice(0, 60),
                        id: el.id || '',
                        name: el.getAttribute('name') || '',
                    });
                }
                return items;
            }""",
            limit,
        )
        return {"url": page.url, "title": await page.title(), "elements": elements}

    async def click(self, text_or_selector: str) -> dict[str, Any]:
        page = await self._ensure_page()
        try:
            await page.get_by_text(text_or_selector, exact=False).first.click(timeout=4000)
            return {"status": "clicked", "target": text_or_selector, "url": page.url}
        except Exception:
            await page.locator(text_or_selector).first.click(timeout=4000)
            return {"status": "clicked_selector", "target": text_or_selector, "url": page.url}

    async def fill(self, selector_or_placeholder: str, value: str, press_enter: bool = False) -> dict[str, Any]:
        page = await self._ensure_page()
        try:
            loc = page.get_by_placeholder(selector_or_placeholder, exact=False).first
            await loc.fill(value, timeout=3000)
        except Exception:
            loc = page.locator(selector_or_placeholder).first
            await loc.fill(value, timeout=3000)
        if press_enter:
            await loc.press("Enter")
        return {"status": "filled", "target": selector_or_placeholder, "pressed_enter": press_enter}

    async def list_tabs(self) -> list[dict[str, Any]]:
        if self._context is None:
            return []
        tabs = []
        for idx, p in enumerate(self._context.pages):
            tabs.append({"index": idx, "url": p.url, "title": await p.title()})
        return tabs

    async def capture_screenshot(self, output_path: Optional[str] = None, full_page: bool = False) -> dict[str, Any]:
        """Capture a real Playwright screenshot on D: for visual review & before/after verification."""
        page = await self._ensure_page()
        out = Path(output_path) if output_path else (BASE_DIR / ".cache" / "screenshots" / "browser_latest.png")
        out.parent.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(out), full_page=full_page)
        return {"status": "captured", "path": str(out), "url": page.url, "size_bytes": out.stat().st_size}

    async def download_file(self, url: str, dest_dir: Optional[str] = None) -> dict[str, Any]:
        """Download an authorized file with streaming size tracking and verification."""
        out_dir = Path(dest_dir) if dest_dir else (BASE_DIR / ".cache" / "downloads")
        out_dir.mkdir(parents=True, exist_ok=True)
        filename = url.rstrip("/").split("/")[-1].split("?")[0] or "download.bin"
        dest_path = out_dir / filename

        bytes_downloaded = 0
        async with httpx.AsyncClient(follow_redirects=True, timeout=60.0) as client:
            async with client.stream("GET", url) as resp:
                resp.raise_for_status()
                with dest_path.open("wb") as f:
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        f.write(chunk)
                        bytes_downloaded += len(chunk)

        return {
            "status": "downloaded",
            "path": str(dest_path),
            "bytes": bytes_downloaded,
            "exists": dest_path.exists(),
        }

    async def extract_article(self, url: str) -> dict[str, Any]:
        """Fast static HTML extraction via trafilatura without opening a browser."""
        import trafilatura

        async with httpx.AsyncClient(follow_redirects=True, timeout=20.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
        extracted = trafilatura.extract(resp.text) or ""
        return {
            "url": url,
            "content": wrap_untrusted_content(url, extracted[:4000]),
        }

    async def close(self) -> None:
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
            self._context = None
            self._page = None
        if self._pw is not None:
            await self._pw.stop()
            self._pw = None


browser_engine = BrowserEngine()
