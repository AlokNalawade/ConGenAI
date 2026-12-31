"""API router for Long-form Video Production (Phases 1-7)."""

from datetime import datetime, timezone
import asyncio
import os
import uuid
from typing import Any, Dict, List, Optional
from fastapi import Body, APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.core.config import settings
from app.core.security import require_admin_api_key
from app.services.longform_audio import LongformAudioPlan, LongformAudioProducer
from app.services.longform_director import LongformScreenplay, LongformStoryDirector
from app.services.longform_planner import LongformConfig, RuntimePlanResult, RuntimePlanner, SceneTimingInput, ShotTimingInput
from app.services.longform_qa import LongformQAReport, LongformQAService
from app.services.longform_renderer import LongformRenderer, ShotTooShortError
from app.services.longform_shot_planner import LongformShotPlan, LongformShotPlanner
from app.services.longform_visuals import LongformVisualGenerator

router = APIRouter()
_ACTIVE_LONGFORM_TASKS: Dict[str, asyncio.Task] = {}


class RetryShotRequest(BaseModel):
    prompt_override: Optional[str] = None


class ApproveExportRequest(BaseModel):
    override_incomplete: bool = False
    reason: str = ""


def _append_job_event(state: Dict[str, Any], status: str, detail: str = "") -> None:
    history = state.setdefault("job_history", [])
    history.append({
        "status": status,
        "detail": detail,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })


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


async def _run_longform_production(project_id: str) -> Dict[str, Any]:
    state = _load_or_404(project_id)
    config = LongformConfig.model_validate(state["config"])
    screenplay = LongformScreenplay.model_validate(state["screenplay"])
    shot_plan = LongformShotPlan.model_validate(state["shot_plan"])

    try:
        state["status"] = "audio_producing"
        state["error"] = None
        LongformVisualGenerator.save_checkpoint(project_id, state)

        if state.get("audio_plan"):
            audio_plan = LongformAudioPlan.model_validate(state["audio_plan"])
        else:
            audio_plan = await LongformAudioProducer().produce_audio(screenplay, shot_plan)
            state["audio_plan"] = audio_plan.model_dump()
            state["shot_plan"] = shot_plan.model_dump()
            LongformVisualGenerator.save_checkpoint(project_id, state)

        total_shots = max(1, len(shot_plan.shots))

        def _save_cp(sp: LongformShotPlan) -> None:
            done_shots = sum(1 for s in sp.shots if s.approved and s.video_path)
            state["shot_plan"] = sp.model_dump()
            state["status"] = "rendering"
            state["progress"] = {
                "completed_shots": done_shots,
                "total_shots": total_shots,
                "percent": int(round((done_shots / total_shots) * 100)),
            }
            LongformVisualGenerator.save_checkpoint(project_id, state)

        visual_gen = LongformVisualGenerator()
        shot_plan = await visual_gen.generate_all_shots(config, shot_plan, on_checkpoint=_save_cp)
        state["shot_plan"] = shot_plan.model_dump()
        state["status"] = "assembling"
        LongformVisualGenerator.save_checkpoint(project_id, state)

        timeline, export_pkg = None, None
        shot_recovery_attempts: Dict[str, int] = {}
        max_loop_iters = max(4, len(shot_plan.shots) * 3 + 1)
        for _ in range(max_loop_iters):
            try:
                timeline, export_pkg = LongformRenderer.render_final_package(
                    config, screenplay, shot_plan, audio_plan
                )
                break
            except ShotTooShortError as short_err:
                attempts_for_shot = shot_recovery_attempts.get(short_err.shot_id, 0)
                if attempts_for_shot >= 3:
                    raise
                shot_recovery_attempts[short_err.shot_id] = attempts_for_shot + 1
                sh_obj = next((s for s in shot_plan.shots if s.shot_id == short_err.shot_id), None)
                if attempts_for_shot == 0:
                    _append_job_event(
                        state,
                        "rendering",
                        f"Auto-recovering short clip {short_err.shot_id} ({short_err.src_dur:.2f}s < {short_err.target_dur:.2f}s) via retry.",
                    )
                    await visual_gen.retry_single_shot(config, shot_plan, short_err.shot_id)
                elif attempts_for_shot == 1 and sh_obj is not None:
                    next_mode = "i2v" if sh_obj.generation_mode == "r2v" else "t2v"
                    sh_obj.generation_mode = next_mode
                    _append_job_event(
                        state,
                        "rendering",
                        f"Auto-recovering short clip {short_err.shot_id} by switching strategy to {next_mode}.",
                    )
                    await visual_gen.retry_single_shot(config, shot_plan, short_err.shot_id)
                elif sh_obj is not None:
                    cur_slot = float(sh_obj.actual_duration_s or sh_obj.target_duration_s)
                    overhead = max(0.0, short_err.target_dur - cur_slot)
                    revised_dur = round(max(0.5, short_err.src_dur * 1.38 - overhead), 2)
                    audio_plan = LongformAudioProducer.resync_audio_after_shot_resize(
                        shot_plan, audio_plan, short_err.shot_id, revised_dur
                    )
                    state["audio_plan"] = audio_plan.model_dump()
                    _append_job_event(
                        state,
                        "rendering",
                        f"Auto-recovering short clip {short_err.shot_id} by revising slot duration to {revised_dur:.2f}s and resyncing audio.",
                    )
                state["shot_plan"] = shot_plan.model_dump()
                LongformVisualGenerator.save_checkpoint(project_id, state)
        state["timeline"] = timeline.model_dump()
        state["export_package"] = export_pkg.model_dump()

        qa_report = await LongformQAService.evaluate_async(config, screenplay, shot_plan, audio_plan, timeline, export_pkg)
        state["qa_report"] = qa_report.model_dump()
        state["status"] = "awaiting_approval" if qa_report.approval_required else "completed"
        state["progress"] = {"completed_shots": total_shots, "total_shots": total_shots, "percent": 100}
        LongformVisualGenerator.save_checkpoint(project_id, state)
        return state
    except Exception as exc:
        state["status"] = "failed"
        state["error"] = str(exc)
        LongformVisualGenerator.save_checkpoint(project_id, state)
        raise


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
async def plan_longform_project(
    config: LongformConfig,
    allow_runtime_mismatch: bool = Query(default=False),
):
    """Phase 1-3: Validate config, direct screenplay, build action-driven shot plan, and enforce runtime tolerance."""
    project_id = f"lf_{uuid.uuid4().hex[:10]}"
    director = LongformStoryDirector()
    try:
        screenplay = await director.generate_screenplay(config)
        shot_plan = await LongformShotPlanner.build_shot_plan_with_llm(
            project_id, config, screenplay, strict=True
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    runtime_plan = _compute_runtime_plan(config, screenplay, shot_plan)
    if not runtime_plan.within_tolerance and not allow_runtime_mismatch:
        raise HTTPException(status_code=400, detail=runtime_plan.recommendation)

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
        "progress": {"completed_shots": 0, "total_shots": len(shot_plan.shots), "percent": 0},
    }
    LongformVisualGenerator.save_checkpoint(project_id, state)
    return state


@router.post("/{project_id}/produce", dependencies=[Depends(require_admin_api_key)])
async def produce_longform_project(
    project_id: str,
    background: bool = Query(default=False),
):
    """Phase 4-7: Resumable audio production, visual generation, timeline assembly, and QA."""
    state = _load_or_404(project_id)
    if background:
        existing = _ACTIVE_LONGFORM_TASKS.get(project_id)
        if existing and not existing.done():
            return state
        state["status"] = "queued"
        state["execution_mode"] = "arq_worker"
        _append_job_event(state, "queued", "Persisted queued state before ARQ enqueue.")
        LongformVisualGenerator.save_checkpoint(project_id, state)

        from app.workflows.task_queue import enqueue_longform_job
        arq_job_id = await enqueue_longform_job(project_id)
        if arq_job_id:
            state["arq_job_id"] = arq_job_id
            LongformVisualGenerator.save_checkpoint(project_id, state)
            return state

        if settings.ENV.lower() == "production":
            state["status"] = "failed"
            state["error"] = "Durable Redis/ARQ worker is unavailable in production."
            _append_job_event(state, "failed", state["error"])
            LongformVisualGenerator.save_checkpoint(project_id, state)
            raise HTTPException(status_code=503, detail=state["error"])

        state["execution_mode"] = "in_process_fallback"
        _append_job_event(state, "queued", "Redis unavailable in dev; using in-process fallback.")
        LongformVisualGenerator.save_checkpoint(project_id, state)
        _ACTIVE_LONGFORM_TASKS[project_id] = asyncio.create_task(_run_longform_production(project_id))
        return state

    try:
        return await _run_longform_production(project_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/{project_id}/shots/{shot_id}/retry", dependencies=[Depends(require_admin_api_key)])
async def retry_longform_shot(project_id: str, shot_id: str, req: RetryShotRequest):
    """Retry a single shot and invalidate stale timeline, export_package, and qa_report."""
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
    state["timeline"] = None
    state["export_package"] = None
    state["qa_report"] = None
    state["status"] = "rendering"
    LongformVisualGenerator.save_checkpoint(project_id, state)
    return updated_shot.model_dump()


@router.post("/{project_id}/approve-export", dependencies=[Depends(require_admin_api_key)])
async def approve_longform_export(
    project_id: str,
    req: ApproveExportRequest = Body(default_factory=ApproveExportRequest),
):
    """Approve final export, blocking incomplete QA unless explicitly overridden with an audit reason."""
    state = _load_or_404(project_id)
    if not state.get("qa_report"):
        raise HTTPException(status_code=400, detail="Project has not been rendered/evaluated yet.")
    qa_report = LongformQAReport.model_validate(state["qa_report"])
    if qa_report.qa_status == "incomplete":
        if not req.override_incomplete or len(req.reason.strip()) < 8:
            raise HTTPException(
                status_code=400,
                detail="Cannot approve incomplete QA without override_incomplete=true and an audit reason (>= 8 chars).",
            )
        qa_report.override_audit = {
            "type": "incomplete_qa_override",
            "reason": req.reason.strip(),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    elif qa_report.qa_status == "failed":
        if len(req.reason.strip()) < 8:
            raise HTTPException(
                status_code=400,
                detail="Cannot approve failed QA without an audit reason (>= 8 chars).",
            )
        qa_report.override_audit = {
            "type": "failed_qa_override",
            "reason": req.reason.strip(),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    qa_report.export_approved = True
    state["qa_report"] = qa_report.model_dump()
    state["status"] = "completed"
    _append_job_event(state, "completed", f"Export approved (qa_status={qa_report.qa_status}).")
    LongformVisualGenerator.save_checkpoint(project_id, state)
    return state
