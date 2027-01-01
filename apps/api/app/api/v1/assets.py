from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload
from typing import Any, Dict, List, Optional
import os
import uuid

from app.core.config import settings
from app.db.database import get_db
from app.db.models import (
    Asset as DBAsset,
    Channel as DBChannel,
    Content as DBContent,
    DramaSeries as DBDramaSeries,
    Scene as DBScene,
)
from app.models.schemas import Asset
from app.agents.image import ImageAgent
from app.agents.voice import VoiceAgent

router = APIRouter()

@router.post("/scenes/{scene_id}/image", response_model=Asset)
async def generate_scene_image(scene_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    # 1. Fetch scene
    result = await db.execute(select(DBScene).filter(DBScene.id == scene_id))
    scene = result.scalars().first()
    if not scene:
        raise HTTPException(status_code=404, detail="Scene not found")
        
    # 2. Run Agent
    agent = ImageAgent()
    try:
        caption = scene.onscreen_text or scene.narration
        image_path = await agent.generate(
            prompt=scene.visual_prompt or scene.visual_description,
            caption_text=caption
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    # 3. Save to DB
    db_asset = DBAsset(
        content_id=scene.content_id,
        scene_id=scene_id,
        asset_type="image",
        path=image_path,
        mime_type="image/jpeg",
        provider="mock",
        model="mock-sd"
    )
    db.add(db_asset)
    
    scene.status = "image_generated"
    await db.commit()
    await db.refresh(db_asset)
    
    return db_asset

@router.post("/scenes/{scene_id}/voice", response_model=Asset)
async def generate_scene_voice(scene_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    # 1. Fetch scene
    result = await db.execute(select(DBScene).filter(DBScene.id == scene_id))
    scene = result.scalars().first()
    if not scene:
        raise HTTPException(status_code=404, detail="Scene not found")
        
    if not scene.narration:
        scene.narration = f"Scene {scene.scene_number}: {scene.visual_description or 'AI short video content.'}"
        
    # 2. Run Agent
    agent = VoiceAgent()
    try:
        voice_path = await agent.generate(text=scene.narration)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    # 3. Save to DB
    db_asset = DBAsset(
        content_id=scene.content_id,
        scene_id=scene_id,
        asset_type="audio",
        path=voice_path,
        mime_type="audio/mpeg",
        provider="edge-tts",
        model="en-US-ChristopherNeural"
    )
    db.add(db_asset)
    
    scene.status = "audio_generated"
    await db.commit()
    await db.refresh(db_asset)
    
    return db_asset

@router.get("/content/{content_id}/assets", response_model=List[Asset])
async def get_assets(content_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(DBAsset).filter(DBAsset.content_id == content_id))
    return result.scalars().all()


def _to_asset_url(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    raw = str(path).strip()
    if not raw:
        return None
    if raw.startswith("/assets/") or raw.startswith("http://") or raw.startswith("https://"):
        return raw
    norm = raw.replace("\\", "/")
    assets_norm = os.path.abspath(settings.ASSETS_DIR).replace("\\", "/").rstrip("/")
    if norm.startswith(assets_norm + "/"):
        return "/assets/" + norm[len(assets_norm) + 1 :]
    marker = "/assets/"
    if marker in norm:
        return "/assets/" + norm.split(marker, 1)[1].lstrip("/")
    return None


@router.get("/assets/library")
async def get_assets_library(db: AsyncSession = Depends(get_db)) -> Dict[str, Any]:
    """Return all generated assets grouped by Drama Series/Episode, Channel/Video, and Long-Form Project."""
    # 1. Drama Series & Episodes
    series_rows = (
        await db.execute(
            select(DBDramaSeries)
            .options(selectinload(DBDramaSeries.episodes))
            .order_by(DBDramaSeries.created_at.desc())
        )
    ).scalars().all()

    series_out: List[Dict[str, Any]] = []
    for s in series_rows:
        bible = s.story_bible if isinstance(s.story_bible, dict) else {}
        bible_sheets = []
        for group_key in ("characters", "locations", "props"):
            for item in bible.get(group_key) or []:
                if isinstance(item, dict):
                    url = _to_asset_url(item.get("image_path") or item.get("image_url"))
                    if url:
                        bible_sheets.append({
                            "group": group_key,
                            "name": item.get("name") or item.get("id") or group_key,
                            "url": url,
                        })

        eps = sorted(
            list(s.episodes or []),
            key=lambda e: (int(getattr(e, "season_number", 1) or 1), int(e.episode_number or 0)),
        )
        episodes_out = []
        for ep in eps:
            ep_sheets = []
            for label, blob in (("location", ep.locations_json), ("prop", ep.props_json)):
                items_list = blob if isinstance(blob, list) else (blob.get("items") if isinstance(blob, dict) else [])
                for it in items_list or []:
                    if isinstance(it, dict):
                        url = _to_asset_url(it.get("image_path") or it.get("image_url"))
                        if url:
                            ep_sheets.append({"group": label, "name": it.get("name") or label, "url": url})

            scene_assets = []
            script = ep.script_json if isinstance(ep.script_json, dict) else {}
            for sc in script.get("scenes") or []:
                if not isinstance(sc, dict):
                    continue
                sc_num = sc.get("scene_number")
                for kind, key in (("image", "image_path"), ("video", "video_path"), ("audio", "audio_path")):
                    u = _to_asset_url(sc.get(key))
                    if u:
                        scene_assets.append({"scene_number": sc_num, "type": kind, "url": u})

            episodes_out.append({
                "episode_id": str(ep.id),
                "season_number": int(getattr(ep, "season_number", 1) or 1),
                "episode_number": ep.episode_number,
                "title": ep.title,
                "status": ep.status,
                "final_video_url": _to_asset_url(ep.final_video_path),
                "sheets": ep_sheets,
                "scene_assets": scene_assets,
            })

        series_out.append({
            "series_id": str(s.id),
            "title": s.title,
            "status": s.status,
            "bible_sheets": bible_sheets,
            "episodes": episodes_out,
        })

    # 2. Channels & Standard Content Videos
    ch_rows = (await db.execute(select(DBChannel).order_by(DBChannel.created_at.desc()))).scalars().all()
    ch_names = {str(c.id): c.name for c in ch_rows}

    content_rows = (
        await db.execute(
            select(DBContent)
            .options(selectinload(DBContent.assets))
            .order_by(DBContent.created_at.desc())
            .limit(120)
        )
    ).scalars().all()

    channels_map: Dict[str, Dict[str, Any]] = {}
    for c in content_rows:
        cid_key = str(c.channel_id) if c.channel_id else "standalone"
        ch_label = ch_names.get(cid_key, "Standalone Videos") if c.channel_id else "Standalone Videos"
        bucket = channels_map.setdefault(
            cid_key,
            {"channel_id": cid_key, "channel_name": ch_label, "items": []},
        )
        mapped_assets = []
        final_url = None
        for a in c.assets or []:
            u = _to_asset_url(a.path)
            if not u:
                continue
            if a.asset_type in {"video", "final_video"} and not final_url:
                final_url = u
            mapped_assets.append({
                "asset_id": str(a.id),
                "asset_type": a.asset_type,
                "filename": a.filename or os.path.basename(u),
                "url": u,
                "provider": a.provider,
            })
        bucket["items"].append({
            "content_id": str(c.id),
            "title": c.title,
            "status": c.status,
            "final_video_url": final_url,
            "assets": mapped_assets,
        })

    # 3. Long-Form Projects
    from app.services.longform_visuals import LongformVisualGenerator
    lf_dir = os.path.join(settings.ASSETS_DIR, "longform")
    longform_out: List[Dict[str, Any]] = []
    if os.path.isdir(lf_dir):
        for proj_id in sorted(os.listdir(lf_dir), reverse=True):
            st = LongformVisualGenerator.load_checkpoint(proj_id)
            if not st:
                continue
            cfg = st.get("config") or {}
            sp = st.get("shot_plan") or {}
            exp = st.get("export_package") or {}
            ap = st.get("audio_plan") or {}
            refs = []
            for r in (sp.get("character_refs") or []) + (sp.get("environment_refs") or []):
                u = _to_asset_url(r.get("image_path"))
                if u:
                    refs.append({"name": r.get("name"), "type": r.get("ref_type"), "url": u})
            shots = []
            for sh in sp.get("shots") or []:
                v_u = _to_asset_url(sh.get("video_path"))
                k_u = _to_asset_url(sh.get("keyframe_path"))
                if v_u or k_u:
                    shots.append({"shot_id": sh.get("shot_id"), "video_url": v_u, "keyframe_url": k_u})
            longform_out.append({
                "project_id": proj_id,
                "title": cfg.get("title") or proj_id,
                "status": st.get("status"),
                "final_video_url": _to_asset_url(exp.get("video_path")),
                "thumbnail_url": _to_asset_url(exp.get("thumbnail_path")),
                "mixed_audio_url": _to_asset_url(ap.get("mixed_audio_path")),
                "references": refs,
                "shots": shots,
            })

    return {
        "series": series_out,
        "channels": list(channels_map.values()),
        "longform": longform_out,
    }
