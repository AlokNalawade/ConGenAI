"""Interactive AI Quality Coach API endpoints for diagnosing & improving generated videos."""

import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm.attributes import flag_modified

from app.agents.quality_assistant import QualityAssistantAgent, QualityAssistantResponse
from app.api.v1.pipeline_regeneration import RegenerateBody, regenerate_content
from app.core.config import settings
from app.core.logging import log_manager
from app.db.database import get_db
from app.db.models import (
    AgentRun as DBAgentRun,
    Asset as DBAsset,
    Content as DBContent,
    PipelineRun as DBPipelineRun,
    Scene as DBScene,
    Script as DBScript,
)
from app.quality.evaluator import run_ffprobe_inspection
from app.services.editorial_memory import EditorialMemoryService, FeedbackCategory
from app.services.pipeline_snapshot_service import PipelineSnapshotService
from app.workflows.worker import job_manager

router = APIRouter()


class AssistantChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    auto_apply: bool = Field(
        default=True,
        description="When true, automatically apply suggested scene/script/taste fixes and trigger regeneration when requested.",
    )


class AssistantApplyRequest(BaseModel):
    plan: QualityAssistantResponse
    trigger_regeneration: bool = True


async def _build_project_context(
    db: AsyncSession,
    content: DBContent,
    canonical_run: Optional[DBPipelineRun],
) -> Dict[str, Any]:
    run_id = canonical_run.id if canonical_run else None

    script_q = select(DBScript).filter(DBScript.content_id == content.id)
    if run_id:
        script_q = script_q.filter(DBScript.pipeline_run_id == run_id)
    script = (await db.execute(script_q.order_by(DBScript.created_at.desc()))).scalars().first()

    scenes_q = select(DBScene).filter(DBScene.content_id == content.id)
    if run_id:
        scenes_q = scenes_q.filter(DBScene.pipeline_run_id == run_id)
    scenes = (await db.execute(scenes_q.order_by(DBScene.scene_number))).scalars().all()

    assets_q = select(DBAsset).filter(DBAsset.content_id == content.id)
    if run_id:
        assets_q = assets_q.filter(DBAsset.pipeline_run_id == run_id)
    assets = (await db.execute(assets_q.order_by(DBAsset.created_at.desc()))).scalars().all()

    scene_videos: Dict[str, Dict[str, Any]] = {}
    scene_images: Dict[str, Dict[str, Any]] = {}
    final_video_asset = None
    for asset in assets:
        sid = str(asset.scene_id) if asset.scene_id else None
        if asset.asset_type == "scene_video" and sid and sid not in scene_videos:
            scene_videos[sid] = {"path": asset.path, "duration": asset.duration, "model": asset.model}
        elif asset.asset_type == "image" and sid and sid not in scene_images:
            scene_images[sid] = {"path": asset.path, "model": asset.model}
        elif asset.asset_type == "video" and not asset.scene_id and final_video_asset is None:
            final_video_asset = asset

    agent_q = select(DBAgentRun).filter(DBAgentRun.content_id == content.id)
    if run_id:
        agent_q = agent_q.filter(DBAgentRun.pipeline_run_id == run_id)
    agent_runs = (await db.execute(agent_q.order_by(DBAgentRun.created_at))).scalars().all()

    final_video_probe = None
    if final_video_asset and final_video_asset.path and os.path.isfile(final_video_asset.path):
        final_video_probe = await run_ffprobe_inspection(final_video_asset.path)

    return {
        "content_id": str(content.id),
        "title": content.title,
        "description": content.description,
        "platform": content.platform,
        "content_type": content.content_type,
        "target_duration": content.target_duration,
        "status": content.status,
        "quality_score": content.quality_score,
        "pipeline_run": {
            "id": str(run_id) if run_id else None,
            "status": canonical_run.status if canonical_run else None,
            "stage": canonical_run.current_stage if canonical_run else None,
            "error": canonical_run.error if canonical_run else None,
            "run_type": canonical_run.run_type if canonical_run else None,
        },
        "script": {
            "hook": script.hook,
            "body": script.body,
            "cta": script.cta,
            "estimated_duration": script.estimated_duration,
            "word_count": script.word_count,
        } if script else None,
        "scenes": [
            {
                "scene_number": sc.scene_number,
                "duration": sc.duration,
                "narration": sc.narration,
                "visual_description": sc.visual_description,
                "visual_prompt": sc.visual_prompt,
                "onscreen_text": sc.onscreen_text,
                "video_asset": scene_videos.get(str(sc.id)),
                "image_asset": scene_images.get(str(sc.id)),
            }
            for sc in scenes
        ],
        "final_video_probe": final_video_probe,
        "recent_agent_runs": [
            {
                "stage": ar.stage,
                "agent": ar.agent,
                "status": ar.status,
                "duration_seconds": ar.duration_seconds,
                "error": ar.error,
            }
            for ar in agent_runs[-12:]
        ],
        "editorial_guidelines": EditorialMemoryService.get_instance().get_editorial_guidelines(),
    }


async def _apply_assistant_plan(
    db: AsyncSession,
    content: DBContent,
    canonical_run: Optional[DBPipelineRun],
    plan: QualityAssistantResponse,
    trigger_regeneration: bool = True,
) -> Dict[str, Any]:
    """Persist structured prompt/script/taste improvements and optionally queue regeneration."""
    actions_applied: List[str] = []
    run_id = canonical_run.id if canonical_run else None

    # 1. Scene edits
    if plan.scene_updates and run_id:
        sc_res = await db.execute(
            select(DBScene).filter(DBScene.content_id == content.id, DBScene.pipeline_run_id == run_id)
        )
        scene_by_num = {sc.scene_number: sc for sc in sc_res.scalars().all()}
        for upd in plan.scene_updates:
            sc = scene_by_num.get(upd.scene_number)
            if not sc:
                continue
            changed_fields = []
            if upd.visual_prompt is not None and upd.visual_prompt.strip():
                sc.visual_prompt = upd.visual_prompt.strip()
                changed_fields.append("visual_prompt")
            if upd.visual_description is not None and upd.visual_description.strip():
                sc.visual_description = upd.visual_description.strip()
                changed_fields.append("visual_description")
            if upd.narration is not None:
                sc.narration = upd.narration.strip()
                changed_fields.append("narration")
            if upd.onscreen_text is not None:
                sc.onscreen_text = upd.onscreen_text.strip()
                changed_fields.append("onscreen_text")
            if upd.duration is not None and upd.duration >= 1.0:
                sc.duration = min(10.0, float(upd.duration))
                changed_fields.append("duration")
            if changed_fields:
                actions_applied.append(f"Updated Scene {upd.scene_number} ({', '.join(changed_fields)})")

    # 2. Script edits
    if plan.script_update and run_id:
        script_row = (
            await db.execute(
                select(DBScript)
                .filter(DBScript.content_id == content.id, DBScript.pipeline_run_id == run_id)
                .order_by(DBScript.created_at.desc())
            )
        ).scalars().first()
        if script_row:
            sc_fields = []
            if plan.script_update.hook is not None and plan.script_update.hook.strip():
                script_row.hook = plan.script_update.hook.strip()
                sc_fields.append("hook")
            if plan.script_update.body is not None:
                script_row.body = plan.script_update.body.strip()
                sc_fields.append("body")
            if plan.script_update.cta is not None:
                script_row.cta = plan.script_update.cta.strip()
                sc_fields.append("cta")
            if sc_fields:
                total_txt = f"{script_row.hook or ''} {script_row.body or ''} {script_row.cta or ''}".strip()
                script_row.word_count = len(total_txt.split())
                actions_applied.append(f"Updated Script ({', '.join(sc_fields)})")

    # 3. Persistent taste rules
    if plan.taste_rules:
        mem = EditorialMemoryService.get_instance()
        for tr in plan.taste_rules:
            try:
                cat = FeedbackCategory(tr.category)
            except ValueError:
                cat = FeedbackCategory.PACING
            mem.record_script_or_pacing_rule(tr.rule, category=cat, topic=content.title)
            actions_applied.append(f"Saved {cat.value} rule: {tr.rule}")

    if actions_applied:
        await db.commit()

    # 4. Trigger regeneration if requested
    regen_result = None
    desired_mode = plan.regenerate_mode
    if trigger_regeneration and desired_mode == "none" and plan.scene_updates:
        if len(plan.scene_updates) == 1:
            desired_mode = "scene"
            plan.regenerate_scene_number = plan.scene_updates[0].scene_number
        else:
            desired_mode = "visuals"

    if trigger_regeneration and desired_mode != "none":
        active_job = await job_manager.get_active_job_by_content(str(content.id))
        if active_job:
            actions_applied.append(
                f"Saved edits; skipped queuing regeneration because job '{active_job.job_id}' is active."
            )
        else:
            scene_num = plan.regenerate_scene_number
            if desired_mode == "scene" and not scene_num and plan.scene_updates:
                scene_num = plan.scene_updates[0].scene_number
            if desired_mode == "scene" and scene_num:
                regen_result = await regenerate_content(
                    content_id=content.id,
                    body=RegenerateBody(
                        mode="scene",
                        scene_number=scene_num,
                        reason=plan.diagnosis_summary or "AI Quality Coach improvement",
                    ),
                    db=db,
                )
                actions_applied.append(f"Queued Scene {scene_num} regeneration (job {regen_result['job_id']})")
            else:
                effective_mode = "full" if desired_mode == "full" else "visuals"
                regen_result = await regenerate_content(
                    content_id=content.id,
                    body=RegenerateBody(
                        mode=effective_mode,
                        reason=plan.diagnosis_summary or "AI Quality Coach improvement",
                    ),
                    db=db,
                )
                actions_applied.append(f"Queued {effective_mode} regeneration (job {regen_result['job_id']})")

    if actions_applied:
        try:
            await log_manager.broadcast(
                f"🤖 [QualityCoach] Applied improvements to '{content.title}': " + "; ".join(actions_applied),
                agent="QualityCoach",
            )
        except Exception:
            pass

    return {
        "actions_applied": actions_applied,
        "regeneration": regen_result,
    }


@router.get("/assistant/history")
async def get_assistant_history(
    content_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
):
    content = (await db.execute(select(DBContent).filter(DBContent.id == content_id))).scalars().first()
    if not content:
        raise HTTPException(status_code=404, detail="Content not found")
    meta = dict(content.metadata_json or {})
    return {
        "content_id": str(content_id),
        "history": list(meta.get("assistant_history") or []),
        "editorial_guidelines": EditorialMemoryService.get_instance().get_editorial_guidelines(),
    }


@router.delete("/assistant/history")
async def clear_assistant_history(
    content_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
):
    content = (await db.execute(select(DBContent).filter(DBContent.id == content_id))).scalars().first()
    if not content:
        raise HTTPException(status_code=404, detail="Content not found")
    meta = dict(content.metadata_json or {})
    meta["assistant_history"] = []
    content.metadata_json = meta
    flag_modified(content, "metadata_json")
    await db.commit()
    return {"content_id": str(content_id), "cleared": True}


@router.post("/assistant/chat")
async def chat_with_quality_assistant(
    content_id: uuid.UUID,
    body: AssistantChatRequest,
    db: AsyncSession = Depends(get_db),
):
    """Ask quality questions or request targeted scene/script/style improvements."""
    content = (await db.execute(select(DBContent).filter(DBContent.id == content_id))).scalars().first()
    if not content:
        raise HTTPException(status_code=404, detail="Content not found")

    canonical_run = await PipelineSnapshotService.resolve_canonical_run(db, content_id)
    project_context = await _build_project_context(db, content, canonical_run)

    meta = dict(content.metadata_json or {})
    history = list(meta.get("assistant_history") or [])

    model_name = settings.DEFAULT_MODEL
    if canonical_run and isinstance(canonical_run.model_overrides, dict):
        model_name = canonical_run.model_overrides.get("script") or model_name

    agent = QualityAssistantAgent(model=model_name)
    plan = await agent.analyze_and_assist(
        message=body.message,
        project_context=project_context,
        history=history,
    )

    applied_info = {"actions_applied": [], "regeneration": None}
    has_actionable_changes = bool(
        plan.scene_updates or plan.script_update or plan.taste_rules or plan.regenerate_mode != "none"
    )
    if body.auto_apply and has_actionable_changes:
        applied_info = await _apply_assistant_plan(
            db, content, canonical_run, plan, trigger_regeneration=True
        )
        # Re-read metadata in case regeneration touched anything
        await db.refresh(content)
        meta = dict(content.metadata_json or {})
        history = list(meta.get("assistant_history") or [])

    now_iso = datetime.now(timezone.utc).isoformat()
    history.append({"role": "user", "content": body.message.strip(), "timestamp": now_iso})
    assistant_entry = {
        "role": "assistant",
        "content": plan.reply,
        "diagnosis_summary": plan.diagnosis_summary,
        "actions_applied": applied_info["actions_applied"],
        "plan": plan.model_dump() if (not body.auto_apply and has_actionable_changes) else None,
        "regeneration": applied_info["regeneration"],
        "timestamp": now_iso,
    }
    history.append(assistant_entry)
    meta["assistant_history"] = history[-30:]
    content.metadata_json = meta
    flag_modified(content, "metadata_json")
    await db.commit()

    return {
        "content_id": str(content_id),
        "reply": plan.reply,
        "diagnosis_summary": plan.diagnosis_summary,
        "plan": plan.model_dump(),
        "applied": bool(body.auto_apply and has_actionable_changes),
        "actions_applied": applied_info["actions_applied"],
        "regeneration": applied_info["regeneration"],
        "history": meta["assistant_history"],
    }


@router.post("/assistant/apply")
async def apply_assistant_suggestions(
    content_id: uuid.UUID,
    body: AssistantApplyRequest,
    db: AsyncSession = Depends(get_db),
):
    """Apply a previously proposed AI fix plan and trigger regeneration."""
    content = (await db.execute(select(DBContent).filter(DBContent.id == content_id))).scalars().first()
    if not content:
        raise HTTPException(status_code=404, detail="Content not found")

    canonical_run = await PipelineSnapshotService.resolve_canonical_run(db, content_id)
    applied_info = await _apply_assistant_plan(
        db,
        content,
        canonical_run,
        body.plan,
        trigger_regeneration=body.trigger_regeneration,
    )
    return {
        "content_id": str(content_id),
        "applied": True,
        **applied_info,
    }
