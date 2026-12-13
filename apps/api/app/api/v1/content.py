from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from typing import Any, Dict, List, Optional
import asyncio
import os
import re
import uuid

from app.core.config import settings
from app.db.database import get_db
from app.db.models import (
    AgentRun as DBAgentRun,
    AnalyticsSnapshot as DBAnalyticsSnapshot,
    Asset as DBAsset,
    Channel as DBChannel,
    Content as DBContent,
    ContentIdea as DBContentIdea,
    ContentDNA as DBContentDNA,
    Evidence as DBEvidence,
    Experiment as DBExperiment,
    PipelineJobDB,
    PipelineRun as DBPipelineRun,
    Publication as DBPublication,
    Research as DBResearch,
    Scene as DBScene,
    Script as DBScript,
    Source as DBSource,
    Strategy as DBStrategy,
)
from app.models.schemas import Content, ContentCreate, ContentUpdate

router = APIRouter()

VIDEO_GALLERY_STATUSES = ("awaiting_approval", "approved", "published", "completed")
_GENERATED_SUBFOLDERS = ("images", "audio", "videos", "subtitles", "thumbnails")
_MEDIA_EXTENSIONS = (
    ".mp4", ".mov", ".webm", ".mkv",
    ".png", ".jpg", ".jpeg", ".webp",
    ".wav", ".mp3", ".ass", ".srt",
)


def _norm_abs(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _is_under_dir(path: str, directory: str) -> bool:
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(directory))
    except ValueError:
        return False
    return rel != ".." and not rel.startswith(".." + os.sep) and not os.path.isabs(rel)


def _collect_paths_from_metadata(value: Any, found: set[str], depth: int = 0) -> None:
    if depth > 2 or value is None:
        return
    if isinstance(value, str):
        stripped = value.strip()
        if stripped and stripped.lower().endswith(_MEDIA_EXTENSIONS):
            found.add(stripped)
    elif isinstance(value, dict):
        for v in value.values():
            _collect_paths_from_metadata(v, found, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_paths_from_metadata(item, found, depth + 1)


def _remove_generated_file(path: str) -> bool:
    """Delete a single generated media file on disk while never touching user music files."""
    if not path:
        return False
    music_dir = os.path.join(settings.ASSETS_DIR, "music")
    if _is_under_dir(path, music_dir):
        return False
    candidates = [path]
    if not os.path.isabs(path):
        candidates.append(os.path.join(settings.ASSETS_DIR, path))
    for candidate in candidates:
        if os.path.isfile(candidate):
            if _is_under_dir(candidate, music_dir):
                return False
            in_generated = any(
                _is_under_dir(candidate, os.path.join(settings.ASSETS_DIR, sub))
                for sub in _GENERATED_SUBFOLDERS
            )
            if in_generated or candidate.lower().endswith(_MEDIA_EXTENSIONS):
                try:
                    os.remove(candidate)
                    return True
                except OSError:
                    return False
    return False


def purge_generated_media_files(
    referenced_paths: Optional[set[str]] = None,
    subfolders: tuple[str, ...] = _GENERATED_SUBFOLDERS,
) -> int:
    """Recursively remove generated files from asset subfolders, keeping user music & referenced files."""
    normalized_refs = {_norm_abs(p) for p in (referenced_paths or set()) if p}
    deleted = 0
    music_dir = os.path.join(settings.ASSETS_DIR, "music")
    for subfolder in subfolders:
        folder = os.path.join(settings.ASSETS_DIR, subfolder)
        if not os.path.isdir(folder):
            continue
        for root, _, files in os.walk(folder):
            if _is_under_dir(root, music_dir):
                continue
            for name in files:
                file_path = os.path.join(root, name)
                if _norm_abs(file_path) in normalized_refs:
                    continue
                try:
                    os.remove(file_path)
                    deleted += 1
                except OSError:
                    pass
    return deleted


async def delete_contents_cascade(
    db: AsyncSession,
    content_ids: list[uuid.UUID],
) -> dict[str, int]:
    """Delete content rows, all dependent FK rows, and associated media files on disk."""
    if not content_ids:
        return {"deleted_contents": 0, "deleted_files": 0}

    try:
        from app.workflows.cancellation import request_pipeline_cancellation

        for cid in content_ids:
            await request_pipeline_cancellation(str(cid))
    except Exception:
        pass

    assets_res = await db.execute(select(DBAsset).filter(DBAsset.content_id.in_(content_ids)))
    assets = assets_res.scalars().all()
    paths_to_delete: set[str] = set()
    for a in assets:
        if a.path:
            paths_to_delete.add(a.path)
        _collect_paths_from_metadata(a.metadata_json, paths_to_delete)

    pub_ids = list(
        (await db.execute(select(DBPublication.id).filter(DBPublication.content_id.in_(content_ids)))).scalars().all()
    )
    if pub_ids:
        await db.execute(delete(DBAnalyticsSnapshot).where(DBAnalyticsSnapshot.publication_id.in_(pub_ids)))
    await db.execute(delete(DBPublication).where(DBPublication.content_id.in_(content_ids)))

    await db.execute(delete(DBContentDNA).where(DBContentDNA.content_id.in_(content_ids)))
    await db.execute(delete(DBExperiment).where(DBExperiment.content_id.in_(content_ids)))

    res_ids = list(
        (await db.execute(select(DBResearch.id).filter(DBResearch.content_id.in_(content_ids)))).scalars().all()
    )
    if res_ids:
        src_ids = list(
            (await db.execute(select(DBSource.id).filter(DBSource.research_id.in_(res_ids)))).scalars().all()
        )
        if src_ids:
            await db.execute(delete(DBEvidence).where(DBEvidence.source_id.in_(src_ids)))
        await db.execute(delete(DBSource).where(DBSource.research_id.in_(res_ids)))

    await db.execute(update(DBAsset).where(DBAsset.content_id.in_(content_ids)).values(parent_asset_id=None))
    await db.execute(delete(DBAsset).where(DBAsset.content_id.in_(content_ids)))
    await db.execute(delete(DBScene).where(DBScene.content_id.in_(content_ids)))
    await db.execute(delete(DBScript).where(DBScript.content_id.in_(content_ids)))
    await db.execute(delete(DBStrategy).where(DBStrategy.content_id.in_(content_ids)))
    await db.execute(delete(DBResearch).where(DBResearch.content_id.in_(content_ids)))
    await db.execute(delete(DBAgentRun).where(DBAgentRun.content_id.in_(content_ids)))
    await db.execute(delete(PipelineJobDB).where(PipelineJobDB.content_id.in_(content_ids)))
    await db.execute(update(DBPipelineRun).where(DBPipelineRun.content_id.in_(content_ids)).values(parent_run_id=None))
    await db.execute(delete(DBPipelineRun).where(DBPipelineRun.content_id.in_(content_ids)))
    result = await db.execute(delete(DBContent).where(DBContent.id.in_(content_ids)))
    await db.commit()

    deleted_files = sum(1 for p in paths_to_delete if _remove_generated_file(p))
    return {
        "deleted_contents": int(result.rowcount or len(content_ids)),
        "deleted_files": deleted_files,
    }

@router.post("/", response_model=Content)
async def create_content(content: ContentCreate, db: AsyncSession = Depends(get_db)):
    data = content.model_dump()
    ch_name: Optional[str] = None
    explicit_comfy = str((data.get("metadata_json") or {}).get("comfyui_path") or "").strip()
    idea_comfy = ""
    if data.get("idea_id"):
        idea_row = await db.get(DBContentIdea, data["idea_id"])
        if idea_row and getattr(idea_row, "comfyui_path", None):
            idea_comfy = str(idea_row.comfyui_path).strip()

    if data.get("channel_id"):
        ch = await db.get(DBChannel, data["channel_id"])
        if not ch:
            raise HTTPException(status_code=404, detail="Channel not found")
        ch_name = ch.name
        if not data.get("platform"):
            data["platform"] = ch.platform or "Shorts"
        if not data.get("content_type"):
            data["content_type"] = ch.content_type or "Educational"
        if not data.get("target_duration") and ch.target_duration:
            data["target_duration"] = ch.target_duration
        merged_meta = dict(ch.metadata_json or {})
        merged_meta.update(data.get("metadata_json") or {})
        merged_meta.setdefault("channel_id", str(ch.id))
        merged_meta.setdefault("channel_name", ch.name)
        if ch.niche:
            merged_meta.setdefault("channel_niche", ch.niche)
        if ch.reference_channels:
            merged_meta.setdefault("reference_channels", ch.reference_channels)
        if ch.visual_style_pack and not merged_meta.get("visual_style_pack"):
            merged_meta["visual_style_pack"] = ch.visual_style_pack
        if ch.brand_handle and not merged_meta.get("brand_handle"):
            merged_meta["brand_handle"] = ch.brand_handle
        resolved_comfy = explicit_comfy or idea_comfy or str(ch.comfyui_path or "").strip()
        if resolved_comfy:
            merged_meta["comfyui_path"] = resolved_comfy
        data["metadata_json"] = merged_meta
    elif idea_comfy and not explicit_comfy:
        meta = dict(data.get("metadata_json") or {})
        meta["comfyui_path"] = idea_comfy
        data["metadata_json"] = meta

    db_content = DBContent(**data)
    db.add(db_content)
    await db.commit()
    await db.refresh(db_content)
    schema_item = Content.model_validate(db_content)
    schema_item.channel_name = ch_name
    return schema_item

@router.get("/", response_model=List[Content])
async def read_contents(skip: int = 0, limit: int = 100, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(DBContent).offset(skip).limit(limit))
    contents = result.scalars().all()
    if not contents:
        return []

    content_ids = [c.id for c in contents]
    jobs_res = await db.execute(
        select(PipelineJobDB)
        .filter(PipelineJobDB.content_id.in_(content_ids))
        .order_by(PipelineJobDB.created_at.desc())
    )
    latest_job_by_content = {}
    for job in jobs_res.scalars().all():
        cid = str(job.content_id)
        if cid not in latest_job_by_content:
            latest_job_by_content[cid] = job

    channel_ids = list({c.channel_id for c in contents if c.channel_id})
    channel_names: Dict[str, str] = {}
    if channel_ids:
        ch_res = await db.execute(select(DBChannel.id, DBChannel.name).filter(DBChannel.id.in_(channel_ids)))
        channel_names = {str(ch_id): ch_name for ch_id, ch_name in ch_res.all()}

    enriched = []
    for item in contents:
        schema_item = Content.model_validate(item)
        if item.channel_id:
            schema_item.channel_name = channel_names.get(str(item.channel_id))
        elif isinstance(item.metadata_json, dict) and item.metadata_json.get("channel_name"):
            schema_item.channel_name = str(item.metadata_json["channel_name"])
        job = latest_job_by_content.get(str(item.id))
        if job and job.status in ("queued", "dispatching", "running", "resuming"):
            schema_item.active_job_status = job.status
            if job.progress_percent is not None:
                schema_item.progress_percent = int(job.progress_percent)
            if job.current_stage and job.current_stage != "NEW":
                schema_item.stage_detail = job.current_stage
            elif job.status in ("queued", "dispatching"):
                schema_item.stage_detail = "Queued for worker"
        elif item.status in ("awaiting_approval", "approved", "completed", "published"):
            schema_item.progress_percent = 100
        elif item.status in ("failed", "cancelled"):
            schema_item.progress_percent = 0
        enriched.append(schema_item)
    return enriched

@router.get("/videos")
async def list_videos(db: AsyncSession = Depends(get_db)):
    """
    Return all content that has a final video asset, with metadata for the gallery view.
    Single query per table — no N+1. Includes: video path, quality score, script hook,
    platform, status, and creation date for filtering/sorting.
    """
    VIDEO_STATUSES = ("awaiting_approval", "approved", "published", "completed")

    # All content in terminal/ready states, newest first
    content_res = await db.execute(
        select(DBContent)
        .filter(DBContent.status.in_(VIDEO_STATUSES))
        .order_by(DBContent.created_at.desc())
    )
    all_content = content_res.scalars().all()
    if not all_content:
        return []

    content_ids = [c.id for c in all_content]

    # All final video assets for these content items in one query.
    # Order newest-first because regenerated content can have multiple final videos.
    # The first asset encountered for each content is therefore the latest version.
    assets_res = await db.execute(
        select(DBAsset)
        .filter(
            DBAsset.content_id.in_(content_ids),
            DBAsset.asset_type == "video",
            DBAsset.scene_id.is_(None),
        )
        .order_by(DBAsset.created_at.desc())
    )
    all_assets = assets_res.scalars().all()
    video_by_content = {}
    for a in all_assets:
        cid = str(a.content_id)
        if cid not in video_by_content:
            video_by_content[cid] = a

    # Latest script hook & body for each content in one query
    scripts_res = await db.execute(
        select(DBScript)
        .filter(DBScript.content_id.in_(content_ids))
        .order_by(DBScript.created_at.desc())
    )
    all_scripts = scripts_res.scalars().all()
    script_by_content: Dict[str, DBScript] = {}
    for s in all_scripts:
        cid = str(s.content_id)
        if cid not in script_by_content:
            script_by_content[cid] = s

    channel_ids = list({c.channel_id for c in all_content if c.channel_id})
    channel_names: Dict[str, str] = {}
    if channel_ids:
        ch_res = await db.execute(select(DBChannel.id, DBChannel.name).filter(DBChannel.id.in_(channel_ids)))
        channel_names = {str(ch_id): ch_name for ch_id, ch_name in ch_res.all()}

    from app.services.social_caption_service import resolve_content_social_caption

    results = []
    for c in all_content:
        cid = str(c.id)
        asset = video_by_content.get(cid)
        if not asset:
            continue  # skip content without a video asset
        ch_name = channel_names.get(str(c.channel_id)) if c.channel_id else (
            str(c.metadata_json.get("channel_name")) if isinstance(c.metadata_json, dict) and c.metadata_json.get("channel_name") else None
        )
        sc_row = script_by_content.get(cid)
        results.append({
            "id": cid,
            "channel_id": str(c.channel_id) if c.channel_id else None,
            "channel_name": ch_name,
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
            ),
        })

    return results

@router.get("/audio-options")
async def get_audio_options():
    """List available music styles, local custom audio tracks, SFX files, and voice presets."""
    from app.services.audio_design_service import list_audio_options
    return list_audio_options()


@router.get("/{content_id}", response_model=Content)
async def read_content(content_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(DBContent).filter(DBContent.id == content_id))
    content = result.scalars().first()
    if content is None:
        raise HTTPException(status_code=404, detail="Content not found")
    from app.services.social_caption_service import resolve_content_social_caption

    sc_row = (
        await db.execute(
            select(DBScript).filter(DBScript.content_id == content_id).order_by(DBScript.created_at.desc())
        )
    ).scalars().first()
    schema_item = Content.model_validate(content)
    schema_item.social_caption = resolve_content_social_caption(
        content,
        hook=sc_row.hook if sc_row else None,
        body=sc_row.body if sc_row else None,
    )
    return schema_item

class AudioMixRequest(BaseModel):
    enable_voice: bool = True
    enable_music: bool = True
    enable_sfx: bool = True
    enable_text: Optional[bool] = None
    music_style: str = "auto"
    music_track: Optional[str] = None
    voice_name: Optional[str] = None
    regenerate_voice: bool = False


@router.post("/{content_id}/audio-mix")
async def remix_content_audio(
    content_id: uuid.UUID,
    body: AudioMixRequest,
    db: AsyncSession = Depends(get_db),
):
    """Add or remix voice narration, background music, and realistic sound effects on a rendered video."""
    res = await db.execute(select(DBContent).filter(DBContent.id == content_id))
    db_content = res.scalars().first()
    if db_content is None:
        raise HTTPException(status_code=404, detail="Content not found")

    from app.core.logging import asset_url_for_path
    from app.services.audio_design_service import (
        render_scene_sfx,
        render_timeline_sfx,
        resolve_or_generate_music_track,
    )
    from app.services.tts_service import TTSService
    from app.services.video_service import VideoService, probe_media_duration

    vid_res = await db.execute(
        select(DBAsset)
        .filter(DBAsset.content_id == content_id, DBAsset.asset_type == "video")
        .order_by(DBAsset.created_at.desc())
    )
    existing_videos = [v for v in vid_res.scalars().all() if v.path and os.path.isfile(v.path)]
    source_video_asset = existing_videos[0] if existing_videos else None

    if source_video_asset is None:
        raise HTTPException(status_code=400, detail="No rendered video file found for this content yet")

    target_run_id = source_video_asset.pipeline_run_id
    scenes_query = select(DBScene).filter(DBScene.content_id == content_id)
    if target_run_id:
        scenes_query = scenes_query.filter(DBScene.pipeline_run_id == target_run_id)
    scenes = list((await db.execute(scenes_query.order_by(DBScene.scene_number))).scalars().all())
    if not scenes and target_run_id:
        scenes = list(
            (await db.execute(select(DBScene).filter(DBScene.content_id == content_id).order_by(DBScene.scene_number)))
            .scalars()
            .all()
        )

    scene_vid_assets = list(
        (
            await db.execute(
                select(DBAsset)
                .filter(DBAsset.content_id == content_id, DBAsset.asset_type == "scene_video")
                .order_by(DBAsset.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    scene_vid_by_scene = {}
    for sv in scene_vid_assets:
        if sv.scene_id and sv.scene_id not in scene_vid_by_scene and sv.path and os.path.isfile(sv.path):
            scene_vid_by_scene[sv.scene_id] = sv

    audio_assets = list(
        (
            await db.execute(
                select(DBAsset)
                .filter(DBAsset.content_id == content_id, DBAsset.asset_type == "audio")
                .order_by(DBAsset.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    audio_by_scene = {}
    for aa in audio_assets:
        if aa.scene_id and aa.scene_id not in audio_by_scene and aa.path and os.path.isfile(aa.path):
            audio_by_scene[aa.scene_id] = aa

    prev_meta = dict(db_content.metadata_json or {})
    prev_voice = prev_meta.get("voice_name")
    requested_voice = (body.voice_name or "").strip() or prev_voice or None
    voice_changed = bool(body.voice_name and body.voice_name.strip() != prev_voice)

    voice_segments: list[dict[str, Any]] = []
    sfx_timeline_items: list[dict[str, Any]] = []
    text_segments: list[dict[str, Any]] = []
    cursor_sec = 0.0
    tts_service = TTSService()

    for sc in scenes:
        sv = scene_vid_by_scene.get(sc.id)
        probed_sv_dur = probe_media_duration(sv.path) if sv else 0.0
        seg_dur = probed_sv_dur if probed_sv_dur > 0 else float(sc.duration or 5.0)
        sfx_timeline_items.append(
            {
                "duration": seg_dur,
                "sound_effect": sc.sound_effect or "",
                "visual_prompt": sc.visual_prompt or sc.visual_description or db_content.title or "",
            }
        )
        caption_txt = (sc.onscreen_text or sc.narration or "").strip()
        if caption_txt:
            text_segments.append(
                {
                    "text": caption_txt,
                    "start_seconds": cursor_sec,
                    "duration": seg_dur,
                }
            )

        if body.enable_voice:
            existing_audio = audio_by_scene.get(sc.id)
            aud_path = existing_audio.path if (existing_audio and not body.regenerate_voice and not voice_changed) else None
            if not aud_path:
                clean_text = re.sub(r"\[[^\]]{1,40}\]", "", sc.narration or "").strip()
                if not clean_text:
                    clean_text = (db_content.title or "").strip()
                if clean_text:
                    aud_path = await tts_service.generate_voice(clean_text, voice=requested_voice)
                    aud_dur = probe_media_duration(aud_path) or seg_dur
                    db.add(
                        DBAsset(
                            content_id=content_id,
                            scene_id=sc.id,
                            pipeline_run_id=target_run_id,
                            asset_type="audio",
                            path=aud_path,
                            filename=os.path.basename(aud_path),
                            mime_type="audio/mp3",
                            duration=aud_dur,
                            provider="edge-tts",
                            model=requested_voice or tts_service.default_voice,
                            status="completed",
                        )
                    )
            if aud_path and os.path.isfile(aud_path):
                voice_segments.append({"path": aud_path, "start_seconds": cursor_sec, "duration": seg_dur})
        cursor_sec += seg_dur

    total_video_dur = probe_media_duration(source_video_asset.path) or cursor_sec or 5.0

    # Fallback narration when content has no DBScene rows
    if body.enable_voice and not scenes:
        script_row = (
            await db.execute(
                select(DBScript).filter(DBScript.content_id == content_id).order_by(DBScript.created_at.desc())
            )
        ).scalars().first()
        fallback_text = " ".join(
            part for part in (
                script_row.hook if script_row else "",
                script_row.body if script_row else "",
                script_row.cta if script_row else "",
            )
            if part
        ).strip() or db_content.title or ""
        if fallback_text:
            aud_path = await tts_service.generate_voice(fallback_text, voice=requested_voice)
            voice_segments.append({"path": aud_path, "start_seconds": 0.0, "duration": total_video_dur})

    brand_handle = str(prev_meta.get("brand_handle") or "").strip() or None
    source_meta = dict(source_video_asset.metadata_json or {})
    had_burned_text = bool(
        source_meta.get(
            "has_burned_text",
            prev_meta.get("enable_text", bool(scenes and any((s.onscreen_text or "").strip() for s in scenes))),
        )
    )
    want_text = body.enable_text if body.enable_text is not None else bool(prev_meta.get("enable_text", False))
    should_burn_text = bool(want_text and not had_burned_text and text_segments)
    should_burn_watermark = bool(
        brand_handle and not had_burned_text and not source_meta.get("has_burned_watermark")
    )
    text_removal_requires_regen = bool(body.enable_text is False and had_burned_text)

    sfx_path: Optional[str] = None
    music_path: Optional[str] = None
    subtitle_ass_path: Optional[str] = None
    try:
        if body.enable_sfx:
            if sfx_timeline_items:
                sfx_path = await asyncio.to_thread(render_timeline_sfx, sfx_timeline_items)
            else:
                sfx_path = await asyncio.to_thread(
                    render_scene_sfx,
                    db_content.description or "",
                    db_content.title or "",
                    total_video_dur,
                )

        if body.enable_music:
            music_path = resolve_or_generate_music_track(
                music_style=body.music_style,
                preferred_track=body.music_track,
                duration=total_video_dur,
                generate_fallback=True,
                topic_hint=f"{db_content.title or ''} {db_content.description or ''}",
            )

        if should_burn_text or should_burn_watermark:
            from app.services.kinetic_subtitle_service import KineticSubtitleService
            sub_dir = os.path.join(settings.ASSETS_DIR, "subtitles")
            os.makedirs(sub_dir, exist_ok=True)
            ass_candidate = os.path.join(sub_dir, f"mix_sub_{uuid.uuid4().hex[:8]}.ass")
            subtitle_ass_path = KineticSubtitleService.generate_timeline_ass(
                text_segments if should_burn_text else [{"start_seconds": 0.0, "duration": total_video_dur, "text": ""}],
                ass_candidate,
                brand_handle=(brand_handle if not source_meta.get("has_burned_watermark") else None),
            )

        video_service = VideoService()
        new_video_path = await asyncio.to_thread(
            video_service.remix_video_audio,
            source_video_asset.path,
            voice_segments=voice_segments if body.enable_voice else None,
            sfx_path=sfx_path,
            music_path=music_path,
            subtitle_ass_path=subtitle_ass_path,
        )
    finally:
        for temp_wav in (sfx_path, music_path):
            if temp_wav and os.path.exists(temp_wav):
                bname = os.path.basename(temp_wav)
                if bname.startswith(("sfx_sc_", "sfx_timeline_", "bgm_pulse_", "bgm_synth_")):
                    try:
                        os.remove(temp_wav)
                    except OSError:
                        pass
        if subtitle_ass_path and os.path.exists(subtitle_ass_path):
            try:
                os.remove(subtitle_ass_path)
            except OSError:
                pass

    # Remove previous final video rows and orphaned final MP4 files while preserving scene clips
    for old_vid in existing_videos:
        if old_vid.path != new_video_path and os.path.isfile(old_vid.path):
            try:
                os.remove(old_vid.path)
            except OSError:
                pass
    await db.execute(delete(DBAsset).where(DBAsset.content_id == content_id, DBAsset.asset_type == "video"))

    new_has_burned_text = bool(had_burned_text or should_burn_text)
    new_has_burned_watermark = bool(
        brand_handle and (source_meta.get("has_burned_watermark") or had_burned_text or should_burn_text or should_burn_watermark)
    )
    new_asset = DBAsset(
        content_id=content_id,
        pipeline_run_id=target_run_id,
        asset_type="video",
        path=new_video_path,
        filename=os.path.basename(new_video_path),
        mime_type="video/mp4",
        duration=total_video_dur,
        provider=source_video_asset.provider or "wan-diffusers",
        model=source_video_asset.model,
        status="completed",
        metadata_json={
            **source_meta,
            "has_burned_text": new_has_burned_text,
            "has_burned_watermark": new_has_burned_watermark,
            "audio_mix": {
                "enable_voice": body.enable_voice,
                "enable_music": body.enable_music,
                "enable_sfx": body.enable_sfx,
                "enable_text": want_text,
                "music_style": body.music_style,
                "music_track": body.music_track,
                "voice_name": requested_voice,
            },
        },
    )
    db.add(new_asset)

    prev_meta.update(
        {
            "enable_voice": body.enable_voice,
            "enable_music": body.enable_music,
            "enable_sfx": body.enable_sfx,
            "enable_text": want_text,
            "music_style": body.music_style,
            "music_track": body.music_track,
            "voice_name": requested_voice,
        }
    )
    db_content.metadata_json = prev_meta
    await db.commit()

    return {
        "ok": True,
        "video_path": new_video_path,
        "video_url": asset_url_for_path(new_video_path),
        "enable_voice": body.enable_voice,
        "enable_music": body.enable_music,
        "enable_sfx": body.enable_sfx,
        "enable_text": want_text,
        "has_burned_text": new_has_burned_text,
        "text_removal_requires_regen": text_removal_requires_regen,
        "music_style": body.music_style,
        "music_track": body.music_track,
    }


@router.put("/{content_id}", response_model=Content)
async def update_content(content_id: uuid.UUID, content: ContentUpdate, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(DBContent).filter(DBContent.id == content_id))
    db_content = result.scalars().first()
    if db_content is None:
        raise HTTPException(status_code=404, detail="Content not found")
    
    update_data = content.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(db_content, key, value)
        
    await db.commit()
    await db.refresh(db_content)
    return db_content

# Place static "/videos" delete route BEFORE "/{content_id}" so FastAPI does not parse "videos" as UUID.
@router.delete("/videos")
async def delete_all_videos(db: AsyncSession = Depends(get_db)):
    """Delete all generated video content records and wipe video/thumbnail/subtitle files from disk."""
    video_asset_cids = select(DBAsset.content_id).filter(
        DBAsset.asset_type.in_(("video", "scene_video"))
    )
    res = await db.execute(
        select(DBContent.id).filter(
            DBContent.status.in_(VIDEO_GALLERY_STATUSES) | DBContent.id.in_(video_asset_cids)
        )
    )
    content_ids = list(res.scalars().all())
    stats = await delete_contents_cascade(db, content_ids)

    remaining_res = await db.execute(select(DBAsset.path, DBAsset.metadata_json))
    remaining_paths: set[str] = set()
    for path_val, meta_val in remaining_res.all():
        if path_val:
            remaining_paths.add(path_val)
        _collect_paths_from_metadata(meta_val, remaining_paths)

    swept_files = purge_generated_media_files(
        referenced_paths=remaining_paths,
        subfolders=_GENERATED_SUBFOLDERS,
    )
    return {
        "ok": True,
        "deleted_contents": stats["deleted_contents"],
        "deleted_files": stats["deleted_files"] + swept_files,
    }


@router.delete("/{content_id}")
async def delete_content(content_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(DBContent).filter(DBContent.id == content_id))
    db_content = result.scalars().first()
    if db_content is None:
        raise HTTPException(status_code=404, detail="Content not found")

    stats = await delete_contents_cascade(db, [content_id])
    return {"ok": True, **stats}
