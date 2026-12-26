"""Autonomous Visual QA Engine: Multi-Viewport Playwright Inspection, Accessibility, Console/Network & Pixel Diff."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image

from backend.config import BASE_DIR
from backend.engines.browser.browser_engine import browser_engine

QA_DIR = BASE_DIR / ".cache" / "visual_qa"

DEFAULT_VIEWPORTS = (
    ("desktop", 1280, 800),
    ("tablet", 768, 1024),
    ("mobile", 390, 844),
)


def compute_image_diff_percent(before_path: str, after_path: str) -> dict[str, Any]:
    """Compute pixel-level visual difference percentage between two screenshots."""
    p1, p2 = Path(before_path), Path(after_path)
    if not p1.exists() or not p2.exists():
        return {"status": "error", "error": "One or both screenshot paths do not exist."}
    im1 = np.asarray(Image.open(p1).convert("RGB"), dtype=np.int16)
    im2 = np.asarray(Image.open(p2).convert("RGB"), dtype=np.int16)
    if im1.shape != im2.shape:
        im2_resized = Image.open(p2).convert("RGB").resize((im1.shape[1], im1.shape[0]))
        im2 = np.asarray(im2_resized, dtype=np.int16)
    diff = np.abs(im1 - im2)
    changed_mask = np.any(diff > 12, axis=2)
    pct = round(float(np.mean(changed_mask)) * 100.0, 3)
    return {"status": "ok", "changed_percent": pct, "shape": list(im1.shape)}


async def inspect_page_visual_qa(
    url: str,
    tag: str = "run",
    viewports: tuple[tuple[str, int, int], ...] = DEFAULT_VIEWPORTS,
    out_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Run real multi-viewport Visual QA with DOM, accessibility, console, network, and screenshot checks."""
    target_dir = out_dir or QA_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    page = await browser_engine._ensure_page()
    console_errors: list[str] = []
    network_failures: list[dict[str, Any]] = []

    def _on_console(msg: Any) -> None:
        if msg.type == "error":
            console_errors.append(str(msg.text)[:240])

    def _on_response(resp: Any) -> None:
        if resp.status >= 400 and "favicon.ico" not in resp.url:
            network_failures.append({"url": resp.url, "status": resp.status})

    page.on("console", _on_console)
    page.on("response", _on_response)

    defects: list[dict[str, str]] = []
    screenshots: dict[str, str] = {}
    viewport_reports: list[dict[str, Any]] = []

    try:
        for vp_name, width, height in viewports:
            await page.set_viewport_size({"width": width, "height": height})
            await page.goto(url, wait_until="networkidle", timeout=25000)

            shot_path = target_dir / f"{tag}_{vp_name}.png"
            await page.screenshot(path=str(shot_path), full_page=True)
            screenshots[vp_name] = str(shot_path)

            audit = await page.evaluate(
                """() => {
                    const overflow = document.documentElement.scrollWidth > window.innerWidth + 1;
                    const imgs = Array.from(document.querySelectorAll('img'));
                    const brokenImgs = imgs.filter(i => !i.complete || i.naturalWidth === 0).length;
                    const missingAlt = imgs.filter(i => !i.getAttribute('alt')).length;
                    const inputs = Array.from(document.querySelectorAll('input, textarea, select'));
                    const unlabeledInputs = inputs.filter(el => {
                        const id = el.id;
                        const hasLabel = id && document.querySelector(`label[for="${id}"]`);
                        return !hasLabel && !el.getAttribute('aria-label') && !el.getAttribute('placeholder');
                    }).length;
                    const buttons = document.querySelectorAll('button, [role="button"]').length;
                    const h1Count = document.querySelectorAll('h1').length;
                    return {
                        title: document.title || '',
                        overflow,
                        scrollWidth: document.documentElement.scrollWidth,
                        innerWidth: window.innerWidth,
                        brokenImgs,
                        missingAlt,
                        unlabeledInputs,
                        buttons,
                        h1Count,
                        bodyTextLen: (document.body.innerText || '').trim().length,
                    };
                }"""
            )

            if not audit["title"]:
                defects.append({"viewport": vp_name, "severity": "medium", "issue": "Missing <title>", "fix_hint": "Add a descriptive <title> tag."})
            if audit["h1Count"] == 0:
                defects.append({"viewport": vp_name, "severity": "low", "issue": "Missing <h1> heading", "fix_hint": "Include a semantic primary <h1> heading."})
            if audit["overflow"]:
                defects.append(
                    {
                        "viewport": vp_name,
                        "severity": "high",
                        "issue": f"Horizontal overflow ({audit['scrollWidth']}px > {audit['innerWidth']}px)",
                        "fix_hint": "Use responsive max-width/flex-wrap/overflow-x-hidden rules.",
                    }
                )
            if audit["brokenImgs"] > 0:
                defects.append({"viewport": vp_name, "severity": "high", "issue": f"{audit['brokenImgs']} broken image(s)", "fix_hint": "Verify image paths/sources."})
            if audit["missingAlt"] > 0:
                defects.append({"viewport": vp_name, "severity": "medium", "issue": f"{audit['missingAlt']} image(s) missing alt text", "fix_hint": "Add descriptive alt attributes."})
            if audit["unlabeledInputs"] > 0:
                defects.append({"viewport": vp_name, "severity": "medium", "issue": f"{audit['unlabeledInputs']} unlabeled input(s)", "fix_hint": "Add <label>, aria-label, or placeholder."})

            viewport_reports.append({"viewport": vp_name, "width": width, "height": height, "screenshot": str(shot_path), **audit})

        for err in console_errors:
            defects.append({"viewport": "all", "severity": "high", "issue": f"Console error: {err}", "fix_hint": "Fix runtime JS error."})
        for nf in network_failures:
            defects.append({"viewport": "all", "severity": "high", "issue": f"Network {nf['status']}: {nf['url']}", "fix_hint": "Verify resource URL/endpoint."})

        high_count = sum(1 for d in defects if d["severity"] == "high")
        score = max(0, 100 - high_count * 25 - (len(defects) - high_count) * 5)
        return {
            "url": url,
            "pass": high_count == 0,
            "score": score,
            "defects": defects,
            "console_errors": console_errors,
            "network_failures": network_failures,
            "screenshots": screenshots,
            "viewports": viewport_reports,
        }
    finally:
        try:
            page.remove_listener("console", _on_console)
            page.remove_listener("response", _on_response)
        except Exception:
            pass
