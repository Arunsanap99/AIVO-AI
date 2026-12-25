"""LiveKit Real-Time Audio Room Bridge for AIVO AI."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Optional

import numpy as np

from backend.security.credentials import get_api_key

logger = logging.getLogger("aivo.voice.livekit")

EventCallback = Callable[[dict[str, Any]], Awaitable[None]]


class LiveKitBridge:
    """Manages LiveKit Cloud/Server room lifecycle, token minting, audio publishing, and track subscription."""

    def __init__(self) -> None:
        self.room: Any = None
        self.connected: bool = False
        self.room_name: str = "aivo-operator-room"
        self.identity: str = "aivo-desktop-agent"
        self.audio_source: Any = None
        self.audio_track: Any = None
        self.last_error: Optional[str] = None
        self.connect_latency_ms: float = 0.0
        self.remote_participants: int = 0
        self.published_frames: int = 0
        self._on_event: Optional[EventCallback] = None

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

    async def connect(self, room_name: Optional[str] = None, on_event: Optional[EventCallback] = None) -> dict[str, Any]:
        if not self.is_configured():
            self.last_error = "LiveKit credentials not configured"
            return {"status": "error", "error": self.last_error}
        if self.connected and self.room is not None:
            return {"status": "already_connected", "room": self.room_name}

        from livekit import rtc

        self._on_event = on_event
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

            await room.connect(url, jwt)
            self.room = room
            self.connected = True
            self.last_error = None
            self.connect_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            # Publish 16 kHz mono microphone/assistant audio track
            self.audio_source = rtc.AudioSource(16000, 1)
            self.audio_track = rtc.LocalAudioTrack.create_audio_track("aivo-mic", self.audio_source)
            await room.local_participant.publish_track(self.audio_track)

            return {
                "status": "connected",
                "room": self.room_name,
                "url": url,
                "connect_latency_ms": self.connect_latency_ms,
                "track_published": True,
            }
        except Exception as exc:
            self.connected = False
            self.last_error = str(exc)
            logger.error("LiveKit connect failed: %s", exc)
            return {"status": "error", "error": self.last_error}

    async def publish_pcm_int16(self, pcm_f32: np.ndarray, sample_rate: int = 16000) -> None:
        """Forward microphone or assistant audio frame to the connected LiveKit room."""
        if not self.connected or self.audio_source is None or len(pcm_f32) == 0:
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
        await self.audio_source.capture_frame(frame)
        self.published_frames += 1

    def _dispatch_event(self, payload: dict[str, Any]) -> None:
        if self._on_event:
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._on_event(payload))
            except RuntimeError:
                pass

    async def disconnect(self) -> dict[str, Any]:
        if self.room is not None:
            try:
                await self.room.disconnect()
            except Exception:
                pass
        self.room = None
        self.audio_source = None
        self.audio_track = None
        self.connected = False
        return {"status": "disconnected"}

    def get_status(self) -> dict[str, Any]:
        return {
            "configured": self.is_configured(),
            "connected": self.connected,
            "room": self.room_name,
            "identity": self.identity,
            "connect_latency_ms": self.connect_latency_ms,
            "published_frames": self.published_frames,
            "remote_participants": self.remote_participants,
            "last_error": self.last_error,
        }


livekit_bridge = LiveKitBridge()
