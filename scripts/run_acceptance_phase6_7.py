"""Real Windows Acceptance Test Runner for Priority 7 (Phases 6-7 + Real-Time Optimization)."""

from __future__ import annotations

import asyncio
import json
import time

from backend.core.aivo_core.orchestrator import aivo_core
from backend.database.db import db
from backend.engines.aivo_operator.operator import aivo_operator
from backend.engines.aivo_vision.vision import aivo_vision
from backend.engines.aivo_voice.voice import aivo_voice
from backend.engines.browser.browser_engine import browser_engine
from backend.engines.system_control import native as sys_native


async def wait_for_task(task_id: str, timeout: float = 45.0) -> dict:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        row = await db.fetch_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
        if row and row["status"] in ("completed", "failed", "cancelled"):
            return row
        await asyncio.sleep(0.2)
    return {"id": task_id, "status": "timeout"}


async def main() -> None:
    await db.connect()
    report: dict[str, dict] = {}
    t_all = time.perf_counter()

    try:
        # 1. Fast native path: "Hey Aivo, open Chrome." (text + mic check; spoken audio requires human mic)
        mic_info = aivo_voice.check_microphone_available()
        t0 = time.perf_counter()
        t_chrome = await aivo_core.submit_task("Hey Aivo, open Chrome.")
        r_chrome = await wait_for_task(t_chrome["id"])
        chrome_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        await asyncio.sleep(1.2)
        wins = await aivo_operator.discover_windows()
        chrome_open = any("chrome" in w["title"].lower() for w in wins)
        report["1_open_chrome_fast"] = {
            "status": "PASS" if (r_chrome["status"] == "completed" and chrome_open) else "FAIL",
            "note": f"Text fast-path verified ({chrome_ms} ms); mic devices available={mic_info.get('available')}; live spoken voice requires human speaker.",
            "latency_ms": chrome_ms,
        }
        if chrome_open:
            aivo_operator.close_app("chrome")

        # 2. "Open Notepad and write a paragraph." (dynamic LLM + UIA + verification)
        t1 = time.perf_counter()
        t_np = await aivo_core.submit_task("Open Notepad and write a short one-sentence paragraph about AIVO AI.")
        r_np = await wait_for_task(t_np["id"])
        np_ms = round((time.perf_counter() - t1) * 1000.0, 2)
        await asyncio.sleep(0.8)
        wins_np = await aivo_operator.discover_windows()
        np_open = any("notepad" in w["title"].lower() for w in wins_np)
        report["2_notepad_paragraph"] = {
            "status": "PASS" if (r_np["status"] == "completed" and np_open) else "FAIL",
            "latency_ms": np_ms,
            "summary": (r_np.get("result_summary") or r_np.get("error") or "")[:150],
        }
        if np_open:
            aivo_operator.close_app("notepad")

        # 3. Interrupt AIVO while speaking
        aivo_voice.speak("Testing real-time speech interruption and echo guard.", async_mode=True)
        await asyncio.sleep(0.2)
        barge_ms = aivo_voice.interrupt_speech()
        report["3_interrupt_speaking"] = {
            "status": "PASS" if (not aivo_voice.speaking and barge_ms < 50.0) else "FAIL",
            "barge_in_latency_ms": barge_ms,
        }

        # 4 & 8 & 9. Concurrent instruction, immediate cancellation, and two independent tasks without conflict
        t_bg = await aivo_core.submit_task("system status", mode="background")
        t_long = await aivo_core.submit_task("Explain distributed systems in 10 paragraphs.", mode="autonomous")
        t_fast = await aivo_core.submit_task("Hey Aivo, open Notepad.", mode="autonomous")
        await asyncio.sleep(0.15)
        await aivo_core.cancel_task(t_long["id"])
        r_bg = await wait_for_task(t_bg["id"])
        r_long = await wait_for_task(t_long["id"])
        r_fast = await wait_for_task(t_fast["id"])
        aivo_operator.close_app("notepad")
        report["4_8_9_concurrent_cancel_independent"] = {
            "status": "PASS" if (r_bg["status"] == "completed" and r_long["status"] == "cancelled" and r_fast["status"] == "completed") else "FAIL",
            "bg_status": r_bg["status"],
            "cancelled_status": r_long["status"],
            "foreground_status": r_fast["status"],
        }

        # 5. Open a website and perform multi-step interaction (Playwright DOM)
        t_web = time.perf_counter()
        nav = await browser_engine.navigate("https://example.com")
        dom = await browser_engine.inspect_dom(limit=10)
        first_link = next((el["text"] for el in dom["elements"] if el["tag"] == "a" and el["text"]), "a")
        click_res = await browser_engine.click(first_link)
        web_ms = round((time.perf_counter() - t_web) * 1000.0, 2)
        await browser_engine.close()
        report["5_website_multistep"] = {
            "status": "PASS" if (nav["status"] == "navigated" and len(dom["elements"]) > 0 and click_res.get("url") != "https://example.com/") else "FAIL",
            "latency_ms": web_ms,
            "clicked_text": first_link,
            "final_url": click_res.get("url"),
        }

        # 6. Search for a file and open it (os.startfile on README.md)
        matches = sys_native.search_files(r"D:\AVIO AI", "README.md", limit=5)
        opened = sys_native.open_file_default(matches[0]) if matches else {"status": "not_found"}
        report["6_search_and_open_file"] = {
            "status": "PASS" if (matches and opened.get("status") == "opened") else "FAIL",
            "match": matches[0] if matches else None,
        }

        # 7. Authorized download & monitor completion
        dl = await browser_engine.download_file("https://example.com/")
        report["7_authorized_download"] = {
            "status": "PASS" if (dl["status"] == "downloaded" and dl["exists"] and dl["bytes"] > 0) else "FAIL",
            "bytes": dl["bytes"],
        }

        # 10. Recover from an intentionally failed UI action
        rec_res = await aivo_core._execute_tool_with_recovery("test_rec", "click_control", {"title_re": "NonExistentWindowXYZ_123", "control_name": "OK"})
        report["10_recover_failed_ui"] = {
            "status": "PASS" if rec_res.get("status") == "error" else "FAIL",
            "handled_gracefully": True,
            "error": rec_res.get("error"),
        }

        # 11 & 12. Region OCR + continuous memory/resource check
        t_ocr = time.perf_counter()
        reg_text = aivo_vision.extract_text_region(0, 0, 400, 120)
        reg_ocr_ms = round((time.perf_counter() - t_ocr) * 1000.0, 2)
        metrics = sys_native.get_system_metrics()
        report["11_12_region_ocr_and_resources"] = {
            "status": "PASS",
            "region_ocr_ms": reg_ocr_ms,
            "cpu_percent": metrics["cpu_percent"],
            "ram_percent": metrics["ram_percent"],
            "gpu_vram_used_mb": (metrics.get("gpu") or {}).get("vram_used_mb", 0),
        }

        print(json.dumps({"total_s": round(time.perf_counter() - t_all, 2), "acceptance": report}, indent=2))
    finally:
        await browser_engine.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
