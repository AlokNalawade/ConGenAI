"""Channel Streams API: save channels with reference channels, batch-schedule trending videos, and group/download videos."""

import io
import os
import re
import uuid
import zipfile
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.agents.research import ResearchAgent
from app.core.compute_config import compute_config
from app.core.config import settings
from app.db.database import get_db
from app.db.models import (
    Asset as DBAsset,
    Channel as DBChannel,
    Content as DBContent,
    ContentBatch as DBContentBatch,
    ContentIdea as DBContentIdea,
    PipelineJobDB,
    PipelineRun as DBPipelineRun,
    Script as DBScript,
)
from app.models.schemas import (
    Channel,
    ChannelCreate,
    ChannelUpdate,
    ReferenceChannelItem,
)
from app.services.quote_bank import diversify_quotes_by_author, pick_curated_local_quotes
from app.services.research_collector import collect_grounded_facts, collect_quotes
from app.workflows.task_queue import enqueue_pipeline_job
from app.workflows.workflow_state import WorkflowState

router = APIRouter()

_READY_VIDEO_STATUSES = ("awaiting_approval", "approved", "published", "completed")
_IN_PROD_STATUSES = (
    "researching",
    "strategizing",
    "scripting",
    "planning_scenes",
    "generating_assets",
    "generating_voice",
    "rendering_video",
    "quality_check",
)


class ComfyUICheckRequest(BaseModel):
    comfyui_path: Optional[str] = None


@router.post("/comfyui/check")
async def check_comfyui_path_endpoint(req: ComfyUICheckRequest):
    """Validate a ComfyUI path, URL, or workflow JSON and inspect available checkpoints/nodes."""
    from app.services.comfyui_service import inspect_comfyui_path
    return await inspect_comfyui_path(req.comfyui_path)


class ChannelBatchRequest(BaseModel):
    count: int = Field(default=10, ge=1, le=50, description="Number of distinct videos to generate")
    cooldown_seconds: Optional[int] = Field(
        default=None,
        ge=0,
        le=3600,
        description="Cooldown delay between consecutive video jobs (defaults to channel default, 180s = 3m)",
    )
    topic_hint: Optional[str] = Field(default=None, description="Optional custom trend/theme focus for this batch")
    comfyui_path: Optional[str] = Field(default=None, description="Optional ComfyUI path/URL/workflow override for this batch")
    model_overrides: Optional[Dict[str, str]] = None


def _serialize_refs(items: Optional[List[Any]]) -> List[Dict[str, str]]:
    cleaned: List[Dict[str, str]] = []
    for item in items or []:
        if isinstance(item, ReferenceChannelItem):
            data = item.model_dump()
        elif isinstance(item, dict):
            data = {
                "name": str(item.get("name") or "").strip(),
                "handle_or_url": str(item.get("handle_or_url") or "").strip(),
                "notes": str(item.get("notes") or "").strip(),
            }
        else:
            text = str(item or "").strip()
            data = {"name": text, "handle_or_url": "", "notes": ""}
        if data["name"] or data["handle_or_url"]:
            if not data["name"]:
                data["name"] = data["handle_or_url"]
            cleaned.append(data)
    return cleaned


def _channel_to_schema(ch: DBChannel, stats: Optional[Dict[str, int]] = None) -> Channel:
    s = stats or {}
    return Channel(
        id=ch.id,
        name=ch.name,
        niche=ch.niche,
        description=ch.description,
        platform=ch.platform or "Shorts",
        content_type=ch.content_type or "Educational",
        visual_style_pack=ch.visual_style_pack,
        target_duration=ch.target_duration,
        brand_handle=ch.brand_handle,
        reference_channels=[ReferenceChannelItem(**r) for r in _serialize_refs(ch.reference_channels)],
        default_cooldown_seconds=180 if ch.default_cooldown_seconds is None else int(ch.default_cooldown_seconds),
        comfyui_path=ch.comfyui_path,
        metadata_json=ch.metadata_json,
        created_at=ch.created_at,
        updated_at=ch.updated_at,
        total_videos=s.get("total", 0),
        ready_videos=s.get("ready", 0),
        in_production_videos=s.get("in_production", 0),
        failed_videos=s.get("failed", 0),
    )


@router.get("/", response_model=List[Channel])
async def list_channels(db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(DBChannel).order_by(DBChannel.created_at.desc()))
    channels = res.scalars().all()
    if not channels:
        return []

    channel_ids = [ch.id for ch in channels]
    c_res = await db.execute(select(DBContent.channel_id, DBContent.status).filter(DBContent.channel_id.in_(channel_ids)))
    stats_map: Dict[str, Dict[str, int]] = {}
    for ch_id, c_status in c_res.all():
        key = str(ch_id)
        bucket = stats_map.setdefault(key, {"total": 0, "ready": 0, "in_production": 0, "failed": 0})
        bucket["total"] += 1
        if c_status in _READY_VIDEO_STATUSES:
            bucket["ready"] += 1
        elif c_status in _IN_PROD_STATUSES:
            bucket["in_production"] += 1
        elif c_status in ("failed", "cancelled"):
            bucket["failed"] += 1

    return [_channel_to_schema(ch, stats_map.get(str(ch.id))) for ch in channels]


@router.post("/", response_model=Channel, status_code=status.HTTP_201_CREATED)
async def create_channel(payload: ChannelCreate, db: AsyncSession = Depends(get_db)):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Channel name is required.")
    existing = await db.execute(select(DBChannel).filter(DBChannel.name == name))
    if existing.scalars().first():
        raise HTTPException(status_code=400, detail=f"Channel '{name}' already exists.")

    db_channel = DBChannel(
        name=name,
        niche=payload.niche,
        description=payload.description,
        platform=payload.platform or "Shorts",
        content_type=payload.content_type or "Educational",
        visual_style_pack=payload.visual_style_pack or None,
        target_duration=payload.target_duration,
        brand_handle=payload.brand_handle,
        reference_channels=_serialize_refs(payload.reference_channels),
        default_cooldown_seconds=payload.default_cooldown_seconds,
        comfyui_path=(payload.comfyui_path or "").strip() or None,
        metadata_json=payload.metadata_json,
    )
    db.add(db_channel)
    await db.commit()
    await db.refresh(db_channel)
    return _channel_to_schema(db_channel)


@router.get("/{channel_id}", response_model=Channel)
async def get_channel(channel_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    ch = await db.get(DBChannel, channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found")
    return _channel_to_schema(ch)


@router.put("/{channel_id}", response_model=Channel)
async def update_channel(channel_id: uuid.UUID, payload: ChannelUpdate, db: AsyncSession = Depends(get_db)):
    ch = await db.get(DBChannel, channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found")

    updates = payload.model_dump(exclude_unset=True)
    if "name" in updates and updates["name"] is not None:
        new_name = updates["name"].strip()
        if not new_name:
            raise HTTPException(status_code=400, detail="Channel name cannot be empty.")
        dup = await db.execute(select(DBChannel).filter(DBChannel.name == new_name, DBChannel.id != channel_id))
        if dup.scalars().first():
            raise HTTPException(status_code=400, detail=f"Channel '{new_name}' already exists.")
        updates["name"] = new_name
    if "reference_channels" in updates:
        updates["reference_channels"] = _serialize_refs(updates["reference_channels"])
    if "comfyui_path" in updates:
        updates["comfyui_path"] = (updates["comfyui_path"] or "").strip() or None

    for key, val in updates.items():
        setattr(ch, key, val)
    await db.commit()
    await db.refresh(ch)
    return _channel_to_schema(ch)


@router.delete("/{channel_id}")
async def delete_channel(channel_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    ch = await db.get(DBChannel, channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found")
    await db.execute(update(DBContent).where(DBContent.channel_id == channel_id).values(channel_id=None))
    await db.execute(update(DBContentBatch).where(DBContentBatch.channel_id == channel_id).values(channel_id=None))
    await db.delete(ch)
    await db.commit()
    return {"ok": True}


@router.get("/{channel_id}/videos")
async def list_channel_videos(channel_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    """Return rendered videos belonging to a specific channel for publishing/downloading."""
    ch = await db.get(DBChannel, channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found")

    c_res = await db.execute(
        select(DBContent)
        .filter(DBContent.channel_id == channel_id, DBContent.status.in_(_READY_VIDEO_STATUSES))
        .order_by(DBContent.created_at.desc())
    )
    contents = c_res.scalars().all()
    if not contents:
        return {"channel": _channel_to_schema(ch), "videos": []}

    content_ids = [c.id for c in contents]
    a_res = await db.execute(
        select(DBAsset)
        .filter(
            DBAsset.content_id.in_(content_ids),
            DBAsset.asset_type == "video",
            DBAsset.scene_id.is_(None),
        )
        .order_by(DBAsset.created_at.desc())
    )
    video_by_content: Dict[str, DBAsset] = {}
    for asset in a_res.scalars().all():
        cid = str(asset.content_id)
        if cid not in video_by_content:
            video_by_content[cid] = asset

    s_res = await db.execute(
        select(DBScript).filter(DBScript.content_id.in_(content_ids)).order_by(DBScript.created_at.desc())
    )
    script_by_content: Dict[str, DBScript] = {}
    for sc in s_res.scalars().all():
        cid = str(sc.content_id)
        if cid not in script_by_content:
            script_by_content[cid] = sc

    from app.services.social_caption_service import resolve_content_social_caption

    videos = []
    for c in contents:
        cid = str(c.id)
        asset = video_by_content.get(cid)
        if not asset:
            continue
        sc_row = script_by_content.get(cid)
        videos.append({
            "id": cid,
            "channel_id": str(channel_id),
            "channel_name": ch.name,
            "batch_id": c.batch_id,
            "title": c.title,
            "status": c.status,
            "platform": c.platform,
            "content_type": c.content_type,
            "quality_score": c.quality_score,
            "created_at": c.created_at.isoformat() if c.created_at else None,
            "video_path": asset.path,
            "video_duration": asset.duration,
            "hook": sc_row.hook if sc_row else None,
            "social_caption": resolve_content_social_caption(
                c,
                hook=sc_row.hook if sc_row else None,
                body=sc_row.body if sc_row else None,
                brand_handle=ch.brand_handle,
                niche=ch.niche or "",
            ),
        })
    return {"channel": _channel_to_schema(ch), "videos": videos}


@router.get("/{channel_id}/download-zip")
async def download_channel_videos_zip(channel_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    """Package all ready rendered MP4 files in a channel into one downloadable ZIP archive."""
    ch = await db.get(DBChannel, channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found")

    c_res = await db.execute(
        select(DBContent)
        .filter(DBContent.channel_id == channel_id, DBContent.status.in_(_READY_VIDEO_STATUSES))
        .order_by(DBContent.created_at.desc())
    )
    contents = c_res.scalars().all()
    if not contents:
        raise HTTPException(status_code=404, detail="No completed videos found for this channel.")

    content_ids = [c.id for c in contents]
    a_res = await db.execute(
        select(DBAsset)
        .filter(DBAsset.content_id.in_(content_ids), DBAsset.asset_type == "video", DBAsset.scene_id.is_(None))
        .order_by(DBAsset.created_at.desc())
    )
    latest_asset: Dict[str, DBAsset] = {}
    for asset in a_res.scalars().all():
        cid = str(asset.content_id)
        if cid not in latest_asset:
            latest_asset[cid] = asset

    asset_root = os.path.realpath(settings.ASSETS_DIR)
    buf = io.BytesIO()
    added = 0
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for idx, c in enumerate(contents, 1):
            asset = latest_asset.get(str(c.id))
            if not asset or not asset.path:
                continue
            cand = asset.path if os.path.isabs(asset.path) else os.path.join(asset_root, asset.path)
            if not os.path.isfile(cand):
                continue
            safe_title = re.sub(r"[^a-zA-Z0-9_-]+", "_", (c.title or f"video_{idx}").strip()).strip("_")[:60]
            zf.write(cand, arcname=f"{idx:02d}_{safe_title or c.id}.mp4")
            added += 1

    if added == 0:
        raise HTTPException(status_code=404, detail="No rendered MP4 files exist on disk for this channel.")

    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", ch.name.lower()).strip("_") or "channel"
    buf.seek(0)
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{slug}_videos.zip"'},
    )


@router.post("/{channel_id}/generate-batch", status_code=status.HTTP_202_ACCEPTED)
async def generate_channel_batch(
    channel_id: uuid.UUID,
    req: ChannelBatchRequest,
    db: AsyncSession = Depends(get_db),
):
    """Research trending topics from channel references and queue N distinct videos with GPU cooldown."""
    ch = await db.get(DBChannel, channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found")

    cooldown_secs = (
        int(req.cooldown_seconds)
        if req.cooldown_seconds is not None
        else (180 if ch.default_cooldown_seconds is None else int(ch.default_cooldown_seconds))
    )
    platform = ch.platform or "Shorts"
    refs = _serialize_refs(ch.reference_channels)

    existing_res = await db.execute(select(DBContent.title).filter(DBContent.channel_id == channel_id))
    existing_titles = [t for (t,) in existing_res.all() if t]

    search_seed = req.topic_hint or ch.niche or ch.name
    grounded_sources = await collect_grounded_facts(search_seed, ch.description or "")

    ch_meta = dict(ch.metadata_json or {})
    theme_blob = f"{ch.name} {ch.niche or ''} {ch.description or ''}".lower()
    is_quote_channel = bool(
        (ch.content_type or "").strip().lower() in {"quote reel", "quote_reel"}
        or (
            ch_meta.get("enable_voice") is False
            and bool(ch_meta.get("enable_text"))
            and re.search(
                r"\b(?:motivat\w*|stoic\w*|quote\w*|discipline|wisdom|mindset|philosoph\w*|leader\w*|sage\w*)\b",
                theme_blob,
            )
        )
    )
    batch_quotes: List[Dict[str, str]] = []
    if is_quote_channel:
        quote_target = max(16, int(req.count) * 2)
        online_q = await collect_quotes(
            search_seed,
            ch.description or "",
            max_quotes=quote_target,
            target_duration=ch.target_duration,
        )
        local_q = pick_curated_local_quotes(
            search_seed,
            ch.description or "",
            max_quotes=quote_target,
            target_duration=ch.target_duration,
        )
        seen_q_norms: set[str] = set()
        # Interleave curated iconic quotes (historians/leaders/sages/entrepreneurs/cinema) with live online quotes
        max_len = max(len(online_q), len(local_q))
        interleaved: List[Dict[str, str]] = []
        for idx in range(max_len):
            if idx < len(local_q):
                interleaved.append(local_q[idx])
            if idx < len(online_q):
                interleaved.append(online_q[idx])
        deduped_pool: List[Dict[str, str]] = []
        for q_item in interleaved:
            qt = str(q_item.get("quote") or "").strip()
            qn = " ".join(re.findall(r"[a-z0-9]+", qt.lower()))
            if qt and qn and qn not in seen_q_norms:
                seen_q_norms.add(qn)
                deduped_pool.append(q_item)
        batch_quotes = diversify_quotes_by_author(deduped_pool, quote_target)

    research_model = (req.model_overrides or {}).get("research") or compute_config.llm.model
    agent = ResearchAgent(model=research_model)
    concepts = await agent.research_channel_trends_and_topics(
        channel_name=ch.name,
        niche=ch.niche or ch.name,
        description=ch.description or "",
        reference_channels=refs,
        count=req.count,
        platform=platform,
        topic_hint=req.topic_hint or "",
        existing_titles=existing_titles,
        grounded_sources=grounded_sources,
        content_type=ch.content_type or "Educational",
        target_duration=ch.target_duration,
        visual_style_pack=ch.visual_style_pack,
        available_quotes=batch_quotes or None,
        is_quote_channel=is_quote_channel,
    )

    batch_id = f"batch_{uuid.uuid4().hex[:8]}"
    db_batch = DBContentBatch(
        id=batch_id,
        channel_id=ch.id,
        topic=req.topic_hint or ch.niche or ch.name,
        requested_count=len(concepts),
        cooldown_seconds=cooldown_secs,
        status="running",
        metadata_json={
            "channel_name": ch.name,
            "cooldown_seconds": cooldown_secs,
            "reference_channels": refs,
        },
    )
    db.add(db_batch)

    base_meta = dict(ch.metadata_json or {})
    if ch.visual_style_pack and not base_meta.get("visual_style_pack"):
        base_meta["visual_style_pack"] = ch.visual_style_pack
    if ch.brand_handle and not base_meta.get("brand_handle"):
        base_meta["brand_handle"] = ch.brand_handle
    if ch.target_duration and not base_meta.get("target_duration"):
        base_meta["target_duration"] = ch.target_duration
    if req.comfyui_path and req.comfyui_path.strip():
        base_meta["comfyui_path"] = req.comfyui_path.strip()
    elif ch.comfyui_path and not base_meta.get("comfyui_path"):
        base_meta["comfyui_path"] = ch.comfyui_path
    if is_quote_channel or (ch.content_type or "").lower() == "quote reel":
        base_meta["reel_format"] = "quote_reel"
        base_meta.setdefault("enable_text", True)

    job_records = []
    for seq_idx, concept in enumerate(concepts, 1):
        idea = DBContentIdea(
            title=concept["title"],
            description=concept["description"],
            topic=ch.niche or ch.name,
            niche=ch.niche,
            target_audience=concept.get("target_audience") or "General",
            platform=platform,
            content_type=ch.content_type or "Educational",
            status="approved",
            source=f"channel:{ch.name}",
            comfyui_path=ch.comfyui_path,
        )
        db.add(idea)
        await db.flush()

        meta = {
            **base_meta,
            "channel_id": str(ch.id),
            "channel_name": ch.name,
            "channel_niche": ch.niche or ch.name,
            "channel_description": ch.description or "",
            "reference_channels": refs,
            "angle": concept.get("angle"),
            "hook_strategy": concept.get("hook_strategy"),
            "differentiator": concept.get("differentiator"),
            "trend_signal": concept.get("trend_signal"),
            "target_audience": concept.get("target_audience"),
            "avoid_overlap_with": concept.get("avoid_overlap_with") or [],
            "batch_sequence": seq_idx,
            "cooldown_seconds": cooldown_secs,
        }
        if concept.get("selected_quote"):
            meta["selected_quote"] = concept["selected_quote"]
        if concept.get("selected_author"):
            meta["selected_author"] = concept["selected_author"]

        content = DBContent(
            idea_id=idea.id,
            batch_id=batch_id,
            channel_id=ch.id,
            title=concept["title"],
            description=concept["description"],
            content_type=ch.content_type or "Educational",
            platform=platform,
            target_duration=ch.target_duration,
            status=WorkflowState.IDEA.value,
            metadata_json=meta,
        )
        db.add(content)
        await db.flush()

        run_id = uuid.uuid4()
        db.add(
            DBPipelineRun(
                id=run_id,
                content_id=content.id,
                status="queued",
                current_stage="INIT",
                is_current=True,
            )
        )
        await db.flush()

        job_id = f"job_{uuid.uuid4().hex[:8]}"
        db.add(
            PipelineJobDB(
                id=job_id,
                content_id=content.id,
                status="queued",
                progress_percent=0,
                model_overrides=req.model_overrides or {},
                resume=0,
                pipeline_run_id=run_id,
            )
        )
        job_records.append((job_id, content.id, run_id, concept))

    await db.commit()

    queued_jobs = []
    for job_id, content_id, run_id, concept in job_records:
        await enqueue_pipeline_job(
            job_id=job_id,
            content_id=str(content_id),
            pipeline_run_id=str(run_id),
            model_overrides=req.model_overrides or {},
            resume=False,
        )
        queued_jobs.append({
            "job_id": job_id,
            "content_id": str(content_id),
            "title": concept["title"],
            "angle": concept.get("angle"),
            "trend_signal": concept.get("trend_signal"),
        })

    return {
        "batch_id": batch_id,
        "channel_id": str(ch.id),
        "channel_name": ch.name,
        "cooldown_seconds": cooldown_secs,
        "count": len(queued_jobs),
        "status": "202_accepted",
        "queued_jobs": queued_jobs,
    }


class ReferenceSheetUploadRequest(BaseModel):
    role: str = Field(default="hero")
    filename: str = Field(default="sheet.png")
    data_base64: str = Field(..., min_length=8)


@router.post("/reference-sheet/upload")
async def upload_reference_sheet(req: ReferenceSheetUploadRequest):
    """Upload an optional character or environment reference sheet image (base64 JSON) for a channel."""
    import base64

    safe_role = (req.role or "hero").strip().lower()
    if safe_role not in {"hero", "villain", "environment"}:
        raise HTTPException(status_code=400, detail="role must be hero, villain, or environment")
    orig_name = req.filename or "sheet.png"
    ext = os.path.splitext(orig_name)[1].lower()
    if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise HTTPException(status_code=400, detail="Reference sheet must be a PNG, JPG, or WEBP image")

    b64_data = (req.data_base64 or "").strip()
    if "," in b64_data and b64_data.startswith("data:"):
        b64_data = b64_data.split(",", 1)[1]
    try:
        content_bytes = base64.b64decode(b64_data, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 image data: {exc}") from exc

    if not content_bytes or len(content_bytes) < 64:
        raise HTTPException(status_code=400, detail="Uploaded reference sheet image is empty")

    sheet_dir = os.path.join(settings.ASSETS_DIR, "reference_sheets")
    os.makedirs(sheet_dir, exist_ok=True)
    filename = f"{safe_role}_{uuid.uuid4().hex[:12]}{ext}"
    out_path = os.path.join(sheet_dir, filename)
    with open(out_path, "wb") as fh:
        fh.write(content_bytes)

    return {
        "role": safe_role,
        "image_path": out_path,
        "filename": filename,
    }
