"""FastAPI Gateway & Local WebSocket IPC Server for AIVO AI."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from backend.config import settings
from backend.core.aivo_core.orchestrator import aivo_core
from backend.core.aivo_core.tools import TOOL_DEFINITIONS, execute_tool
from backend.core.model_router.router import model_router
from backend.database.db import db
from backend.engines.aivo_operator.operator import aivo_operator
from backend.engines.aivo_vision.vision import aivo_vision
from backend.engines.aivo_voice.livekit_bridge import livekit_bridge
from backend.engines.aivo_voice.voice import SUPPORTED_INDIAN_VOICES, VOICE_SAMPLES_DIR, aivo_voice
from backend.engines.browser.browser_engine import browser_engine
from backend.engines.cognitive.planner import decompose_objective
from backend.engines.connect.remote import aivo_connect
from backend.engines.desktop.controller import desktop_engine
from backend.engines.developer.dev_engine import discover_dev_tools, get_git_workspace_status, run_authorized_cli
from backend.engines.fullstack.state import fullstack_store
from backend.engines.memory.memory_engine import memory_engine
from backend.engines.productivity import documents as doc_engine
from backend.engines.system_control import native as sys_native
from backend.engines.visual_qa.qa_engine import inspect_page_visual_qa
from backend.engines.workforce.g3_supervisor import g3_supervisor
from backend.engines.workforce.skill_factory import skill_proactive_engine
from backend.engines.workforce.supervisor import workforce_supervisor
from backend.security.credentials import delete_api_key, get_configured_providers, store_api_key
from backend.security.guardian import guardian
from backend.security.storage_guard import check_disk_space
from backend.security.voice_auth import voice_auth

logging.basicConfig(level=getattr(logging, settings.aivo_log_level.upper(), logging.INFO))


@asynccontextmanager
async def lifespan(_: FastAPI):
    import asyncio

    await db.connect()
    aivo_voice.set_state_callback(aivo_core.emit, asyncio.get_running_loop())
    aivo_voice.configure_tools(TOOL_DEFINITIONS, execute_tool)

    async def _auto_start_voice() -> None:
        await asyncio.sleep(0.3)
        try:
            await aivo_voice.start_listening(aivo_core.handle_voice_transcript)
        except Exception as exc:
            logging.getLogger("aivo.api").warning("Auto-listen startup skipped: %s", exc)
        aivo_voice.greet_once()

    import os

    auto_task: asyncio.Task[Any] | None = None
    if os.environ.get("AIVO_DISABLE_AUTO_VOICE", "").lower() not in ("1", "true", "yes"):
        auto_task = asyncio.create_task(_auto_start_voice())
    yield
    if auto_task is not None and not auto_task.done():
        auto_task.cancel()
        await asyncio.gather(auto_task, return_exceptions=True)
    await aivo_voice.stop_listening()
    if livekit_bridge.room is not None or livekit_bridge.connected:
        await livekit_bridge.disconnect()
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


@app.get("/api/system/storage")
async def system_storage() -> dict[str, Any]:
    return check_disk_space()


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


@app.get("/api/voice/voices")
async def voice_list_voices() -> dict[str, Any]:
    return {"active": aivo_voice._active_voice_name, "voices": SUPPORTED_INDIAN_VOICES}


@app.post("/api/voice/select/{voice_id}")
async def voice_select_voice(voice_id: str) -> dict[str, Any]:
    return aivo_voice.set_voice(voice_id)


@app.get("/api/voice/samples")
async def voice_list_samples() -> list[dict[str, Any]]:
    if not VOICE_SAMPLES_DIR.exists():
        return []
    return [
        {"filename": p.name, "size_bytes": p.stat().st_size, "url": f"/api/voice/samples/{p.name}"}
        for p in sorted(VOICE_SAMPLES_DIR.glob("*.mp3"))
    ]


@app.get("/api/voice/samples/{filename}")
async def voice_get_sample(filename: str):
    if "/" in filename or "\\" in filename or ".." in filename or not filename.endswith(".mp3"):
        raise HTTPException(status_code=400, detail="Invalid sample filename")
    path = (VOICE_SAMPLES_DIR / filename).resolve()
    if not path.exists() or path.parent != VOICE_SAMPLES_DIR.resolve():
        raise HTTPException(status_code=404, detail="Sample not found")
    return FileResponse(str(path), media_type="audio/mpeg")


@app.get("/api/voice/preferences")
async def voice_get_preferences() -> dict[str, Any]:
    return aivo_voice.get_voice_preferences()


@app.post("/api/voice/preferences")
async def voice_set_preferences(payload: dict[str, str]) -> dict[str, Any]:
    return aivo_voice.set_voice_preferences(payload)


@app.post("/api/voice/livekit/test")
async def voice_test_livekit() -> dict[str, Any]:
    conn = await livekit_bridge.connect(on_event=aivo_core.emit)
    status = livekit_bridge.get_status()
    await livekit_bridge.disconnect()
    return {"connect_result": conn, "status": status}


# --- Phase 7.8: Guardian Security, Voice Auth & Smart Sleep ---
class GuardianConfigRequest(BaseModel):
    enabled: bool | None = None
    require_voice_auth: bool | None = None
    auto_lock_on_unauth: bool | None = None
    auto_sleep_seconds: int | None = None


class MemoryRequest(BaseModel):
    content: str
    category: str = "fact"
    tags: str = ""


class PairRequest(BaseModel):
    device_name: str
    ttl_seconds: int = 300


@app.get("/api/security/guardian")
async def get_guardian_status() -> dict[str, Any]:
    return guardian.get_status()


@app.post("/api/security/guardian")
async def configure_guardian(req: GuardianConfigRequest) -> dict[str, Any]:
    return guardian.configure(
        enabled=req.enabled,
        require_voice_auth=req.require_voice_auth,
        auto_lock_on_unauth=req.auto_lock_on_unauth,
        auto_sleep_seconds=req.auto_sleep_seconds,
    )


@app.post("/api/security/guardian/lock")
async def guardian_lock(dry_run: bool = False) -> dict[str, Any]:
    return guardian.lock_workstation(dry_run=dry_run)


@app.post("/api/security/sleep/enter")
async def smart_sleep_enter(dry_run: bool = False) -> dict[str, Any]:
    return guardian.enter_smart_sleep(dry_run=dry_run)


@app.post("/api/security/sleep/wake")
async def smart_sleep_wake(dry_run: bool = False) -> dict[str, Any]:
    return guardian.wake_from_smart_sleep(dry_run=dry_run)


@app.get("/api/security/events")
async def security_events() -> list[dict[str, Any]]:
    return guardian.get_events()


@app.get("/api/security/voice-auth")
async def voice_auth_status() -> dict[str, Any]:
    return voice_auth.get_status()


@app.post("/api/security/voice-auth/reset")
async def voice_auth_reset() -> dict[str, Any]:
    return voice_auth.reset_profile()


# --- Phase 10: Productivity & Document Discovery ---
@app.get("/api/productivity/discover")
async def productivity_discover(root_dir: str, query: str = "", limit: int = 25) -> list[dict[str, Any]]:
    return doc_engine.discover_local_documents(root_dir, query=query, limit=limit)


@app.get("/api/productivity/extract")
async def productivity_extract(file_path: str) -> dict[str, Any]:
    return doc_engine.extract_document_text(file_path)


# --- Phase 11: Memory & Self-Improvement ---
@app.post("/api/memory/remember")
async def memory_remember(req: MemoryRequest) -> dict[str, Any]:
    return await memory_engine.remember(req.content, category=req.category, tags=req.tags)


@app.get("/api/memory/recall")
async def memory_recall(query: str, limit: int = 5) -> list[dict[str, Any]]:
    return await memory_engine.recall(query, limit=limit)


@app.get("/api/memory/reflections")
async def memory_reflections(limit: int = 20) -> list[dict[str, Any]]:
    return await memory_engine.list_reflections(limit=limit)


# --- Phase 12: Workforce Supervisor ---
@app.get("/api/workforce/status")
async def workforce_status() -> dict[str, Any]:
    return workforce_supervisor.get_status()


@app.get("/api/workforce/runs")
async def workforce_runs(limit: int = 20) -> list[dict[str, Any]]:
    return await g3_supervisor.list_runs(limit=limit)


@app.get("/api/workforce/runs/{run_id}")
async def workforce_run_detail(run_id: str) -> dict[str, Any]:
    run = await g3_supervisor.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Supervisor run not found")
    return run


@app.post("/api/workforce/emergency-stop")
async def workforce_emergency_stop() -> dict[str, Any]:
    return g3_supervisor.trigger_emergency_stop()


# --- Phase 14: Aivo Connect ---
@app.get("/api/connect/status")
async def connect_status() -> dict[str, Any]:
    return aivo_connect.get_status()


@app.post("/api/connect/pair")
async def connect_pair(req: PairRequest) -> dict[str, Any]:
    return aivo_connect.issue_pairing_token(req.device_name, ttl_seconds=req.ttl_seconds)


@app.post("/api/connect/revoke/{device_name}")
async def connect_revoke(device_name: str) -> dict[str, Any]:
    return aivo_connect.revoke_device(device_name)


@app.post("/api/connect/rotate")
async def connect_rotate() -> dict[str, Any]:
    return aivo_connect.rotate_secret()


# --- Autonomous Cognitive Brain, Developer, Skills & Offline Queue ---
class PlanRequest(BaseModel):
    objective: str


class CliRequest(BaseModel):
    command: list[str]
    cwd: str | None = None


class ReminderRequest(BaseModel):
    title: str
    delay_seconds: float = 0.0


@app.post("/api/cognitive/plan")
async def cognitive_plan(req: PlanRequest) -> dict[str, Any]:
    return decompose_objective(req.objective).to_dict()


@app.get("/api/developer/git")
async def developer_git() -> dict[str, Any]:
    return get_git_workspace_status()


@app.get("/api/developer/tools")
async def developer_tools() -> dict[str, Any]:
    return discover_dev_tools()


class VisualQARequest(BaseModel):
    url: str
    tag: str = "manual"


@app.post("/api/visual-qa/inspect")
async def visual_qa_inspect(req: VisualQARequest) -> dict[str, Any]:
    return await inspect_page_visual_qa(req.url, tag=req.tag)


# --- Phase G.1: Full-Stack Autonomous Tasks ---
@app.get("/api/fullstack/tasks")
async def list_fullstack_tasks(limit: int = 25) -> list[dict[str, Any]]:
    return await fullstack_store.list_tasks(limit=limit)


@app.get("/api/fullstack/tasks/{task_id}")
async def get_fullstack_task(task_id: str) -> dict[str, Any]:
    task = await fullstack_store.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Full-stack task not found")
    return task


# --- Phase G.2: Unified Desktop Control ---
@app.get("/api/desktop/observe")
async def desktop_observe(target_title: str | None = None) -> dict[str, Any]:
    return await desktop_engine.observe_desktop(target_title=target_title)


@app.get("/api/desktop/tasks")
async def desktop_tasks_list(limit: int = 25) -> list[dict[str, Any]]:
    return await desktop_engine.list_tasks(limit=limit)


@app.post("/api/desktop/emergency-stop")
async def desktop_emergency_stop() -> dict[str, Any]:
    return desktop_engine.trigger_emergency_stop()


@app.post("/api/developer/cli")
async def developer_cli(req: CliRequest) -> dict[str, Any]:
    return run_authorized_cli(req.command, cwd=req.cwd)


@app.get("/api/skills")
async def list_skills() -> list[dict[str, Any]]:
    return await skill_proactive_engine.list_skills()


@app.post("/api/proactive/reminders")
async def add_reminder(req: ReminderRequest) -> dict[str, Any]:
    return await skill_proactive_engine.add_reminder(req.title, req.delay_seconds)


@app.get("/api/offline/queue")
async def get_offline_queue() -> list[dict[str, Any]]:
    return await skill_proactive_engine.list_offline_queue()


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
