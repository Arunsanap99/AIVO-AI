"""Real-World End-to-End Acceptance Suite for AIVO AI (No Mocks)."""

from __future__ import annotations

import asyncio
import functools
import http.server
import json
from pathlib import Path
import socketserver
import threading
import time
from typing import Any

from backend.config import BASE_DIR
from backend.core.aivo_core.tools import TOOL_DEFINITIONS, execute_tool
from backend.database.db import db
from backend.engines.browser.browser_engine import browser_engine
from backend.engines.cognitive.planner import plan_with_llm, replan_on_failure
from backend.engines.developer.dev_engine import run_authorized_cli
from backend.engines.productivity import documents as doc_engine
from backend.engines.workforce.supervisor import WorkforceSupervisor
from backend.security.guardian import GuardianSecurity
from backend.security.storage_guard import check_disk_space

E2E_DIR = BASE_DIR / ".cache" / "e2e"


def _write_readable_pdf(path: Path, text: str) -> None:
    """Create a minimal standards-compliant PDF containing real selectable ASCII text."""
    esc = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({esc}) Tj ET".encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /Resources << /Font << /F1 4 0 R >> >> /MediaBox [0 0 612 792] /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        f"5 0 obj << /Length {len(stream)} >> stream\n".encode("latin-1") + stream + b"\nendstream endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1")
    )
    path.write_bytes(bytes(out))


async def _start_static_server(directory: Path) -> tuple[socketserver.TCPServer, int]:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port


async def main() -> None:
    E2E_DIR.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"disk": check_disk_space(), "tests": {}}
    await db.connect()

    try:
        # 1. Real Windows app open & close (Notepad)
        t0 = time.perf_counter()
        open_res = await execute_tool("open_application", {"app_name": "notepad"})
        await asyncio.sleep(0.5)
        close_res = await execute_tool("close_application", {"process_name": "notepad"})
        report["tests"]["windows_app_open_close"] = {
            "pass": open_res.get("status") != "error",
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "open": open_res.get("status"),
            "close": close_res.get("status"),
        }

        # 2. Real DOCX creation, extraction & classification
        docx_path = E2E_DIR / "aivo_e2e_report.docx"
        c_res = await execute_tool(
            "create_docx_report",
            {
                "output_path": str(docx_path),
                "title": "AIVO Invoice Report",
                "heading": "Summary",
                "body": "Invoice total Amount Due 15000. Contact qa@aivo.local on 2026-12-26.",
            },
        )
        e_res = await execute_tool("extract_document_text", {"file_path": str(docx_path)})
        report["tests"]["docx_create_and_extract"] = {
            "pass": c_res.get("status") == "created" and e_res.get("classification", {}).get("doc_type") == "invoice",
            "doc_type": e_res.get("classification", {}).get("doc_type"),
        }

        # 3. Discover & extract real readable local PDF
        pdf_path = E2E_DIR / "scholarship_notice.pdf"
        _write_readable_pdf(pdf_path, "AIVO Scholarship Application ID 2026-9910 Email scholar@aivo.local")
        found = await execute_tool("discover_local_documents", {"root_dir": str(E2E_DIR), "query": "scholarship"})
        pdf_ext = await execute_tool("extract_document_text", {"file_path": str(pdf_path)})
        report["tests"]["pdf_discover_and_extract"] = {
            "pass": len(found) == 1 and "2026-9910" in pdf_ext.get("text", ""),
            "extracted_preview": pdf_ext.get("text", "")[:100],
        }

        # 4. Live website research with untrusted-data extraction
        t_web = time.perf_counter()
        web_res = await execute_tool("web_extract_article", {"url": "https://example.com"})
        web_str = str(web_res).lower()
        web_ok = isinstance(web_res, dict) and "<untrusted_data" in web_str and ("domain" in web_str or "example" in web_str)
        report["tests"]["live_web_research"] = {
            "pass": web_ok,
            "latency_ms": round((time.perf_counter() - t_web) * 1000.0, 2),
            "source": "https://example.com",
            "has_untrusted_wrapper": "<untrusted_data" in web_str,
        }

        # 5 & 6. Create real website, launch in Playwright Chromium, inspect UI, fill form WITHOUT submitting
        site_dir = E2E_DIR / "demo_site"
        site_dir.mkdir(parents=True, exist_ok=True)
        (site_dir / "index.html").write_text(
            """<!doctype html>
<html><head><meta charset="utf-8"><title>AIVO E2E Portal</title></head>
<body>
  <h1 id="heading">Scholarship Form</h1>
  <form id="appForm" onsubmit="event.preventDefault(); document.getElementById('status').textContent='SUBMITTED';">
    <input id="name" placeholder="Full Name" />
    <input id="email" placeholder="Email" />
    <button id="submitBtn" type="submit">Submit Application</button>
  </form>
  <p id="status">NOT_SUBMITTED</p>
</body></html>""",
            encoding="utf-8",
        )
        httpd, port = await _start_static_server(site_dir)
        try:
            nav = await browser_engine.navigate(f"http://127.0.0.1:{port}/index.html")
            dom = await browser_engine.inspect_dom(limit=15)
            form_res = await doc_engine.fill_web_form_with_approval(
                field_values={"#name": "Amit Sharma", "#email": "amit@aivo.local"},
                required_fields=["#name", "#email"],
                submit_selector="#submitBtn",
                approved=False,
            )
            page = getattr(browser_engine, "_page", None)
            status_text = await page.locator("#status").text_content() if page else "no_page"
            report["tests"]["website_launch_and_form_gate"] = {
                "pass": (
                    nav.get("status") == "navigated"
                    and nav.get("title") == "AIVO E2E Portal"
                    and form_res.get("status") == "awaiting_submission_approval"
                    and form_res.get("submitted") is False
                    and status_text == "NOT_SUBMITTED"
                ),
                "nav_status": nav.get("status"),
                "nav_title": nav.get("title"),
                "dom_elements": len(dom.get("elements", [])) if isinstance(dom, dict) else 0,
                "form_status": form_res.get("status"),
                "dom_submission_state": status_text,
            }
        finally:
            httpd.shutdown()
            httpd.server_close()

        # 7. Real LLM dynamic structured planning
        t_plan = time.perf_counter()
        tool_names = [t["name"] for t in TOOL_DEFINITIONS]
        plan = await plan_with_llm("Extract invoice data from a local PDF and summarize it", tool_names)
        report["tests"]["llm_dynamic_planning"] = {
            "pass": len(plan.steps) >= 2,
            "latency_ms": round((time.perf_counter() - t_plan) * 1000.0, 2),
            "intent": plan.intent,
            "step_count": len(plan.steps),
        }

        # 8. Step failure recovery + Workforce bounded-retry delegation
        r_retry = replan_on_failure(plan, plan.steps[0].step_id, "Temporary read lock", max_attempts=2)
        sup = WorkforceSupervisor()
        sup.register_external_agent("qa-agent", "QA", ["verify"])
        async def _runner(fb: str | None) -> str:
            return "fixed with tests passing" if fb else "incomplete draft"
        wf_res = await sup.execute_delegated_task(
            "qa-agent", "e2e-t1", _runner, lambda out: ("tests passing" in out, "Missing tests passing"), max_retries=2
        )
        report["tests"]["failure_recovery_and_delegation"] = {
            "pass": r_retry["action"] == "retry" and wf_res["status"] == "verified" and len(wf_res["attempts"]) == 2,
            "replan_action": r_retry["action"],
            "delegation_attempts": len(wf_res["attempts"]),
        }

        # 9. Unauthorized command rejection & destructive CLI argument blocking
        g = GuardianSecurity()
        g.configure(enabled=True, require_voice_auth=True)
        unauth = g.authorize_execution_path(source="cli")
        cli_blk = run_authorized_cli(["git", "reset", "--hard", "HEAD~1"])
        report["tests"]["security_guards"] = {
            "pass": unauth["allowed"] is False and unauth["message"] == "Unauthorized." and cli_blk["status"] == "blocked",
            "guardian_msg": unauth["message"],
            "cli_block_status": cli_blk["status"],
        }

        all_passed = all(v.get("pass") for v in report["tests"].values())
        report["overall_pass"] = all_passed
        print(json.dumps(report, indent=2))
    finally:
        await browser_engine.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
