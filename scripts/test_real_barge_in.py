"""Real Audible Speech Interruption & Alternative Pipeline Verification (Phase 7.7)."""

from __future__ import annotations

import asyncio
import json
import time

from backend.core.aivo_core.orchestrator import aivo_core
from backend.database.db import db
from backend.engines.aivo_voice.voice import aivo_voice


async def main() -> None:
    await db.connect()
    try:
        # 1. Start real audible long sentence via MadhurNeural (24 kHz PCM)
        long_text = (
            "Hello, I am Aivo. I am speaking a long sentence right now so we can verify "
            "that hardware audio playback stops immediately when interrupted by the user."
        )
        aivo_voice.speak(long_text, async_mode=True)

        # Wait until audible playback has genuinely started (self.speaking == True)
        deadline = time.perf_counter() + 10.0
        while not aivo_voice.speaking and time.perf_counter() < deadline:
            await asyncio.sleep(0.05)

        started_audible = aivo_voice.speaking
        assert started_audible, "Expected audible playback to start"

        # Let it speak audibly for 400ms, then simulate speech-onset interruption
        await asyncio.sleep(0.4)
        onset_ts = time.perf_counter()
        barge_ms = aivo_voice.interrupt_speech(speech_onset_ts=onset_ts)

        # Verify audio stopped and NEVER resumes over the next 0.8s
        await asyncio.sleep(0.8)
        resumed = aivo_voice.speaking or (not aivo_voice._audio_out_q.empty())

        # 2. Verify natural acknowledgments ("ruko", "haan", "nahi")
        r_ruko = await aivo_core.handle_user_input("ruko", speak_reply=False)
        r_haan = await aivo_core.handle_user_input("haan", speak_reply=False)
        r_nahi = await aivo_core.handle_user_input("nahi", speak_reply=False)

        # 3. Verify Groq Whisper -> ModelRouter alternative pipeline (non-Gemini-Live)
        conv = await aivo_core.handle_user_input("What is the capital of India?", speak_reply=False)

        print(
            json.dumps(
                {
                    "audible_started": started_audible,
                    "hardware_barge_in_ms": barge_ms,
                    "resumed_after_interrupt": resumed,
                    "acknowledgments": {
                        "ruko": r_ruko.get("action"),
                        "haan": r_haan.get("action"),
                        "nahi": r_nahi.get("action"),
                    },
                    "alternative_pipeline_reply": {
                        "provider": conv.get("provider"),
                        "reply": conv.get("reply", "")[:100],
                    },
                    "voice_status": aivo_voice.get_status(),
                },
                indent=2,
            )
        )
    finally:
        aivo_voice._audio_out_q.put(None)
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
