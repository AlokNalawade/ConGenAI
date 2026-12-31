import asyncio
import os
import secrets
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from typing import Any, Dict, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import settings
from app.core.security import require_admin_api_key
from app.db.database import get_db
from app.api.v1 import ideas, content, research, scripts, scenes, assets, video, pipeline, experiments, channels, pipeline_batch, series, overlay, longform


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start background tasks on startup, cancel them on shutdown."""
    tasks = []
    if not os.getenv("TESTING"):
        from app.core.logging import redis_subscriber_task
        tasks.append(asyncio.create_task(redis_subscriber_task()))

    yield

    for t in tasks:
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title=settings.PROJECT_NAME,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    lifespan=lifespan,
)

if settings.BACKEND_CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[str(origin) for origin in settings.BACKEND_CORS_ORIGINS],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


@app.middleware("http")
async def add_no_cache_header(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


@app.get("/health")
def health_check():
    return {"status": "ok", "project": settings.PROJECT_NAME}


@app.get(f"{settings.API_V1_STR}/system/hardware")
async def hardware_status():
    """Live local GPU telemetry, ComfyUI queue, and Kokoro TTS readiness."""
    import asyncio
    import httpx
    from app.services.comfyui_service import get_gpu_telemetry
    from app.services.tts_service import TTSService

    gpu = await asyncio.to_thread(get_gpu_telemetry)
    comfy_info = {"online": False, "queue_running": 0, "queue_pending": 0}
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            r = await client.get(f"{settings.COMFYUI_HOST.rstrip('/')}/queue")
            if r.status_code == 200:
                q = r.json() or {}
                comfy_info = {
                    "online": True,
                    "queue_running": len(q.get("queue_running") or []),
                    "queue_pending": len(q.get("queue_pending") or []),
                }
    except Exception:
        pass

    k_model, k_voices = TTSService._resolve_kokoro_paths()
    kokoro_ready = os.path.isfile(k_model) and os.path.isfile(k_voices)
    return {
        "gpu": gpu,
        "comfyui": comfy_info,
        "kokoro_tts": {"ready": kokoro_ready},
    }


class StudioRuleInstructionRequest(BaseModel):
    instruction: str


@app.get(f"{settings.API_V1_STR}/system/rules")
async def get_live_studio_rules():
    from app.services.studio_rules_service import DEFAULT_STUDIO_RULES, get_studio_rules
    return {"rules": get_studio_rules(), "defaults": DEFAULT_STUDIO_RULES}


@app.put(f"{settings.API_V1_STR}/system/rules", dependencies=[Depends(require_admin_api_key)])
async def update_live_studio_rules(updates: Dict[str, Any]):
    from app.services.studio_rules_service import save_studio_rules
    return {"rules": save_studio_rules(updates)}


@app.post(f"{settings.API_V1_STR}/system/rules/ask-qwen", dependencies=[Depends(require_admin_api_key)])
async def ask_qwen_studio_rules(req: StudioRuleInstructionRequest):
    from app.services.studio_rules_service import apply_qwen_instruction
    try:
        return await apply_qwen_instruction(req.instruction)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post(f"{settings.API_V1_STR}/system/rules/reset", dependencies=[Depends(require_admin_api_key)])
async def reset_live_studio_rules():
    from app.services.studio_rules_service import reset_studio_rules
    return {"rules": reset_studio_rules(), "summary": "Studio rules reset to defaults."}


class QwenMonitorAskRequest(BaseModel):
    question: str
    auto_apply: bool = True


@app.get(f"{settings.API_V1_STR}/system/qwen-monitor")
async def get_qwen_runtime_monitor(db: AsyncSession = Depends(get_db)):
    from app.services.qwen_monitor_service import collect_runtime_snapshot
    return await collect_runtime_snapshot(db)


@app.get(f"{settings.API_V1_STR}/system/qwen-monitor/history")
async def get_qwen_runtime_history():
    from app.services.qwen_monitor_service import load_chat_history
    return {"history": load_chat_history()}


@app.delete(f"{settings.API_V1_STR}/system/qwen-monitor/history", dependencies=[Depends(require_admin_api_key)])
async def clear_qwen_runtime_history():
    from app.services.qwen_monitor_service import clear_chat_history
    clear_chat_history()
    return {"history": []}


class QwenMonitorUploadRequest(BaseModel):
    image_base64: Optional[str] = None
    file_base64: Optional[str] = None
    filename: str = "sheet.png"
    role: str = "hero"
    description: str = ""
    channel_handle_or_name: str = ""


class QwenMonitorTTSRequest(BaseModel):
    text: str
    voice: Optional[str] = "af_heart"


@app.post(f"{settings.API_V1_STR}/system/qwen-monitor/tts", dependencies=[Depends(require_admin_api_key)])
async def speak_qwen_reply(req: QwenMonitorTTSRequest):
    from app.services.tts_service import TTSService
    clean = (req.text or "").strip()[:1000]
    if not clean:
        raise HTTPException(status_code=400, detail="Text is required.")
    tts = TTSService()
    out_path = await tts.generate_voice(clean, voice=req.voice or "af_heart")
    return {"url": f"/assets/audio/{os.path.basename(out_path)}"}


@app.post(f"{settings.API_V1_STR}/system/qwen-monitor/upload", dependencies=[Depends(require_admin_api_key)])
async def upload_qwen_reference_image(
    req: QwenMonitorUploadRequest,
    db: AsyncSession = Depends(get_db),
):
    import base64
    import io
    import uuid
    from datetime import datetime, timezone
    from PIL import Image
    from sqlalchemy.future import select
    from sqlalchemy.orm.attributes import flag_modified
    from app.db.models import Channel as DBChannel
    from app.services.qwen_monitor_service import (
        _match_channel,
        load_chat_history,
        save_chat_history,
    )

    norm_role = (req.role or "hero").strip().lower()
    if norm_role not in {"hero", "villain", "environment", "reference", "music", "sfx"}:
        norm_role = "hero"

    b64_payload = (req.file_base64 or req.image_base64 or "").strip()
    if "," in b64_payload and b64_payload.startswith("data:"):
        b64_payload = b64_payload.split(",", 1)[1]
    try:
        raw_bytes = base64.b64decode(b64_payload, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 payload: {exc}") from exc

    if not raw_bytes or len(raw_bytes) > 25 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File must be non-empty and under 25 MB.")

    history = load_chat_history()
    now_iso = datetime.now(timezone.utc).isoformat()

    if norm_role in {"music", "sfx"}:
        ext = os.path.splitext(req.filename or "")[1].lower()
        if ext not in {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}:
            raise HTTPException(status_code=400, detail="Audio must be .mp3, .wav, .m4a, .aac, .ogg, or .flac.")
        sub_dir = "music" if norm_role == "music" else "sfx"
        target_dir = os.path.join(settings.ASSETS_DIR, sub_dir)
        os.makedirs(target_dir, exist_ok=True)
        safe_base = "".join(c for c in os.path.splitext(req.filename)[0] if c.isalnum() or c in ("-", "_"))[:40] or norm_role
        filename = f"{safe_base}_{uuid.uuid4().hex[:8]}{ext}"
        out_path = os.path.join(target_dir, filename)
        with open(out_path, "wb") as fh:
            fh.write(raw_bytes)
        rel_url = f"/assets/{sub_dir}/{filename}"
        history.append({
            "role": "user",
            "content": f"Uploaded {norm_role} audio ({filename}, music_track={filename})",
            "preview_audio": [{"role": norm_role, "url": rel_url, "filename": filename}],
            "timestamp": now_iso,
        })
        saved = save_chat_history(history)
        return {"role": norm_role, "url": rel_url, "filename": filename, "attached_to": None, "history": saved}

    if len(raw_bytes) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Image must be under 10 MB.")
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.verify()
            fmt = (img.format or "PNG").lower()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid image file: {exc}") from exc

    sheet_role = "hero" if norm_role == "reference" else norm_role
    ext = "jpg" if fmt == "jpeg" else fmt
    sheet_dir = os.path.join(settings.ASSETS_DIR, "reference_sheets")
    os.makedirs(sheet_dir, exist_ok=True)
    filename = f"{norm_role}_{uuid.uuid4().hex[:12]}.{ext}"
    out_path = os.path.join(sheet_dir, filename)
    with open(out_path, "wb") as fh:
        fh.write(raw_bytes)
    rel_url = f"/assets/reference_sheets/{filename}"

    attached_to = None
    if req.channel_handle_or_name.strip():
        channels = (await db.execute(select(DBChannel))).scalars().all()
        ch = _match_channel(channels, req.channel_handle_or_name)
        if ch:
            meta = dict(ch.metadata_json) if isinstance(ch.metadata_json, dict) else {}
            sheets = dict(meta.get("reference_sheets") or {})
            sheets[sheet_role] = {
                "image_path": out_path,
                "url": rel_url,
                "description": req.description.strip(),
            }
            meta["reference_sheets"] = sheets
            ch.metadata_json = meta
            flag_modified(ch, "metadata_json")
            await db.commit()
            attached_to = ch.brand_handle or ch.name

    note = f"Uploaded {norm_role} image ({filename}, image_path={out_path})"
    if attached_to:
        note += f" and attached to {attached_to} [{sheet_role}]"
    history.append({
        "role": "user",
        "content": note,
        "preview_images": [{"role": norm_role, "url": rel_url}],
        "timestamp": now_iso,
    })
    saved = save_chat_history(history)
    return {
        "role": norm_role,
        "url": rel_url,
        "image_path": out_path,
        "attached_to": attached_to,
        "history": saved,
    }


class QwenMonitorUploadRequest(BaseModel):
    image_base64: Optional[str] = None
    file_base64: Optional[str] = None
    filename: str = "sheet.png"
    role: str = "hero"
    description: str = ""
    channel_handle_or_name: str = ""


class QwenMonitorTTSRequest(BaseModel):
    text: str
    voice: Optional[str] = "af_heart"


@app.post(f"{settings.API_V1_STR}/system/qwen-monitor/tts", dependencies=[Depends(require_admin_api_key)])
async def speak_qwen_reply(req: QwenMonitorTTSRequest):
    from app.services.tts_service import TTSService
    clean = (req.text or "").strip()[:1000]
    if not clean:
        raise HTTPException(status_code=400, detail="Text is required.")
    tts = TTSService()
    out_path = await tts.generate_voice(clean, voice=req.voice or "af_heart")
    return {"url": f"/assets/audio/{os.path.basename(out_path)}"}


@app.post(f"{settings.API_V1_STR}/system/qwen-monitor/upload", dependencies=[Depends(require_admin_api_key)])
async def upload_qwen_reference_image(
    req: QwenMonitorUploadRequest,
    db: AsyncSession = Depends(get_db),
):
    import base64
    import io
    import uuid
    from datetime import datetime, timezone
    from PIL import Image
    from sqlalchemy.future import select
    from sqlalchemy.orm.attributes import flag_modified
    from app.db.models import Channel as DBChannel
    from app.services.qwen_monitor_service import (
        _match_channel,
        load_chat_history,
        save_chat_history,
    )

    norm_role = (req.role or "hero").strip().lower()
    if norm_role not in {"hero", "villain", "environment", "reference", "music", "sfx"}:
        norm_role = "hero"

    b64_payload = (req.file_base64 or req.image_base64 or "").strip()
    if "," in b64_payload and b64_payload.startswith("data:"):
        b64_payload = b64_payload.split(",", 1)[1]
    try:
        raw_bytes = base64.b64decode(b64_payload, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 payload: {exc}") from exc

    if not raw_bytes or len(raw_bytes) > 25 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File must be non-empty and under 25 MB.")

    history = load_chat_history()
    now_iso = datetime.now(timezone.utc).isoformat()

    if norm_role in {"music", "sfx"}:
        ext = os.path.splitext(req.filename or "")[1].lower()
        if ext not in {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}:
            raise HTTPException(status_code=400, detail="Audio must be .mp3, .wav, .m4a, .aac, .ogg, or .flac.")
        sub_dir = "music" if norm_role == "music" else "sfx"
        target_dir = os.path.join(settings.ASSETS_DIR, sub_dir)
        os.makedirs(target_dir, exist_ok=True)
        safe_base = "".join(c for c in os.path.splitext(req.filename)[0] if c.isalnum() or c in ("-", "_"))[:40] or norm_role
        filename = f"{safe_base}_{uuid.uuid4().hex[:8]}{ext}"
        out_path = os.path.join(target_dir, filename)
        with open(out_path, "wb") as fh:
            fh.write(raw_bytes)
        rel_url = f"/assets/{sub_dir}/{filename}"
        history.append({
            "role": "user",
            "content": f"Uploaded {norm_role} audio ({filename}, music_track={filename})",
            "preview_audio": [{"role": norm_role, "url": rel_url, "filename": filename}],
            "timestamp": now_iso,
        })
        saved = save_chat_history(history)
        return {"role": norm_role, "url": rel_url, "filename": filename, "attached_to": None, "history": saved}

    if len(raw_bytes) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Image must be under 10 MB.")
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.verify()
            fmt = (img.format or "PNG").lower()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid image file: {exc}") from exc

    sheet_role = "hero" if norm_role == "reference" else norm_role
    ext = "jpg" if fmt == "jpeg" else fmt
    sheet_dir = os.path.join(settings.ASSETS_DIR, "reference_sheets")
    os.makedirs(sheet_dir, exist_ok=True)
    filename = f"{norm_role}_{uuid.uuid4().hex[:12]}.{ext}"
    out_path = os.path.join(sheet_dir, filename)
    with open(out_path, "wb") as fh:
        fh.write(raw_bytes)
    rel_url = f"/assets/reference_sheets/{filename}"

    attached_to = None
    if req.channel_handle_or_name.strip():
        channels = (await db.execute(select(DBChannel))).scalars().all()
        ch = _match_channel(channels, req.channel_handle_or_name)
        if ch:
            meta = dict(ch.metadata_json) if isinstance(ch.metadata_json, dict) else {}
            sheets = dict(meta.get("reference_sheets") or {})
            sheets[sheet_role] = {
                "image_path": out_path,
                "url": rel_url,
                "description": req.description.strip(),
            }
            meta["reference_sheets"] = sheets
            ch.metadata_json = meta
            flag_modified(ch, "metadata_json")
            await db.commit()
            attached_to = ch.brand_handle or ch.name

    note = f"Uploaded {norm_role} image ({filename}, image_path={out_path})"
    if attached_to:
        note += f" and attached to {attached_to} [{sheet_role}]"
    history.append({
        "role": "user",
        "content": note,
        "preview_images": [{"role": norm_role, "url": rel_url}],
        "timestamp": now_iso,
    })
    saved = save_chat_history(history)
    return {
        "role": norm_role,
        "url": rel_url,
        "image_path": out_path,
        "attached_to": attached_to,
        "history": saved,
    }


@app.post(f"{settings.API_V1_STR}/system/qwen-monitor/ask", dependencies=[Depends(require_admin_api_key)])
async def ask_qwen_runtime_monitor(req: QwenMonitorAskRequest, db: AsyncSession = Depends(get_db)):
    from datetime import datetime, timezone
    from app.services.qwen_monitor_service import (
        QwenRuntimeMonitorAgent,
        apply_monitor_actions,
        collect_runtime_snapshot,
        load_chat_history,
        save_chat_history,
    )
    history = load_chat_history()
    snapshot = await collect_runtime_snapshot(db)
    agent = QwenRuntimeMonitorAgent()
    try:
        plan = await agent.ask(req.question, snapshot, history=history)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Qwen response error: {exc}") from exc
    if plan.create_reel and not plan.draft_direction:
        for prev in reversed(history):
            if prev.get("role") == "assistant" and isinstance(prev.get("draft_direction"), dict):
                plan.draft_direction = prev["draft_direction"]
                break
    applied = (
        await apply_monitor_actions(db, plan)
        if req.auto_apply
        else {"channels_updated": [], "rules_updated": False, "reels_queued": [], "jobs_cancelled": 0, "actions_taken": []}
    )
    now_iso = datetime.now(timezone.utc).isoformat()
    history.append({"role": "user", "content": req.question.strip(), "timestamp": now_iso})
    history.append({
        "role": "assistant",
        "content": plan.reply,
        "severity": plan.severity,
        "quick_replies": plan.quick_replies,
        "upload_request": plan.upload_request,
        "draft_direction": plan.draft_direction,
        "actions_taken": applied.get("actions_taken", []),
        "preview_images": applied.get("preview_images", []),
        "timestamp": now_iso,
    })
    saved = save_chat_history(history)
    return {
        "reply": plan.reply,
        "severity": plan.severity,
        "applied": applied,
        "history": saved,
        "snapshot": snapshot,
    }


app.include_router(ideas.router, prefix=f"{settings.API_V1_STR}/ideas", tags=["ideas"])
app.include_router(content.router, prefix=f"{settings.API_V1_STR}/content", tags=["content"])
app.include_router(pipeline.router, prefix=f"{settings.API_V1_STR}/content/{{content_id}}", tags=["pipeline"])
app.include_router(research.router, prefix=f"{settings.API_V1_STR}/content/{{content_id}}/research", tags=["research"])
app.include_router(scripts.router, prefix=f"{settings.API_V1_STR}/content/{{content_id}}/scripts", tags=["scripts"])
app.include_router(scenes.router, prefix=f"{settings.API_V1_STR}/content/{{content_id}}/scenes", tags=["scenes"])
app.include_router(assets.router, prefix=f"{settings.API_V1_STR}", tags=["assets"])
app.include_router(video.router, prefix=f"{settings.API_V1_STR}/content/{{content_id}}/video", tags=["video"])
app.include_router(experiments.router, prefix=f"{settings.API_V1_STR}/experiments", tags=["experiments"])
app.include_router(channels.router, prefix=f"{settings.API_V1_STR}/channels", tags=["channels"])
app.include_router(pipeline_batch.router, prefix=f"{settings.API_V1_STR}", tags=["batch"])
app.include_router(series.router, prefix=f"{settings.API_V1_STR}/series", tags=["series"])
app.include_router(overlay.router, prefix=f"{settings.API_V1_STR}/video-overlay", tags=["overlay"])
app.include_router(longform.router, prefix=f"{settings.API_V1_STR}/longform", tags=["longform"])


from app.core.logging import log_manager


@app.websocket("/api/ws/logs")
async def websocket_logs(websocket: WebSocket):
    # Browser WebSocket cannot attach arbitrary Authorization headers, so the
    # admin key is accepted as a query parameter for this diagnostics-only socket.
    # In production, use HTTPS/WSS and rotate the key regularly. Local development
    # remains open so the existing dashboard works without extra configuration.
    if settings.ENV.lower() == "production":
        supplied_key = websocket.query_params.get("api_key", "")
        if not settings.ADMIN_API_KEY or not supplied_key or not secrets.compare_digest(
            supplied_key, settings.ADMIN_API_KEY
        ):
            await websocket.close(code=1008, reason="Unauthorized")
            return

    await log_manager.connect(websocket)
    try:
        await log_manager.broadcast("Client connected to live terminal.", agent="System")
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        log_manager.disconnect(websocket)


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_ASSETS_DIR = settings.ASSETS_DIR
os.makedirs(DATA_ASSETS_DIR, exist_ok=True)

app.mount("/assets", StaticFiles(directory=DATA_ASSETS_DIR), name="assets")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
async def root():
    return RedirectResponse(url="/static/index.html")
