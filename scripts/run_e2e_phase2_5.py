"""Real Windows End-to-End Verification & Benchmark Suite for Phases 2-5."""

from __future__ import annotations

import asyncio
import json
import time

from backend.core.aivo_core.orchestrator import aivo_core
from backend.core.model_router.router import model_router
from backend.database.db import db
from backend.engines.aivo_operator.operator import aivo_operator
from backend.engines.aivo_vision.vision import aivo_vision
from backend.engines.aivo_voice.voice import aivo_voice
from backend.engines.system_control import native as sys_native


async def wait_for_task(task_id: str, timeout: float = 45.0) -> dict:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        row = await db.fetch_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
        if row and row["status"] in ("completed", "failed", "cancelled", "awaiting_confirmation"):
            return row
        await asyncio.sleep(0.3)
    return {"id": task_id, "status": "timeout"}


async def main() -> None:
    await db.connect()
    results: dict[str, dict] = {}
    t_start = time.perf_counter()

    try:
        # 0. Hardware & Vision latency benchmarks
        t0 = time.perf_counter()
        img, _ = aivo_vision.capture_screen(active_window_only=False)
        capture_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        t1 = time.perf_counter()
        _ = aivo_vision.extract_text_ocr(img)
        ocr_ms = round((time.perf_counter() - t1) * 1000.0, 2)

        # 1. Real Gemini API test ("Hey Aivo, open Chrome.")
        t2 = time.perf_counter()
        t_chrome = await aivo_core.submit_task("Hey Aivo, open Chrome.", mode="voice")
        row_chrome = await wait_for_task(t_chrome["id"])
        chrome_ms = round((time.perf_counter() - t2) * 1000.0, 2)
        await asyncio.sleep(1.5)
        windows = await aivo_operator.discover_windows()
        chrome_open = any("chrome" in w["title"].lower() for w in windows)
        results["1_open_chrome"] = {
            "task_status": row_chrome["status"],
            "chrome_window_detected": chrome_open,
            "latency_ms": chrome_ms,
            "summary": (row_chrome.get("result_summary") or row_chrome.get("error") or "")[:180],
        }
        if chrome_open:
            aivo_operator.close_app("chrome")

        # 2. "Open Notepad and write a paragraph."
        t3 = time.perf_counter()
        t_np = await aivo_core.submit_task(
            "Open Notepad and write a short one-sentence paragraph about AIVO AI.",
            mode="autonomous",
        )
        row_np = await wait_for_task(t_np["id"])
        np_ms = round((time.perf_counter() - t3) * 1000.0, 2)
        await asyncio.sleep(1.0)
        windows_np = await aivo_operator.discover_windows()
        np_open = any("notepad" in w["title"].lower() for w in windows_np)
        obs_np = await aivo_vision.observe_and_ocr(active_window_only=True) if np_open else {"ocr_text": ""}
        results["2_notepad_paragraph"] = {
            "task_status": row_np["status"],
            "notepad_detected": np_open,
            "ocr_snippet": (obs_np.get("ocr_text") or "")[:120],
            "summary": (row_np.get("result_summary") or row_np.get("error") or "")[:180],
            "latency_ms": np_ms,
        }
        if np_open:
            aivo_operator.close_app("notepad")

        # 3. "Open VS Code."
        t_vsc = await aivo_core.submit_task("Open VS Code.", mode="autonomous")
        row_vsc = await wait_for_task(t_vsc["id"])
        await asyncio.sleep(1.5)
        windows_vsc = await aivo_operator.discover_windows()
        vsc_open = any("visual studio code" in w["title"].lower() for w in windows_vsc)
        results["3_open_vscode"] = {
            "task_status": row_vsc["status"],
            "vscode_detected": vsc_open,
        }

        # 4. "Search for a file."
        t_sf = await aivo_core.submit_task(
            "Search for REPOSITORY_AUDIT.md inside D:\\AVIO AI", mode="autonomous"
        )
        row_sf = await wait_for_task(t_sf["id"])
        results["4_search_file"] = {
            "task_status": row_sf["status"],
            "summary": (row_sf.get("result_summary") or row_sf.get("error") or "")[:180],
        }

        # 5. Interrupt AIVO while it is speaking
        aivo_voice.speak(
            "This is a long test sentence to verify real-time barge-in interruption on Windows SAPI5.",
            async_mode=True,
        )
        await asyncio.sleep(0.25)
        barge_ms = aivo_voice.interrupt_speech()
        results["5_interrupt_speech"] = {"barge_in_latency_ms": barge_ms, "speaking_after": aivo_voice.speaking}

        # 6 & 7. Concurrent task submission + Cancel an active task
        t_a = await aivo_core.submit_task("system status")
        t_b = await aivo_core.submit_task("Explain quantum computing in 5 paragraphs.")
        await asyncio.sleep(0.1)
        await aivo_core.cancel_task(t_b["id"])
        row_a = await wait_for_task(t_a["id"])
        row_b = await wait_for_task(t_b["id"])
        results["6_7_concurrent_and_cancel"] = {
            "task_a_status": row_a["status"],
            "task_b_status": row_b["status"],
        }

        metrics = sys_native.get_system_metrics()
        output = {
            "benchmarks": {
                "screen_capture_ms": capture_ms,
                "tesseract_ocr_ms": ocr_ms,
                "barge_in_ms": barge_ms,
                "total_e2e_s": round(time.perf_counter() - t_start, 2),
                "system_metrics": metrics,
                "provider_status": await model_router.get_status_snapshot(),
            },
            "workflows": results,
        }
        print(json.dumps(output, indent=2))
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
