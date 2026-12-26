"""Aivo Voice: Full-Duplex Multi-Provider Voice Engine (Groq Whisper -> Local Whisper, MadhurNeural TTS, LiveKit, Instant Barge-In)."""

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
import wave
from typing import Any, Awaitable, Callable, Optional

import httpx
import numpy as np

from backend.config import BASE_DIR
from backend.engines.aivo_voice.livekit_bridge import livekit_bridge
from backend.security.credentials import get_api_key
from backend.security.guardian import guardian
from backend.security.voice_auth import voice_auth

logger = logging.getLogger("aivo.voice")

MODELS_DIR = BASE_DIR / "models" / "whisper"
VOICE_PREFS_PATH = BASE_DIR / "backend" / "database" / "voice_preferences.json"
VOICE_SAMPLES_DIR = BASE_DIR / ".cache" / "voice_samples"
os.environ.setdefault("HF_HOME", str(BASE_DIR / ".cache" / "huggingface"))

CONSISTENT_INDIAN_MALE_VOICE = "gemini-live:gemini-live-1"
GROQ_ORPHEUS_AUTHORIZED: bool = os.environ.get("AIVO_ENABLE_GROQ_ORPHEUS", "").lower() in ("1", "true", "yes")
GEMINI_LIVE_VOICE_NAME = "Charon"
SUPPORTED_INDIAN_VOICES: dict[str, str] = {
    "gemini-live:gemini-live-1": "Gemini Live 1 Native Audio (Charon, Indian Male)",
    "en-IN-PrabhatNeural": "Indian English Male (en-IN-PrabhatNeural)",
    "hi-IN-MadhurNeural": "Indian Hindi/Hinglish Male (hi-IN-MadhurNeural)",
    "mr-IN-ManoharNeural": "Indian Marathi Male (mr-IN-ManoharNeural)",
}
ALLOWED_FALLBACK_VOICES = {
    "en-IN-PrabhatNeural",
    "hi-IN-MadhurNeural",
    "mr-IN-ManoharNeural",
}

TranscriptCallback = Callable[[str, str], Awaitable[None]]
StateCallback = Callable[[dict[str, Any]], Awaitable[None]]
ToolExecutorCallback = Callable[[str, dict[str, Any]], Awaitable[Any]]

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


def _normalize_for_tts(text: str) -> str:
    """Clean markdown, links, symbols, and format natural pauses for Indian neural pronunciation."""
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)  # markdown links -> text
    s = re.sub(r"https?://\S+", "", s)  # strip bare URLs
    s = re.sub(r"^\s*[-*•]\s+", "", s, flags=re.MULTILINE)  # bullet markers
    s = re.sub(r"[`*_#<>|~^]+", "", s)
    s = s.replace("—", ", ").replace("–", ", ").replace(";", ",")
    s = s.replace("AIVO", "Aivo").replace("aivo", "Aivo")
    s = re.sub(r"\b([CDEF]):\\", r"\1 drive ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b([CDEF]):(?=\s|$|\.)", r"\1 drive", s, flags=re.IGNORECASE)
    s = s.replace("127.0.0.1", "localhost")
    s = re.sub(r"([.!?।]){2,}", r"\1", s)  # collapse repeated punctuation
    s = re.sub(r"\s+([,.!?।])", r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


class AivoVoice:
    """Provider-independent full-duplex voice engine with <200ms hardware barge-in and automatic fallback."""

    def __init__(self) -> None:
        self.listening: bool = False
        self.speaking: bool = False
        self.muted: bool = False
        self.wake_word_enabled: bool = False
        self.push_to_talk_active: bool = False
        self.conversation_window_seconds: float = 35.0
        self.sample_rate: int = 16000
        self.output_sample_rate: int = 24000
        self.language_hint: Optional[str] = None
        self.mic_level: float = 0.0
        self.tts_level: float = 0.0

        self._listen_task: Optional[asyncio.Task[Any]] = None
        self._active_response_task: Optional[asyncio.Task[Any]] = None
        self._on_transcript: Optional[TranscriptCallback] = None
        self._on_state: Optional[StateCallback] = None
        self._on_interrupt: Optional[Callable[[], None]] = None
        self._tool_executor: Optional[ToolExecutorCallback] = None
        self._tool_declarations: list[dict[str, Any]] = []
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._http_client: Optional[httpx.AsyncClient] = None
        self._whisper_model: Any = None

        self._audio_out_q: queue.Queue[Optional[tuple[int, np.ndarray]]] = queue.Queue()
        self._player_thread: Optional[threading.Thread] = None
        self._active_out_stream: Any = None
        self._stream_lock = threading.Lock()
        self._barge_in_event = threading.Event()
        self._generation_id: int = 0

        self._last_barge_in_ms: float = 0.0
        self._last_tts_latency_ms: float = 0.0
        self._last_first_audible_ms: float = 0.0
        self._last_stt_latency_ms: float = 0.0
        self._tts_gen_t0: dict[int, float] = {}
        self._tts_gen_audible_logged: set[int] = set()
        self._last_tts_error: Optional[str] = None
        self._last_mic_error: Optional[str] = None
        self._last_spoken_text: str = ""
        self._last_spoken_end_ts: float = 0.0
        self._last_interaction_ts: float = 0.0
        self._last_transcript: str = ""
        self._last_transcript_ts: float = 0.0
        self._ptt_frames: list[np.ndarray] = []
        self._reconnect_attempts: int = 0
        self._active_voice_name: str = CONSISTENT_INDIAN_MALE_VOICE
        self._active_stt_provider: str = "groq-whisper"
        self._active_tts_provider: str = "gemini-live-1"
        self._gemini_cooldown_until: float = 0.0
        self._groq_orpheus_cooldown_until: float = 0.0
        self._groq_stt_cooldown_until: float = 0.0
        self._greeted_this_session: bool = False
        self._language_voice_prefs: dict[str, str] = self._load_voice_prefs()
        self._diagnostics_log: deque[dict[str, Any]] = deque(maxlen=50)
        self._response_latencies_ms: deque[float] = deque(maxlen=50)
        self._barge_in_latencies_ms: deque[float] = deque(maxlen=50)
        guardian.register_unload_callback(self.unload_models)

    def unload_models(self) -> None:
        """Free cached local STT model from RAM (invoked automatically during Smart Sleep)."""
        if self._whisper_model is not None:
            self._whisper_model = None
            self.record_diagnostic("SLEEP", "Unloaded local faster-whisper model from RAM")

    def configure_tools(self, declarations: list[dict[str, Any]], executor: ToolExecutorCallback) -> None:
        self._tool_declarations = declarations
        self._tool_executor = executor

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=25.0)
        return self._http_client

    def record_diagnostic(self, stage: str, detail: str, latency_ms: Optional[float] = None) -> None:
        entry: dict[str, Any] = {"ts": round(time.time(), 2), "stage": stage, "detail": detail[:160]}
        if latency_ms is not None:
            entry["latency_ms"] = round(latency_ms, 2)
            logger.info("[PERF] %s: %s (%.2f ms)", stage, detail[:100], latency_ms)
        self._diagnostics_log.append(entry)

    def get_diagnostics(self) -> dict[str, Any]:
        return {"status": self.get_status(), "events": list(self._diagnostics_log)}

    def set_state_callback(self, cb: Optional[StateCallback], loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        self._on_state = cb
        if loop is not None:
            self._loop = loop

    def set_interrupt_callback(self, cb: Optional[Callable[[], None]]) -> None:
        """Register hook invoked on hardware barge-in to cancel in-flight LLM generation."""
        self._on_interrupt = cb

    def _emit_state_threadsafe(self, payload: dict[str, Any]) -> None:
        if self._on_state and self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._on_state(payload), self._loop)

    def _ensure_player_thread(self) -> None:
        if self._player_thread is not None and self._player_thread.is_alive():
            return
        self._player_thread = threading.Thread(target=self._audio_player_loop, daemon=True, name="aivo-audio-out")
        self._player_thread.start()

    def _audio_player_loop(self) -> None:
        import sounddevice as sd

        last_level_emit = 0.0
        stream = None
        try:
            stream = sd.OutputStream(samplerate=self.output_sample_rate, channels=1, dtype="float32")
            stream.start()
            with self._stream_lock:
                self._active_out_stream = stream

            while True:
                item = self._audio_out_q.get()
                if item is None:
                    break
                gen_id, chunk = item
                if gen_id != self._generation_id or self._barge_in_event.is_set() or len(chunk) == 0:
                    continue

                # Ensure stream is active if previously aborted by barge-in
                if not stream.active:
                    try:
                        stream.start()
                    except Exception:
                        pass

                self.speaking = True
                rms = float(np.sqrt(np.mean(np.square(chunk))))
                self.tts_level = round(min(1.0, rms * 5.0), 3)
                now = time.time()
                if (now - last_level_emit) >= 0.075:
                    last_level_emit = now
                    self._emit_state_threadsafe(
                        {"type": "audio_level", "mic_level": self.mic_level, "tts_level": self.tts_level, "speaking": True}
                    )
                if livekit_bridge.connected and self._loop and not self._loop.is_closed():
                    asyncio.run_coroutine_threadsafe(
                        livekit_bridge.publish_pcm_int16(chunk, self.output_sample_rate, is_tts=True),
                        self._loop,
                    )
                try:
                    stream.write(chunk.reshape(-1, 1))
                    if gen_id not in self._tts_gen_audible_logged and gen_id in self._tts_gen_t0:
                        self._tts_gen_audible_logged.add(gen_id)
                        aud_ms = round((time.perf_counter() - self._tts_gen_t0.pop(gen_id)) * 1000.0, 2)
                        self._last_first_audible_ms = aud_ms
                        self.record_diagnostic("TTS_FIRST_AUDIBLE", f"gen={gen_id} voice={self._active_tts_provider}", aud_ms)
                except Exception:
                    # Stream was aborted mid-write by barge-in
                    continue

                if self._audio_out_q.empty():
                    self.speaking = False
                    self.tts_level = 0.0
                    self._last_spoken_end_ts = time.time()
                    self._emit_state_threadsafe({"type": "voice_state", "speaking": False, "tts_level": 0.0})
        except Exception as exc:
            self._last_tts_error = str(exc)
            logger.error("Audio playback loop error: %s", exc)
        finally:
            self.speaking = False
            self.tts_level = 0.0
            with self._stream_lock:
                self._active_out_stream = None
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass

    def _enqueue_pcm(self, pcm_f32: np.ndarray, gen_id: int) -> None:
        if len(pcm_f32) == 0 or gen_id != self._generation_id or self._barge_in_event.is_set():
            return
        # Ensure finite, contiguous float32 mono without hard digital clipping
        clean = np.nan_to_num(np.asarray(pcm_f32, dtype=np.float32).reshape(-1), nan=0.0, posinf=0.0, neginf=0.0)
        clean = np.clip(clean, -0.98, 0.98)
        self._ensure_player_thread()
        block = int(self.output_sample_rate * 0.04)  # 40ms frames eliminate underrun crackle; stream.abort() stays <10ms
        for i in range(0, len(clean), block):
            if gen_id != self._generation_id or self._barge_in_event.is_set():
                break
            self._audio_out_q.put((gen_id, clean[i : i + block]))

    def _load_voice_prefs(self) -> dict[str, str]:
        import json as _json

        defaults = {
            "en": "en-IN-PrabhatNeural",
            "hi": "hi-IN-MadhurNeural",
            "hinglish": "hi-IN-MadhurNeural",
            "mr": "mr-IN-ManoharNeural",
        }
        if not VOICE_PREFS_PATH.exists():
            return defaults
        try:
            data = _json.loads(VOICE_PREFS_PATH.read_text(encoding="utf-8"))
            for k in defaults:
                if data.get(k) in ALLOWED_FALLBACK_VOICES:
                    defaults[k] = data[k]
        except Exception:
            pass
        return defaults

    def get_voice_preferences(self) -> dict[str, Any]:
        return {"preferences": dict(self._language_voice_prefs), "allowed_voices": sorted(ALLOWED_FALLBACK_VOICES)}

    def set_voice_preferences(self, updates: dict[str, str]) -> dict[str, Any]:
        import json as _json

        for lang, vid in updates.items():
            if lang in self._language_voice_prefs and vid in ALLOWED_FALLBACK_VOICES:
                self._language_voice_prefs[lang] = vid
        VOICE_PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
        VOICE_PREFS_PATH.write_text(_json.dumps(self._language_voice_prefs, indent=2), encoding="utf-8")
        return self.get_voice_preferences()

    def _resolve_fallback_voice(self, language: Optional[str] = None, text: str = "") -> str:
        raw_lang = (language or "").lower().strip()
        if not raw_lang and text:
            if re.search(r"[\u0900-\u097F]", text):
                raw_lang = "mr" if any(t in text for t in ("आहे", "नाही", "मला", "तुम्ही", "काय", "सांगा", "साठी", "कोणती")) else "hi"
            else:
                raw_lang = "en"
        lang_key = raw_lang or (self.language_hint or "en").lower().strip()
        if lang_key.startswith("en"):
            key = "en"
        elif lang_key.startswith("mr") or "marathi" in lang_key:
            key = "mr"
        elif "hinglish" in lang_key:
            key = "hinglish"
        else:
            key = "hi"
        return self._language_voice_prefs.get(key, "en-IN-PrabhatNeural" if key == "en" else "hi-IN-MadhurNeural")

    def set_voice(self, voice_id: str) -> dict[str, Any]:
        """Lock AIVO to one consistent Indian neural voice across all languages."""
        if voice_id not in SUPPORTED_INDIAN_VOICES:
            return {"status": "error", "error": f"Unsupported voice: {voice_id}", "supported": list(SUPPORTED_INDIAN_VOICES.keys())}
        self._active_voice_name = voice_id
        self.record_diagnostic("VOICE", f"Locked voice to {voice_id}")
        return {"status": "ok", "voice_name": self._active_voice_name, "label": SUPPORTED_INDIAN_VOICES[voice_id]}

    async def _stream_gemini_live_sentence(self, text: str, gen_id: int, t0: float) -> tuple[bool, float]:
        """Stream 24 kHz raw PCM from verified Gemini Live (gemini-live-1, Charon male) directly to speaker queue."""
        api_key = get_api_key("gemini")
        if not api_key:
            raise RuntimeError("Gemini API key not configured for Gemini Live.")
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
        first_sent = False
        first_ms = 0.0
        async with client.aio.live.connect(
            model="gemini-live-1",
            config=types.LiveConnectConfig(
                response_modalities=["AUDIO"],
                speech_config=types.SpeechConfig(
                    voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=GEMINI_LIVE_VOICE_NAME)
                    )
                ),
                system_instruction=(
                    "You are Aivo, a natural Indian male voice assistant. "
                    "Speak clearly in a warm, natural Indian male accent (English/Hindi/Hinglish/Marathi) at a natural conversational pace. "
                    "Read only the requested text verbatim with zero extra commentary."
                ),
            ),
        ) as session:
            await session.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(text=f"Speak this naturally verbatim: {text}")]),
                turn_complete=True,
            )
            async for msg in session.receive():
                if gen_id != self._generation_id or self._barge_in_event.is_set():
                    return first_sent, first_ms
                sc = getattr(msg, "server_content", None)
                if sc and sc.model_turn:
                    for part in sc.model_turn.parts:
                        inline = getattr(part, "inline_data", None)
                        if inline and inline.data:
                            pcm_i16 = np.frombuffer(inline.data, dtype=np.int16)
                            pcm_f32 = pcm_i16.astype(np.float32) / 32768.0
                            if len(pcm_f32) > 0:
                                if not first_sent:
                                    first_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                                    first_sent = True
                                    self._last_tts_latency_ms = first_ms
                                    self._response_latencies_ms.append(first_ms)
                                    self.record_diagnostic("TTS_GEMINI_LIVE", f"gemini-live-1/{GEMINI_LIVE_VOICE_NAME}: {text}", first_ms)
                                self._enqueue_pcm(pcm_f32, gen_id)
                if sc and sc.turn_complete:
                    break
        return first_sent, first_ms

    async def _stream_groq_orpheus_english(self, text: str, gen_id: int, t0: float) -> tuple[bool, float]:
        """Try Groq Orpheus English male voice (troy) if terms are accepted on Groq account."""
        groq_key = get_api_key("groq")
        if not groq_key:
            return False, 0.0
        # Only use English-only Orpheus model for ASCII/English utterances
        if any(ord(ch) > 127 for ch in text):
            return False, 0.0
        client = self._get_http_client()
        resp = await client.post(
            "https://api.groq.com/openai/v1/audio/speech",
            headers={"Authorization": f"Bearer {groq_key}"},
            json={"model": "canopylabs/orpheus-v1-english", "input": text, "voice": "troy", "response_format": "wav"},
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Groq Orpheus HTTP {resp.status_code}: {resp.text[:140]}")
        with wave.open(io.BytesIO(resp.content), "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            raw = wf.readframes(wf.getnframes())
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if ch > 1:
            arr = arr.reshape(-1, ch).mean(axis=1)
        if sr != self.output_sample_rate and len(arr) > 0:
            import av

            resampler = av.AudioResampler(format="flt", layout="mono", rate=self.output_sample_rate)
            frame = av.AudioFrame.from_ndarray(arr.reshape(1, -1), format="flt", layout="mono")
            frame.sample_rate = sr
            parts = [r.to_ndarray().reshape(-1).astype(np.float32) for r in resampler.resample(frame)]
            arr = np.concatenate(parts) if parts else arr
        if len(arr) == 0:
            return False, 0.0
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self._active_tts_provider = "groq-orpheus/troy"
        self._last_tts_latency_ms = ms
        self._response_latencies_ms.append(ms)
        self.record_diagnostic("TTS_GROQ_ORPHEUS", f"troy: {text}", ms)
        self._enqueue_pcm(arr, gen_id)
        return True, ms

    async def _stream_edge_madhur_fallback(self, text: str, gen_id: int, t0: float, language: Optional[str] = None) -> tuple[bool, float]:
        """Non-Piper multilingual fallback using user-selected per-language voice at natural rate/pitch."""
        import edge_tts

        selected_voice = self._resolve_fallback_voice(language, text=text)
        last_exc: Optional[Exception] = None
        for attempt in range(2):
            mp3_buf = bytearray()
            try:
                # Single-pass PyAV MP3 decode avoids mid-frame boundary clicks/crackling
                t_dec = time.perf_counter()
                first_mp3_ms: Optional[float] = None
                comm = edge_tts.Communicate(text, selected_voice, rate="+0%", pitch="+0Hz")
                async for ch in comm.stream():
                    if gen_id != self._generation_id or self._barge_in_event.is_set():
                        return False, 0.0
                    if ch["type"] == "audio":
                        if first_mp3_ms is None:
                            first_mp3_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                        mp3_buf.extend(ch["data"])
                synth_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                if not mp3_buf:
                    raise RuntimeError("Empty audio from edge-tts")
                t_dec = time.perf_counter()
                pcm = self._decode_mp3_bytes(bytes(mp3_buf))
                decode_ms = round((time.perf_counter() - t_dec) * 1000.0, 2)
                if len(pcm) == 0:
                    raise RuntimeError("MP3 decode returned empty PCM")
                ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self._active_tts_provider = f"edge-tts/{selected_voice}"
                self._last_tts_latency_ms = ms
                self._response_latencies_ms.append(ms)
                self.record_diagnostic(
                    "TTS_EDGE",
                    f"voice={selected_voice} first_mp3={first_mp3_ms}ms synth={synth_ms}ms decode={decode_ms}ms total={ms}ms",
                    ms,
                )
                self._enqueue_pcm(pcm, gen_id)
                return True, ms
            except Exception as exc:
                last_exc = exc
                if self._barge_in_event.is_set() or attempt == 1:
                    break
                await asyncio.sleep(0.15)
        if last_exc is not None:
            raise last_exc
        return False, 0.0

    async def _stream_sentence_to_pcm(self, text: str, gen_id: int, t0: float, language: Optional[str] = None) -> tuple[bool, float]:
        """Primary: Gemini Live 1 (Charon) with cooldown -> Groq Orpheus (EN if authorized) -> user-selected Edge voice."""
        now = time.time()
        if now >= self._gemini_cooldown_until:
            try:
                ok, ms = await self._stream_gemini_live_sentence(text, gen_id, t0)
                if ok:
                    self._active_tts_provider = f"gemini-live-1/{GEMINI_LIVE_VOICE_NAME}"
                    return ok, ms
            except Exception as exc:
                msg = str(exc)
                if "1011" in msg or "exceeded your current quota" in msg.lower():
                    cooldown = 300.0
                elif "quota" in msg.lower() or "429" in msg:
                    cooldown = 60.0
                else:
                    cooldown = 15.0
                self._gemini_cooldown_until = time.time() + cooldown
                self.record_diagnostic("TTS_FALLBACK", f"Gemini Live cooldown {int(cooldown)}s ({msg[:60]})")
                self._emit_state_threadsafe({"type": "voice_state", "tts_provider": "fallback", "error_hint": "Gemini quota cooldown — using fallback voice"})

        # Fallback 1: Groq Orpheus male (only attempted when explicitly authorized after terms acceptance)
        if GROQ_ORPHEUS_AUTHORIZED and time.time() >= self._groq_orpheus_cooldown_until:
            try:
                ok, ms = await self._stream_groq_orpheus_english(text, gen_id, t0)
                if ok:
                    return ok, ms
            except Exception as exc:
                msg = str(exc)
                if "400" in msg or "terms" in msg.lower():
                    self._groq_orpheus_cooldown_until = time.time() + 300.0
                self.record_diagnostic("TTS_FALLBACK", f"Groq Orpheus skipped ({msg[:60]}) -> hi-IN-MadhurNeural")

        # Fallback 2: User-selected verified non-Piper fallback voice
        return await self._stream_edge_madhur_fallback(text, gen_id, t0, language=language)

    def _decode_mp3_bytes(self, data: bytes) -> np.ndarray:
        import av

        if not data:
            return np.zeros(0, dtype="float32")
        buf = io.BytesIO(data)
        try:
            container = av.open(buf, format="mp3")
            resampler = av.AudioResampler(format="flt", layout="mono", rate=self.output_sample_rate)
            parts: list[np.ndarray] = []
            for frame in container.decode(audio=0):
                for r in resampler.resample(frame):
                    parts.append(r.to_ndarray().reshape(-1).astype("float32"))
            container.close()
            return np.concatenate(parts) if parts else np.zeros(0, dtype="float32")
        except Exception:
            return np.zeros(0, dtype="float32")

    async def _synthesize_sentence_pcm(self, text: str) -> np.ndarray:
        """Synthesize natural Indian male voice (hi-IN-MadhurNeural) with 1 retry on transient WS 1006."""
        import edge_tts

        last_exc: Optional[Exception] = None
        for attempt in range(2):
            try:
                comm = edge_tts.Communicate(text, "hi-IN-MadhurNeural", rate="+0%", pitch="+0Hz")
                mp3_buf = bytearray()
                async for chunk in comm.stream():
                    if self._barge_in_event.is_set():
                        return np.zeros(0, dtype="float32")
                    if chunk["type"] == "audio":
                        mp3_buf.extend(chunk["data"])
                if not mp3_buf:
                    raise RuntimeError("Empty audio received from edge-tts")
                return self._decode_mp3_bytes(bytes(mp3_buf))
            except Exception as exc:
                last_exc = exc
                if self._barge_in_event.is_set() or attempt == 1:
                    break
                await asyncio.sleep(0.15)
        if last_exc is not None:
            raise last_exc
        return np.zeros(0, dtype="float32")

    def speak(self, text: str, async_mode: bool = True, language: Optional[str] = None) -> None:
        """Stream speech chunk-by-chunk in one locked Indian neural voice (cancellable by barge-in)."""
        cleaned = _normalize_for_tts(text)
        if not cleaned:
            return
        self._last_tts_error = None
        self._barge_in_event.clear()
        self._generation_id += 1
        gen_id = self._generation_id
        self._last_spoken_text = cleaned
        self._tts_gen_t0[gen_id] = time.perf_counter()
        if len(self._tts_gen_t0) > 16:
            oldest = next(iter(self._tts_gen_t0))
            self._tts_gen_t0.pop(oldest, None)
            self._tts_gen_audible_logged.discard(oldest)

        async def _stream_tts() -> None:
            t0 = self._tts_gen_t0.get(gen_id, time.perf_counter())
            prefetch_task: Optional[asyncio.Task[tuple[bool, float]]] = None
            try:
                self._emit_state_threadsafe({"type": "voice_state", "speaking": True, "tts_level": 0.4})
                # Send short replies in ONE single Gemini Live session to save quota & eliminate extra handshakes.
                # When Gemini Live is in cooldown, pipeline Edge fallback sentences with 1-ahead prefetch so
                # sentence 1 plays immediately and sentence order stays exact with minimal gaps.
                gemini_active = self._active_voice_name.startswith("gemini-live:") and time.time() >= self._gemini_cooldown_until
                if gemini_active:
                    await self._stream_sentence_to_pcm(cleaned, gen_id, t0, language=language)
                else:
                    sentences = _split_sentences(cleaned)
                    for idx, sentence in enumerate(sentences):
                        if gen_id != self._generation_id or self._barge_in_event.is_set():
                            break
                        if prefetch_task is not None:
                            await prefetch_task
                            prefetch_task = None
                        else:
                            await self._stream_sentence_to_pcm(sentence, gen_id, t0, language=language)
                        if idx + 1 < len(sentences) and gen_id == self._generation_id and not self._barge_in_event.is_set():
                            next_t0 = time.perf_counter()
                            prefetch_task = asyncio.create_task(
                                self._stream_sentence_to_pcm(sentences[idx + 1], gen_id, next_t0, language=language)
                            )
                            t0 = next_t0
            except asyncio.CancelledError:
                if prefetch_task is not None and not prefetch_task.done():
                    prefetch_task.cancel()
                return
            except Exception as exc:
                if prefetch_task is not None and not prefetch_task.done():
                    prefetch_task.cancel()
                self._last_tts_error = str(exc)
                self.record_diagnostic("TTS_ERROR", str(exc))
                logger.error("TTS stream error: %s", exc)

        if async_mode:
            if self._loop and not self._loop.is_closed():
                self._active_response_task = asyncio.run_coroutine_threadsafe(_stream_tts(), self._loop)  # type: ignore[assignment]
            else:
                threading.Thread(target=lambda: asyncio.run(_stream_tts()), daemon=True).start()
        else:
            try:
                asyncio.get_running_loop()
                t = threading.Thread(target=lambda: asyncio.run(_stream_tts()), daemon=True)
                t.start()
                t.join(timeout=30.0)
            except RuntimeError:
                asyncio.run(_stream_tts())

    def interrupt_speech(self, speech_onset_ts: Optional[float] = None) -> float:
        """Immediately stop hardware speaker output, cancel pending generation, and flush buffers."""
        t0 = speech_onset_ts if speech_onset_ts is not None else time.perf_counter()
        self._generation_id += 1
        self._barge_in_event.set()

        # Cancel active response generation task if running on asyncio loop
        if self._active_response_task is not None:
            try:
                self._active_response_task.cancel()
            except Exception:
                pass
            self._active_response_task = None

        # Notify orchestrator to drop any in-flight LLM response generation
        if self._on_interrupt is not None:
            try:
                self._on_interrupt()
            except Exception:
                pass

        # Drain queued audio frames
        while not self._audio_out_q.empty():
            try:
                self._audio_out_q.get_nowait()
            except queue.Empty:
                break

        # Immediately abort PortAudio/WASAPI hardware output stream
        with self._stream_lock:
            if self._active_out_stream is not None:
                try:
                    self._active_out_stream.abort()
                except Exception:
                    pass

        self.speaking = False
        self.tts_level = 0.0
        self._last_spoken_end_ts = time.time()
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        self._last_barge_in_ms = latency
        self._barge_in_latencies_ms.append(latency)
        self.record_diagnostic("BARGE_IN", "Hardware stream aborted & buffers cleared", latency)
        self._emit_state_threadsafe({"type": "voice_state", "speaking": False, "tts_level": 0.0, "interrupted": True})
        return latency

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

    def greet_once(self, phrase: str = "Hello! I'm Aivo. How can I help you?") -> dict[str, Any]:
        """Greet user once per backend session; prevents duplicate greetings across reconnects."""
        if self._greeted_this_session:
            return {"status": "skipped", "reason": "already_greeted"}
        self._greeted_this_session = True
        self.speak(phrase, async_mode=True, language="en")
        self.record_diagnostic("GREETING", f"Startup greeting queued via {self._active_voice_name}/{GEMINI_LIVE_VOICE_NAME}")
        return {"status": "greeted", "phrase": phrase, "voice": self._active_voice_name}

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
            return {"available": len(inputs) > 0, "default_input_index": default_in, "input_devices": inputs}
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

    def is_self_echo(self, transcript: str) -> bool:
        if not self._last_spoken_text or (time.time() - self._last_spoken_end_ts) > 3.0:
            return False
        t_norm = re.sub(r"\W+", " ", transcript.lower()).strip()
        s_norm = re.sub(r"\W+", " ", self._last_spoken_text.lower()).strip()
        if not t_norm or not s_norm:
            return False
        if t_norm in s_norm and len(t_norm) > 10:
            return True
        return difflib.SequenceMatcher(None, t_norm, s_norm[: len(t_norm) + 20]).ratio() >= 0.78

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
        if cleaned.lower() == self._last_transcript.lower() and (now - self._last_transcript_ts) < 2.5:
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

    def _register_cuda_dlls(self) -> None:
        """Register pip-installed nvidia/*/bin DLL directories on D: for Windows CUDA loading."""
        from pathlib import Path

        site_nvidia = BASE_DIR / ".venv" / "Lib" / "site-packages" / "nvidia"
        if not site_nvidia.is_dir():
            return
        for bin_dir in site_nvidia.glob("*/bin"):
            if bin_dir.is_dir():
                try:
                    os.add_dll_directory(str(bin_dir))
                except (AttributeError, OSError):
                    pass
                p = str(bin_dir)
                if p not in os.environ.get("PATH", ""):
                    os.environ["PATH"] = p + os.pathsep + os.environ.get("PATH", "")

    def load_whisper(self, model_size: str = "base") -> Any:
        if self._whisper_model is not None:
            return self._whisper_model
        import ctranslate2
        from faster_whisper import WhisperModel

        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        self._register_cuda_dlls()

        # Prefer RTX 2050 CUDA (float16, ~305 MiB VRAM, 4.5x faster warm) with safe CPU fallback
        if ctranslate2.get_cuda_device_count() > 0:
            for local_only in (True, False):
                try:
                    self._whisper_model = WhisperModel(
                        model_size,
                        device="cuda",
                        compute_type="float16",
                        download_root=str(MODELS_DIR),
                        local_files_only=local_only,
                    )
                    self.record_diagnostic("STT_DEVICE", f"faster-whisper {model_size} loaded on CUDA (float16)")
                    return self._whisper_model
                except Exception as exc:
                    if local_only:
                        continue
                    logger.warning("CUDA Whisper load failed, falling back to CPU: %s", exc)

        try:
            self._whisper_model = WhisperModel(
                model_size,
                device="cpu",
                compute_type="int8",
                cpu_threads=6,
                download_root=str(MODELS_DIR),
                local_files_only=True,
            )
        except Exception:
            self._whisper_model = WhisperModel(
                model_size,
                device="cpu",
                compute_type="int8",
                cpu_threads=6,
                download_root=str(MODELS_DIR),
            )
        self.record_diagnostic("STT_DEVICE", f"faster-whisper {model_size} loaded on CPU (int8)")
        return self._whisper_model

    def _transcribe_local_whisper(self, audio_f32: np.ndarray) -> tuple[str, str]:
        model = self.load_whisper("base")
        # Gentle auto-gain for quiet Intel SST laptop microphones without clipping
        peak = float(np.max(np.abs(audio_f32))) if len(audio_f32) > 0 else 0.0
        proc_audio = audio_f32 * min(10.0, 0.7 / peak) if 0.002 < peak < 0.25 else audio_f32
        segments, info = model.transcribe(
            proc_audio,
            language=self.language_hint,
            initial_prompt="English, Hindi, Hinglish, Marathi conversation. Aivo, Notepad, Chrome, VS Code, workspace, note.",
            vad_filter=True,
            beam_size=1,
            without_timestamps=True,
            no_speech_threshold=0.75,
            log_prob_threshold=-1.4,
        )
        detected_lang = getattr(info, "language", "unknown")
        # Reject hallucinated unsupported languages (e.g. de/es on quiet noise bursts)
        if not self.language_hint and detected_lang not in ("en", "hi", "mr"):
            self.record_diagnostic("STT_LANG_REJECT", f"Dropped unsupported lang={detected_lang} (peak={peak:.4f})")
            return "", detected_lang
        parts: list[str] = []
        for seg in segments:
            if getattr(seg, "no_speech_prob", 0.0) > 0.75 or getattr(seg, "avg_logprob", 0.0) < -1.4:
                continue
            txt = seg.text.strip()
            if txt and txt.lower().strip(" .!?") not in _HALLUCINATION_PHRASES:
                parts.append(txt)
        joined = " ".join(parts).strip()
        if not joined:
            self.record_diagnostic("STT_EMPTY", f"Local whisper returned empty (lang={detected_lang}, peak={peak:.4f}, dur={len(audio_f32)/self.sample_rate:.2f}s)")
        return joined, detected_lang

    async def transcribe_with_fallback(self, audio_f32: np.ndarray) -> tuple[str, str, str]:
        """Multi-provider STT: Groq whisper-large-v3-turbo -> local faster-whisper fallback."""
        t0 = time.perf_counter()
        groq_key = get_api_key("groq")
        if groq_key and time.time() >= self._groq_stt_cooldown_until:
            try:
                pcm_i16 = (np.clip(audio_f32, -1.0, 1.0) * 32767.0).astype(np.int16)
                wav_buf = io.BytesIO()
                with wave.open(wav_buf, "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(self.sample_rate)
                    wf.writeframes(pcm_i16.tobytes())
                client = self._get_http_client()
                data_fields: dict[str, str] = {"model": "whisper-large-v3-turbo", "response_format": "verbose_json"}
                if self.language_hint:
                    data_fields["language"] = self.language_hint
                resp = await client.post(
                    "https://api.groq.com/openai/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {groq_key}"},
                    files={"file": ("speech.wav", wav_buf.getvalue(), "audio/wav")},
                    data=data_fields,
                )
                resp.raise_for_status()
                payload = resp.json()
                segs = payload.get("segments") or []
                if segs and all(s.get("no_speech_prob", 0.0) > 0.65 for s in segs):
                    return "", "unknown", "groq-whisper"
                txt = (payload.get("text") or "").strip()
                lang = payload.get("language") or "en"
                self._last_stt_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self._active_stt_provider = "groq-whisper"
                if txt:
                    self.record_diagnostic("STT", f"[groq/{lang}] {txt}", self._last_stt_latency_ms)
                return txt, lang, "groq-whisper"
            except Exception as exc:
                if "429" in str(exc):
                    self._groq_stt_cooldown_until = time.time() + 60.0
                self.record_diagnostic("STT_FALLBACK", f"Groq STT failed ({exc}) -> local faster-whisper")

        loop = asyncio.get_running_loop()
        txt, lang = await loop.run_in_executor(None, self._transcribe_local_whisper, audio_f32)
        self._last_stt_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self._active_stt_provider = "faster-whisper"
        if txt:
            self.record_diagnostic("STT", f"[local/{lang}] {txt}", self._last_stt_latency_ms)
        return txt, lang, "faster-whisper"

    def start_push_to_talk(self) -> dict[str, Any]:
        self._ptt_frames.clear()
        self.push_to_talk_active = True
        self.muted = False
        if self.speaking:
            self.interrupt_speech()
        return {"status": "ptt_recording"}

    async def stop_push_to_talk(self) -> dict[str, Any]:
        self.push_to_talk_active = False
        if not self._ptt_frames:
            return {"status": "empty", "transcript": ""}
        audio_data = np.concatenate(self._ptt_frames)
        self._ptt_frames.clear()
        text, lang, provider = await self.transcribe_with_fallback(audio_data)
        accepted, cleaned = self.should_accept_utterance(text)
        if accepted and cleaned and self._on_transcript:
            await self._on_transcript(cleaned, lang)
        return {"status": "transcribed", "transcript": cleaned if accepted else "", "language": lang, "provider": provider}

    async def start_listening(self, on_transcript: TranscriptCallback) -> dict[str, Any]:
        mic_info = self.check_microphone_available()
        if not mic_info.get("available"):
            self._last_mic_error = mic_info.get("error") or "No microphone found"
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
        self._listen_task = asyncio.create_task(self._full_duplex_mic_loop())
        self._emit_state_threadsafe({"type": "voice_state", "listening": True, "muted": False})
        return {
            "status": "listening",
            "stt_provider": "groq-whisper" if get_api_key("groq") else "faster-whisper",
            "voice": CONSISTENT_INDIAN_MALE_VOICE,
            "devices": mic_info["input_devices"],
            "livekit_connected": livekit_bridge.connected,
        }

    async def stop_listening(self) -> dict[str, Any]:
        self.listening = False
        self.mic_level = 0.0
        if self._listen_task and not self._listen_task.done():
            self._listen_task.cancel()
            try:
                await asyncio.wait_for(self._listen_task, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
        self._listen_task = None
        if livekit_bridge.connected:
            await livekit_bridge.disconnect()
        self._emit_state_threadsafe({"type": "voice_state", "listening": False, "mic_level": 0.0})
        return {"status": "stopped"}

    async def _full_duplex_mic_loop(self) -> None:
        """Continuous full-duplex microphone loop with <150ms barge-in, pre-roll buffer, and Groq->local STT."""
        import sounddevice as sd

        loop = asyncio.get_running_loop()
        chunk_samples = int(self.sample_rate * 0.06)  # 60ms frames for <150ms barge-in
        pre_roll: deque[np.ndarray] = deque(maxlen=6)  # 360ms pre-roll
        speech_buffer: list[np.ndarray] = []
        silence_frames = 0
        in_speech = False
        noise_floor = 0.001
        consecutive_loud = 0
        speech_onset_ts = 0.0
        last_level_emit = 0.0

        while self.listening:
            q: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=150)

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

                        rms = float(np.sqrt(np.mean(np.square(frame))))
                        self.mic_level = round(min(1.0, rms * 12.0), 3)
                        now = time.time()
                        if (now - last_level_emit) >= 0.075 and self._on_state:
                            last_level_emit = now
                            await self._on_state(
                                {
                                    "type": "audio_level",
                                    "mic_level": self.mic_level,
                                    "tts_level": self.tts_level,
                                    "speaking": self.speaking,
                                }
                            )

                        # Responsive barge-in & quiet-mic threshold: never drop soft laptop voice or block real speech
                        threshold = max(0.022, noise_floor * 2.6) if self.speaking else max(0.006, noise_floor * 2.5)

                        if rms > threshold:
                            if consecutive_loud == 0:
                                speech_onset_ts = time.perf_counter()
                            consecutive_loud += 1
                            if not in_speech and (not self.speaking or consecutive_loud >= 2):
                                in_speech = True
                                speech_buffer.extend(pre_roll)
                                pre_roll.clear()
                                if self.speaking:
                                    self.interrupt_speech(speech_onset_ts=speech_onset_ts)
                            silence_frames = 0
                            if in_speech:
                                speech_buffer.append(frame)
                        else:
                            consecutive_loud = 0
                            if in_speech:
                                speech_buffer.append(frame)
                                silence_frames += 1
                                max_frames = int(15.0 / 0.06)  # 15s safety cap prevents stuck capture in noisy rooms
                                if silence_frames >= 10 or len(speech_buffer) >= max_frames:  # 600ms endpointing respects natural pauses
                                    audio_data = np.concatenate(speech_buffer)
                                    speech_buffer.clear()
                                    in_speech = False
                                    silence_frames = 0
                                    if len(audio_data) >= int(self.sample_rate * 0.30):
                                        if guardian.enabled and guardian.require_voice_auth:
                                            v_res = voice_auth.verify(audio_data, sample_rate=self.sample_rate)
                                            auth = guardian.authorize_command(
                                                speaker_verified=bool(v_res.get("verified")),
                                                spoof_suspected=bool(v_res.get("spoof", {}).get("is_spoof_suspected")),
                                                source="voice",
                                            )
                                            if not auth.get("allowed"):
                                                self.record_diagnostic("GUARDIAN_REJECT", str(auth.get("reason")))
                                                continue
                                        text, lang, _ = await self.transcribe_with_fallback(audio_data)
                                        accepted, cleaned = self.should_accept_utterance(text)
                                        if accepted and cleaned and self._on_transcript:
                                            await self._on_transcript(cleaned, lang)
                            else:
                                pre_roll.append(frame)
                                if not self.speaking:
                                    noise_floor = 0.95 * noise_floor + 0.05 * min(rms, 0.02)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                self._reconnect_attempts += 1
                self._last_mic_error = str(exc)
                self.record_diagnostic("MIC_ERROR", str(exc))
                logger.warning("Microphone error (attempt %d): %s", self._reconnect_attempts, exc)
                if self._reconnect_attempts >= 5:
                    self.listening = False
                    self._emit_state_threadsafe({"type": "voice_state", "listening": False, "error": self._last_mic_error})
                    return
                await asyncio.sleep(min(2.0 * self._reconnect_attempts, 8.0))

    def get_latency_percentiles(self) -> dict[str, float]:
        if not self._response_latencies_ms:
            return {"p50_ms": 0.0, "p95_ms": 0.0, "samples": 0}
        arr = np.array(self._response_latencies_ms, dtype=np.float64)
        return {
            "p50_ms": round(float(np.percentile(arr, 50)), 2),
            "p95_ms": round(float(np.percentile(arr, 95)), 2),
            "samples": len(arr),
        }

    def get_status(self) -> dict[str, Any]:
        return {
            "listening": self.listening,
            "speaking": self.speaking,
            "muted": self.muted,
            "wake_word_enabled": self.wake_word_enabled,
            "push_to_talk_active": self.push_to_talk_active,
            "language_hint": self.language_hint or "auto",
            "voice_name": self._active_voice_name,
            "tts_provider": self._active_tts_provider,
            "gemini_cooldown_remaining_s": max(0, int(self._gemini_cooldown_until - time.time())),
            "stt_provider": self._active_stt_provider,
            "gemini_live_available": bool(get_api_key("gemini")),
            "mic_level": self.mic_level,
            "tts_level": self.tts_level,
            "livekit": livekit_bridge.get_status(),
            "last_barge_in_ms": self._last_barge_in_ms,
            "last_tts_latency_ms": self._last_tts_latency_ms,
            "last_first_audible_ms": self._last_first_audible_ms,
            "last_stt_latency_ms": self._last_stt_latency_ms,
            "latency_percentiles": self.get_latency_percentiles(),
            "last_mic_error": self._last_mic_error,
            "last_tts_error": self._last_tts_error,
        }


aivo_voice = AivoVoice()
