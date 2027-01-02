from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from typing import Any, Dict, List, Optional
import asyncio
import os
import uuid

from app.core.security import require_admin_api_key
from app.db.database import get_db
from app.db.models import Asset as DBAsset, Content as DBContent, Script as DBScript, Scene as DBScene
from app.models.schemas import Scene
from app.agents.scene import SceneAgent

router = APIRouter()

@router.post("/generate", response_model=List[Scene])
async def generate_scenes(content_id: uuid.UUID, model: str = None, db: AsyncSession = Depends(get_db)):
    # 1. Fetch content and script
    content_result = await db.execute(select(DBContent).filter(DBContent.id == content_id))
    content = content_result.scalars().first()
    if not content:
        raise HTTPException(status_code=404, detail="Content not found")
        
    script_result = await db.execute(select(DBScript).filter(DBScript.content_id == content_id).order_by(DBScript.created_at.desc()))
    script = script_result.scalars().first()
    if not script:
        raise HTTPException(status_code=400, detail="Script must be generated before scenes")

    script_data = {
        "hook": script.hook,
        "body": script.body,
        "cta": script.cta
    }
    
    # 2. Run Agent
    agent = SceneAgent(model=model)
    try:
        scene_data = await agent.plan_scenes(script_data=script_data)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    # 3. Save to DB
    scene_dict_data = scene_data.model_dump() if hasattr(scene_data, "model_dump") else scene_data
    scenes_to_return = []
    for scene_dict in scene_dict_data.get("scenes", []):
        db_scene = DBScene(
            content_id=content_id,
            scene_number=scene_dict.get("scene_number"),
            duration=scene_dict.get("duration"),
            narration=scene_dict.get("narration"),
            visual_description=scene_dict.get("visual_description"),
            visual_prompt=scene_dict.get("visual_prompt"),
            onscreen_text=scene_dict.get("onscreen_text"),
            transition=scene_dict.get("transition"),
            sound_effect=scene_dict.get("sound_effect"),
            status="pending"
        )
        db.add(db_scene)
        scenes_to_return.append(db_scene)
        
    await db.commit()
    for s in scenes_to_return:
        await db.refresh(s)
        
    # Update content status
    content.status = "scenes"
    db.add(content)
    await db.commit()
    
    return scenes_to_return

@router.get("/", response_model=List[Scene])
async def get_scenes(content_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(DBScene).filter(DBScene.content_id == content_id).order_by(DBScene.scene_number))
    return result.scalars().all()


class ScenePromptUpdateRequest(BaseModel):
    visual_prompt: str = Field(min_length=1)
    narration: Optional[str] = None


class MergeScenesRequest(BaseModel):
    scene_numbers: Optional[List[int]] = None


@router.get("/breakdown")
async def get_scenes_breakdown(content_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> Dict[str, Any]:
    """Return scenes with editable prompts and current video/image/audio asset URLs."""
    from app.api.v1.assets import _to_asset_url

    content_res = await db.execute(select(DBContent).filter(DBContent.id == content_id))
    content = content_res.scalars().first()
    if not content:
        raise HTTPException(status_code=404, detail="Content not found")

    scenes = (
        await db.execute(select(DBScene).filter(DBScene.content_id == content_id).order_by(DBScene.scene_number))
    ).scalars().all()
    assets = (
        await db.execute(select(DBAsset).filter(DBAsset.content_id == content_id).order_by(DBAsset.created_at.desc()))
    ).scalars().all()

    by_scene: Dict[str, Dict[str, str]] = {}
    final_video_url = None
    for a in assets:
        u = _to_asset_url(a.path)
        if not u:
            continue
        if a.scene_id is None and a.asset_type in {"video", "final_video"} and not final_video_url:
            final_video_url = u
        if a.scene_id:
            sid = str(a.scene_id)
            bucket = by_scene.setdefault(sid, {})
            if a.asset_type == "scene_video" and "video_url" not in bucket:
                bucket["video_url"] = u
            elif a.asset_type == "image" and "image_url" not in bucket:
                bucket["image_url"] = u
            elif a.asset_type == "audio" and "audio_url" not in bucket:
                bucket["audio_url"] = u

    # Deduplicate by scene_number keeping latest scene row
    seen_num: Dict[int, DBScene] = {}
    for sc in scenes:
        seen_num[int(sc.scene_number)] = sc

    items = []
    for num in sorted(seen_num.keys()):
        sc = seen_num[num]
        urls = by_scene.get(str(sc.id), {})
        items.append({
            "scene_id": str(sc.id),
            "scene_number": num,
            "duration": sc.duration,
            "narrative_beat": getattr(sc, "narrative_beat", None),
            "visual_prompt": sc.visual_prompt or sc.visual_description or "",
            "visual_description": sc.visual_description or "",
            "narration": sc.narration or "",
            "video_url": urls.get("video_url"),
            "image_url": urls.get("image_url"),
            "audio_url": urls.get("audio_url"),
        })

    return {
        "content_id": str(content.id),
        "title": content.title,
        "status": content.status,
        "final_video_url": final_video_url,
        "scenes": items,
    }


@router.patch("/{scene_number}", dependencies=[Depends(require_admin_api_key)])
async def update_scene_prompt(
    content_id: uuid.UUID,
    scene_number: int,
    req: ScenePromptUpdateRequest,
    db: AsyncSession = Depends(get_db),
):
    """Update a scene's visual_prompt (and optional narration) before regenerating."""
    res = await db.execute(
        select(DBScene)
        .filter(DBScene.content_id == content_id, DBScene.scene_number == scene_number)
        .order_by(DBScene.created_at.desc())
    )
    sc = res.scalars().first()
    if not sc:
        raise HTTPException(status_code=404, detail=f"Scene {scene_number} not found.")
    sc.visual_prompt = req.visual_prompt.strip()
    sc.visual_description = req.visual_prompt.strip()
    if req.narration is not None:
        sc.narration = req.narration.strip()
    await db.commit()
    await db.refresh(sc)
    return {
        "scene_number": sc.scene_number,
        "visual_prompt": sc.visual_prompt,
        "narration": sc.narration,
    }


@router.post("/merge", dependencies=[Depends(require_admin_api_key)])
async def merge_content_scenes(
    content_id: uuid.UUID,
    req: MergeScenesRequest = MergeScenesRequest(),
    db: AsyncSession = Depends(get_db),
):
    """Merge selected (or all) rendered scene clips for this content into a single final MP4."""
    from app.services.video_service import VideoService, probe_media_duration

    scenes = (
        await db.execute(select(DBScene).filter(DBScene.content_id == content_id).order_by(DBScene.scene_number))
    ).scalars().all()
    if not scenes:
        raise HTTPException(status_code=404, detail="No scenes found for this content.")

    assets = (
        await db.execute(
            select(DBAsset)
            .filter(DBAsset.content_id == content_id, DBAsset.asset_type == "scene_video")
            .order_by(DBAsset.created_at.desc())
        )
    ).scalars().all()
    latest_vid_by_scene: Dict[str, str] = {}
    for a in assets:
        if a.scene_id and a.path and os.path.isfile(a.path):
            latest_vid_by_scene.setdefault(str(a.scene_id), a.path)

    wanted = set(int(n) for n in req.scene_numbers) if req.scene_numbers else None
    seen_num: Dict[int, DBScene] = {}
    for sc in scenes:
        seen_num[int(sc.scene_number)] = sc

    clip_paths: List[str] = []
    for num in sorted(seen_num.keys()):
        if wanted is not None and num not in wanted:
            continue
        p = latest_vid_by_scene.get(str(seen_num[num].id))
        if p:
            clip_paths.append(p)

    if len(clip_paths) < 2:
        raise HTTPException(status_code=400, detail="Need at least 2 rendered scene clips to merge.")

    out_path = await asyncio.to_thread(VideoService().merge_videos, clip_paths)
    dur = probe_media_duration(out_path)
    db_asset = DBAsset(
        content_id=content_id,
        asset_type="video",
        path=out_path,
        filename=os.path.basename(out_path),
        mime_type="video/mp4",
        duration=dur or None,
        provider="ffmpeg-merge",
        model="local",
        status="completed",
    )
    db.add(db_asset)
    await db.commit()
    await db.refresh(db_asset)
    return {
        "url": f"/assets/videos/{os.path.basename(out_path)}",
        "filename": os.path.basename(out_path),
        "duration": round(dur, 2),
        "merged_scene_count": len(clip_paths),
    }
