"""Live Voice & Autonomous Action Recovery Acceptance Runner."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from backend.core.aivo_core.orchestrator import aivo_core
from backend.database.db import db
from backend.engines.aivo_operator.operator import aivo_operator
from backend.engines.aivo_voice.voice import aivo_voice
from backend.engines.system_control import native as sys_native


async def main() -> None:
    await db.connect()
    report: dict[str, Any] = {"metrics_before": sys_native.get_system_metrics(), "tests": {}}
    try:
        # 1. Fast LLM voice response latency (should route to Groq qwen3.8-27b!)
        t_llm = time.perf_counter()
        llm_res = await aivo_core.handle_user_input("Say hi in 4 words.", mode="voice", speak_reply=False)
        report["tests"]["fast_llm_reply"] = {
            "pass": bool(llm_res.get("reply")),
            "provider": llm_res.get("provider"),
            "latency_ms": round((time.perf_counter() - t_llm) * 1000.0, 2),
            "reply": llm_res.get("reply", "")[:80],
        }

        # 2. Real TTS synthesis + audible start + hardware barge-in latency
        t_tts = time.perf_counter()
        aivo_voice.speak("Hello, I am Aivo testing low-latency speech and instant interruption right now.", async_mode=True)
        deadline = time.perf_counter() + 10.0
        while not aivo_voice.speaking and time.perf_counter() < deadline:
            await asyncio.sleep(0.03)
        tts_first_ms = round((time.perf_counter() - t_tts) * 1000.0, 2)
        audible = aivo_voice.speaking
        await asyncio.sleep(0.25)
        onset = time.perf_counter()
        barge_ms = aivo_voice.interrupt_speech(speech_onset_ts=onset)
        await asyncio.sleep(0.4)
        resumed = aivo_voice.speaking or (not aivo_voice._audio_out_q.empty())
        report["tests"]["tts_and_barge_in"] = {
            "pass": audible and barge_ms < 200.0 and not resumed,
            "audible_started": audible,
            "tts_first_audio_ms": tts_first_ms,
            "hardware_barge_in_ms": barge_ms,
            "resumed_after_interrupt": resumed,
            "voice": aivo_voice._active_voice_name,
        }

        # 3. Voice command: "Open Notepad"
        t_np = time.perf_counter()
        np_res = await aivo_core.handle_user_input("Open Notepad", mode="voice", speak_reply=False)
        await asyncio.sleep(1.0)
        close_np = aivo_operator.close_app("notepad")
        report["tests"]["voice_open_notepad"] = {
            "pass": np_res.get("kind") == "task" and close_np.get("status") == "closed",
            "latency_ms": round((time.perf_counter() - t_np) * 1000.0, 2),
            "reply": np_res.get("reply"),
        }

        # 4. Voice command: "Create a project note on D drive"
        note_res = await aivo_core.handle_user_input("Create a project note on D drive", mode="voice", speak_reply=False)
        report["tests"]["voice_create_note_d"] = {
            "pass": bool(note_res.get("verified")),
            "path": note_res.get("path"),
            "reply": note_res.get("reply"),
        }

        # 5. Voice command: "Open the workspace"
        ws_res = await aivo_core.handle_user_input("Open the workspace", mode="voice", speak_reply=False)
        report["tests"]["voice_open_workspace"] = {
            "pass": ws_res.get("action") == "open_workspace",
            "reply": ws_res.get("reply"),
        }

        # 6. Voice command: "Show my current tasks"
        list_res = await aivo_core.handle_user_input("Show my current tasks", mode="voice", speak_reply=False)
        report["tests"]["voice_show_tasks"] = {
            "pass": list_res.get("kind") == "task_list",
            "count": list_res.get("count"),
        }

        # 7. Voice command: "Stop the current task"
        stop_res = await aivo_core.handle_user_input("Stop the current task", mode="voice", speak_reply=False)
        report["tests"]["voice_stop_task"] = {
            "pass": stop_res.get("action") == "tasks_cancelled",
            "reply": stop_res.get("reply"),
        }

        report["metrics_after"] = sys_native.get_system_metrics()
        report["physical_mic_acceptance"] = "BLOCKED (requires live human speech into physical microphone)"
        report["overall_automated_pass"] = all(t.get("pass") for t in report["tests"].values())
        print(json.dumps(report, indent=2))
    finally:
        aivo_voice._audio_out_q.put(None)
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
