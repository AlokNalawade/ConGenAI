"""API router for Long-form Video Production (Phases 1-7)."""

import os
import uuid
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.config import settings
from app.core.security import require_admin_api_key
from app.services.longform_audio import LongformAudioPlan, LongformAudioProducer
from app.services.longform_director import LongformScreenplay, LongformStoryDirector
from app.services.longform_planner import LongformConfig, RuntimePlanResult, RuntimePlanner, SceneTimingInput, ShotTimingInput
from app.services.longform_qa import LongformQAReport, LongformQAService
from app.services.longform_renderer import LongformRenderer, LongformTimeline, YouTubeExportPackage
from app.services.longform_shot_planner import LongformShotPlan, LongformShotPlanner
from app.services.longform_visuals import LongformVisualGenerator

router = APIRouter()


class RetryShotRequest(BaseModel):
    prompt_override: Optional[str] = None


def _load_or_404(project_id: str) -> Dict[str, Any]:
    state = LongformVisualGenerator.load_checkpoint(project_id)
    if not state:
        raise HTTPException(status_code=404, detail=f"Long-form project '{project_id}' not found.")
    return state


def _compute_runtime_plan(config: LongformConfig, screenplay: LongformScreenplay, shot_plan: LongformShotPlan) -> RuntimePlanResult:
    shots_by_sc: Dict[int, List[ShotTimingInput]] = {}
    for sh in shot_plan.shots:
        shots_by_sc.setdefault(sh.scene_number, []).append(
            ShotTimingInput(shot_id=sh.shot_id, duration_s=float(sh.actual_duration_s or sh.target_duration_s))
        )
    scene_inputs = [
        SceneTimingInput(
            scene_number=sc.scene_number,
            narration=sc.narration,
            dialogue_lines=[d.line for d in sc.dialogue],
            shots=shots_by_sc.get(sc.scene_number, []),
        )
        for sc in sorted(screenplay.scenes, key=lambda s: s.scene_number)
    ]
    return RuntimePlanner.calculate_plan(config, scene_inputs)


@router.get("/")
async def list_longform_projects():
    base_dir = os.path.join(settings.ASSETS_DIR, "longform")
    if not os.path.isdir(base_dir):
        return []
    items = []
    for name in sorted(os.listdir(base_dir)):
        state = LongformVisualGenerator.load_checkpoint(name)
        if state:
            cfg = state.get("config") or {}
            qa = state.get("qa_report") or {}
            items.append({
                "project_id": name,
                "title": cfg.get("title") or name,
                "video_format": cfg.get("video_format"),
                "status": state.get("status", "planned"),
                "qa_passed": qa.get("passed"),
            })
    return items


@router.get("/{project_id}")
async def get_longform_project(project_id: str):
    return _load_or_404(project_id)


@router.post("/plan", dependencies=[Depends(require_admin_api_key)])
async def plan_longform_project(config: LongformConfig):
    """Phase 1-3: Validate config, direct screenplay, build shot plan, and compute runtime plan."""
    project_id = f"lf_{uuid.uuid4().hex[:10]}"
    director = LongformStoryDirector()
    try:
        screenplay = await director.generate_screenplay(config)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    shot_plan = LongformShotPlanner.build_shot_plan(project_id, config, screenplay)
    runtime_plan = _compute_runtime_plan(config, screenplay, shot_plan)

    state = {
        "project_id": project_id,
        "status": "planned",
        "config": config.model_dump(),
        "screenplay": screenplay.model_dump(),
        "shot_plan": shot_plan.model_dump(),
        "runtime_plan": runtime_plan.model_dump(),
        "audio_plan": None,
        "timeline": None,
        "export_package": None,
        "qa_report": None,
    }
    LongformVisualGenerator.save_checkpoint(project_id, state)
    return state


@router.post("/{project_id}/produce", dependencies=[Depends(require_admin_api_key)])
async def produce_longform_project(project_id: str):
    """Phase 4-7: Resumable audio production, visual generation, timeline assembly, and QA."""
    state = _load_or_404(project_id)
    config = LongformConfig.model_validate(state["config"])
    screenplay = LongformScreenplay.model_validate(state["screenplay"])
    shot_plan = LongformShotPlan.model_validate(state["shot_plan"])

    # Phase 4: Audio production (or reuse if already completed on resume)
    if state.get("audio_plan"):
        audio_plan = LongformAudioPlan.model_validate(state["audio_plan"])
    else:
        audio_plan = await LongformAudioProducer().produce_audio(screenplay, shot_plan)
        state["audio_plan"] = audio_plan.model_dump()
        state["shot_plan"] = shot_plan.model_dump()
        LongformVisualGenerator.save_checkpoint(project_id, state)

    # Phase 5: Visuals with per-shot checkpointing
    def _save_cp(sp: LongformShotPlan) -> None:
        state["shot_plan"] = sp.model_dump()
        state["status"] = "rendering"
        LongformVisualGenerator.save_checkpoint(project_id, state)

    visual_gen = LongformVisualGenerator()
    shot_plan = await visual_gen.generate_all_shots(config, shot_plan, on_checkpoint=_save_cp)
    state["shot_plan"] = shot_plan.model_dump()

    # Phase 6: Timeline & YouTube export
    timeline, export_pkg = LongformRenderer.render_final_package(config, screenplay, shot_plan, audio_plan)
    state["timeline"] = timeline.model_dump()
    state["export_package"] = export_pkg.model_dump()

    # Phase 7: QA & approval gate
    qa_report = LongformQAService.evaluate(config, screenplay, shot_plan, audio_plan, timeline, export_pkg)
    state["qa_report"] = qa_report.model_dump()
    state["status"] = "awaiting_approval" if qa_report.approval_required else "completed"
    LongformVisualGenerator.save_checkpoint(project_id, state)
    return state


@router.post("/{project_id}/shots/{shot_id}/retry", dependencies=[Depends(require_admin_api_key)])
async def retry_longform_shot(project_id: str, shot_id: str, req: RetryShotRequest):
    """Retry a single shot without regenerating the rest of the episode."""
    state = _load_or_404(project_id)
    config = LongformConfig.model_validate(state["config"])
    shot_plan = LongformShotPlan.model_validate(state["shot_plan"])
    try:
        updated_shot = await LongformVisualGenerator().retry_single_shot(
            config, shot_plan, shot_id, prompt_override=req.prompt_override
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    state["shot_plan"] = shot_plan.model_dump()
    LongformVisualGenerator.save_checkpoint(project_id, state)
    return updated_shot.model_dump()


@router.post("/{project_id}/approve-export", dependencies=[Depends(require_admin_api_key)])
async def approve_longform_export(project_id: str):
    """Explicitly approve final export when QA flagged critical issues."""
    state = _load_or_404(project_id)
    if not state.get("qa_report"):
        raise HTTPException(status_code=400, detail="Project has not been rendered/evaluated yet.")
    qa_report = LongformQAReport.model_validate(state["qa_report"])
    qa_report.export_approved = True
    state["qa_report"] = qa_report.model_dump()
    state["status"] = "completed"
    LongformVisualGenerator.save_checkpoint(project_id, state)
    return state
