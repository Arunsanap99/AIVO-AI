"""Aivo Voice: Gemini Live (gemini-live-1) Real-Time Bidirectional Indian Male Voice & Tool Pipeline."""

from __future__ import annotations

import asyncio
from collections import deque
import logging
import queue
import threading
import time
from typing import Any, Awaitable, Callable, Optional

import numpy as np

from backend.engines.aivo_voice.livekit_bridge import livekit_bridge
from backend.security.credentials import get_api_key

logger = logging.getLogger("aivo.voice")

GEMINI_LIVE_MODEL = "gemini-live-1"
GEMINI_INDIAN_MALE_VOICE = "en-in-assistant-4"

TranscriptCallback = Callable[[str, str], Awaitable[None]]
StateCallback = Callable[[dict[str, Any]], Awaitable[None]]
ToolExecutorCallback = Callable[[str, dict[str, Any]], Awaitable[Any]]


class AivoVoice:
    """Real-time full-duplex Gemini Live voice engine with one consistent Indian male voice."""

    def __init__(self) -> None:
        self.listening: bool = False
        self.speaking: bool = False
        self.muted: bool = False
        self.wake_word_enabled: bool = False
        self.push_to_talk_active: bool = False
        self.sample_rate: int = 16000
        self.output_sample_rate: int = 24000
        self.language_hint: Optional[str] = None
        self.mic_level: float = 0.0
        self.tts_level: float = 0.0

        self._listen_task: Optional[asyncio.Task[Any]] = None
        self._on_transcript: Optional[TranscriptCallback] = None
        self._on_state: Optional[StateCallback] = None
        self._tool_executor: Optional[ToolExecutorCallback] = None
        self._tool_declarations: list[dict[str, Any]] = []
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._genai_client: Any = None
        self._live_session: Any = None

        self._audio_out_q: queue.Queue[Optional[np.ndarray]] = queue.Queue()
        self._player_thread: Optional[threading.Thread] = None
        self._barge_in_event = threading.Event()
        self._last_barge_in_ms: float = 0.0
        self._last_tts_latency_ms: float = 0.0
        self._last_stt_latency_ms: float = 0.0
        self._last_tts_error: Optional[str] = None
        self._last_mic_error: Optional[str] = None
        self._last_spoken_end_ts: float = 0.0
        self._active_voice_name: str = GEMINI_INDIAN_MALE_VOICE
        self._diagnostics_log: deque[dict[str, Any]] = deque(maxlen=40)

    def configure_tools(self, declarations: list[dict[str, Any]], executor: ToolExecutorCallback) -> None:
        self._tool_declarations = declarations
        self._tool_executor = executor

    def _get_genai_client(self) -> Any:
        from google import genai

        api_key = get_api_key("gemini")
        if not api_key:
            return None
        if self._genai_client is None:
            self._genai_client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
        return self._genai_client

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

    def _emit_state_threadsafe(self, payload: dict[str, Any]) -> None:
        if self._on_state and self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._on_state(payload), self._loop)

    def _ensure_player_thread(self) -> None:
        if self._player_thread is not None and self._player_thread.is_alive():
            return
        self._player_thread = threading.Thread(target=self._audio_player_loop, daemon=True, name="aivo-gemini-audio-out")
        self._player_thread.start()

    def _audio_player_loop(self) -> None:
        import sounddevice as sd

        stream = None
        try:
            stream = sd.OutputStream(samplerate=self.output_sample_rate, channels=1, dtype="float32")
            stream.start()
            while True:
                chunk = self._audio_out_q.get()
                if chunk is None:
                    break
                if self._barge_in_event.is_set() or len(chunk) == 0:
                    continue
                self.speaking = True
                rms = float(np.sqrt(np.mean(np.square(chunk))))
                self.tts_level = round(min(1.0, rms * 5.0), 3)
                self._emit_state_threadsafe(
                    {"type": "audio_level", "mic_level": self.mic_level, "tts_level": self.tts_level, "speaking": True}
                )
                if livekit_bridge.connected and self._loop and not self._loop.is_closed():
                    asyncio.run_coroutine_threadsafe(
                        livekit_bridge.publish_pcm_int16(chunk, self.output_sample_rate, is_tts=True),
                        self._loop,
                    )
                stream.write(chunk.reshape(-1, 1))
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
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass

    def _enqueue_pcm_bytes(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes or self._barge_in_event.is_set():
            return
        self._ensure_player_thread()
        pcm_f32 = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        block = int(self.output_sample_rate * 0.04)  # 40ms chunks for responsive barge-in & orb
        for i in range(0, len(pcm_f32), block):
            self._audio_out_q.put(pcm_f32[i : i + block])

    def _build_live_config(self, with_tools: bool = True) -> Any:
        from google.genai import types

        tools_list = None
        if with_tools and self._tool_declarations:
            decls = [
                types.FunctionDeclaration(
                    name=t["name"],
                    description=t["description"],
                    parameters_json_schema=t["parameters"],
                )
                for t in self._tool_declarations
            ]
            tools_list = [types.Tool(function_declarations=decls)]

        return types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=GEMINI_INDIAN_MALE_VOICE)
                )
            ),
            tools=tools_list,
            system_instruction=(
                "You are Aivo, a fast, helpful Indian male virtual operator on Windows. "
                "You speak naturally with a warm Indian accent and understand English, Hindi, Hinglish, and Marathi. "
                "When the user asks you to perform a computer action (open apps, type text, search files, browse web, check system), "
                "ALWAYS call the appropriate tool and then give a brief spoken confirmation of the real result. "
                "For general questions or greetings, answer concisely in 1-2 sentences."
            ),
        )

    def speak(self, text: str, async_mode: bool = True, language: Optional[str] = None) -> None:
        """Speak text using Gemini Live's Indian male voice (en-in-assistant-4)."""
        cleaned = text.strip()
        if not cleaned:
            return
        self._last_tts_error = None
        self._barge_in_event.clear()

        async def _speak_via_gemini_live() -> None:
            client = self._get_genai_client()
            if client is None:
                self._last_tts_error = "Gemini API key not configured"
                return
            t0 = time.perf_counter()
            first_audio = False
            try:
                # Reuse active live session if connected (eliminates ~1.5s WS handshake)
                if self._live_session is not None:
                    await self._live_session.send_realtime_input(
                        text=f"Speak this exact message naturally: {cleaned}"
                    )
                    self.record_diagnostic("TTS_REUSE", f"Sent on active Gemini Live session", round((time.perf_counter() - t0) * 1000.0, 2))
                    return

                config = self._build_live_config(with_tools=False)
                async with client.aio.live.connect(model=GEMINI_LIVE_MODEL, config=config) as session:
                    await session.send_realtime_input(text=f"Speak this exact message naturally: {cleaned}")
                    async for resp in session.receive():
                        if self._barge_in_event.is_set():
                            break
                        sc = resp.server_content
                        if not sc:
                            continue
                        if sc.model_turn:
                            for p in sc.model_turn.parts:
                                if p.inline_data and p.inline_data.data:
                                    if not first_audio:
                                        self._last_tts_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                                        self.record_diagnostic(
                                            "TTS", f"Gemini Live ({GEMINI_INDIAN_MALE_VOICE}): {cleaned}", self._last_tts_latency_ms
                                        )
                                        first_audio = True
                                    self._enqueue_pcm_bytes(p.inline_data.data)
                        if sc.turn_complete:
                            break
            except Exception as exc:
                self._last_tts_error = str(exc)
                self.record_diagnostic("TTS_ERROR", str(exc))
                logger.error("Gemini Live TTS error: %s", exc)

        if async_mode:
            if self._loop and not self._loop.is_closed():
                asyncio.run_coroutine_threadsafe(_speak_via_gemini_live(), self._loop)
            else:
                threading.Thread(target=lambda: asyncio.run(_speak_via_gemini_live()), daemon=True).start()
        else:
            try:
                asyncio.get_running_loop()
                t = threading.Thread(target=lambda: asyncio.run(_speak_via_gemini_live()), daemon=True)
                t.start()
                t.join(timeout=30.0)
            except RuntimeError:
                asyncio.run(_speak_via_gemini_live())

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
            self.speak(phrase, async_mode=True)
            return {
                "status": "ok",
                "phrase": phrase,
                "voice": f"Gemini Live ({GEMINI_INDIAN_MALE_VOICE})",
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

    def interrupt_speech(self) -> float:
        t0 = time.perf_counter()
        self._barge_in_event.set()
        while not self._audio_out_q.empty():
            try:
                self._audio_out_q.get_nowait()
            except queue.Empty:
                break
        self.speaking = False
        self.tts_level = 0.0
        self._last_spoken_end_ts = time.time()
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        self._last_barge_in_ms = latency
        self.record_diagnostic("BARGE_IN", "Speech interrupted", latency)
        self._emit_state_threadsafe({"type": "voice_state", "speaking": False, "tts_level": 0.0, "interrupted": True})
        return latency

    def start_push_to_talk(self) -> dict[str, Any]:
        self.push_to_talk_active = True
        self.muted = False
        if self.speaking:
            self.interrupt_speech()
        return {"status": "ptt_recording"}

    async def stop_push_to_talk(self) -> dict[str, Any]:
        self.push_to_talk_active = False
        self.muted = True
        return {"status": "ptt_stopped"}

    async def start_listening(self, on_transcript: TranscriptCallback) -> dict[str, Any]:
        if not get_api_key("gemini"):
            return {"status": "error", "error": "Gemini API key required for Gemini Live voice"}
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
        if livekit_bridge.is_configured() and not livekit_bridge.connected:
            lk_res = await livekit_bridge.connect(on_event=self._on_state)
            self.record_diagnostic("LIVEKIT", f"Room {lk_res.get('status')}", lk_res.get("connect_latency_ms"))
        self._listen_task = asyncio.create_task(self._gemini_live_loop())
        self._emit_state_threadsafe({"type": "voice_state", "listening": True, "muted": False})
        return {
            "status": "listening",
            "mode": "gemini_live",
            "voice": GEMINI_INDIAN_MALE_VOICE,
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

    async def _gemini_live_loop(self) -> None:
        """Full-duplex Gemini Live WebSocket loop: Mic PCM -> Gemini Live -> Tools + 24kHz Indian Male Audio."""
        import sounddevice as sd
        from google import genai
        from google.genai import types

        loop = asyncio.get_running_loop()
        chunk_samples = int(self.sample_rate * 0.08)  # 80ms PCM frames
        api_key = get_api_key("gemini") or ""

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
                try:
                    loop.call_soon_threadsafe(_enqueue, indata[:, 0].copy())
                except RuntimeError:
                    pass

            try:
                client = self._get_genai_client()
                if client is None:
                    raise RuntimeError("Gemini API key not configured")
                config = self._build_live_config(with_tools=True)
                async with client.aio.live.connect(model=GEMINI_LIVE_MODEL, config=config) as session:
                    self._live_session = session
                    self.record_diagnostic("GEMINI_LIVE", f"Connected ({GEMINI_INDIAN_MALE_VOICE})")

                    async def send_mic_task() -> None:
                        last_emit = 0.0
                        with sd.InputStream(
                            samplerate=self.sample_rate,
                            channels=1,
                            dtype="float32",
                            blocksize=chunk_samples,
                            callback=audio_cb,
                        ):
                            while self.listening:
                                try:
                                    frame = await asyncio.wait_for(q.get(), timeout=1.0)
                                except asyncio.TimeoutError:
                                    continue

                                rms = float(np.sqrt(np.mean(np.square(frame))))
                                self.mic_level = round(min(1.0, rms * 12.0), 3)
                                now = time.time()
                                if (now - last_emit) > 0.06 and self._on_state:
                                    last_emit = now
                                    await self._on_state(
                                        {
                                            "type": "audio_level",
                                            "mic_level": self.mic_level,
                                            "tts_level": self.tts_level,
                                            "speaking": self.speaking,
                                        }
                                    )

                                if livekit_bridge.connected:
                                    await livekit_bridge.publish_pcm_int16(frame, self.sample_rate, is_tts=False)

                                # Echo guard while AIVO is speaking: only forward strong human barge-in
                                if self.speaking and rms < max(0.045, self.tts_level * 0.25):
                                    continue

                                pcm_i16 = (np.clip(frame, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
                                await session.send_realtime_input(
                                    audio=types.Blob(data=pcm_i16, mime_type="audio/pcm;rate=16000")
                                )

                    async def receive_live_task() -> None:
                        while self.listening:
                            async for resp in session.receive():
                                if not self.listening:
                                    break
                                if resp.tool_call and resp.tool_call.function_calls:
                                    responses = []
                                    for fc in resp.tool_call.function_calls:
                                        t_tool = time.perf_counter()
                                        self._emit_state_threadsafe({"type": "orb_state", "state": "executing", "status_text": "Working on it..."})
                                        if self._tool_executor:
                                            result = await self._tool_executor(fc.name, dict(fc.args or {}))
                                        else:
                                            result = {"status": "error", "error": "No tool executor wired"}
                                        tool_ms = round((time.perf_counter() - t_tool) * 1000.0, 2)
                                        self.record_diagnostic("TOOL", f"Executed {fc.name}", tool_ms)
                                        responses.append(
                                            types.FunctionResponse(
                                                id=fc.id,
                                                name=fc.name,
                                                response={"result": result},
                                            )
                                        )
                                    await session.send_tool_response(function_responses=responses)
                                    continue

                                sc = resp.server_content
                                if not sc:
                                    continue
                                if sc.interrupted:
                                    self.interrupt_speech()
                                if sc.input_transcription and sc.input_transcription.text:
                                    self.record_diagnostic("STT", sc.input_transcription.text)
                                if sc.output_transcription and sc.output_transcription.text:
                                    self.record_diagnostic("AI", sc.output_transcription.text)
                                if sc.model_turn:
                                    self._barge_in_event.clear()
                                    for p in sc.model_turn.parts:
                                        if p.inline_data and p.inline_data.data:
                                            self._enqueue_pcm_bytes(p.inline_data.data)
                                if sc.turn_complete:
                                    self._emit_state_threadsafe({"type": "orb_state", "state": "listening", "status_text": "Listening..."})

                    await asyncio.gather(send_mic_task(), receive_live_task())
            except asyncio.CancelledError:
                return
            except Exception as exc:
                self._last_mic_error = str(exc)
                self.record_diagnostic("GEMINI_LIVE_ERR", str(exc))
                logger.warning("Gemini Live session error, reconnecting: %s", exc)
                await asyncio.sleep(2.0)
            finally:
                self._live_session = None

    def get_status(self) -> dict[str, Any]:
        return {
            "listening": self.listening,
            "speaking": self.speaking,
            "muted": self.muted,
            "wake_word_enabled": self.wake_word_enabled,
            "push_to_talk_active": self.push_to_talk_active,
            "language_hint": self.language_hint or "auto",
            "voice_name": f"Gemini Live ({GEMINI_INDIAN_MALE_VOICE})",
            "mic_level": self.mic_level,
            "tts_level": self.tts_level,
            "gemini_live_available": bool(get_api_key("gemini")),
            "gemini_live_connected": self._live_session is not None,
            "livekit": livekit_bridge.get_status(),
            "last_barge_in_ms": self._last_barge_in_ms,
            "last_tts_latency_ms": self._last_tts_latency_ms,
            "last_stt_latency_ms": self._last_stt_latency_ms,
            "last_mic_error": self._last_mic_error,
            "last_tts_error": self._last_tts_error,
        }


aivo_voice = AivoVoice()
