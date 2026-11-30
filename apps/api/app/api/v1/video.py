from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from typing import List
import uuid

from app.db.database import get_db
from app.db.models import Scene as DBScene, Asset as DBAsset, Content as DBContent
from app.models.schemas import Asset
from app.agents.video import VideoAgent
from app.services.h3_service import H3MacService
from app.services.higgsfield_service import HiggsfieldVideoService
from app.services.wan_service import WanVideoService
from pydantic import BaseModel, Field

router = APIRouter()

@router.post("/generate", response_model=Asset)
async def generate_video(content_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    # 1. Fetch scenes for this content
    result = await db.execute(select(DBScene).filter(DBScene.content_id == content_id).order_by(DBScene.scene_number))
    scenes = result.scalars().all()
    
    if not scenes:
        raise HTTPException(status_code=400, detail="No scenes found for this content")
        
    agent = VideoAgent()
    scene_video_paths = []
    
    # 2. For each scene, find its image and audio, then create a scene video
    for scene in scenes:
        assets_res = await db.execute(select(DBAsset).filter(DBAsset.scene_id == scene.id))
        assets = assets_res.scalars().all()
        
        image_asset = next((a for a in assets if a.asset_type == "image"), None)
        audio_asset = next((a for a in assets if a.asset_type == "audio"), None)
        
        if not image_asset or not audio_asset:
            raise HTTPException(status_code=400, detail=f"Scene {scene.id} is missing image or audio asset")
            
        try:
            scene_vid_path = await agent.assemble_scene(image_asset.path, audio_asset.path, scene.onscreen_text)
            scene_video_paths.append(scene_vid_path)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Error rendering scene {scene.id}: {str(e)}")
            
    # 3. Concatenate all scene videos
    try:
        final_video_path = await agent.assemble_final(scene_video_paths)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error concatenating final video: {str(e)}")
        
    # 4. Save to DB
    db_asset = DBAsset(
        content_id=content_id,
        asset_type="video",
        path=final_video_path,
        mime_type="video/mp4",
        provider="ffmpeg",
        model="local"
    )
    db.add(db_asset)
    
    # Update content status
    content_result = await db.execute(select(DBContent).filter(DBContent.id == content_id))
    content = content_result.scalars().first()
    if content:
        content.status = "completed"
        db.add(content)
        
    await db.commit()
    await db.refresh(db_asset)
    
    return db_asset


class HiggsfieldGenerateRequest(BaseModel):
    content_id: uuid.UUID
    prompt: str = Field(min_length=1)
    duration: int = Field(default=5, ge=5, le=15)
    resolution: str = "2K"
    aspect_ratio: str = "auto"
    aigc_watermark: bool = False


@router.post("/higgsfield/generate", response_model=Asset)
async def generate_higgsfield_video(request: HiggsfieldGenerateRequest, db: AsyncSession = Depends(get_db)):
    """Generate a video through Higgsfield and persist the downloaded asset."""
    content_result = await db.execute(
        select(DBContent).filter(DBContent.id == request.content_id)
    )
    if not content_result.scalars().first():
        raise HTTPException(status_code=404, detail="Content not found")

    try:
        result = await HiggsfieldVideoService().generate(
            prompt=request.prompt,
            duration=request.duration,
            resolution=request.resolution,
            aspect_ratio=request.aspect_ratio,
            aigc_watermark=request.aigc_watermark,
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))

    asset = DBAsset(
        content_id=request.content_id,
        asset_type="video",
        path=result["path"],
        mime_type="video/mp4",
        provider="higgsfield",
        model=result["model"],
        prompt=request.prompt,
        duration=float(result["duration"]),
        metadata_json={
            "resolution": result["resolution"],
            "aspect_ratio": result["aspect_ratio"],
            "aigc_watermark": request.aigc_watermark,
            "source_url": result["source_url"],
        },
    )
    db.add(asset)
    await db.commit()
    await db.refresh(asset)
    return asset


class H3GenerateRequest(BaseModel):
    content_id: uuid.UUID
    prompt: str = Field(min_length=1)
    width: int = 640
    height: int = 384
    seconds: float = 5.0
    steps: int = 16
    seed: int = 21
    audio: bool = True


@router.post("/h3/generate", response_model=Asset)
async def generate_h3_video(request: H3GenerateRequest, db: AsyncSession = Depends(get_db)):
    """Minimal Apple-Silicon H3 smoke-test endpoint.

    This path is intentionally separate from the normal scene compositor until
    H3 generation is validated on the developer's 16 GB MacBook Air.
    """
    content_result = await db.execute(
        select(DBContent).filter(DBContent.id == request.content_id)
    )
    content = content_result.scalars().first()
    if not content:
        raise HTTPException(status_code=404, detail="Content not found")

    try:
        path = await H3MacService().generate(
            prompt=request.prompt,
            width=request.width,
            height=request.height,
            seconds=request.seconds,
            steps=request.steps,
            seed=request.seed,
            audio=request.audio,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    asset = DBAsset(
        content_id=request.content_id,
        asset_type="video",
        path=path,
        mime_type="video/mp4",
        provider="h3",
        model="minimax-h3",
        metadata_json={
            "width": request.width,
            "height": request.height,
            "seconds": request.seconds,
            "steps": request.steps,
            "audio": request.audio,
            "backend": "minimax-h3-stream-mac",
        },
    )
    db.add(asset)
    await db.commit()
    await db.refresh(asset)
    return asset


class WanGenerateRequest(BaseModel):
    content_id: uuid.UUID
    prompt: str = Field(min_length=1)
    duration: float = Field(default=5.0, ge=1.0, le=10.0)
    aspect_ratio: str = "9:16"
    seed: int = 42


@router.post("/wan/generate", response_model=Asset)
async def generate_wan_video(request: WanGenerateRequest, db: AsyncSession = Depends(get_db)):
    """Generate a local CUDA video clip using Wan2.2-TI2V-5B-Diffusers."""
    content_result = await db.execute(
        select(DBContent).filter(DBContent.id == request.content_id)
    )
    if not content_result.scalars().first():
        raise HTTPException(status_code=404, detail="Content not found")

    service = WanVideoService()
    try:
        result = await service.generate(
            prompt=request.prompt,
            duration=request.duration,
            aspect_ratio=request.aspect_ratio,
            seed=request.seed,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        service.unload()

    asset = DBAsset(
        content_id=request.content_id,
        asset_type="video",
        path=result["path"],
        mime_type="video/mp4",
        provider="wan-diffusers",
        model=result["model"],
        prompt=request.prompt,
        duration=float(result["duration"]),
        metadata_json={
            "width": result["width"],
            "height": result["height"],
            "num_frames": result["num_frames"],
            "fps": result["fps"],
            "aspect_ratio": result["aspect_ratio"],
        },
    )
    db.add(asset)
    await db.commit()
    await db.refresh(asset)
    return asset
