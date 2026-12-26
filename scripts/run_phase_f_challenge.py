"""Phase F Real Autonomous Acceptance Challenge:
LLM-generated responsive Task Manager -> Live server -> Multi-viewport Visual QA -> Auto-fix loop -> Real CRUD verification.
"""

from __future__ import annotations

import asyncio
import functools
import http.server
import json
from pathlib import Path
import re
import socketserver
import threading
import time
from typing import Any

from backend.config import BASE_DIR
from backend.core.model_router.router import model_router
from backend.engines.browser.browser_engine import browser_engine
from backend.engines.developer.dev_engine import discover_dev_tools
from backend.engines.visual_qa.qa_engine import compute_image_diff_percent, inspect_page_visual_qa
from backend.security.storage_guard import check_disk_space

APP_DIR = BASE_DIR / ".cache" / "phase_f_taskapp"


def _strip_fences(raw: str) -> str:
    txt = raw.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:html)?\s*|\s*```$", "", txt, flags=re.IGNORECASE | re.DOTALL).strip()
    return txt


async def _start_server(directory: Path) -> tuple[socketserver.TCPServer, int]:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port


async def main() -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    disk = check_disk_space()
    if disk["d_critical"]:
        raise RuntimeError("Insufficient space on D: drive")

    t0 = time.perf_counter()
    tools = discover_dev_tools()

    prompt = (
        "Build a complete, self-contained single-file HTML5 web application (inline CSS and JS, zero external CDN dependencies) "
        "for a modern responsive Task Management app. Requirements:\n"
        "- Semantic <title> and <h1> heading.\n"
        "- Clean dark modern UI with emerald/cyan accents.\n"
        "- Add task input (with placeholder and aria-label) and Add Task button.\n"
        "- Search input (with placeholder and aria-label).\n"
        "- Filter buttons: All, Active, Completed.\n"
        "- Working CRUD: add task, toggle complete checkbox, delete button.\n"
        "- Persistent storage via localStorage.\n"
        "- Zero horizontal overflow on 390px mobile, 768px tablet, and 1280px desktop.\n"
        "Return ONLY raw HTML starting with <!doctype html>."
    )
    gen_resp = await model_router.generate(prompt, system_instruction="Return only valid single-file HTML.", prefer_fast=True)
    html = _strip_fences(gen_resp.text)
    index_path = APP_DIR / "index.html"
    index_path.write_text(html, encoding="utf-8")

    httpd, port = await _start_server(APP_DIR)
    url = f"http://127.0.0.1:{port}/index.html"
    report: dict[str, Any] = {
        "disk": disk,
        "installed_dev_tools": list(tools["installed"].keys()),
        "generated_by": {"provider": gen_resp.provider, "model": gen_resp.model, "bytes": len(html)},
    }

    try:
        qa1 = await inspect_page_visual_qa(url, tag="phase_f_v1", out_dir=APP_DIR / "qa")
        report["visual_qa_v1"] = {
            "pass": qa1["pass"],
            "score": qa1["score"],
            "defect_count": len(qa1["defects"]),
            "defects": qa1["defects"],
            "console_errors": qa1["console_errors"],
            "network_failures": qa1["network_failures"],
            "screenshots": qa1["screenshots"],
        }

        final_qa = qa1
        if not qa1["pass"] and qa1["defects"]:
            # Bounded self-correction attempt driven by real Visual QA defects
            fix_prompt = (
                "Fix the following Visual QA defects in this HTML app and return ONLY the corrected single-file HTML:\n"
                f"DEFECTS: {json.dumps(qa1['defects'])}\n\nCURRENT HTML:\n{html[:12000]}"
            )
            fix_resp = await model_router.generate(fix_prompt, system_instruction="Return only valid single-file HTML.", prefer_fast=True)
            fixed_html = _strip_fences(fix_resp.text)
            if "<!doctype html" in fixed_html.lower() or "<html" in fixed_html.lower():
                index_path.write_text(fixed_html, encoding="utf-8")
                qa2 = await inspect_page_visual_qa(url, tag="phase_f_v2", out_dir=APP_DIR / "qa")
                diff = compute_image_diff_percent(qa1["screenshots"]["desktop"], qa2["screenshots"]["desktop"])
                report["visual_qa_v2"] = {
                    "pass": qa2["pass"],
                    "score": qa2["score"],
                    "defect_count": len(qa2["defects"]),
                    "defects": qa2["defects"],
                    "desktop_diff_percent": diff.get("changed_percent"),
                }
                final_qa = qa2

        # Real interactive CRUD + persistence test in Playwright Chromium
        page = await browser_engine._ensure_page()
        await page.set_viewport_size({"width": 1280, "height": 800})
        await page.goto(url, wait_until="networkidle")

        added_task = "Verify AIVO autonomous build"
        crud_ok = False
        persisted = False
        try:
            # Find first non-search text input for adding a task
            inputs = page.locator("input[type='text'], input:not([type])")
            cnt = await inputs.count()
            task_input = None
            for i in range(cnt):
                ph = ((await inputs.nth(i).get_attribute("placeholder")) or "").lower()
                if "search" not in ph:
                    task_input = inputs.nth(i)
                    break
            if task_input is not None:
                await task_input.fill(added_task)
                add_btn = page.locator("button[type='submit'], button:has-text('Add')").first
                await add_btn.click()
                await page.wait_for_timeout(300)
                body_after_add = await page.inner_text("body")
                crud_ok = added_task in body_after_add

                # Reload to verify localStorage persistence
                await page.reload(wait_until="networkidle")
                body_after_reload = await page.inner_text("body")
                persisted = added_task in body_after_reload
        except Exception as exc:
            report["crud_error"] = str(exc)

        report["interactive_verification"] = {"add_task_visible": crud_ok, "persisted_after_reload": persisted}
        report["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        report["overall_pass"] = bool(final_qa["pass"] and crud_ok and persisted)
        print(json.dumps(report, indent=2))
    finally:
        httpd.shutdown()
        httpd.server_close()
        await browser_engine.close()


if __name__ == "__main__":
    asyncio.run(main())
