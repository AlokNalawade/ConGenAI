"""Optional Drama Series Studio API: Story Bible, Character/Location/Prop Sheets, Episode Director, ComfyUI Render, and HITL Approvals."""

import os
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.logging import log_manager
from app.core.security import require_admin_api_key

from app.db.database import get_db
from app.db.models import DramaEpisode as DBDramaEpisode, DramaSeries as DBDramaSeries
from app.services.drama_series_service import DramaSeriesService

router = APIRouter()


class SeriesCreateRequest(BaseModel):
    premise: str = Field(..., min_length=5)
    style_theme: str = Field(default="K-pop / Modern K-Drama")
    episode_count: int = Field(default=5, ge=1, le=20)
    episode_duration: int = Field(default=45, ge=15, le=180)
    cooldown_seconds: int = Field(default=90, ge=0, le=300)
    enable_tts: bool = Field(default=True)
    enable_subtitles: bool = Field(default=True)
    enable_music: bool = Field(default=True)
    comfyui_path: Optional[str] = Field(default=None)


class BibleUpdateRequest(BaseModel):
    title: Optional[str] = None
    story_bible: Dict[str, Any]
    approve: bool = False


class CharacterSheetGenRequest(BaseModel):
    character_index: Optional[int] = None
    sheet_prompt: Optional[str] = None


class EpisodeScriptUpdateRequest(BaseModel):
    script_json: Dict[str, Any]
    locations_json: Optional[List[Dict[str, Any]]] = None
    props_json: Optional[List[Dict[str, Any]]] = None
    approve: bool = False


class EpisodeSheetGenRequest(BaseModel):
    kind: str = Field(..., pattern="^(location|prop)$")
    item_index: Optional[int] = None
    prompt: Optional[str] = None


class EpisodeSheetApproveRequest(BaseModel):
    kind: str = Field(..., pattern="^(location|prop)$")
    item_index: int = Field(..., ge=0)


class EpisodeRenderRequest(BaseModel):
    scene_numbers: Optional[List[int]] = None
    edited_prompt: Optional[str] = None


class NewSeasonRequest(BaseModel):
    episode_count: int = Field(default=4, ge=1, le=20)
    season_premise: Optional[str] = None


def _serialize_episode(ep: DBDramaEpisode) -> Dict[str, Any]:
    return {
        "id": str(ep.id),
        "series_id": str(ep.series_id),
        "season_number": int(getattr(ep, "season_number", 1) or 1),
        "episode_number": ep.episode_number,
        "title": ep.title,
        "synopsis": ep.synopsis,
        "cliffhanger": ep.cliffhanger,
        "status": ep.status,
        "script_json": ep.script_json or {},
        "locations_json": ep.locations_json or [],
        "props_json": ep.props_json or [],
        "final_video_path": ep.final_video_path,
        "error": ep.error,
        "created_at": ep.created_at.isoformat() if ep.created_at else None,
    }


def _serialize_series(s: DBDramaSeries) -> Dict[str, Any]:
    eps = sorted(list(s.episodes or []), key=lambda e: (int(getattr(e, "season_number", 1) or 1), e.episode_number))
    return {
        "id": str(s.id),
        "title": s.title,
        "premise": s.premise,
        "style_theme": s.style_theme,
        "episode_count": s.episode_count,
        "episode_duration": s.episode_duration,
        "cooldown_seconds": s.cooldown_seconds,
        "enable_tts": bool(s.enable_tts),
        "enable_subtitles": bool(s.enable_subtitles),
        "enable_music": bool(s.enable_music),
        "comfyui_path": s.comfyui_path,
        "story_bible": s.story_bible or {},
        "status": s.status,
        "created_at": s.created_at.isoformat() if s.created_at else None,
        "episodes": [_serialize_episode(e) for e in eps],
    }


async def _get_series_or_404(db: AsyncSession, series_id: str) -> DBDramaSeries:
    try:
        sid = uuid.UUID(series_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid series_id") from exc
    res = await db.execute(
        select(DBDramaSeries)
        .options(selectinload(DBDramaSeries.episodes))
        .execution_options(populate_existing=True)
        .filter(DBDramaSeries.id == sid)
    )
    series = res.scalars().first()
    if not series:
        raise HTTPException(status_code=404, detail="Drama series not found")
    return series


async def _get_episode_or_404(
    db: AsyncSession, series_id: str, ep_num: int, season: int = 1
) -> tuple[DBDramaSeries, DBDramaEpisode]:
    series = await _get_series_or_404(db, series_id)
    ep = next(
        (e for e in (series.episodes or []) if int(getattr(e, "season_number", 1) or 1) == season and e.episode_number == ep_num),
        None,
    )
    if not ep:
        raise HTTPException(status_code=404, detail=f"Season {season} Episode {ep_num} not found in series")
    return series, ep


@router.get("/")
async def list_series(db: AsyncSession = Depends(get_db)):
    res = await db.execute(
        select(DBDramaSeries)
        .options(selectinload(DBDramaSeries.episodes))
        .order_by(DBDramaSeries.created_at.desc())
    )
    return [_serialize_series(s) for s in res.scalars().all()]


@router.post("/", dependencies=[Depends(require_admin_api_key)])
async def create_series(req: SeriesCreateRequest, db: AsyncSession = Depends(get_db)):
    svc = DramaSeriesService()
    bible = await svc.generate_series_bible(
        premise=req.premise,
        style_theme=req.style_theme,
        episode_count=req.episode_count,
        episode_duration=req.episode_duration,
    )
    series = DBDramaSeries(
        title=bible.get("title") or req.premise[:60],
        premise=req.premise,
        style_theme=req.style_theme,
        episode_count=req.episode_count,
        episode_duration=req.episode_duration,
        cooldown_seconds=req.cooldown_seconds,
        enable_tts=1 if req.enable_tts else 0,
        enable_subtitles=1 if req.enable_subtitles else 0,
        enable_music=1 if req.enable_music else 0,
        comfyui_path=(req.comfyui_path or "").strip() or None,
        story_bible=bible,
        status="bible_review",
    )
    db.add(series)
    await db.flush()

    for outline in bible.get("episodes_outline") or []:
        db.add(
            DBDramaEpisode(
                series_id=series.id,
                season_number=1,
                episode_number=int(outline.get("episode_number") or 1),
                title=str(outline.get("title") or "Untitled Episode"),
                synopsis=str(outline.get("synopsis") or ""),
                cliffhanger=str(outline.get("cliffhanger") or ""),
                status="pending",
            )
        )
    await db.commit()
    return _serialize_series(await _get_series_or_404(db, str(series.id)))


@router.delete("/", dependencies=[Depends(require_admin_api_key)])
async def delete_all_series(db: AsyncSession = Depends(get_db)):
    """Delete all Drama Series, their episodes, and generated media files inside ASSETS_DIR."""
    from app.api.v1.content import _remove_generated_file

    res = await db.execute(select(DBDramaSeries).options(selectinload(DBDramaSeries.episodes)))
    all_series = res.scalars().all()
    if not all_series:
        return {"status": "deleted", "deleted_series": 0, "deleted_files": 0}

    paths: set[str] = set()
    for s in all_series:
        for ch in ((s.story_bible or {}).get("characters") or []):
            if isinstance(ch, dict) and ch.get("image_path"):
                paths.add(str(ch["image_path"]))
        for ep in (s.episodes or []):
            if ep.final_video_path:
                paths.add(str(ep.final_video_path))
            for item in list(ep.locations_json or []) + list(ep.props_json or []):
                if isinstance(item, dict) and item.get("image_path"):
                    paths.add(str(item["image_path"]))
            for sc in ((ep.script_json or {}).get("scenes") or []):
                if isinstance(sc, dict):
                    for k in ("video_path", "audio_path", "keyframe_path"):
                        if sc.get(k):
                            paths.add(str(sc[k]))

    count = len(all_series)
    for s in all_series:
        await db.delete(s)
    await db.commit()

    deleted_files = sum(1 for p in paths if _remove_generated_file(p))
    return {"status": "deleted", "deleted_series": count, "deleted_files": deleted_files}


@router.delete("/{series_id}", dependencies=[Depends(require_admin_api_key)])
async def delete_series(series_id: str, db: AsyncSession = Depends(get_db)):
    series = await _get_series_or_404(db, series_id)
    await db.delete(series)
    await db.commit()
    return {"status": "deleted", "series_id": series_id}


@router.put("/{series_id}/bible", dependencies=[Depends(require_admin_api_key)])
async def update_and_approve_bible(series_id: str, req: BibleUpdateRequest, db: AsyncSession = Depends(get_db)):
    series = await _get_series_or_404(db, series_id)
    if req.title and req.title.strip():
        series.title = req.title.strip()
    series.story_bible = req.story_bible
    if req.approve:
        series.status = "sheets_review"
    # Sync episode titles/synopses from edited outline
    outline_map = {
        int(o.get("episode_number") or 0): o
        for o in (req.story_bible.get("episodes_outline") or [])
        if isinstance(o, dict)
    }
    for ep in series.episodes or []:
        if ep.episode_number in outline_map:
            o = outline_map[ep.episode_number]
            ep.title = str(o.get("title") or ep.title)
            ep.synopsis = str(o.get("synopsis") or ep.synopsis)
            ep.cliffhanger = str(o.get("cliffhanger") or ep.cliffhanger)
    await db.commit()
    return _serialize_series(await _get_series_or_404(db, series_id))


@router.post("/{series_id}/character-sheets", dependencies=[Depends(require_admin_api_key)])
async def generate_character_sheets(series_id: str, req: CharacterSheetGenRequest, db: AsyncSession = Depends(get_db)):
    series = await _get_series_or_404(db, series_id)
    bible = dict(series.story_bible or {})
    chars = [dict(c) for c in (bible.get("characters") or [])]
    if req.character_index is not None and req.sheet_prompt is not None:
        if 0 <= req.character_index < len(chars):
            chars[req.character_index]["sheet_prompt"] = req.sheet_prompt.strip()
            bible["characters"] = chars
    svc = DramaSeriesService()
    try:
        updated_bible = await svc.generate_character_sheets(
            bible,
            comfyui_path=series.comfyui_path,
            character_index=req.character_index,
            cooldown_seconds=min(5, int(series.cooldown_seconds or 0)),
        )
    except TimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail=f"Character sheet generation timed out (ComfyUI may still be busy rendering another job): {exc}",
        ) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Character sheet error: {exc}") from exc
    series.story_bible = updated_bible
    await db.commit()
    return _serialize_series(await _get_series_or_404(db, series_id))


@router.post("/{series_id}/character-sheets/{idx}/approve", dependencies=[Depends(require_admin_api_key)])
async def approve_character_sheet(series_id: str, idx: int, db: AsyncSession = Depends(get_db)):
    series = await _get_series_or_404(db, series_id)
    bible = dict(series.story_bible or {})
    chars = [dict(c) for c in (bible.get("characters") or [])]
    if idx < 0 or idx >= len(chars):
        raise HTTPException(status_code=404, detail="Character index out of range")
    chars[idx]["approved"] = True
    bible["characters"] = chars
    series.story_bible = bible
    if chars and all(bool(c.get("approved")) for c in chars):
        series.status = "approved"
    await db.commit()
    return _serialize_series(await _get_series_or_404(db, series_id))


@router.post("/{series_id}/seasons", dependencies=[Depends(require_admin_api_key)])
async def create_next_season(series_id: str, req: NewSeasonRequest, db: AsyncSession = Depends(get_db)):
    series = await _get_series_or_404(db, series_id)
    existing_seasons = [int(getattr(e, "season_number", 1) or 1) for e in (series.episodes or [])]
    next_season = (max(existing_seasons) if existing_seasons else 0) + 1
    svc = DramaSeriesService()
    season_data = await svc.generate_next_season_outline(
        series_title=series.title,
        premise=series.premise,
        style_theme=series.style_theme or "K-Drama",
        story_bible=series.story_bible or {},
        next_season_number=next_season,
        episode_count=req.episode_count,
        episode_duration=int(series.episode_duration or 45),
        season_premise=req.season_premise,
    )
    bible = dict(series.story_bible or {})
    seasons_list = list(bible.get("seasons") or [{"season_number": 1, "title": "Season 1", "arc": bible.get("logline") or series.premise}])
    seasons_list.append({
        "season_number": next_season,
        "title": season_data["title"],
        "arc": season_data["arc"],
    })
    bible["seasons"] = seasons_list
    outlines = list(bible.get("episodes_outline") or []) + list(season_data.get("episodes_outline") or [])
    bible["episodes_outline"] = outlines
    series.story_bible = bible

    for outline in season_data.get("episodes_outline") or []:
        db.add(
            DBDramaEpisode(
                series_id=series.id,
                season_number=next_season,
                episode_number=int(outline.get("episode_number") or 1),
                title=str(outline.get("title") or f"S{next_season} Episode"),
                synopsis=str(outline.get("synopsis") or ""),
                cliffhanger=str(outline.get("cliffhanger") or ""),
                status="pending",
            )
        )
    await db.commit()
    return _serialize_series(await _get_series_or_404(db, series_id))


@router.post("/{series_id}/episodes/{ep_num}/plan", dependencies=[Depends(require_admin_api_key)])
async def plan_episode(series_id: str, ep_num: int, season: int = 1, db: AsyncSession = Depends(get_db)):
    series, ep = await _get_episode_or_404(db, series_id, ep_num, season=season)
    svc = DramaSeriesService()
    plan = await svc.generate_episode_plan(
        series_title=series.title,
        style_theme=series.style_theme or "K-Drama",
        episode_duration=int(series.episode_duration or 45),
        story_bible=series.story_bible or {},
        episode_number=ep.episode_number,
        episode_title=ep.title,
        episode_synopsis=ep.synopsis or series.premise,
        episode_cliffhanger=ep.cliffhanger or "",
    )
    ep.locations_json = plan["locations"]
    ep.props_json = plan["props"]
    ep.script_json = plan["script_json"]
    ep.status = "script_review"
    ep.error = None
    await db.commit()
    return _serialize_episode(ep)


@router.put("/{series_id}/episodes/{ep_num}/script", dependencies=[Depends(require_admin_api_key)])
async def update_and_approve_episode_script(
    series_id: str,
    ep_num: int,
    req: EpisodeScriptUpdateRequest,
    season: int = 1,
    db: AsyncSession = Depends(get_db),
):
    _, ep = await _get_episode_or_404(db, series_id, ep_num, season=season)
    ep.script_json = req.script_json
    if req.locations_json is not None:
        ep.locations_json = req.locations_json
    if req.props_json is not None:
        ep.props_json = req.props_json
    if req.approve:
        ep.status = "sheets_review"
    await db.commit()
    return _serialize_episode(ep)


@router.post("/{series_id}/episodes/{ep_num}/sheets", dependencies=[Depends(require_admin_api_key)])
async def generate_episode_sheets(
    series_id: str,
    ep_num: int,
    req: EpisodeSheetGenRequest,
    season: int = 1,
    db: AsyncSession = Depends(get_db),
):
    series, ep = await _get_episode_or_404(db, series_id, ep_num, season=season)
    items = list(ep.locations_json or []) if req.kind == "location" else list(ep.props_json or [])
    if req.item_index is not None and req.prompt is not None and 0 <= req.item_index < len(items):
        items[req.item_index] = {**dict(items[req.item_index]), "prompt": req.prompt.strip()}
    svc = DramaSeriesService()
    try:
        updated = await svc.generate_episode_sheets(
            items,
            kind=req.kind,
            comfyui_path=series.comfyui_path,
            item_index=req.item_index,
            cooldown_seconds=min(15, int(series.cooldown_seconds or 0)),
        )
    except TimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail=f"Episode {req.kind} sheet generation timed out (ComfyUI may still be busy): {exc}",
        ) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Episode {req.kind} sheet error: {exc}") from exc
    if req.kind == "location":
        ep.locations_json = updated
    else:
        ep.props_json = updated
    await db.commit()
    return _serialize_episode(ep)


@router.post("/{series_id}/episodes/{ep_num}/sheets/approve", dependencies=[Depends(require_admin_api_key)])
async def approve_episode_sheet(
    series_id: str,
    ep_num: int,
    req: EpisodeSheetApproveRequest,
    season: int = 1,
    db: AsyncSession = Depends(get_db),
):
    _, ep = await _get_episode_or_404(db, series_id, ep_num, season=season)
    items = [dict(x) for x in (ep.locations_json or [] if req.kind == "location" else ep.props_json or [])]
    if req.item_index < 0 or req.item_index >= len(items):
        raise HTTPException(status_code=404, detail="Sheet index out of range")
    items[req.item_index]["approved"] = True
    if req.kind == "location":
        ep.locations_json = items
    else:
        ep.props_json = items
    all_locs = all(bool(x.get("approved")) for x in (ep.locations_json or []))
    all_props = all(bool(x.get("approved")) for x in (ep.props_json or []))
    if all_locs and all_props:
        ep.status = "scenes_review"
    await db.commit()
    return _serialize_episode(ep)


@router.post("/{series_id}/episodes/{ep_num}/render", dependencies=[Depends(require_admin_api_key)])
async def render_episode(series_id: str, ep_num: int, req: EpisodeRenderRequest, season: int = 1, db: AsyncSession = Depends(get_db)):
    series, ep = await _get_episode_or_404(db, series_id, ep_num, season=season)
    if ep.status not in {"scenes_review", "rendering", "clips_review", "completed"}:
        raise HTTPException(
            status_code=409,
            detail="Episode script and location/prop sheets must be approved before rendering scenes.",
        )
    unapproved_sheets = [
        item.get("name")
        for item in list(ep.locations_json or []) + list(ep.props_json or [])
        if isinstance(item, dict) and not item.get("approved")
    ]
    if unapproved_sheets:
        raise HTTPException(
            status_code=409,
            detail=f"Approve all location/prop sheets before rendering: {', '.join(str(x) for x in unapproved_sheets)}",
        )
    if req.scene_numbers and req.edited_prompt and len(req.scene_numbers) == 1:
        target_sc = int(req.scene_numbers[0])
        sc_json = dict(ep.script_json or {})
        scenes = [dict(s) for s in (sc_json.get("scenes") or [])]
        for sc in scenes:
            if int(sc.get("scene_number") or 0) == target_sc:
                sc["visual_prompt"] = req.edited_prompt.strip()
        sc_json["scenes"] = scenes
        ep.script_json = sc_json

    ep.status = "rendering"
    ep.error = None
    await db.commit()

    svc = DramaSeriesService()
    async def _save_scene_progress(updated_scenes: List[Dict[str, Any]]) -> None:
        ep.script_json = {"scenes": updated_scenes}
        await db.commit()

    try:
        updated_script = await svc.render_episode_scenes(
            series_cfg={
                "style_theme": series.style_theme,
                "comfyui_path": series.comfyui_path,
                "cooldown_seconds": series.cooldown_seconds,
                "enable_tts": bool(series.enable_tts),
                "enable_subtitles": bool(series.enable_subtitles),
            },
            story_bible=series.story_bible or {},
            episode_data={
                "script_json": ep.script_json or {},
                "locations_json": ep.locations_json or [],
                "props_json": ep.props_json or [],
            },
            scene_numbers=req.scene_numbers,
            on_scene_complete=_save_scene_progress,
        )
        ep.script_json = updated_script
        ep.status = "clips_review"
        await db.commit()
        return _serialize_episode(ep)
    except Exception as exc:
        ep.status = "failed"
        ep.error = str(exc)
        await db.commit()
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/{series_id}/episodes/{ep_num}/scenes/{scene_number}/approve", dependencies=[Depends(require_admin_api_key)])
async def approve_episode_scene(series_id: str, ep_num: int, scene_number: int, season: int = 1, db: AsyncSession = Depends(get_db)):
    _, ep = await _get_episode_or_404(db, series_id, ep_num, season=season)
    sc_json = dict(ep.script_json or {})
    scenes = [dict(s) for s in (sc_json.get("scenes") or [])]
    found = False
    for sc in scenes:
        if int(sc.get("scene_number") or 0) == scene_number:
            sc["approved"] = True
            found = True
    if not found:
        raise HTTPException(status_code=404, detail=f"Scene {scene_number} not found")
    sc_json["scenes"] = scenes
    ep.script_json = sc_json
    await db.commit()
    return _serialize_episode(ep)


@router.post("/{series_id}/episodes/{ep_num}/assemble", dependencies=[Depends(require_admin_api_key)])
async def assemble_episode(series_id: str, ep_num: int, season: int = 1, db: AsyncSession = Depends(get_db)):
    series, ep = await _get_episode_or_404(db, series_id, ep_num, season=season)
    scenes = [s for s in ((ep.script_json or {}).get("scenes") or []) if isinstance(s, dict)]
    rendered = [s for s in scenes if str(s.get("video_path") or "").strip()]
    if not rendered:
        raise HTTPException(status_code=409, detail="Render episode scenes before assembling.")
    unapproved_scenes = [str(s.get("scene_number")) for s in rendered if not s.get("approved")]
    if unapproved_scenes:
        raise HTTPException(
            status_code=409,
            detail=f"Approve all rendered scenes before assembly (unapproved: {', '.join(unapproved_scenes)}).",
        )
    ep.status = "assembling"
    await db.commit()
    svc = DramaSeriesService()
    try:
        final_path = await svc.assemble_episode(
            series_cfg={
                "title": series.title,
                "style_theme": series.style_theme,
                "comfyui_path": series.comfyui_path,
                "enable_tts": bool(series.enable_tts),
                "enable_music": bool(series.enable_music),
            },
            episode_data={
                "title": ep.title,
                "script_json": ep.script_json or {},
            },
        )
        ep.final_video_path = final_path
        ep.status = "completed"
        await db.commit()
        return _serialize_episode(ep)
    except Exception as exc:
        ep.status = "failed"
        ep.error = str(exc)
        await db.commit()
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/{series_id}/episodes/{ep_num}/run-e2e", dependencies=[Depends(require_admin_api_key)])
async def run_episode_end_to_end(series_id: str, ep_num: int, season: int = 1, db: AsyncSession = Depends(get_db)):
    """Run Plan -> Location/Prop Sheets -> ComfyUI Render (with cooldown) -> Assemble when explicitly enabled."""
    if not getattr(settings, "ALLOW_DRAMA_AUTO_E2E", False):
        raise HTTPException(
            status_code=403,
            detail="Automatic one-click Drama E2E is disabled (ALLOW_DRAMA_AUTO_E2E=False). Use step-by-step HITL approvals or enable ALLOW_DRAMA_AUTO_E2E=true.",
        )
    series, ep = await _get_episode_or_404(db, series_id, ep_num, season=season)
    svc = DramaSeriesService()

    async def _save_scene_progress(updated_scenes: List[Dict[str, Any]]) -> None:
        ep.script_json = {"scenes": updated_scenes}
        await db.commit()

    try:
        # 1. Plan if not already planned
        if not ((ep.script_json or {}).get("scenes")):
            plan = await svc.generate_episode_plan(
                series_title=series.title,
                style_theme=series.style_theme or "K-Drama",
                episode_duration=int(series.episode_duration or 45),
                story_bible=series.story_bible or {},
                episode_number=ep.episode_number,
                episode_title=ep.title,
                episode_synopsis=ep.synopsis or series.premise,
                episode_cliffhanger=ep.cliffhanger or "",
            )
            ep.locations_json = plan["locations"]
            ep.props_json = plan["props"]
            ep.script_json = plan["script_json"]
            ep.status = "sheets_review"
            ep.error = None
            await db.commit()

        # 2. Generate any missing location & prop sheets
        generated_sheets = False
        sheet_cd = min(15, int(series.cooldown_seconds or 0))
        locs = list(ep.locations_json or [])
        if any(not str(l.get("image_path") or "").strip() for l in locs):
            ep.locations_json = await svc.generate_episode_sheets(
                locs,
                kind="location",
                comfyui_path=series.comfyui_path,
                cooldown_seconds=sheet_cd,
            )
            await db.commit()
            generated_sheets = True

        props = list(ep.props_json or [])
        if any(not str(p.get("image_path") or "").strip() for p in props):
            ep.props_json = await svc.generate_episode_sheets(
                props,
                kind="prop",
                comfyui_path=series.comfyui_path,
                cooldown_seconds=sheet_cd,
            )
            await db.commit()
            generated_sheets = True

        if generated_sheets and int(series.cooldown_seconds or 0) > 0 and not os.getenv("TESTING"):
            import asyncio as _asyncio
            stage_cd = min(30, int(series.cooldown_seconds or 90))
            await log_manager.broadcast(
                f"❄️ [DramaSeries] Cooling GPU for {stage_cd}s between sheet generation and video rendering...",
                agent="DramaRender",
            )
            await _asyncio.sleep(stage_cd)

        # 3. Render any missing scenes in ComfyUI
        ep.status = "rendering"
        ep.error = None
        await db.commit()
        ep.script_json = await svc.render_episode_scenes(
            series_cfg={
                "style_theme": series.style_theme,
                "comfyui_path": series.comfyui_path,
                "cooldown_seconds": series.cooldown_seconds,
                "enable_tts": bool(series.enable_tts),
                "enable_subtitles": bool(series.enable_subtitles),
            },
            story_bible=series.story_bible or {},
            episode_data={
                "script_json": ep.script_json or {},
                "locations_json": ep.locations_json or [],
                "props_json": ep.props_json or [],
            },
            on_scene_complete=_save_scene_progress,
        )
        await db.commit()

        # 4. Assemble final episode
        ep.status = "assembling"
        await db.commit()
        final_path = await svc.assemble_episode(
            series_cfg={
                "title": series.title,
                "style_theme": series.style_theme,
                "comfyui_path": series.comfyui_path,
                "enable_tts": bool(series.enable_tts),
                "enable_music": bool(series.enable_music),
            },
            episode_data={
                "title": ep.title,
                "script_json": ep.script_json or {},
            },
        )
        ep.final_video_path = final_path
        ep.status = "completed"
        await db.commit()
        return _serialize_episode(ep)
    except Exception as exc:
        ep.status = "failed"
        ep.error = str(exc)
        await db.commit()
        raise HTTPException(status_code=500, detail=str(exc)) from exc
