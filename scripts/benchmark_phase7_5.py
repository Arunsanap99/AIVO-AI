"""Phase 7.5 Real-Time Performance Benchmark (Before/After Latency Comparison)."""

from __future__ import annotations

import asyncio
import json
import time

from backend.core.aivo_core.orchestrator import aivo_core
from backend.core.model_router.router import model_router
from backend.database.db import db
from backend.engines.aivo_operator.operator import aivo_operator
from backend.engines.aivo_voice.voice import aivo_voice
from backend.engines.system_control import native as sys_native


async def main() -> None:
    await db.connect()
    try:
        # 1. Warm ModelRouter providers so speed-aware routing has real measured latencies
        for p in ("gemini", "groq"):
            await model_router.test_provider(p)

        # 2. Fast conversational query using prefer_fast=True (should pick fastest healthy provider)
        t0 = time.perf_counter()
        conv = await aivo_core.handle_user_input("What is 2 plus 2? Answer in 3 words.", speak_reply=False)
        conv_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        # 3. Fast native OS command ("Hey Aivo, open Chrome.")
        t1 = time.perf_counter()
        task_res = await aivo_core.submit_task("Hey Aivo, open Chrome.")
        runner = aivo_core._active_tasks.get(task_res["id"])
        if runner:
            await runner
        fast_cmd_ms = round((time.perf_counter() - t1) * 1000.0, 2)
        aivo_operator.close_app("chrome")

        # 4. Persistent Gemini Live TTS first-audio latency
        aivo_voice.speak("Ready.", async_mode=False)
        tts_ms = aivo_voice._last_tts_latency_ms

        # 5. Barge-in latency
        barge_ms = aivo_voice.interrupt_speech()

        metrics = sys_native.get_system_metrics()
        print(
            json.dumps(
                {
                    "fast_native_open_chrome_ms": fast_cmd_ms,
                    "speed_aware_conversation": {
                        "provider": conv.get("provider"),
                        "latency_ms": conv_ms,
                    },
                    "gemini_live_tts_ms": tts_ms,
                    "barge_in_ms": barge_ms,
                    "provider_avg_latencies_ms": {
                        k: v.avg_latency_ms for k, v in model_router.providers.items()
                    },
                    "system": {
                        "cpu_percent": metrics["cpu_percent"],
                        "ram_percent": metrics["ram_percent"],
                        "vram_used_mb": (metrics.get("gpu") or {}).get("vram_used_mb", 0),
                    },
                },
                indent=2,
            )
        )
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
