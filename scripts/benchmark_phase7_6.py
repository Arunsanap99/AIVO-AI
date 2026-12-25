"""Phase 7.6 Real-Time Gemini Live Persistent-Session P50/P95 & Interruption Benchmark."""

from __future__ import annotations

import asyncio
import json
import time

import numpy as np

from backend.engines.aivo_voice.voice import AivoVoice, GEMINI_INDIAN_MALE_VOICE, GEMINI_LIVE_MODEL
from backend.engines.system_control import native as sys_native


async def main() -> None:
    voice = AivoVoice()
    client = voice._get_genai_client()
    assert client is not None, "Gemini API key required"

    config = voice._build_live_config(with_tools=False)
    prompts = [
        "Say ready.",
        "What is 5 plus 7?",
        "Say ok.",
        "Name one color.",
        "Say done.",
    ]
    first_audio_latencies: list[float] = []
    barge_ms = 0.0

    async with client.aio.live.connect(model=GEMINI_LIVE_MODEL, config=config) as session:
        for idx, p in enumerate(prompts):
            t0 = time.perf_counter()
            got_first = False
            await session.send_realtime_input(text=p)
            async for resp in session.receive():
                sc = resp.server_content
                if not sc:
                    continue
                if sc.model_turn:
                    for part in sc.model_turn.parts:
                        if part.inline_data and part.inline_data.data:
                            if not got_first:
                                first_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                                first_audio_latencies.append(first_ms)
                                got_first = True
                            voice._enqueue_pcm_bytes(part.inline_data.data)
                            if idx == len(prompts) - 1:
                                barge_ms = voice.interrupt_speech()
                                break
                if (idx == len(prompts) - 1 and got_first) or sc.turn_complete:
                    break

    voice._audio_out_q.put(None)
    arr = np.array(first_audio_latencies, dtype=np.float64)
    metrics = sys_native.get_system_metrics()
    print(
        json.dumps(
            {
                "voice": GEMINI_INDIAN_MALE_VOICE,
                "turns": len(first_audio_latencies),
                "first_audio_latencies_ms": first_audio_latencies,
                "p50_ms": round(float(np.percentile(arr, 50)), 2),
                "p95_ms": round(float(np.percentile(arr, 95)), 2),
                "barge_in_ms": barge_ms,
                "system": {
                    "cpu_percent": metrics["cpu_percent"],
                    "ram_percent": metrics["ram_percent"],
                    "vram_used_mb": (metrics.get("gpu") or {}).get("vram_used_mb", 0),
                },
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
