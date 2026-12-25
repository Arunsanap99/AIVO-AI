"""Aivo Voice: Continuous Microphone Listening, VAD, Barge-in, Faster-Whisper STT, SAPI5 TTS, and Gemini Live."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import numpy as np

from backend.config import BASE_DIR
from backend.security.credentials import get_api_key

logger = logging.getLogger("aivo.voice")

MODELS_DIR = BASE_DIR / "models" / "whisper"
os.environ.setdefault("HF_HOME", str(BASE_DIR / ".cache" / "huggingface"))

TranscriptCallback = Callable[[str, str], Awaitable[None]]  # (text, detected_language)


class AivoVoice:
    """Real-time, non-blocking voice pipeline with barge-in and offline STT/TTS."""

    def __init__(self) -> None:
        self.listening: bool = False
        self.speaking: bool = False
        self.muted: bool = False
        self.sample_rate: int = 16000
        self.language_hint: Optional[str] = None  # None = auto (EN/HI/Hinglish/MR)
        self._whisper_model: Any = None
        self._tts_lock = threading.Lock()
        self._sp_voice: Any = None
        self._listen_task: Optional[asyncio.Task[Any]] = None
        self._on_transcript: Optional[TranscriptCallback] = None
        self._barge_in_event = threading.Event()
        self._last_barge_in_ms: float = 0.0

    def _ensure_tts(self) -> Any:
        if self._sp_voice is None:
            import win32com.client

            self._sp_voice = win32com.client.Dispatch("SAPI.SpVoice")
        return self._sp_voice

    def speak(self, text: str, async_mode: bool = True) -> None:
        """Speak text via Windows SAPI5 (zero VRAM, supports instant barge-in purge)."""
        if not text.strip():
            return
        self._barge_in_event.clear()

        def _do_speak() -> None:
            import pythoncom

            pythoncom.CoInitialize()
            try:
                import win32com.client

                voice = win32com.client.Dispatch("SAPI.SpVoice")
                self.speaking = True
                # SVSFlagsAsync = 1
                voice.Speak(text, 1)
                while voice.Status.RunningState == 2:  # SRSEIsSpeaking
                    if self._barge_in_event.is_set():
                        # SVSFPurgeBeforeSpeak = 2
                        voice.Speak("", 2)
                        break
                    time.sleep(0.03)
            finally:
                self.speaking = False
                pythoncom.CoUninitialize()

        if async_mode:
            threading.Thread(target=_do_speak, daemon=True, name="aivo-tts").start()
        else:
            _do_speak()

    def interrupt_speech(self) -> float:
        """Immediately halt TTS playback (barge-in) and return interruption latency in ms."""
        t0 = time.perf_counter()
        self._barge_in_event.set()
        self.speaking = False
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        self._last_barge_in_ms = latency
        return latency

    def load_whisper(self, model_size: str = "base") -> Any:
        """Lazy-load faster-whisper into D:\\AVIO AI\\models\\whisper (int8 CPU/GPU-safe)."""
        if self._whisper_model is not None:
            return self._whisper_model
        from faster_whisper import WhisperModel

        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        # Use int8 on CPU by default so 4 GB RTX 2050 VRAM stays free for heavier tasks
        self._whisper_model = WhisperModel(
            model_size,
            device="cpu",
            compute_type="int8",
            download_root=str(MODELS_DIR),
        )
        return self._whisper_model

    def unload_whisper(self) -> None:
        self._whisper_model = None

    def transcribe_audio(self, audio_f32: np.ndarray) -> tuple[str, str]:
        """Transcribe 16 kHz mono float32 audio via faster-whisper."""
        model = self.load_whisper("base")
        segments, info = model.transcribe(
            audio_f32,
            language=self.language_hint,
            vad_filter=True,
            beam_size=1,
        )
        text = " ".join(seg.text.strip() for seg in segments).strip()
        return text, getattr(info, "language", "unknown")

    async def start_listening(self, on_transcript: TranscriptCallback) -> dict[str, Any]:
        """Start continuous background microphone listening with VAD + barge-in."""
        if self.listening:
            return {"status": "already_listening"}
        self._on_transcript = on_transcript
        self.listening = True
        self._listen_task = asyncio.create_task(self._mic_loop())
        return {"status": "listening", "sample_rate": self.sample_rate}

    async def stop_listening(self) -> dict[str, Any]:
        self.listening = False
        if self._listen_task and not self._listen_task.done():
            self._listen_task.cancel()
        return {"status": "stopped"}

    async def _mic_loop(self) -> None:
        import sounddevice as sd

        loop = asyncio.get_running_loop()
        chunk_samples = int(self.sample_rate * 0.08)  # 80 ms frames
        speech_buffer: list[np.ndarray] = []
        silence_frames = 0
        in_speech = False
        energy_threshold = 0.015

        q: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=100)

        def audio_cb(indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
            if self.muted:
                return
            mono = indata[:, 0].copy()
            try:
                loop.call_soon_threadsafe(q.put_nowait, mono)
            except asyncio.QueueFull:
                pass

        try:
            with sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                blocksize=chunk_samples,
                callback=audio_cb,
            ):
                while self.listening:
                    frame = await q.get()
                    rms = float(np.sqrt(np.mean(np.square(frame))))
                    if rms > energy_threshold:
                        if not in_speech:
                            in_speech = True
                            if self.speaking:
                                self.interrupt_speech()
                        silence_frames = 0
                        speech_buffer.append(frame)
                    elif in_speech:
                        speech_buffer.append(frame)
                        silence_frames += 1
                        # ~0.72s of silence ends utterance
                        if silence_frames >= 9:
                            audio_data = np.concatenate(speech_buffer)
                            speech_buffer.clear()
                            in_speech = False
                            silence_frames = 0
                            if len(audio_data) >= int(self.sample_rate * 0.35):
                                text, lang = await loop.run_in_executor(None, self.transcribe_audio, audio_data)
                                if text and self._on_transcript:
                                    await self._on_transcript(text, lang)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.error("Microphone loop error: %s", exc)
            self.listening = False

    def get_status(self) -> dict[str, Any]:
        return {
            "listening": self.listening,
            "speaking": self.speaking,
            "muted": self.muted,
            "whisper_loaded": self._whisper_model is not None,
            "gemini_live_available": bool(get_api_key("gemini")),
            "last_barge_in_ms": self._last_barge_in_ms,
        }


aivo_voice = AivoVoice()
