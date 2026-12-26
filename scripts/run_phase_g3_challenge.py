"""Phase G.3 Real Multi-Agent Workforce Acceptance Challenge.

Executes a genuine 6-node dependency graph with concurrent independent agents,
exclusive desktop locking, controlled bounded failure recovery, independent Reviewer
verification, real Playwright browser testing, and real Windows Notepad report verification.
"""

from __future__ import annotations

import asyncio
import functools
import http.server
import json
from pathlib import Path
import re
import socketserver
import subprocess
import threading
import time
from typing import Any

from backend.config import BASE_DIR
from backend.core.model_router.router import model_router
from backend.database.db import db
from backend.engines.aivo_operator.operator import aivo_operator
from backend.engines.browser.browser_engine import browser_engine
from backend.engines.desktop.controller import desktop_engine
from backend.engines.developer.dev_engine import discover_dev_tools
from backend.engines.visual_qa.qa_engine import inspect_page_visual_qa
from backend.engines.workforce.g3_models import AgentResult, SubTask, reviewer_verify_deliverable
from backend.engines.workforce.g3_supervisor import G3SupervisorEngine
from backend.security.storage_guard import check_disk_space

G3_DIR = BASE_DIR / ".cache" / "g3_challenge"


def _strip_fences(raw: str) -> str:
    txt = raw.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:html)?\s*|\s*```$", "", txt, flags=re.IGNORECASE | re.DOTALL).strip()
    return txt


async def main() -> None:
    G3_DIR.mkdir(parents=True, exist_ok=True)
    app_dir = G3_DIR / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    app_file = app_dir / "index.html"
    report_file = G3_DIR / f"g3_verified_report_{int(time.time())}.txt"

    await db.connect()
    sup = G3SupervisorEngine(max_concurrency=3)
    flaky_state = {"attempts": 0}

    # --- Real Specialist Agent Handlers ---
    async def research_agent(task: SubTask, _: dict[str, AgentResult]) -> AgentResult:
        tools = discover_dev_tools()
        disk = check_disk_space()
        await asyncio.sleep(0.15)  # Real concurrent overlap window
        return AgentResult(
            task.task_id,
            "research",
            "passed",
            output=f"Discovered {len(tools['installed'])} installed tools",
            evidence={"installed_tools": list(tools["installed"].keys()), "d_free_gb": disk["d_free_gb"]},
        )

    async def developer_agent(task: SubTask, _: dict[str, AgentResult]) -> AgentResult:
        prompt = (
            "Build a self-contained single-file HTML5 responsive Task Management web app (inline CSS+JS, zero CDNs). "
            "Include <title>, <h1>, inline SVG favicon data URI, add task input (with aria-label/placeholder) + Add button, "
            "search input, complete checkbox, delete button, localStorage persistence, and zero horizontal overflow at 390/768/1280px. "
            "Return ONLY raw HTML starting with <!doctype html>."
        )
        resp = await model_router.generate(prompt, system_instruction="Return only valid single-file HTML.", prefer_fast=True)
        html = _strip_fences(resp.text)
        app_file.write_text(html, encoding="utf-8")
        return AgentResult(
            task.task_id,
            "developer",
            "passed",
            output=f"Generated {len(html)} bytes via {resp.provider}/{resp.model}",
            artifacts=[str(app_file)],
            evidence={"provider": resp.provider, "model": resp.model, "bytes": len(html)},
        )

    async def tester_agent(task: SubTask, prev: dict[str, AgentResult]) -> AgentResult:
        if task.task_id == "flaky_audit":
            flaky_state["attempts"] += 1
            if flaky_state["attempts"] == 1:
                raise RuntimeError("Simulated transient audit stall (attempt 1)")
            return AgentResult(
                task.task_id,
                "tester",
                "passed",
                output="Recovered audit check passed on attempt 2",
                evidence={"attempts": flaky_state["attempts"], "recovered": True},
            )

        # Real Playwright Chromium Visual QA + CRUD + reload persistence
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(app_dir))
        httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{port}/index.html"
        try:
            qa = await inspect_page_visual_qa(url, tag="g3_app", out_dir=G3_DIR / "qa")
            page = await browser_engine._ensure_page()
            await page.set_viewport_size({"width": 1280, "height": 800})
            await page.goto(url, wait_until="networkidle")
            task_txt = "G3 Multi-Agent Verified Task"
            crud_ok = False
            persisted = False
            inputs = page.locator("input[type='text'], input:not([type])")
            for i in range(await inputs.count()):
                ph = ((await inputs.nth(i).get_attribute("placeholder")) or "").lower()
                if "search" not in ph:
                    await inputs.nth(i).fill(task_txt)
                    await page.locator("button[type='submit'], button:has-text('Add')").first.click()
                    await page.wait_for_timeout(300)
                    crud_ok = task_txt in (await page.inner_text("body"))
                    await page.reload(wait_until="networkidle")
                    persisted = task_txt in (await page.inner_text("body"))
                    break
            ok = bool(qa["pass"] and crud_ok and persisted)
            return AgentResult(
                task.task_id,
                "tester",
                "passed" if ok else "failed",
                output=f"QA score={qa['score']}, crud={crud_ok}, persisted={persisted}",
                artifacts=list(qa["screenshots"].values()),
                evidence={"qa_score": qa["score"], "defects": qa["defects"], "crud_ok": crud_ok, "persisted": persisted},
            )
        finally:
            httpd.shutdown()
            httpd.server_close()

    async def reviewer_agent(task: SubTask, prev: dict[str, AgentResult]) -> AgentResult:
        # Independently verify upstream deliverables & generate report strictly from real evidence
        dev_res = prev["build_app"]
        test_res = prev["verify_browser"]
        flaky_res = prev["flaky_audit"]
        rev_ok, issues = reviewer_verify_deliverable(dev_res, [str(app_file)])
        if not rev_ok or test_res.status != "passed" or flaky_res.status != "passed":
            return AgentResult(task.task_id, "reviewer", "rejected", errors=issues or ["Upstream verification incomplete."])

        lines = [
            "AIVO AI — Phase G.3 Verified Multi-Agent Report",
            f"Developer Provider: {dev_res.evidence.get('provider')} ({dev_res.evidence.get('model')})",
            f"App Artifact: {app_file} ({dev_res.evidence.get('bytes')} bytes)",
            f"Visual QA Score: {test_res.evidence.get('qa_score')}/100",
            f"Browser CRUD: {test_res.evidence.get('crud_ok')} | Reload Persisted: {test_res.evidence.get('persisted')}",
            f"Controlled Failure Recovered On Attempt: {flaky_res.evidence.get('attempts')}",
            f"Installed Tools Count: {len(prev['research_spec'].evidence.get('installed_tools', []))}",
        ]
        report_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return AgentResult(
            task.task_id,
            "reviewer",
            "passed",
            output="Independently verified deliverables and generated report.",
            artifacts=[str(report_file)],
            evidence={"report_size_bytes": report_file.stat().st_size, "qa_score": test_res.evidence.get("qa_score")},
        )

    async def desktop_agent(task: SubTask, _: dict[str, AgentResult]) -> AgentResult:
        # Open the real generated report in Windows Notepad under exclusive desktop_ui lock
        if not report_file.exists():
            return AgentResult(task.task_id, "desktop", "failed", errors=["Report file missing."])
        subprocess.Popen(["notepad.exe", str(report_file)])
        await asyncio.sleep(1.2)
        focus = await desktop_engine.focus_and_verify_window(report_file.name, max_retries=3)
        obs = await desktop_engine.observe_desktop(target_title=report_file.name, screenshot_tag="g3_report_notepad")
        aivo_operator.close_app("notepad")
        matched = focus.get("status") == "verified"
        return AgentResult(
            task.task_id,
            "desktop",
            "passed" if matched else "failed",
            output=f"Notepad opened & verified: {focus.get('foreground_title')}",
            artifacts=[obs["screenshot"]] if obs.get("screenshot") else [],
            evidence={"window_matched": matched, "foreground_title": focus.get("foreground_title"), "focus_ms": focus.get("latency_ms")},
        )

    tasks = [
        SubTask("research_spec", "research", "Discover installed tools & disk constraints"),
        SubTask("build_app", "developer", "Generate responsive task-management web app", expected_artifacts=[str(app_file)]),
        SubTask("verify_browser", "tester", "Run multi-viewport Visual QA & browser CRUD", depends_on=["build_app"]),
        SubTask("flaky_audit", "tester", "Controlled recoverable failure check", depends_on=["research_spec"], max_retries=2),
        SubTask(
            "review_deliverables",
            "reviewer",
            "Independently verify deliverables & write report",
            depends_on=["research_spec", "verify_browser", "flaky_audit"],
            expected_artifacts=[str(report_file)],
        ),
        SubTask(
            "open_report_desktop",
            "desktop",
            "Open verified report in real Windows Notepad",
            depends_on=["review_deliverables"],
            resource_lock="desktop_ui",
        ),
    ]

    try:
        out = await sup.execute_graph(
            "Build task web app, browser test, recover failure, review & report, verify in Windows Notepad",
            tasks,
            {
                "research": research_agent,
                "developer": developer_agent,
                "tester": tester_agent,
                "reviewer": reviewer_agent,
                "desktop": desktop_agent,
            },
        )
        out["disk"] = check_disk_space()
        out["message_count"] = len(out.get("messages", []))
        out.pop("messages", None)
        print(json.dumps(out, indent=2))
    finally:
        aivo_operator.close_app("notepad")
        await browser_engine.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
