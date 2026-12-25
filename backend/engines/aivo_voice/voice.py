"""Aivo Voice: Continuous Microphone Listening, Echo Guard, Wake Word, Push-to-Talk, VAD, Barge-in, and STT/TTS."""

from __future__ import annotations

import asyncio
import difflib
import logging
import os
import re
import threading
import time
from typing import Any, Awaitable, Callable, Optional

import numpy as np

from backend.config import BASE_DIR
from backend.security.credentials import get_api_key

logger = logging.getLogger("aivo.voice")

MODELS_DIR = BASE_DIR / "models" / "whisper"
os.environ.setdefault("HF_HOME", str(BASE_DIR / ".cache" / "huggingface"))

TranscriptCallback = Callable[[str, str], Awaitable[None]]  # (text, detected_language)


class AivoVoice:
    """Real-time, non-blocking voice pipeline with echo guard, barge-in, wake word, and push-to-talk."""

    def __init__(self) -> None:
        self.listening: bool = False
        self.speaking: bool = False
        self.muted: bool = False
        self.wake_word_enabled: bool = False
        self.push_to_talk_active: bool = False
        self.conversation_window_seconds: float = 30.0
        self.sample_rate: int = 16000
        self.language_hint: Optional[str] = None  # None = auto (EN/HI/Hinglish/MR)
        self.preferred_voice_name: str = "Zira"
        self._whisper_model: Any = None
        self._listen_task: Optional[asyncio.Task[Any]] = None
        self._on_transcript: Optional[TranscriptCallback] = None
        self._barge_in_event = threading.Event()
        self._last_barge_in_ms: float = 0.0
        self._last_spoken_text: str = ""
        self._last_spoken_end_ts: float = 0.0
        self._last_interaction_ts: float = 0.0
        self._ptt_frames: list[np.ndarray] = []
        self._reconnect_attempts: int = 0
        self._last_mic_error: Optional[str] = None

    def check_microphone_available(self) -> dict[str, Any]:
        """Check available Windows audio input devices."""
        try:
            import sounddevice as sd

            devices = sd.query_devices()
            inputs = [d["name"] for d in devices if d.get("max_input_channels", 0) > 0]
            default_in = sd.default.device[0] if sd.default.device else None
            return {
                "available": len(inputs) > 0,
                "default_input_index": default_in,
                "input_devices": inputs,
            }
        except Exception as exc:
            return {"available": False, "error": str(exc), "input_devices": []}

    def speak(self, text: str, async_mode: bool = True) -> None:
        """Speak text via a consistent Windows SAPI5 voice with instant barge-in purge."""
        if not text.strip():
            return
        self._barge_in_event.clear()
        self._last_spoken_text = text.strip()

        def _do_speak() -> None:
            import pythoncom

            pythoncom.CoInitialize()
            try:
                import win32com.client

                voice = win32com.client.Dispatch("SAPI.SpVoice")
                # Select consistent voice if available
                try:
                    for v in voice.GetVoices():
                        if self.preferred_voice_name.lower() in v.GetDescription().lower():
                            voice.Voice = v
                            break
                except Exception:
                    pass
                voice.Rate = 1
                self.speaking = True
                voice.Speak(text, 1)  # SVSFlagsAsync = 1
                while voice.Status.RunningState == 2:
                    if self._barge_in_event.is_set():
                        voice.Speak("", 2)  # SVSFPurgeBeforeSpeak = 2
                        break
                    time.sleep(0.025)
            finally:
                self.speaking = False
                self._last_spoken_end_ts = time.time()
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
        self._last_spoken_end_ts = time.time()
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        self._last_barge_in_ms = latency
        return latency

    def is_self_echo(self, transcript: str) -> bool:
        """Reject transcripts that echo AIVO's own recent TTS output."""
        if not self._last_spoken_text or (time.time() - self._last_spoken_end_ts) > 3.5:
            return False
        t_norm = re.sub(r"\W+", " ", transcript.lower()).strip()
        s_norm = re.sub(r"\W+", " ", self._last_spoken_text.lower()).strip()
        if not t_norm or not s_norm:
            return False
        if t_norm in s_norm and len(t_norm) > 8:
            return True
        ratio = difflib.SequenceMatcher(None, t_norm, s_norm[: len(t_norm) + 20]).ratio()
        return ratio >= 0.75

    def should_accept_utterance(self, transcript: str) -> tuple[bool, str]:
        """Apply echo guard and optional wake-word + conversational follow-up window."""
        if self.is_self_echo(transcript):
            return False, ""
        now = time.time()
        cleaned = transcript.strip()
        has_wake = bool(re.match(r"^(hey|hi|ok)\s+aivo[,!\s]*", cleaned, flags=re.IGNORECASE))
        if has_wake:
            cleaned = re.sub(r"^(hey|hi|ok)\s+aivo[,!\s]*", "", cleaned, flags=re.IGNORECASE).strip()
            self._last_interaction_ts = now
            return True, cleaned
        if not self.wake_word_enabled:
            self._last_interaction_ts = now
            return True, cleaned
        # Inside active conversational follow-up window -> no wake word needed
        if (now - self._last_interaction_ts) <= self.conversation_window_seconds:
            self._last_interaction_ts = now
            return True, cleaned
        return False, ""

    def load_whisper(self, model_size: str = "base") -> Any:
        """Lazy-load faster-whisper into D:\\AVIO AI\\models\\whisper (int8 CPU)."""
        if self._whisper_model is not None:
            return self._whisper_model
        from faster_whisper import WhisperModel

        MODELS_DIR.mkdir(parents=True, exist_ok=True)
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

    def start_push_to_talk(self) -> dict[str, Any]:
        self._ptt_frames.clear()
        self.push_to_talk_active = True
        if self.speaking:
            self.interrupt_speech()
        return {"status": "ptt_recording"}

    async def stop_push_to_talk(self) -> dict[str, Any]:
        self.push_to_talk_active = False
        if not self._ptt_frames:
            return {"status": "empty", "transcript": ""}
        audio_data = np.concatenate(self._ptt_frames)
        self._ptt_frames.clear()
        loop = asyncio.get_running_loop()
        text, lang = await loop.run_in_executor(None, self.transcribe_audio, audio_data)
        if text and self._on_transcript:
            await self._on_transcript(text, lang)
        return {"status": "transcribed", "transcript": text, "language": lang}

    async def start_listening(self, on_transcript: TranscriptCallback) -> dict[str, Any]:
        """Start continuous background microphone listening with VAD, echo guard, and auto-recovery."""
        mic_info = self.check_microphone_available()
        if not mic_info.get("available"):
            self._last_mic_error = mic_info.get("error") or "No microphone input device found"
            return {"status": "error", "error": self._last_mic_error}
        if self.listening:
            return {"status": "already_listening"}
        self._on_transcript = on_transcript
        self.listening = True
        self._reconnect_attempts = 0
        self._listen_task = asyncio.create_task(self._mic_loop())
        return {"status": "listening", "sample_rate": self.sample_rate, "devices": mic_info["input_devices"]}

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
        noise_floor = 0.008
        consecutive_loud = 0

        while self.listening:
            q: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=120)

            def audio_cb(indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
                if self.muted:
                    return
                mono = indata[:, 0].copy()
                if self.push_to_talk_active:
                    self._ptt_frames.append(mono)
                    return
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
                    self._reconnect_attempts = 0
                    self._last_mic_error = None
                    while self.listening:
                        try:
                            frame = await asyncio.wait_for(q.get(), timeout=2.0)
                        except asyncio.TimeoutError:
                            continue

                        # Cooldown right after TTS stops to avoid tail echo
                        if (time.time() - self._last_spoken_end_ts) < 0.45:
                            continue

                        rms = float(np.sqrt(np.mean(np.square(frame))))
                        # Higher barge-in threshold while speaking to reject speaker echo
                        threshold = max(0.035, noise_floor * 3.0) if self.speaking else max(0.014, noise_floor * 2.2)

                        if rms > threshold:
                            consecutive_loud += 1
                            if not in_speech and (not self.speaking or consecutive_loud >= 2):
                                in_speech = True
                                if self.speaking:
                                    self.interrupt_speech()
                            silence_frames = 0
                            if in_speech:
                                speech_buffer.append(frame)
                        else:
                            consecutive_loud = 0
                            if in_speech:
                                speech_buffer.append(frame)
                                silence_frames += 1
                                if silence_frames >= 8:  # ~640ms silence
                                    audio_data = np.concatenate(speech_buffer)
                                    speech_buffer.clear()
                                    in_speech = False
                                    silence_frames = 0
                                    if len(audio_data) >= int(self.sample_rate * 0.35):
                                        text, lang = await loop.run_in_executor(None, self.transcribe_audio, audio_data)
                                        accepted, cleaned = self.should_accept_utterance(text)
                                        if accepted and cleaned and self._on_transcript:
                                            await self._on_transcript(cleaned, lang)
                            else:
                                # Adaptive noise floor tracking during silence
                                noise_floor = 0.95 * noise_floor + 0.05 * min(rms, 0.02)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                self._reconnect_attempts += 1
                self._last_mic_error = str(exc)
                logger.warning("Microphone disconnected/error (attempt %d): %s", self._reconnect_attempts, exc)
                if self._reconnect_attempts >= 5:
                    self.listening = False
                    return
                await asyncio.sleep(min(2.0 * self._reconnect_attempts, 8.0))

    def get_status(self) -> dict[str, Any]:
        return {
            "listening": self.listening,
            "speaking": self.speaking,
            "muted": self.muted,
            "wake_word_enabled": self.wake_word_enabled,
            "push_to_talk_active": self.push_to_talk_active,
            "whisper_loaded": self._whisper_model is not None,
            "gemini_live_available": bool(get_api_key("gemini")),
            "last_barge_in_ms": self._last_barge_in_ms,
            "last_mic_error": self._last_mic_error,
        }


aivo_voice = AivoVoice()
