import asyncio
import os
import uuid
from typing import List, Literal
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.security import require_admin_api_key
from app.services.video_service import VideoService, probe_media_duration

router = APIRouter()

ALLOWED_VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
MAX_VIDEO_UPLOAD_BYTES = 250 * 1024 * 1024  # 250 MB


class VideoOverlayRequest(BaseModel):
    source_video_url: str = Field(min_length=1)
    quote_text: str = Field(default="")
    channel_name: str = Field(default="")
    caption_style: Literal["quote_minimal", "kinetic"] = "quote_minimal"


def _resolve_asset_path(asset_url: str) -> str:
    """Resolve an /assets/... URL safely inside settings.ASSETS_DIR."""
    clean = (asset_url or "").strip().split("?", 1)[0].split("#", 1)[0]
    if clean.startswith("/assets/"):
        rel = clean[len("/assets/"):]
    elif clean.startswith("assets/"):
        rel = clean[len("assets/"):]
    else:
        raise HTTPException(status_code=400, detail="source_video_url must be a local /assets/... path.")

    assets_root = os.path.realpath(settings.ASSETS_DIR)
    candidate = os.path.realpath(os.path.join(assets_root, rel.lstrip("/\\")))
    if candidate != assets_root and not candidate.startswith(assets_root + os.sep):
        raise HTTPException(status_code=400, detail="Invalid asset path.")
    return candidate


@router.post("/upload", dependencies=[Depends(require_admin_api_key)])
async def upload_overlay_video(
    request: Request,
    filename: str = Query(default="video.mp4"),
):
    """Upload a local video file for quote & channel name overlay."""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in ALLOWED_VIDEO_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported video format '{ext or 'unknown'}'. Allowed: {', '.join(sorted(ALLOWED_VIDEO_EXTS))}.",
        )

    raw = await request.body()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded video file is empty.")
    if len(raw) > MAX_VIDEO_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Video exceeds 250 MB upload limit.")

    uploads_dir = os.path.join(settings.ASSETS_DIR, "uploads")
    os.makedirs(uploads_dir, exist_ok=True)
    saved_name = f"overlay_src_{uuid.uuid4().hex[:10]}{ext}"
    out_path = os.path.join(uploads_dir, saved_name)
    with open(out_path, "wb") as f:
        f.write(raw)

    dur = probe_media_duration(out_path)
    if dur <= 0:
        try:
            os.remove(out_path)
        except OSError:
            pass
        raise HTTPException(status_code=400, detail="Uploaded file is not a valid readable video.")

    return {
        "url": f"/assets/uploads/{saved_name}",
        "filename": saved_name,
        "duration": round(dur, 2),
    }


@router.post("/apply", dependencies=[Depends(require_admin_api_key)])
async def apply_video_overlay(req: VideoOverlayRequest):
    """Burn a quote and channel name/handle onto an existing video."""
    if not req.quote_text.strip() and not req.channel_name.strip():
        raise HTTPException(status_code=400, detail="Provide a quote, a channel name, or both.")

    src_path = _resolve_asset_path(req.source_video_url)
    if not os.path.isfile(src_path):
        raise HTTPException(status_code=404, detail="Source video file not found.")

    try:
        out_path = await asyncio.to_thread(
            VideoService().overlay_quote_and_handle,
            src_path,
            req.quote_text,
            req.channel_name,
            req.caption_style,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    out_name = os.path.basename(out_path)
    return {
        "url": f"/assets/videos/{out_name}",
        "filename": out_name,
    }


class VideoMergeRequest(BaseModel):
    source_video_urls: List[str] = Field(min_length=2)


@router.post("/merge", dependencies=[Depends(require_admin_api_key)])
async def merge_videos_endpoint(req: VideoMergeRequest):
    """Merge 2 or more existing/uploaded videos into a single normalized MP4."""
    src_paths = [_resolve_asset_path(u) for u in req.source_video_urls]
    for p in src_paths:
        if not os.path.isfile(p):
            raise HTTPException(status_code=404, detail=f"Source video file not found: {os.path.basename(p)}")

    try:
        out_path = await asyncio.to_thread(VideoService().merge_videos, src_paths)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    out_name = os.path.basename(out_path)
    dur = probe_media_duration(out_path)
    return {
        "url": f"/assets/videos/{out_name}",
        "filename": out_name,
        "duration": round(dur, 2),
    }

