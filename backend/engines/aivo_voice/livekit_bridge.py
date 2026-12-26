"""LiveKit Real-Time Bidirectional Audio Bridge for AIVO AI."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Optional

import numpy as np

from backend.security.credentials import get_api_key

logger = logging.getLogger("aivo.voice.livekit")

EventCallback = Callable[[dict[str, Any]], Awaitable[None]]
RemoteAudioCallback = Callable[[np.ndarray, int], Awaitable[None]]


class LiveKitBridge:
    """Manages LiveKit room lifecycle, mic + TTS track publishing, and remote audio subscription."""

    def __init__(self) -> None:
        self.room: Any = None
        self.connected: bool = False
        self.room_name: str = "aivo-operator-room"
        self.identity: str = "aivo-desktop-agent"
        self.mic_source: Any = None
        self.tts_source: Any = None
        self.last_error: Optional[str] = None
        self.connect_latency_ms: float = 0.0
        self.remote_participants: int = 0
        self.mic_published_frames: int = 0
        self.tts_published_frames: int = 0
        self.remote_audio_frames: int = 0
        self._on_event: Optional[EventCallback] = None
        self._on_remote_audio: Optional[RemoteAudioCallback] = None
        self._sub_tasks: list[asyncio.Task[Any]] = []

    def is_configured(self) -> bool:
        return bool(
            get_api_key("livekit_url")
            and get_api_key("livekit_api_key")
            and get_api_key("livekit_api_secret")
        )

    def create_token(self, identity: Optional[str] = None, room_name: Optional[str] = None) -> str:
        from livekit import api

        api_key = get_api_key("livekit_api_key")
        api_secret = get_api_key("livekit_api_secret")
        if not api_key or not api_secret:
            raise RuntimeError("LiveKit API key/secret not configured in Windows Credential Manager")

        grant = api.VideoGrants(
            room_join=True,
            room=room_name or self.room_name,
            can_publish=True,
            can_subscribe=True,
            can_publish_data=True,
        )
        token = (
            api.AccessToken(api_key, api_secret)
            .with_identity(identity or self.identity)
            .with_name("Aivo Operator")
            .with_grants(grant)
        )
        return token.to_jwt()

    async def connect(
        self,
        room_name: Optional[str] = None,
        on_event: Optional[EventCallback] = None,
        on_remote_audio: Optional[RemoteAudioCallback] = None,
    ) -> dict[str, Any]:
        if not self.is_configured():
            self.last_error = "LiveKit credentials not configured"
            return {"status": "error", "error": self.last_error}
        if self.connected and self.room is not None:
            return {"status": "already_connected", "room": self.room_name}

        from livekit import rtc

        self._on_event = on_event
        self._on_remote_audio = on_remote_audio
        if room_name:
            self.room_name = room_name

        url = get_api_key("livekit_url") or ""
        t0 = time.perf_counter()
        try:
            jwt = self.create_token(self.identity, self.room_name)
            room = rtc.Room()

            @room.on("participant_connected")
            def _on_p_conn(p: Any) -> None:
                self.remote_participants = len(room.remote_participants)
                self._dispatch_event({"type": "livekit_event", "event": "participant_connected", "identity": p.identity})

            @room.on("participant_disconnected")
            def _on_p_disc(p: Any) -> None:
                self.remote_participants = len(room.remote_participants)
                self._dispatch_event({"type": "livekit_event", "event": "participant_disconnected", "identity": p.identity})

            @room.on("disconnected")
            def _on_disc() -> None:
                self.connected = False
                self._dispatch_event({"type": "livekit_event", "event": "disconnected"})

            @room.on("track_subscribed")
            def _on_track(track: Any, publication: Any, participant: Any) -> None:
                self._dispatch_event(
                    {
                        "type": "livekit_event",
                        "event": "track_subscribed",
                        "kind": str(getattr(track, "kind", "")),
                        "participant": participant.identity,
                    }
                )
                if getattr(track, "kind", None) == rtc.TrackKind.KIND_AUDIO:
                    try:
                        loop = asyncio.get_running_loop()
                        self._sub_tasks.append(loop.create_task(self._consume_remote_audio(track)))
                    except RuntimeError:
                        pass

            await room.connect(url, jwt)
            self.room = room
            self.connected = True
            self.last_error = None
            self.connect_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            # Publish bidirectional tracks: 16 kHz mic input + 24 kHz assistant TTS output
            self.mic_source = rtc.AudioSource(16000, 1)
            mic_track = rtc.LocalAudioTrack.create_audio_track("aivo-mic", self.mic_source)
            await room.local_participant.publish_track(mic_track)

            self.tts_source = rtc.AudioSource(24000, 1)
            tts_track = rtc.LocalAudioTrack.create_audio_track("aivo-tts", self.tts_source)
            await room.local_participant.publish_track(tts_track)

            return {
                "status": "connected",
                "room": self.room_name,
                "url": url,
                "connect_latency_ms": self.connect_latency_ms,
                "tracks_published": ["aivo-mic", "aivo-tts"],
            }
        except Exception as exc:
            self.connected = False
            self.last_error = str(exc)
            logger.error("LiveKit connect failed: %s", exc)
            return {"status": "error", "error": self.last_error}

    async def _consume_remote_audio(self, track: Any) -> None:
        from livekit import rtc

        try:
            stream = rtc.AudioStream(track, sample_rate=16000, num_channels=1)
            async for event in stream:
                self.remote_audio_frames += 1
                if self._on_remote_audio:
                    pcm_i16 = np.frombuffer(event.frame.data, dtype=np.int16)
                    pcm_f32 = (pcm_i16.astype(np.float32)) / 32768.0
                    await self._on_remote_audio(pcm_f32, 16000)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Remote audio stream ended: %s", exc)

    async def publish_pcm_int16(self, pcm_f32: np.ndarray, sample_rate: int = 16000, is_tts: bool = False) -> None:
        """Forward mic or TTS audio frame into the connected LiveKit room."""
        source = self.tts_source if is_tts else self.mic_source
        if not self.connected or source is None or len(pcm_f32) == 0:
            return
        from livekit import rtc

        clipped = np.clip(pcm_f32, -1.0, 1.0)
        pcm_i16 = (clipped * 32767.0).astype(np.int16)
        frame = rtc.AudioFrame(
            data=pcm_i16.tobytes(),
            sample_rate=sample_rate,
            num_channels=1,
            samples_per_channel=len(pcm_i16),
        )
        await source.capture_frame(frame)
        if is_tts:
            self.tts_published_frames += 1
        else:
            self.mic_published_frames += 1

    def _dispatch_event(self, payload: dict[str, Any]) -> None:
        if self._on_event:
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._on_event(payload))
            except RuntimeError:
                pass

    async def disconnect(self) -> dict[str, Any]:
        tasks = [t for t in self._sub_tasks if not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._sub_tasks.clear()
        self.connected = False
        room = self.room
        self.room = None
        self.mic_source = None
        self.tts_source = None
        if room is not None:
            try:
                await asyncio.wait_for(room.disconnect(), timeout=3.0)
            except Exception:
                pass
        return {"status": "disconnected"}

    def get_status(self) -> dict[str, Any]:
        return {
            "configured": self.is_configured(),
            "connected": self.connected,
            "room": self.room_name,
            "identity": self.identity,
            "connect_latency_ms": self.connect_latency_ms,
            "mic_published_frames": self.mic_published_frames,
            "tts_published_frames": self.tts_published_frames,
            "remote_audio_frames": self.remote_audio_frames,
            "remote_participants": self.remote_participants,
            "last_error": self.last_error,
        }


livekit_bridge = LiveKitBridge()
