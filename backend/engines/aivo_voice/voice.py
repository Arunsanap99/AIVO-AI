"""Aivo Voice: Single Consistent Indian Male Voice (Madhur), Pre-Roll Buffer, Echo Guard, LiveKit, and Diagnostics."""

from __future__ import annotations

import asyncio
from collections import deque
import difflib
import io
import logging
import os
import queue
import re
import threading
import time
from typing import Any, Awaitable, Callable, Optional

import numpy as np

from backend.config import BASE_DIR
from backend.engines.aivo_voice.livekit_bridge import livekit_bridge
from backend.security.credentials import get_api_key

logger = logging.getLogger("aivo.voice")

MODELS_DIR = BASE_DIR / "models" / "whisper"
os.environ.setdefault("HF_HOME", str(BASE_DIR / ".cache" / "huggingface"))

TranscriptCallback = Callable[[str, str], Awaitable[None]]
StateCallback = Callable[[dict[str, Any]], Awaitable[None]]

# Single consistent Indian Male neural voice identity across English, Hindi, Hinglish, and Marathi
CONSISTENT_INDIAN_MALE_VOICE = "hi-IN-MadhurNeural"

_HALLUCINATION_PHRASES = {
    "thank you",
    "thank you.",
    "thanks for watching",
    "thanks for watching.",
    "bye",
    "bye.",
    "you",
    "subtitles by",
    "amara.org",
}


def _split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"(?<=[.!?।])\s+", text.strip()) if p.strip()]
    return parts or [text.strip()]


class AivoVoice:
    """Real-time, non-blocking voice pipeline with one consistent Indian male voice and full diagnostics."""

    def __init__(self) -> None:
        self.listening: bool = False
        self.speaking: bool = False
        self.muted: bool = False
        self.wake_word_enabled: bool = False
        self.push_to_talk_active: bool = False
        self.conversation_window_seconds: float = 30.0
        self.sample_rate: int = 16000
        self.language_hint: Optional[str] = None  # None = auto (EN/HI/Hinglish/MR)
        self.mic_level: float = 0.0
        self.tts_level: float = 0.0

        self._whisper_model: Any = None
        self._listen_task: Optional[asyncio.Task[Any]] = None
        self._on_transcript: Optional[TranscriptCallback] = None
        self._on_state: Optional[StateCallback] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        self._tts_queue: queue.Queue[Optional[tuple[str, str]]] = queue.Queue()
        self._tts_thread: Optional[threading.Thread] = None
        self._barge_in_event = threading.Event()
        self._last_barge_in_ms: float = 0.0
        self._last_tts_latency_ms: float = 0.0
        self._last_stt_latency_ms: float = 0.0
        self._last_tts_error: Optional[str] = None
        self._active_voice_name: str = CONSISTENT_INDIAN_MALE_VOICE

        self._last_spoken_text: str = ""
        self._last_spoken_end_ts: float = 0.0
        self._last_interaction_ts: float = 0.0
        self._last_transcript: str = ""
        self._last_transcript_ts: float = 0.0
        self._ptt_frames: list[np.ndarray] = []
        self._reconnect_attempts: int = 0
        self._last_mic_error: Optional[str] = None
        self._diagnostics_log: deque[dict[str, Any]] = deque(maxlen=40)

    def record_diagnostic(self, stage: str, detail: str, latency_ms: Optional[float] = None) -> None:
        entry: dict[str, Any] = {
            "ts": round(time.time(), 2),
            "stage": stage,
            "detail": detail[:160],
        }
        if latency_ms is not None:
            entry["latency_ms"] = round(latency_ms, 2)
        self._diagnostics_log.append(entry)

    def get_diagnostics(self) -> dict[str, Any]:
        return {
            "status": self.get_status(),
            "events": list(self._diagnostics_log),
        }

    def set_state_callback(self, cb: Optional[StateCallback], loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        self._on_state = cb
        if loop is not None:
            self._loop = loop

    def _emit_state_threadsafe(self, payload: dict[str, Any]) -> None:
        if self._on_state and self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._on_state(payload), self._loop)

    def _select_indian_male_voice(self, text: str = "", language: Optional[str] = None) -> str:
        """Always return the single consistent Indian male voice identity (no random voice switching)."""
        return CONSISTENT_INDIAN_MALE_VOICE

    async def _synthesize_edge_pcm(self, text: str, voice_name: str) -> tuple[np.ndarray, int]:
        import av
        import edge_tts

        communicate = edge_tts.Communicate(text, voice_name, rate="+0%", pitch="-2Hz")
        mp3_buf = io.BytesIO()
        async for chunk in communicate.stream():
            if self._barge_in_event.is_set():
                return np.zeros(0, dtype="float32"), 24000
            if chunk["type"] == "audio":
                mp3_buf.write(chunk["data"])

        mp3_buf.seek(0)
        container = av.open(mp3_buf, format="mp3")
        resampler = av.AudioResampler(format="flt", layout="mono", rate=24000)
        chunks: list[np.ndarray] = []
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                chunks.append(resampled.to_ndarray().reshape(-1).astype("float32"))
        container.close()
        pcm = np.concatenate(chunks) if chunks else np.zeros(0, dtype="float32")
        return pcm, 24000

    def _play_pcm_with_barge_in(self, pcm: np.ndarray, sample_rate: int) -> None:
        import sounddevice as sd

        if len(pcm) == 0:
            return
        block = int(sample_rate * 0.035)  # 35ms frames
        with sd.OutputStream(samplerate=sample_rate, channels=1, dtype="float32") as stream:
            for idx in range(0, len(pcm), block):
                if self._barge_in_event.is_set():
                    stream.abort()
                    break
                chunk = pcm[idx : idx + block]
                rms = float(np.sqrt(np.mean(np.square(chunk))))
                self.tts_level = round(min(1.0, rms * 5.0), 3)
                self._emit_state_threadsafe(
                    {"type": "audio_level", "mic_level": self.mic_level, "tts_level": self.tts_level, "speaking": True}
                )
                if livekit_bridge.connected and self._loop and not self._loop.is_closed():
                    asyncio.run_coroutine_threadsafe(
                        livekit_bridge.publish_pcm_int16(chunk, sample_rate, is_tts=True),
                        self._loop,
                    )
                stream.write(chunk.reshape(-1, 1))

    def _ensure_tts_worker(self) -> None:
        if self._tts_thread is not None and self._tts_thread.is_alive():
            return
        self._tts_thread = threading.Thread(target=self._tts_worker_loop, daemon=True, name="aivo-tts-worker")
        self._tts_thread.start()

    def _tts_worker_loop(self) -> None:
        while True:
            item = self._tts_queue.get()
            if item is None:
                break
            text, lang = item
            if not text.strip():
                continue
            self._barge_in_event.clear()
            self._last_spoken_text = text.strip()
            voice_name = self._select_indian_male_voice(text, lang)
            self._active_voice_name = voice_name
            self.speaking = True
            self._emit_state_threadsafe({"type": "voice_state", "speaking": True, "tts_level": 0.45})
            t_start = time.perf_counter()
            first_chunk_logged = False
            try:
                for sentence in _split_sentences(text):
                    if self._barge_in_event.is_set():
                        break
                    pcm, sr = asyncio.run(self._synthesize_edge_pcm(sentence, voice_name))
                    if not first_chunk_logged:
                        self._last_tts_latency_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
                        self.record_diagnostic("TTS", f"First audio ({voice_name}): {sentence}", self._last_tts_latency_ms)
                        first_chunk_logged = True
                    if not self._barge_in_event.is_set() and len(pcm) > 0:
                        self._play_pcm_with_barge_in(pcm, sr)
            except Exception as edge_exc:
                self._last_tts_error = f"Neural TTS error: {edge_exc}"
                self.record_diagnostic("TTS_ERROR", str(edge_exc))
                logger.error("Neural Indian TTS failed: %s", edge_exc)
            finally:
                self.speaking = False
                self.tts_level = 0.0
                self._last_spoken_end_ts = time.time()
                self._emit_state_threadsafe({"type": "voice_state", "speaking": False, "tts_level": 0.0})

    def speak(self, text: str, async_mode: bool = True, language: Optional[str] = None) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        self._last_tts_error = None
        if async_mode:
            self._ensure_tts_worker()
            self._tts_queue.put((cleaned, language or ""))
        else:
            self._barge_in_event.clear()
            voice_name = self._select_indian_male_voice(cleaned, language)
            self._active_voice_name = voice_name
            self.speaking = True
            try:
                pcm, sr = asyncio.run(self._synthesize_edge_pcm(cleaned, voice_name))
                self._play_pcm_with_barge_in(pcm, sr)
            except Exception as exc:
                self._last_tts_error = str(exc)
                logger.error("Neural Indian TTS failed: %s", exc)
            finally:
                self.speaking = False
                self._last_spoken_end_ts = time.time()

    def test_speaker(self) -> dict[str, Any]:
        try:
            import sounddevice as sd

            sr = 24000
            t = np.linspace(0, 0.22, int(sr * 0.22), endpoint=False, dtype="float32")
            tone1 = 0.15 * np.sin(2 * np.pi * 440.0 * t) * np.exp(-t * 6)
            tone2 = 0.15 * np.sin(2 * np.pi * 554.37 * t) * np.exp(-t * 6)
            sd.play(np.concatenate([tone1, tone2]).reshape(-1, 1), samplerate=sr)
            sd.wait()
            out_dev = sd.query_devices(sd.default.device[1])["name"] if sd.default.device else "Default"
            self.record_diagnostic("SPEAKER", f"Chime played on {out_dev}")
            return {"status": "ok", "output_device": out_dev}
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    def test_voice(self) -> dict[str, Any]:
        phrase = "Hello! I'm Aivo. How can I help you?"
        try:
            self.speak(phrase, async_mode=True, language="en")
            return {
                "status": "ok",
                "phrase": phrase,
                "voice": CONSISTENT_INDIAN_MALE_VOICE,
                "error": self._last_tts_error,
            }
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    def check_microphone_available(self) -> dict[str, Any]:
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

    def test_microphone(self, duration_s: float = 0.4) -> dict[str, Any]:
        info = self.check_microphone_available()
        if not info.get("available"):
            return {"status": "error", "error": info.get("error") or "No microphone found", **info}
        try:
            import sounddevice as sd

            samples = int(self.sample_rate * duration_s)
            rec = sd.rec(samples, samplerate=self.sample_rate, channels=1, dtype="float32")
            sd.wait()
            rms = float(np.sqrt(np.mean(np.square(rec))))
            self.record_diagnostic("MIC", f"Test RMS={rms:.5f}, devices={len(info.get('input_devices', []))}")
            return {
                "status": "ok",
                "rms": round(rms, 5),
                "default_input_index": info.get("default_input_index"),
                "input_devices": info.get("input_devices", []),
            }
        except Exception as exc:
            return {"status": "error", "error": str(exc), **info}

    def interrupt_speech(self) -> float:
        t0 = time.perf_counter()
        self._barge_in_event.set()
        while not self._tts_queue.empty():
            try:
                self._tts_queue.get_nowait()
            except queue.Empty:
                break
        self.speaking = False
        self.tts_level = 0.0
        self._last_spoken_end_ts = time.time()
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        self._last_barge_in_ms = latency
        self.record_diagnostic("BARGE_IN", "Speech interrupted by user", latency)
        self._emit_state_threadsafe({"type": "voice_state", "speaking": False, "tts_level": 0.0, "interrupted": True})
        return latency

    def is_self_echo(self, transcript: str) -> bool:
        if not self._last_spoken_text or (time.time() - self._last_spoken_end_ts) > 3.5:
            return False
        t_norm = re.sub(r"\W+", " ", transcript.lower()).strip()
        s_norm = re.sub(r"\W+", " ", self._last_spoken_text.lower()).strip()
        if not t_norm or not s_norm:
            return False
        if t_norm in s_norm and len(t_norm) > 8:
            return True
        return difflib.SequenceMatcher(None, t_norm, s_norm[: len(t_norm) + 20]).ratio() >= 0.72

    def should_accept_utterance(self, transcript: str) -> tuple[bool, str]:
        cleaned = transcript.strip()
        stripped_punct = cleaned.lower().strip(" .!?,")
        if not stripped_punct or len(stripped_punct) < 2:
            return False, ""
        if stripped_punct in _HALLUCINATION_PHRASES:
            return False, ""
        if self.is_self_echo(cleaned):
            self.record_diagnostic("ECHO_REJECTED", cleaned)
            return False, ""

        now = time.time()
        if cleaned.lower() == self._last_transcript.lower() and (now - self._last_transcript_ts) < 3.0:
            return False, ""
        self._last_transcript = cleaned
        self._last_transcript_ts = now

        has_wake = bool(re.match(r"^(hey|hi|ok)\s+aivo[,!\s]*", cleaned, flags=re.IGNORECASE))
        if has_wake:
            stripped = re.sub(r"^(hey|hi|ok)\s+aivo[,!\s]*", "", cleaned, flags=re.IGNORECASE).strip()
            self._last_interaction_ts = now
            return True, stripped or "hey aivo"
        if not self.wake_word_enabled:
            self._last_interaction_ts = now
            return True, cleaned
        if (now - self._last_interaction_ts) <= self.conversation_window_seconds:
            self._last_interaction_ts = now
            return True, cleaned
        return False, ""

    def load_whisper(self, model_size: str = "base") -> Any:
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
        t0 = time.perf_counter()
        model = self.load_whisper("base")
        segments, info = model.transcribe(
            audio_f32,
            language=self.language_hint,
            vad_filter=True,
            beam_size=1,
            no_speech_threshold=0.6,
            log_prob_threshold=-1.0,
        )
        valid_parts: list[str] = []
        for seg in segments:
            if getattr(seg, "no_speech_prob", 0.0) > 0.6:
                continue
            if getattr(seg, "avg_logprob", 0.0) < -1.0:
                continue
            txt = seg.text.strip()
            if txt and txt.lower().strip(" .!?") not in _HALLUCINATION_PHRASES:
                valid_parts.append(txt)
        text = " ".join(valid_parts).strip()
        lang = getattr(info, "language", "unknown")
        self._last_stt_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if text:
            self.record_diagnostic("STT", f"[{lang}] {text}", self._last_stt_latency_ms)
        return text, lang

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
        accepted, cleaned = self.should_accept_utterance(text)
        if accepted and cleaned and self._on_transcript:
            await self._on_transcript(cleaned, lang)
        return {"status": "transcribed", "transcript": cleaned if accepted else "", "language": lang}

    async def start_listening(self, on_transcript: TranscriptCallback) -> dict[str, Any]:
        mic_info = self.check_microphone_available()
        if not mic_info.get("available"):
            self._last_mic_error = mic_info.get("error") or "No microphone input device found"
            return {"status": "error", "error": self._last_mic_error}
        if self.listening:
            return {"status": "already_listening"}
        self._loop = asyncio.get_running_loop()
        self._on_transcript = on_transcript
        self.listening = True
        self.muted = False
        self._reconnect_attempts = 0
        if livekit_bridge.is_configured() and not livekit_bridge.connected:
            lk_res = await livekit_bridge.connect(on_event=self._on_state)
            self.record_diagnostic("LIVEKIT", f"Room {lk_res.get('status')}", lk_res.get("connect_latency_ms"))
        self._listen_task = asyncio.create_task(self._mic_loop())
        self._emit_state_threadsafe({"type": "voice_state", "listening": True, "muted": False})
        return {
            "status": "listening",
            "sample_rate": self.sample_rate,
            "devices": mic_info["input_devices"],
            "livekit_connected": livekit_bridge.connected,
        }

    async def stop_listening(self) -> dict[str, Any]:
        self.listening = False
        self.mic_level = 0.0
        if self._listen_task and not self._listen_task.done():
            self._listen_task.cancel()
        if livekit_bridge.connected:
            await livekit_bridge.disconnect()
        self._emit_state_threadsafe({"type": "voice_state", "listening": False, "mic_level": 0.0})
        return {"status": "stopped"}

    async def _mic_loop(self) -> None:
        import sounddevice as sd

        loop = asyncio.get_running_loop()
        chunk_samples = int(self.sample_rate * 0.08)  # 80ms
        pre_roll: deque[np.ndarray] = deque(maxlen=5)  # 400ms pre-roll prevents clipped first words
        speech_buffer: list[np.ndarray] = []
        silence_frames = 0
        in_speech = False
        noise_floor = 0.010
        consecutive_loud = 0
        last_level_emit = 0.0

        while self.listening:
            q: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=120)

            def _enqueue(arr: np.ndarray) -> None:
                try:
                    q.put_nowait(arr)
                except asyncio.QueueFull:
                    pass

            def audio_cb(indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
                if self.muted:
                    return
                mono = indata[:, 0].copy()
                if self.push_to_talk_active:
                    self._ptt_frames.append(mono)
                    return
                try:
                    loop.call_soon_threadsafe(_enqueue, mono)
                except RuntimeError:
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

                        if livekit_bridge.connected:
                            await livekit_bridge.publish_pcm_int16(frame, self.sample_rate, is_tts=False)

                        if (time.time() - self._last_spoken_end_ts) < 0.50:
                            continue

                        rms = float(np.sqrt(np.mean(np.square(frame))))
                        self.mic_level = round(min(1.0, rms * 12.0), 3)
                        now = time.time()
                        if (now - last_level_emit) > 0.06 and self._on_state:
                            last_level_emit = now
                            await self._on_state(
                                {
                                    "type": "audio_level",
                                    "mic_level": self.mic_level,
                                    "tts_level": self.tts_level,
                                    "speaking": self.speaking,
                                }
                            )

                        threshold = (
                            max(0.045, noise_floor * 3.2, self.tts_level * 0.25)
                            if self.speaking
                            else max(0.018, noise_floor * 2.4)
                        )

                        if rms > threshold:
                            consecutive_loud += 1
                            if not in_speech and (not self.speaking or consecutive_loud >= 2):
                                in_speech = True
                                speech_buffer.extend(pre_roll)
                                pre_roll.clear()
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
                                if silence_frames >= 5:  # 400ms fast endpointing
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
                                pre_roll.append(frame)
                                noise_floor = 0.95 * noise_floor + 0.05 * min(rms, 0.025)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                self._reconnect_attempts += 1
                self._last_mic_error = str(exc)
                self.record_diagnostic("MIC_ERROR", str(exc))
                logger.warning("Microphone disconnected/error (attempt %d): %s", self._reconnect_attempts, exc)
                if self._reconnect_attempts >= 5:
                    self.listening = False
                    self._emit_state_threadsafe({"type": "voice_state", "listening": False, "error": self._last_mic_error})
                    return
                await asyncio.sleep(min(2.0 * self._reconnect_attempts, 8.0))

    def get_status(self) -> dict[str, Any]:
        return {
            "listening": self.listening,
            "speaking": self.speaking,
            "muted": self.muted,
            "wake_word_enabled": self.wake_word_enabled,
            "push_to_talk_active": self.push_to_talk_active,
            "language_hint": self.language_hint or "auto",
            "voice_name": self._active_voice_name,
            "mic_level": self.mic_level,
            "tts_level": self.tts_level,
            "whisper_loaded": self._whisper_model is not None,
            "gemini_live_available": bool(get_api_key("gemini")),
            "livekit": livekit_bridge.get_status(),
            "last_barge_in_ms": self._last_barge_in_ms,
            "last_tts_latency_ms": self._last_tts_latency_ms,
            "last_stt_latency_ms": self._last_stt_latency_ms,
            "last_mic_error": self._last_mic_error,
            "last_tts_error": self._last_tts_error,
        }


aivo_voice = AivoVoice()
