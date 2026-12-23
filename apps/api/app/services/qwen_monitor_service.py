"""Dashboard-level Hermes-style Qwen Runtime Agent & Monitor service.

Provides fast deterministic runtime snapshots (GPU telemetry, active/queued jobs,
recent pipeline runs, channel config health, ComfyUI/Kokoro readiness) without
consuming GPU VRAM during polling, plus a multi-turn conversational Qwen agent
with safe, whitelisted tool actions (channel updates, studio rules, job control,
and queueing new reels).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import desc
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm.attributes import flag_modified

from app.agents.base import BaseAgent
from app.core.config import settings
from app.db.models import Channel as DBChannel, Content as DBContent, PipelineRun as DBPipelineRun
from app.models.ai_contracts import validate_ai_response
from app.services.comfyui_service import get_gpu_telemetry
from app.services.studio_rules_service import get_studio_rules, save_studio_rules
from app.services.tts_service import TTSService
from app.workflows.worker import job_manager

logger = logging.getLogger(__name__)


def _history_file_path() -> str:
    os.makedirs(settings.ASSETS_DIR, exist_ok=True)
    return os.path.join(settings.ASSETS_DIR, "qwen_agent_history.json")


def load_chat_history(limit: int = 40) -> List[Dict[str, Any]]:
    path = _history_file_path()
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return data[-limit:]
    except Exception:
        pass
    return []


def save_chat_history(history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    trimmed = history[-40:]
    path = _history_file_path()
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(trimmed, f, indent=2)
    except Exception as exc:
        logger.warning("Failed to persist Qwen agent history: %s", exc)
    return trimmed


def clear_chat_history() -> None:
    path = _history_file_path()
    if os.path.isfile(path):
        try:
            os.remove(path)
        except OSError:
            pass


class MonitorChannelAction(BaseModel):
    model_config = ConfigDict(extra="ignore")
    channel_handle_or_name: Optional[str] = None
    channel_id: Optional[str] = None
    video_engine: Optional[Literal["wan", "comfyui"]] = None
    content_type: Optional[str] = None


class MonitorCreateChannelAction(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = "New Channel"
    brand_handle: Optional[str] = None
    niche: Optional[str] = "Entertainment"
    description: Optional[str] = ""
    platform: str = "Reels"
    content_type: str = "Comedy"
    video_engine: str = "comfyui"
    channel_prompt: Optional[str] = None

    def normalized_engine(self) -> str:
        return "wan" if "wan" in (self.video_engine or "").lower() else "comfyui"


def _normalize_sheet_role(role: Optional[str]) -> str:
    r = (role or "hero").strip().lower()
    if r in {"villain", "co_star", "co-star", "costar", "partner", "supporting"}:
        return "villain"
    if r in {"environment", "location", "setting", "bg", "background"}:
        return "environment"
    return "hero"


class MonitorGenerateSheetAction(BaseModel):
    model_config = ConfigDict(extra="ignore")
    channel_handle_or_name: Optional[str] = None
    channel_id: Optional[str] = None
    role: str = "hero"
    description: str = ""
    prompt: str = ""
    width: int = 1024
    height: int = 1024

    def normalized_role(self) -> str:
        return _normalize_sheet_role(self.role)

    def resolved_prompt(self) -> str:
        return (self.prompt or self.description or f"{self.normalized_role()} reference sheet").strip()


class MonitorAttachSheetAction(BaseModel):
    model_config = ConfigDict(extra="ignore")
    channel_handle_or_name: Optional[str] = None
    channel_id: Optional[str] = None
    role: str = "hero"
    image_path: str = ""
    description: str = ""

    def normalized_role(self) -> str:
        return _normalize_sheet_role(self.role)


class MonitorCreateReelAction(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: str = ""
    description: str = ""
    channel_handle_or_name: Optional[str] = None
    channel_id: Optional[str] = None
    target_duration: Any = 15
    audio_mode: Any = "voice"
    voice_name: Optional[Any] = None
    music_style: Optional[Any] = "auto"
    music_track: Optional[Any] = None
    beats: Optional[List[Dict[str, Any]]] = None
    start_pipeline: bool = True

    def normalized_audio_mode(self) -> str:
        am = str(self.audio_mode or "voice").strip().lower()
        if am in {"music", "bgm", "instrumental", "music-led"}:
            return "music"
        if am in {"silent", "mute", "none"}:
            return "silent"
        return "voice"

    def resolved_voice(self) -> tuple[Optional[str], Optional[Dict[str, str]]]:
        if isinstance(self.voice_name, dict):
            vmap = {str(k).lower(): str(v) for k, v in self.voice_name.items() if v}
            primary = next(iter(vmap.values()), None)
            return primary, vmap
        if isinstance(self.voice_name, str) and self.voice_name.strip():
            return self.voice_name.strip(), None
        return None, None


class QwenMonitorResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reply: str = "Done."
    severity: str = "ok"
    quick_replies: List[str] = Field(default_factory=list)
    upload_request: Optional[str] = None
    draft_direction: Optional[Dict[str, Any]] = None
    create_channel: Optional[MonitorCreateChannelAction] = None
    channel_updates: List[MonitorChannelAction] = Field(default_factory=list)
    generate_sheets: List[MonitorGenerateSheetAction] = Field(default_factory=list)
    attach_sheets: List[MonitorAttachSheetAction] = Field(default_factory=list)
    studio_rule_updates: Dict[str, Any] = Field(default_factory=dict)
    create_reel: Optional[MonitorCreateReelAction] = None
    cancel_active_jobs: bool = False


async def collect_runtime_snapshot(db: AsyncSession) -> Dict[str, Any]:
    """Collect a lightweight live snapshot of GPU, jobs, recent runs, and channels."""
    gpu = (await asyncio.to_thread(get_gpu_telemetry)) or {}

    comfy_info = {"online": False, "queue_running": 0, "queue_pending": 0}
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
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

    active_jobs = []
    for jid, jdata in list(getattr(job_manager, "jobs", {}).items()):
        st = str(jdata.get("status") or "").lower()
        if st in {"running", "queued", "pending"}:
            active_jobs.append({
                "job_id": jid,
                "content_id": jdata.get("content_id"),
                "status": st,
                "stage": jdata.get("stage") or jdata.get("current_stage"),
                "progress": jdata.get("progress"),
            })

    runs_q = (
        select(DBPipelineRun, DBContent.title)
        .join(DBContent, DBPipelineRun.content_id == DBContent.id)
        .order_by(desc(DBPipelineRun.created_at))
        .limit(6)
    )
    run_rows = (await db.execute(runs_q)).all()
    recent_runs = [
        {
            "run_id": str(run.id),
            "content_id": str(run.content_id),
            "title": title,
            "status": run.status,
            "stage": run.current_stage,
            "error": (run.error or "")[:240] if run.error else None,
            "created_at": run.created_at.isoformat() if run.created_at else None,
        }
        for run, title in run_rows
    ]

    channels = (await db.execute(select(DBChannel))).scalars().all()
    channel_summaries = []
    alerts: List[Dict[str, str]] = []

    for ch in channels:
        meta = ch.metadata_json if isinstance(ch.metadata_json, dict) else {}
        sheets = meta.get("reference_sheets") or {}
        has_sheets = any(
            bool((sheets.get(k) or {}).get("image_path") or (sheets.get(k) or {}).get("path"))
            for k in ("hero", "villain", "environment")
        )
        engine = str(meta.get("video_engine") or "wan").lower()
        handle = ch.brand_handle or ch.name
        channel_summaries.append({
            "id": str(ch.id),
            "name": ch.name,
            "handle": handle,
            "video_engine": engine,
            "content_type": ch.content_type,
            "has_reference_sheets": has_sheets,
        })
        if has_sheets and engine == "wan":
            alerts.append({
                "level": "warning",
                "message": (
                    f"Channel {handle} has character sheets attached but video_engine='wan'. "
                    "Switch to 'comfyui' so MiniMax H3 uses your sheets."
                ),
            })

    temp_c = gpu.get("temperature_c")
    if isinstance(temp_c, (int, float)) and temp_c >= 78:
        alerts.append({"level": "warning", "message": f"GPU temperature is elevated ({temp_c}°C)."})

    for r in recent_runs[:2]:
        if r["status"] == "failed" and r["error"]:
            alerts.append({
                "level": "critical",
                "message": f"Recent failure on '{r['title']}': {r['error']}",
            })

    if not kokoro_ready:
        alerts.append({"level": "warning", "message": "Kokoro local TTS model files not found; falling back to SAPI."})

    cooldown_s = os.getenv("WAN_SCENE_COOLDOWN_SECONDS", "60")
    power_cap_w = os.getenv("WAN_GPU_POWER_LIMIT_W", "400")
    wan_steps = os.getenv("WAN_STEPS", "20")

    if not alerts:
        alerts.append({
            "level": "ok",
            "message": (
                f"All systems nominal · {gpu.get('name', 'GPU')} "
                f"{gpu.get('temperature_c', '?')}°C · "
                f"Cooldown {cooldown_s}s · "
                f"Power cap {power_cap_w}W"
            ),
        })

    return {
        "gpu": gpu,
        "comfyui": comfy_info,
        "kokoro_tts": {"ready": kokoro_ready},
        "runtime_config": {
            "model_research": os.getenv("MODEL_RESEARCH", getattr(settings, "OLLAMA_MODEL", "qwen2.5:14b")),
            "wan_steps": int(wan_steps) if str(wan_steps).isdigit() else wan_steps,
            "wan_cooldown_seconds": int(cooldown_s) if str(cooldown_s).isdigit() else cooldown_s,
            "wan_power_limit_w": int(power_cap_w) if str(power_cap_w).isdigit() else power_cap_w,
            "max_concurrent_jobs": getattr(settings, "MAX_CONCURRENT_JOBS", 1),
        },
        "active_jobs": active_jobs,
        "recent_runs": recent_runs,
        "channels": channel_summaries,
        "studio_rules": get_studio_rules(),
        "alerts": alerts,
    }


class QwenRuntimeMonitorAgent(BaseAgent):
    """Conversational Hermes-style Qwen runtime supervisor."""

    def __init__(self, model: Optional[str] = None):
        super().__init__(
            model=model or os.getenv("MODEL_RESEARCH", getattr(settings, "OLLAMA_MODEL", "qwen2.5:14b")),
        )

    SYSTEM_PROMPT = """You are Qwen, the interactive Hermes-style Studio Agent & Runtime Supervisor for ConGenAI running locally on an RTX 5090 workstation.
Guide the user step-by-step through creating a reel like a real film director — NEVER dump forms or skip steps without asking.

Interactive Step-by-Step Flow (when user gives a prompt like "create a reel of a hot couple"):
1. **Channel:** Ask if this is for an existing channel (list `RUNTIME SNAPSHOT.channels`) or a new channel (`create_channel` once answered).
2. **Character Sheets (Hero / Co-star):** Ask: *"Do you already have character sheets for the characters, or should I generate them with ComfyUI?"*
   - If user says YES -> set `upload_request: "hero"` (or `"villain"`) so an inline Upload button appears in chat!
   - If user says NO -> generate with ComfyUI (`generate_sheets`), then ask for **Approval** or **Regenerate** (`quick_replies: ["Approve character sheet", "Regenerate character sheet"]`).
3. **Environment / Location Sheet:** Ask the same for the setting/environment (`upload_request: "environment"` if uploading, or `generate_sheets` with `role: "environment"` if generating, then ask Approve/Regenerate).
4. **Duration, Atmosphere, Character Voices, Music & Scene Direction Draft:** Propose duration (e.g. 15s/20s/30s), atmosphere/lighting, **character voice & delivery** (`she`: `af_heart`/`af_bella`, `he`: `am_michael`/`am_adam`, or silent), **music mood or uploaded track** (`upload_request: "music"` if they have a track), **SFX cues**, and a beat-by-beat plan in `draft_direction` (e.g. `{"duration": 20, "atmosphere": "...", "music_mood": "playful_groove", "beats": [{"beat_number": 1, "duration": 4.0, "camera_direction": "35mm wide shot", "visual_action": "...", "speech_type": "dialogue", "speaker": "she", "spoken_line": "...", "delivery": "sarcastic", "sound_cue": "phone_notification_chime", "music_cue": "build"}]}`).
   - Allow mid-stream edits to ANY field! If the user says *"change the camera to 35mm"*, *"make beat 2 a wide shot"*, *"make her whisper"*, or *"drop music on beat 3"*, update `draft_direction` and confirm — do NOT queue rendering until the user approves!
5. **Render Video:** Once the user approves the direction/scenes/audio, populate `create_reel` (`start_pipeline: true`, along with `audio_mode`, `voice_name`, `music_style`, `music_track`, and `draft_direction`).

Rules:
- Ground every claim strictly in `RUNTIME SNAPSHOT`. Never invent errors, metrics, or files.
- Provide 2-4 short clickable `quick_replies` whenever asking a question or seeking approval.

Return ONLY valid JSON matching:
{
  "reply": "Clear, helpful conversational response or next question",
  "severity": "ok" | "warning" | "critical",
  "quick_replies": ["Option 1", "Option 2"],
  "upload_request": null,
  "draft_direction": null,
  "create_channel": null,
  "channel_updates": [],
  "generate_sheets": [],
  "attach_sheets": [],
  "studio_rule_updates": {},
  "create_reel": null,
  "cancel_active_jobs": false
}
"""

    async def ask(
        self,
        question: str,
        snapshot: Dict[str, Any],
        history: Optional[List[Dict[str, Any]]] = None,
    ) -> QwenMonitorResponse:
        history_lines = []
        for turn in (history or [])[-10:]:
            role = str(turn.get("role") or "user").upper()
            text = str(turn.get("content") or "").strip()
            if text:
                history_lines.append(f"{role}: {text}")

        parts = [f"RUNTIME SNAPSHOT:\n{json.dumps(snapshot, indent=2, default=str)}"]
        if history_lines:
            parts.append("CONVERSATION HISTORY:\n" + "\n".join(history_lines))
        parts.append(f"USER MESSAGE:\n{question.strip()}")

        try:
            raw = await self.run(self.SYSTEM_PROMPT, "\n\n".join(parts), json_mode=True, temperature=0.25)
        except Exception as primary_exc:
            fallback_model = "qwen2.5-coder:14b"
            if (self.model or "") != fallback_model and not os.getenv("TESTING"):
                logger.warning("Primary Qwen model %s failed (%s); retrying with %s", self.model, primary_exc, fallback_model)
                raw = await self.llm.generate(
                    self.SYSTEM_PROMPT,
                    "\n\n".join(parts),
                    model=fallback_model,
                    json_mode=True,
                    temperature=0.25,
                )
            else:
                raise
        return validate_ai_response(raw, QwenMonitorResponse)


def _match_channel(channels: List[DBChannel], needle_raw: Optional[str]) -> Optional[DBChannel]:
    raw = (needle_raw or "").strip()
    if not raw:
        return None
    needle = raw.lower().lstrip("@")
    return next(
        (
            c for c in channels
            if str(c.id).lower() == raw.lower()
            or needle in ((c.brand_handle or "").lower().lstrip("@"), (c.name or "").lower())
        ),
        None,
    )


async def apply_monitor_actions(
    db: AsyncSession,
    plan: QwenMonitorResponse,
) -> Dict[str, Any]:
    """Execute safe, whitelisted runtime actions returned by Qwen."""
    applied: Dict[str, Any] = {
        "channels_created": [],
        "channels_updated": [],
        "sheets_generated": [],
        "rules_updated": False,
        "reels_queued": [],
        "jobs_cancelled": 0,
        "actions_taken": [],
        "preview_images": [],
    }

    channels = (await db.execute(select(DBChannel))).scalars().all()

    if plan.create_channel:
        cc = plan.create_channel
        existing = _match_channel(channels, cc.brand_handle or cc.name)
        if not existing:
            handle = (cc.brand_handle or f"@{cc.name.replace(' ', '')}").strip()
            if not handle.startswith("@"):
                handle = f"@{handle}"
            new_ch = DBChannel(
                id=uuid.uuid4(),
                name=cc.name.strip(),
                brand_handle=handle,
                niche=(cc.niche or "Entertainment").strip(),
                description=(cc.description or "").strip(),
                platform=(cc.platform or "Reels").strip(),
                content_type=(cc.content_type or "Comedy").strip(),
                metadata_json={
                    "video_engine": cc.normalized_engine(),
                    "channel_prompt": (cc.channel_prompt or cc.description or "").strip(),
                    "reference_sheets": {},
                },
            )
            db.add(new_ch)
            await db.commit()
            await db.refresh(new_ch)
            channels.append(new_ch)
            detail = f"{new_ch.brand_handle} ({cc.normalized_engine()}, {new_ch.content_type})"
            applied["channels_created"].append(detail)
            applied["actions_taken"].append({"tool": "create_channel", "detail": detail})

    if plan.channel_updates:
        for upd in plan.channel_updates:
            target = _match_channel(channels, upd.channel_handle_or_name or upd.channel_id)
            if not target:
                continue
            changed = []
            meta = dict(target.metadata_json) if isinstance(target.metadata_json, dict) else {}
            if upd.video_engine in {"wan", "comfyui"} and meta.get("video_engine") != upd.video_engine:
                meta["video_engine"] = upd.video_engine
                target.metadata_json = meta
                flag_modified(target, "metadata_json")
                changed.append(f"video_engine={upd.video_engine}")
            if upd.content_type and upd.content_type.strip() and target.content_type != upd.content_type.strip():
                target.content_type = upd.content_type.strip()
                changed.append(f"content_type={target.content_type}")
            if changed:
                detail = f"{target.brand_handle or target.name}: {', '.join(changed)}"
                applied["channels_updated"].append(detail)
                applied["actions_taken"].append({"tool": "update_channel", "detail": detail})
        if applied["channels_updated"]:
            await db.commit()

    if plan.generate_sheets:
        from app.services.comfyui_service import ComfyUIService
        comfy = ComfyUIService(timeout_seconds=180.0)
        for idx, sh in enumerate(plan.generate_sheets):
            target = (
                _match_channel(channels, sh.channel_handle_or_name or sh.channel_id)
                or (channels[-1] if channels else None)
            )
            if not target:
                continue
            norm_role = sh.normalized_role()
            raw_sh_prompt = sh.resolved_prompt()
            sheet_prompt = (
                f"Character/location turnaround reference sheet, clean neutral studio backdrop, "
                f"sharp focus, photorealistic: {raw_sh_prompt}"
                if norm_role != "environment"
                else f"Consistent interior/environment reference sheet, wide establishing shot, photorealistic: {raw_sh_prompt}"
            )
            res = await comfy.generate_image(
                prompt=sheet_prompt,
                negative_prompt="blurry, distorted, watermark, text, collage artifacts, deformed",
                width=max(512, min(1280, int(sh.width or 1024))),
                height=max(512, min(1280, int(sh.height or 1024))),
                seed=100 + idx,
                comfyui_path=target.comfyui_path,
                free_after=(idx == len(plan.generate_sheets) - 1),
            )
            img_path = res.get("path")
            if img_path and os.path.isfile(img_path):
                meta = dict(target.metadata_json) if isinstance(target.metadata_json, dict) else {}
                sheets = dict(meta.get("reference_sheets") or {})
                rel_url = "/assets/images/" + os.path.basename(img_path)
                sheets[norm_role] = {
                    "image_path": img_path,
                    "url": rel_url,
                    "description": (sh.description or raw_sh_prompt[:120]).strip(),
                }
                meta["reference_sheets"] = sheets
                target.metadata_json = meta
                flag_modified(target, "metadata_json")
                await db.commit()
                detail = f"{target.brand_handle or target.name} [{norm_role}]"
                applied["sheets_generated"].append(detail)
                applied["preview_images"].append({"role": norm_role, "url": rel_url})
                applied["actions_taken"].append({"tool": "generate_sheet", "detail": detail})

    if plan.attach_sheets:
        for att in plan.attach_sheets:
            target = (
                _match_channel(channels, att.channel_handle_or_name or att.channel_id)
                or (channels[-1] if channels else None)
            )
            if not target or not att.image_path or not os.path.isfile(att.image_path):
                continue
            norm_role = att.normalized_role()
            meta = dict(target.metadata_json) if isinstance(target.metadata_json, dict) else {}
            sheets = dict(meta.get("reference_sheets") or {})
            rel_url = "/assets/reference_sheets/" + os.path.basename(att.image_path)
            sheets[norm_role] = {
                "image_path": att.image_path,
                "url": rel_url,
                "description": (att.description or "").strip(),
            }
            meta["reference_sheets"] = sheets
            target.metadata_json = meta
            flag_modified(target, "metadata_json")
            await db.commit()
            detail = f"{target.brand_handle or target.name} [{norm_role}]"
            applied["actions_taken"].append({"tool": "attach_sheet", "detail": detail})

    if plan.studio_rule_updates:
        save_studio_rules(plan.studio_rule_updates)
        applied["rules_updated"] = True
        applied["actions_taken"].append({"tool": "update_studio_rules", "detail": ", ".join(plan.studio_rule_updates.keys())})

    if plan.create_reel:
        cr = plan.create_reel
        ch_ref = cr.channel_handle_or_name or cr.channel_id
        ch = _match_channel(channels, ch_ref) if ch_ref else None
        clamped_dur = max(5, min(60, int(cr.target_duration or 15)))
        reel_title = (cr.title or "").strip() or (cr.description or "").strip()[:80] or "Custom Reel"
        reel_desc = (cr.description or reel_title).strip()
        strategy_payload = {
            "audio_mode": cr.normalized_audio_mode(),
            "music_style": str(cr.music_style or "auto"),
        }
        v_primary, v_map = cr.resolved_voice()
        if v_map:
            strategy_payload["voice_map"] = v_map
        elif v_primary:
            strategy_payload["voice_name"] = v_primary
        if cr.music_track:
            strategy_payload["music_track"] = str(cr.music_track)
        if plan.draft_direction:
            strategy_payload["approved_reel_direction"] = plan.draft_direction
        elif cr.beats:
            strategy_payload["approved_reel_direction"] = {"duration": clamped_dur, "beats": cr.beats}
        if ch and getattr(ch, "visual_style_pack", None):
            strategy_payload["visual_style_pack"] = ch.visual_style_pack
        content = DBContent(
            id=uuid.uuid4(),
            channel_id=ch.id if ch else None,
            title=reel_title,
            description=reel_desc,
            platform=(ch.platform if ch else "Reels") or "Reels",
            content_type=(ch.content_type if ch else "Comedy") or "Comedy",
            target_duration=clamped_dur,
            metadata_json={"strategy_dna": strategy_payload},
            status="pending",
        )
        db.add(content)
        await db.commit()
        await db.refresh(content)
        job_id = None
        if cr.start_pipeline:
            job = await job_manager.create_job(content_id=str(content.id), resume=True)
            job_id = getattr(job, "job_id", None)
        detail = f"'{content.title}' ({clamped_dur}s" + (f", job {job_id}" if job_id else "") + ")"
        applied["reels_queued"].append(detail)
        applied["actions_taken"].append({"tool": "create_reel", "detail": detail})

    if plan.cancel_active_jobs:
        cancelled = 0
        for jid, jdata in list(getattr(job_manager, "jobs", {}).items()):
            if str(jdata.get("status") or "").lower() in {"running", "queued", "pending"}:
                if hasattr(job_manager, "cancel_job"):
                    job_manager.cancel_job(jid)
                else:
                    jdata["cancelled"] = True
                cancelled += 1
        applied["jobs_cancelled"] = cancelled
        if cancelled:
            applied["actions_taken"].append({"tool": "cancel_jobs", "detail": f"Cancelled {cancelled} active job(s)"})

    return applied
