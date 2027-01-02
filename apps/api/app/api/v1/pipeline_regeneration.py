"""
Pipeline regeneration and stage-level rerun endpoints.

Implements concurrency guards against racing jobs (409 Conflict)
and full lineage tracking (parent_run_id, run_type, reason).
"""
import os
import uuid
from typing import Dict, List, Optional, Literal
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import delete, update, or_, and_
from sqlalchemy.orm.attributes import flag_modified

from app.db.database import get_db
from app.db.models import (
    Content as DBContent,
    PipelineRun as DBPipelineRun,
    Research as DBResearch,
    Strategy as DBStrategy,
    Script as DBScript,
    Scene as DBScene,
    Asset as DBAsset,
)
from app.workflows.workflow_state import WorkflowState, update_workflow_state
from app.workflows.worker import job_manager

router = APIRouter()


async def _delete_assets_and_files(db: AsyncSession, *where_clauses) -> None:
    """Delete matching DBAsset rows and remove their underlying files safely."""
    rows = (await db.execute(select(DBAsset).where(*where_clauses))).scalars().all()
    for asset in rows:
        if asset.path and os.path.isfile(asset.path):
            try:
                os.remove(asset.path)
            except OSError:
                pass
    await db.execute(delete(DBAsset).where(*where_clauses))


def _bump_seed_offset(content: DBContent, scene_number: Optional[int] = None) -> int:
    """Advance diffusion seed offset so visual regeneration renders a fresh variation."""
    meta = dict(content.metadata_json or {})
    if scene_number is not None:
        sc_map = dict(meta.get("scene_seed_offsets") or {})
        key = str(int(scene_number))
        next_val = int(sc_map.get(key) or 0) + 1000
        sc_map[key] = next_val
        meta["scene_seed_offsets"] = sc_map
    else:
        next_val = int(meta.get("seed_offset") or 0) + 1000
        meta["seed_offset"] = next_val
    content.metadata_json = meta
    flag_modified(content, "metadata_json")
    return next_val


_STAGE_CLEAR_MAP = {
    "research": ["research", "strategy", "script", "scenes", "assets"],
    "strategy": ["strategy", "script", "scenes", "assets"],
    "script": ["script", "scenes", "assets"],
    "scenes": ["scenes", "assets"],
    "media": ["assets_media"],  # image, audio, video, scene_video, subtitle
    "render": ["assets_video"],  # scene_video + final composite video
}

_STAGE_TO_WORKFLOW_STATE = {
    "research": WorkflowState.RESEARCH,
    "strategy": WorkflowState.STRATEGY,
    "script": WorkflowState.SCRIPT,
    "scenes": WorkflowState.SCENES,
    "media": WorkflowState.ASSETS,
    "render": WorkflowState.RENDER,
}


class RegenerateBody(BaseModel):
    mode: Literal["full", "visuals", "scene"] = Field(
        default="full",
        description=(
            "'full'    — Start a completely new pipeline run with lineage. "
            "All stages are re-run from scratch.\n"
            "'visuals' — Keep approved script and scene plan. Only regenerate "
            "images, audio, and video.\n"
            "'scene'   — Keep approved script and other scenes. Only regenerate "
            "a specific scene's media assets."
        ),
    )
    scene_number: Optional[int] = Field(
        default=None,
        description="Scene number to regenerate when mode is 'scene'.",
    )
    scene_numbers: Optional[List[int]] = Field(
        default=None,
        description="Multiple scene numbers to regenerate when mode is 'scene'.",
    )
    prompt_overrides: Optional[Dict[int, str]] = Field(
        default=None,
        description="Optional map of scene_number -> new visual_prompt.",
    )
    reason: Optional[str] = Field(
        default=None,
        description="Optional reason or feedback for why this regeneration was requested.",
    )


@router.post("/regenerate", status_code=status.HTTP_202_ACCEPTED)
async def regenerate_content(
    content_id: uuid.UUID,
    body: Optional[RegenerateBody] = None,
    db: AsyncSession = Depends(get_db),
):
    """
    Regenerate a content item with race condition guards and lineage tracking.
    """
    result = await db.execute(select(DBContent).filter(DBContent.id == content_id))
    content = result.scalars().first()
    if not content:
        raise HTTPException(status_code=404, detail="Content not found")

    # Finding #1 Guard: Reject if an active job is already queued or running
    active_job = await job_manager.get_active_job_by_content(str(content_id))
    if active_job:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot regenerate content: active job '{active_job.job_id}' "
                f"is currently in status '{active_job.status}'."
            ),
        )

    mode = (body.mode if body else None) or "full"
    reason = body.reason if body else None

    # Fetch latest pipeline run for lineage tracking
    run_result = await db.execute(
        select(DBPipelineRun)
        .filter(DBPipelineRun.content_id == content_id)
        .order_by(DBPipelineRun.created_at.desc())
    )
    latest_run = run_result.scalars().first()

    if mode == "scene":
        if not latest_run:
            raise HTTPException(
                status_code=400,
                detail="No pipeline run found for this content. Run the full pipeline first.",
            )
        target_nums: List[int] = []
        if body and body.scene_numbers:
            target_nums = sorted({int(n) for n in body.scene_numbers})
        elif body and body.scene_number is not None:
            target_nums = [int(body.scene_number)]
        if not target_nums:
            raise HTTPException(
                status_code=400,
                detail="scene_number or scene_numbers is required when mode='scene'.",
            )
        
        run_id = latest_run.id

        # Find the selected scene records
        sc_res = await db.execute(
            select(DBScene).filter(
                DBScene.content_id == content_id,
                DBScene.pipeline_run_id == run_id,
                DBScene.scene_number.in_(target_nums),
            )
        )
        target_scenes = sc_res.scalars().all()
        if not target_scenes:
            raise HTTPException(
                status_code=404,
                detail=f"Scenes {target_nums} not found for this pipeline run.",
            )

        overrides = (body.prompt_overrides if body else None) or {}
        target_ids = []
        for tsc in target_scenes:
            target_ids.append(tsc.id)
            sc_num_int = int(tsc.scene_number)
            if sc_num_int in overrides and str(overrides[sc_num_int]).strip():
                new_p = str(overrides[sc_num_int]).strip()
                tsc.visual_prompt = new_p
                tsc.visual_description = new_p
            _bump_seed_offset(content, scene_number=sc_num_int)

        # Delete only assets for these specific scenes, plus any unattached final composite video
        await _delete_assets_and_files(
            db,
            DBAsset.content_id == content_id,
            DBAsset.pipeline_run_id == run_id,
            or_(
                DBAsset.scene_id.in_(target_ids),
                and_(DBAsset.asset_type == "video", DBAsset.scene_id.is_(None)),
            ),
        )

        label = "_".join(str(n) for n in target_nums)
        latest_run.status = "queued"
        latest_run.current_stage = f"RESUMING_SCENES_{label}"
        latest_run.error = None
        latest_run.run_type = f"scene_{label}_regeneration"
        if reason:
            latest_run.reason = reason

        await update_workflow_state(db, content_id, WorkflowState.ASSETS, force=True)
        await db.commit()

        job = await job_manager.create_job(
            content_id=str(content_id),
            resume=True,
            pipeline_run_id=str(run_id),
        )

        return {
            "job_id": job.job_id,
            "content_id": str(content_id),
            "pipeline_run_id": str(run_id),
            "mode": "scene",
            "scene_number": target_nums[0],
            "scene_numbers": target_nums,
            "run_type": f"scene_{label}_regeneration",
            "reason": reason,
            "status": "202_accepted",
            "message": f"Scene(s) {target_nums} regeneration queued. Other scenes preserved.",
        }

    elif mode == "visuals":
        if not latest_run:
            raise HTTPException(
                status_code=400,
                detail="No pipeline run found for this content. Run the full pipeline first.",
            )

        run_id = latest_run.id

        # Delete media + per-scene Wan clips + final composite video for this run
        await _delete_assets_and_files(
            db,
            DBAsset.content_id == content_id,
            DBAsset.pipeline_run_id == run_id,
            DBAsset.asset_type.in_(["image", "audio", "video", "scene_video", "subtitle"]),
        )
        _bump_seed_offset(content)

        # Update run status and lineage
        latest_run.status = "queued"
        latest_run.current_stage = "RESUMING_VISUALS"
        latest_run.error = None
        latest_run.run_type = "visual_regeneration"
        if reason:
            latest_run.reason = reason

        await update_workflow_state(db, content_id, WorkflowState.ASSETS, force=True)
        await db.commit()

        job = await job_manager.create_job(
            content_id=str(content_id),
            resume=True,
            pipeline_run_id=str(run_id),
        )

        return {
            "job_id": job.job_id,
            "content_id": str(content_id),
            "pipeline_run_id": str(run_id),
            "mode": "visuals",
            "run_type": "visual_regeneration",
            "reason": reason,
            "status": "202_accepted",
            "message": (
                "Visuals-only regeneration queued. Script and scene plan are preserved. "
                "Regenerating images, audio, and video only."
            ),
        }

    else:
        # mode == "full" -> fresh run with parent lineage
        new_run_id = uuid.uuid4()
        new_run = DBPipelineRun(
            id=new_run_id,
            content_id=content_id,
            parent_run_id=latest_run.id if latest_run else None,
            run_type="full_regeneration",
            reason=reason,
            is_current=True,
            status="queued",
            current_stage="INIT",
            model_overrides={},
        )
        db.add(new_run)

        # De-prioritize older runs
        await db.execute(
            update(DBPipelineRun)
            .where(DBPipelineRun.content_id == content_id, DBPipelineRun.id != new_run_id)
            .values(is_current=False)
        )
        _bump_seed_offset(content)
        await update_workflow_state(db, content_id, WorkflowState.RESEARCH, force=True)
        await db.commit()

        job = await job_manager.create_job(
            content_id=str(content_id),
            resume=False,
            pipeline_run_id=str(new_run_id),
        )

        return {
            "job_id": job.job_id,
            "content_id": str(content_id),
            "pipeline_run_id": str(new_run_id),
            "parent_run_id": str(latest_run.id) if latest_run else None,
            "mode": "full",
            "run_type": "full_regeneration",
            "reason": reason,
            "status": "202_accepted",
            "message": "Full pipeline regeneration queued with lineage tracking.",
        }


@router.post("/rerun-from/{stage}", status_code=status.HTTP_202_ACCEPTED)
async def rerun_from_stage(
    content_id: uuid.UUID,
    stage: str,
    db: AsyncSession = Depends(get_db),
):
    """
    Re-run the pipeline from a specific stage, preserving all work done before it.
    Guarded against concurrent executions.
    """
    if stage not in _STAGE_CLEAR_MAP:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown stage '{stage}'. Valid values: {list(_STAGE_CLEAR_MAP.keys())}",
        )

    result = await db.execute(select(DBContent).filter(DBContent.id == content_id))
    content = result.scalars().first()
    if not content:
        raise HTTPException(status_code=404, detail="Content not found")

    # Finding #1 Guard
    active_job = await job_manager.get_active_job_by_content(str(content_id))
    if active_job:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot rerun stage: active job '{active_job.job_id}' "
                f"is currently in status '{active_job.status}'."
            ),
        )

    # Find latest pipeline run
    run_result = await db.execute(
        select(DBPipelineRun)
        .filter(DBPipelineRun.content_id == content_id)
        .order_by(DBPipelineRun.created_at.desc())
    )
    pipeline_run = run_result.scalars().first()
    if not pipeline_run:
        raise HTTPException(
            status_code=400,
            detail="No pipeline run found. Run the full pipeline first.",
        )
    run_id = pipeline_run.id

    what_to_clear = _STAGE_CLEAR_MAP[stage]

    if "research" in what_to_clear:
        await db.execute(
            delete(DBResearch).where(
                DBResearch.content_id == content_id,
                DBResearch.pipeline_run_id == run_id,
            )
        )
    if "strategy" in what_to_clear:
        await db.execute(
            delete(DBStrategy).where(
                DBStrategy.content_id == content_id,
                DBStrategy.pipeline_run_id == run_id,
            )
        )
    if "script" in what_to_clear:
        await db.execute(
            delete(DBScript).where(
                DBScript.content_id == content_id,
                DBScript.pipeline_run_id == run_id,
            )
        )
    if "scenes" in what_to_clear:
        await db.execute(
            delete(DBScene).where(
                DBScene.content_id == content_id,
                DBScene.pipeline_run_id == run_id,
            )
        )
    if "assets" in what_to_clear:
        await _delete_assets_and_files(
            db,
            DBAsset.content_id == content_id,
            DBAsset.pipeline_run_id == run_id,
        )
    elif "assets_media" in what_to_clear:
        await _delete_assets_and_files(
            db,
            DBAsset.content_id == content_id,
            DBAsset.pipeline_run_id == run_id,
            DBAsset.asset_type.in_(["image", "audio", "video", "scene_video", "subtitle"]),
        )
    elif "assets_video" in what_to_clear:
        await _delete_assets_and_files(
            db,
            DBAsset.content_id == content_id,
            DBAsset.pipeline_run_id == run_id,
            DBAsset.asset_type.in_(["scene_video", "video"]),
        )

    _bump_seed_offset(content)

    pipeline_run.status = "queued"
    pipeline_run.current_stage = f"RERUN_FROM_{stage.upper()}"
    pipeline_run.error = None
    pipeline_run.run_type = f"stage_rerun_{stage}"
    pipeline_run.reason = f"Rerun from stage {stage}"

    target_state = _STAGE_TO_WORKFLOW_STATE[stage]
    await update_workflow_state(db, content_id, target_state, force=True)
    await db.commit()

    job = await job_manager.create_job(
        content_id=str(content_id),
        resume=True,
        pipeline_run_id=str(run_id),
    )

    return {
        "job_id": job.job_id,
        "content_id": str(content_id),
        "pipeline_run_id": str(run_id),
        "rerun_from": stage,
        "status": "202_accepted",
        "message": f"Re-running pipeline from '{stage}' stage. All upstream work is preserved.",
    }
