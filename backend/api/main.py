"""FastAPI Gateway & Local WebSocket IPC Server for AIVO AI."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend.config import settings
from backend.core.aivo_core.orchestrator import aivo_core
from backend.core.aivo_core.tools import TOOL_DEFINITIONS, execute_tool
from backend.core.model_router.router import model_router
from backend.database.db import db
from backend.engines.aivo_operator.operator import aivo_operator
from backend.engines.aivo_vision.vision import aivo_vision
from backend.engines.aivo_voice.livekit_bridge import livekit_bridge
from backend.engines.aivo_voice.voice import aivo_voice
from backend.engines.browser.browser_engine import browser_engine
from backend.engines.system_control import native as sys_native
from backend.security.credentials import delete_api_key, get_configured_providers, store_api_key

logging.basicConfig(level=getattr(logging, settings.aivo_log_level.upper(), logging.INFO))


@asynccontextmanager
async def lifespan(_: FastAPI):
    import asyncio

    await db.connect()
    aivo_voice.set_state_callback(aivo_core.emit, asyncio.get_running_loop())
    aivo_voice.configure_tools(TOOL_DEFINITIONS, execute_tool)
    yield
    await aivo_voice.stop_listening()
    await browser_engine.close()
    await db.close()


app = FastAPI(title="AIVO AI Core API", version="0.2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "tauri://localhost"],
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logging.getLogger("aivo.api").exception("Unhandled error on %s", request.url.path)
    return JSONResponse(status_code=500, content={"detail": str(exc)})


class TaskRequest(BaseModel):
    instruction: str
    mode: str = "autonomous"
    priority: int = 5
    auto_approve_confirm: bool = False
    depends_on: str | None = None


class ModifyTaskRequest(BaseModel):
    instruction: str


class OverrideRequest(BaseModel):
    enabled: bool


class ConfirmRequest(BaseModel):
    approved: bool


class ProviderKeyRequest(BaseModel):
    provider: str
    api_key: str


class SpeakRequest(BaseModel):
    text: str


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "AIVO AI",
        "tagline": "Think. Speak. Done.",
        "active_window": sys_native.get_active_window_title(),
    }


@app.get("/api/system/metrics")
async def system_metrics() -> dict[str, Any]:
    return sys_native.get_system_metrics()


@app.get("/api/providers")
async def list_providers() -> dict[str, Any]:
    return {
        "providers": await model_router.get_status_snapshot(),
        "configured": get_configured_providers(),
    }


@app.post("/api/providers/key")
async def save_provider_key(req: ProviderKeyRequest) -> dict[str, Any]:
    try:
        ok = store_api_key(req.provider, req.api_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to store API key in Windows Credential Manager")
    model_router.refresh_configuration()
    return {"status": "saved", "provider": req.provider}


@app.delete("/api/providers/key/{provider}")
async def remove_provider_key(provider: str) -> dict[str, Any]:
    delete_api_key(provider)
    model_router.refresh_configuration()
    return {"status": "deleted", "provider": provider}


@app.post("/api/providers/{provider}/test")
async def test_provider(provider: str) -> dict[str, Any]:
    return await model_router.test_provider(provider)


@app.post("/api/chat")
async def chat_or_task(req: TaskRequest) -> dict[str, Any]:
    if not req.instruction.strip():
        raise HTTPException(status_code=400, detail="Instruction cannot be empty")
    return await aivo_core.handle_user_input(req.instruction, mode=req.mode, speak_reply=True)


@app.get("/api/conversations")
async def list_conversations() -> list[dict[str, Any]]:
    return await db.fetch_all("SELECT * FROM conversations ORDER BY id DESC LIMIT 40")


@app.get("/api/tasks")
async def list_tasks() -> list[dict[str, Any]]:
    return await db.fetch_all("SELECT * FROM tasks ORDER BY created_at DESC LIMIT 50")


@app.get("/api/tasks/{task_id}/events")
async def get_task_events(task_id: str) -> list[dict[str, Any]]:
    return await db.fetch_all(
        "SELECT * FROM task_events WHERE task_id = ? ORDER BY id ASC",
        (task_id,),
    )


@app.post("/api/tasks")
async def create_task(req: TaskRequest) -> dict[str, Any]:
    if not req.instruction.strip():
        raise HTTPException(status_code=400, detail="Instruction cannot be empty")
    return await aivo_core.submit_task(
        req.instruction,
        mode=req.mode,
        priority=req.priority,
        auto_approve_confirm=req.auto_approve_confirm,
        depends_on=req.depends_on,
    )


@app.post("/api/tasks/{task_id}/pause")
async def pause_task(task_id: str) -> dict[str, Any]:
    ok = await aivo_core.pause_task(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Task not active")
    return {"status": "paused", "task_id": task_id}


@app.post("/api/tasks/{task_id}/resume")
async def resume_task(task_id: str) -> dict[str, Any]:
    ok = await aivo_core.resume_task(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Task not active")
    return {"status": "running", "task_id": task_id}


@app.post("/api/tasks/{task_id}/modify")
async def modify_task(task_id: str, req: ModifyTaskRequest) -> dict[str, Any]:
    ok = await aivo_core.modify_task(task_id, req.instruction)
    if not ok:
        raise HTTPException(status_code=404, detail="Task not active")
    return {"status": "modified", "task_id": task_id}


@app.post("/api/override")
async def set_override(req: OverrideRequest) -> dict[str, Any]:
    return aivo_core.set_manual_override(req.enabled)


@app.post("/api/system/cleanup")
async def system_cleanup() -> dict[str, Any]:
    return sys_native.cleanup_disposable_caches()


@app.get("/api/browser/tabs")
async def list_browser_tabs() -> list[dict[str, Any]]:
    return await browser_engine.list_tabs()


@app.post("/api/tasks/{task_id}/confirm")
async def confirm_task(task_id: str, req: ConfirmRequest) -> dict[str, Any]:
    ok = await aivo_core.confirm_task(task_id, req.approved)
    if not ok:
        raise HTTPException(status_code=404, detail="No pending confirmation for task")
    return {"status": "confirmed" if req.approved else "denied", "task_id": task_id}


@app.post("/api/tasks/{task_id}/cancel")
async def cancel_task(task_id: str) -> dict[str, Any]:
    await aivo_core.cancel_task(task_id)
    return {"status": "cancelled", "task_id": task_id}


@app.post("/api/emergency-stop")
async def emergency_stop() -> dict[str, Any]:
    cancelled = await aivo_core.emergency_stop()
    return {"status": "stopped", "cancelled_tasks": cancelled}


@app.get("/api/operator/windows")
async def list_windows() -> list[dict[str, Any]]:
    return await aivo_operator.discover_windows()


@app.get("/api/vision/observe")
async def observe_screen(active_window_only: bool = True) -> dict[str, Any]:
    return await aivo_vision.observe_and_ocr(active_window_only=active_window_only)


@app.get("/api/voice/status")
async def voice_status() -> dict[str, Any]:
    return aivo_voice.get_status()


@app.get("/api/voice/diagnostics")
async def voice_diagnostics() -> dict[str, Any]:
    return aivo_voice.get_diagnostics()


@app.post("/api/voice/listen/start")
async def voice_listen_start() -> dict[str, Any]:
    aivo_core.voice_feedback_enabled = True
    return await aivo_voice.start_listening(aivo_core.handle_voice_transcript)


@app.post("/api/voice/listen/stop")
async def voice_listen_stop() -> dict[str, Any]:
    aivo_core.voice_feedback_enabled = False
    return await aivo_voice.stop_listening()


@app.post("/api/voice/speak")
async def voice_speak(req: SpeakRequest) -> dict[str, Any]:
    aivo_voice.speak(req.text, async_mode=True)
    return {"status": "speaking", "chars": len(req.text)}


@app.post("/api/voice/interrupt")
async def voice_interrupt() -> dict[str, Any]:
    latency_ms = aivo_voice.interrupt_speech()
    return {"status": "interrupted", "latency_ms": latency_ms}


@app.post("/api/voice/ptt/start")
async def voice_ptt_start() -> dict[str, Any]:
    return aivo_voice.start_push_to_talk()


@app.post("/api/voice/ptt/stop")
async def voice_ptt_stop() -> dict[str, Any]:
    return await aivo_voice.stop_push_to_talk()


@app.post("/api/voice/wake-word/{enabled}")
async def voice_wake_word(enabled: bool) -> dict[str, Any]:
    aivo_voice.wake_word_enabled = enabled
    return {"wake_word_enabled": aivo_voice.wake_word_enabled}


@app.post("/api/voice/test-voice")
async def voice_test_tts() -> dict[str, Any]:
    return aivo_voice.test_voice()


@app.post("/api/voice/test-speaker")
async def voice_test_speaker() -> dict[str, Any]:
    return aivo_voice.test_speaker()


@app.post("/api/voice/test-mic")
async def voice_test_mic() -> dict[str, Any]:
    return aivo_voice.test_microphone()


@app.post("/api/voice/language/{lang}")
async def voice_set_language(lang: str) -> dict[str, Any]:
    aivo_voice.language_hint = None if lang == "auto" else lang
    return {"language_hint": aivo_voice.language_hint or "auto"}


@app.post("/api/voice/livekit/test")
async def voice_test_livekit() -> dict[str, Any]:
    conn = await livekit_bridge.connect(on_event=aivo_core.emit)
    status = livekit_bridge.get_status()
    await livekit_bridge.disconnect()
    return {"connect_result": conn, "status": status}


@app.websocket("/ws/events")
async def websocket_events(websocket: WebSocket) -> None:
    await websocket.accept()

    async def forward(event: dict[str, Any]) -> None:
        await websocket.send_json(event)

    aivo_core.subscribe(forward)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        aivo_core.unsubscribe(forward)
