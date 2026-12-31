"""Phase 7: Long-form Quality Assurance, frame sampling, audio/runtime/shot/continuity checks, and approval gate."""

import os
import re
import subprocess
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from app.core.config import settings
from app.services.longform_audio import LongformAudioPlan
from app.services.longform_director import LongformScreenplay
from app.services.longform_planner import LongformConfig
from app.services.longform_renderer import LongformTimeline, YouTubeExportPackage
from app.services.longform_shot_planner import LongformShotPlan
from app.services.video_service import extract_video_frame, probe_media_duration, resolve_ffmpeg_exe


Severity = Literal["critical", "warning"]


class QAFinding(BaseModel):
    check_name: str
    severity: Severity
    shot_id: Optional[str] = None
    message: str


QAStatus = Literal["passed", "failed", "incomplete"]


class LongformQAReport(BaseModel):
    qa_status: QAStatus = "passed"
    passed: bool
    approval_required: bool
    export_approved: bool = False
    actual_runtime_seconds: float
    target_runtime_seconds: float
    tolerance_seconds: float
    failed_shot_ids: List[str] = Field(default_factory=list)
    questionable_shot_ids: List[str] = Field(default_factory=list)
    sampled_frame_paths: List[str] = Field(default_factory=list)
    findings: List[QAFinding] = Field(default_factory=list)
    max_audio_db: Optional[float] = None
    mean_audio_db: Optional[float] = None
    override_audit: Optional[Dict[str, Any]] = None


class LongformQAService:
    """Runs runtime, shot integrity, audio quality, frame sampling, continuity, and visual-alignment QA."""

    @staticmethod
    def _probe_audio_levels(media_path: Optional[str]) -> tuple[Optional[float], Optional[float]]:
        if not media_path or not os.path.isfile(media_path):
            return None, None
        ffmpeg_cmd = resolve_ffmpeg_exe()
        try:
            proc = subprocess.run(
                [ffmpeg_cmd, "-i", media_path, "-af", "volumedetect", "-vn", "-sn", "-dn", "-f", "null", "NUL" if os.name == "nt" else "/dev/null"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            stderr = proc.stderr or ""
            m_max = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", stderr)
            m_mean = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", stderr)
            max_db = float(m_max.group(1)) if m_max else None
            mean_db = float(m_mean.group(1)) if m_mean else None
            return max_db, mean_db
        except Exception:
            return None, None

    @classmethod
    async def evaluate_async(
        cls,
        config: LongformConfig,
        screenplay: LongformScreenplay,
        shot_plan: LongformShotPlan,
        audio_plan: LongformAudioPlan,
        timeline: LongformTimeline,
        export_pkg: YouTubeExportPackage,
        require_visual_qa: bool = False,
    ) -> LongformQAReport:
        report = cls.evaluate(config, screenplay, shot_plan, audio_plan, timeline, export_pkg)

        vision_required = bool(
            require_visual_qa or (getattr(settings, "ENABLE_RENDERED_SCENE_REVIEW", False) and not os.getenv("TESTING"))
        )
        vision_completed = False
        if vision_required:
            expected_shots = [sh for sh in shot_plan.shots if sh.video_path and os.path.isfile(sh.video_path)]
            reviewed_shots = 0
            invalid_review = False
            try:
                from app.services.rendered_scene_review import RenderedSceneReviewService
                reviewer = RenderedSceneReviewService()
                prev_vid = None
                for sh in expected_shots:
                    res = await reviewer.review_clip(
                        video_path=sh.video_path,
                        scene_number=sh.scene_number,
                        narration=sh.narration_segment,
                        visual_prompt=sh.visual_prompt,
                        previous_video_path=prev_vid,
                        topic=screenplay.title,
                    )
                    if not isinstance(res, dict) or not isinstance(res.get("passed"), bool):
                        invalid_review = True
                        report.findings.append(
                            QAFinding(
                                check_name="vision_review_invalid_response",
                                severity="warning",
                                shot_id=sh.shot_id,
                                message="Vision QA returned an empty or invalid review schema.",
                            )
                        )
                        continue
                    reviewed_shots += 1
                    prev_vid = sh.video_path
                    if not res["passed"]:
                        sev: Severity = "critical" if res.get("severity") == "critical" else "warning"
                        report.findings.append(
                            QAFinding(
                                check_name="vision_continuity_review",
                                severity=sev,
                                shot_id=sh.shot_id,
                                message=str(res.get("summary") or res.get("reason") or "Visual review flagged continuity or script mismatch."),
                            )
                        )
                        if sev == "critical" and sh.shot_id not in report.failed_shot_ids:
                            report.failed_shot_ids.append(sh.shot_id)
                        elif sh.shot_id not in report.questionable_shot_ids:
                            report.questionable_shot_ids.append(sh.shot_id)
                # Final story-level audit on assembled video
                audit_res = await reviewer.audit_final_video(
                    final_video_path=export_pkg.video_path,
                    topic=screenplay.title,
                    story_arc=screenplay.logline,
                    scenes_summary=[
                        {"scene_number": s.scene_number, "beat": s.story_beat, "narration": s.narration}
                        for s in screenplay.scenes
                    ],
                    total_duration=timeline.total_duration_s,
                )
                required_criteria = (
                    "character_visual_continuity",
                    "scene_progression_advances_story",
                    "dialogue_visual_match",
                    "climax_resolves_setup",
                    "narration_visual_alignment",
                )
                criteria_obj = audit_res.get("criteria") if isinstance(audit_res, dict) else None
                valid_audit_schema = (
                    isinstance(audit_res, dict)
                    and isinstance(audit_res.get("passed"), bool)
                    and isinstance(audit_res.get("score"), (int, float))
                    and isinstance(audit_res.get("continuity_score"), (int, float))
                    and isinstance(audit_res.get("summary"), str)
                    and bool(audit_res["summary"].strip())
                    and isinstance(audit_res.get("story_gaps"), list)
                    and isinstance(criteria_obj, dict)
                    and all(isinstance(criteria_obj.get(k), bool) for k in required_criteria)
                )
                if not valid_audit_schema:
                    invalid_review = True
                    report.findings.append(
                        QAFinding(
                            check_name="final_story_audit_invalid",
                            severity="warning",
                            message="Final story-level audit returned an incomplete schema (missing score, continuity_score, summary, story_gaps, or 5 story criteria).",
                        )
                    )
                else:
                    failed_criteria = [k for k in required_criteria if not criteria_obj[k]]
                    if not audit_res["passed"] or float(audit_res["score"]) < 60.0 or float(audit_res["continuity_score"]) < 60.0 or failed_criteria:
                        sev = "warning" if audit_res.get("severity") == "warning" else "critical"
                        detail_suffix = f" Failed criteria: {', '.join(failed_criteria)}." if failed_criteria else ""
                        report.findings.append(
                            QAFinding(
                                check_name="final_story_audit",
                                severity=sev,
                                message=str(audit_res.get("summary") or "Final story audit flagged coherence issues.") + detail_suffix,
                            )
                        )

                vision_completed = (
                    len(expected_shots) > 0
                    and reviewed_shots == len(expected_shots)
                    and not invalid_review
                )
            except Exception as exc:
                report.findings.append(
                    QAFinding(check_name="vision_review_incomplete", severity="warning", message=f"Vision QA could not complete: {exc}")
                )
                vision_completed = False

        has_critical = any(f.severity == "critical" for f in report.findings)
        if has_critical:
            report.qa_status = "failed"
        elif vision_required and not vision_completed:
            report.qa_status = "incomplete"
        else:
            report.qa_status = "passed"

        report.passed = report.qa_status == "passed"
        report.approval_required = report.qa_status != "passed"
        report.export_approved = report.qa_status == "passed"
        return report

    @classmethod
    def evaluate(
        cls,
        config: LongformConfig,
        screenplay: LongformScreenplay,
        shot_plan: LongformShotPlan,
        audio_plan: LongformAudioPlan,
        timeline: LongformTimeline,
        export_pkg: YouTubeExportPackage,
    ) -> LongformQAReport:
        findings: List[QAFinding] = []
        failed_shots: List[str] = []
        questionable_shots: List[str] = []
        sampled_frames: List[str] = []

        # 39. Runtime verification
        actual_dur = probe_media_duration(export_pkg.video_path) or timeline.total_duration_s
        target_dur = config.target_runtime_seconds
        tol = float(config.tolerance_seconds)
        if abs(actual_dur - target_dur) > tol:
            findings.append(
                QAFinding(
                    check_name="runtime_tolerance",
                    severity="critical",
                    message=f"Final runtime {actual_dur:.1f}s is outside target {target_dur:.1f}s ± {tol:.1f}s.",
                )
            )

        # 40, 42, 43. Missing/duplicated/ordered shots + frame sampling + continuity/alignment checks
        seen_ids: set[str] = set()
        seen_paths: set[str] = set()
        prev_scene = 0
        prev_idx = 0
        thumb_dir = os.path.join(settings.ASSETS_DIR, "longform", shot_plan.project_id, "qa_frames")
        os.makedirs(thumb_dir, exist_ok=True)

        for sh in shot_plan.shots:
            if sh.shot_id in seen_ids:
                findings.append(QAFinding(check_name="duplicate_shot_id", severity="critical", shot_id=sh.shot_id, message="Duplicate shot_id."))
                failed_shots.append(sh.shot_id)
            seen_ids.add(sh.shot_id)

            if not sh.video_path or not os.path.isfile(sh.video_path):
                findings.append(QAFinding(check_name="missing_shot_video", severity="critical", shot_id=sh.shot_id, message="Shot video file is missing."))
                failed_shots.append(sh.shot_id)
            elif sh.video_path in seen_paths:
                findings.append(QAFinding(check_name="duplicate_shot_clip", severity="critical", shot_id=sh.shot_id, message="Shot reuses another shot's video file."))
                failed_shots.append(sh.shot_id)
            else:
                seen_paths.add(sh.video_path)
                frame_out = os.path.join(thumb_dir, f"{sh.shot_id}.jpg")
                extracted = extract_video_frame(sh.video_path, frame_out, timestamp_seconds=0.3)
                if extracted and os.path.isfile(extracted):
                    sampled_frames.append(extracted)
                else:
                    findings.append(QAFinding(check_name="frame_extraction", severity="critical", shot_id=sh.shot_id, message="Could not extract valid frame from rendered shot."))
                    failed_shots.append(sh.shot_id)

            if sh.scene_number < prev_scene or (sh.scene_number == prev_scene and sh.shot_index <= prev_idx):
                findings.append(QAFinding(check_name="shot_order", severity="critical", shot_id=sh.shot_id, message="Shot is out of sequence."))
                failed_shots.append(sh.shot_id)
            prev_scene, prev_idx = sh.scene_number, sh.shot_index

            if not sh.continuity_instructions.strip() or not sh.environment_ref_id:
                findings.append(QAFinding(check_name="continuity_metadata", severity="warning", shot_id=sh.shot_id, message="Missing continuity instructions or environment ref."))
                questionable_shots.append(sh.shot_id)
            if sh.narration_segment.strip() and len(sh.visual_prompt.strip()) < 15:
                findings.append(QAFinding(check_name="visual_narration_match", severity="warning", shot_id=sh.shot_id, message="Visual prompt too thin to match narration."))
                questionable_shots.append(sh.shot_id)

        # 41. Audio gaps (both overlaps AND excessive silence), clipping, volume consistency
        max_db, mean_db = cls._probe_audio_levels(audio_plan.mixed_audio_path or export_pkg.video_path)
        if max_db is not None and max_db >= -0.2:
            findings.append(
                QAFinding(check_name="audio_clipping", severity="critical", message=f"Audio peaks at {max_db:.1f} dB (clipping risk).")
            )
        if mean_db is not None and (mean_db < -34.0 or mean_db > -8.0):
            findings.append(
                QAFinding(check_name="audio_volume_consistency", severity="warning", message=f"Mean audio level {mean_db:.1f} dB is outside ideal range (-34 to -8 dB).")
            )

        speech_segs = sorted(audio_plan.narration_segments + audio_plan.dialogue_segments, key=lambda s: s.start_time_s)
        for idx in range(1, len(speech_segs)):
            prev_end = speech_segs[idx - 1].start_time_s + speech_segs[idx - 1].actual_duration_s
            gap = speech_segs[idx].start_time_s - prev_end
            if gap < -0.05:
                findings.append(
                    QAFinding(
                        check_name="dialogue_sync_overlap",
                        severity="critical",
                        shot_id=speech_segs[idx].shot_id,
                        message=f"Audio segment {speech_segs[idx].segment_id} overlaps previous speech by {abs(gap):.2f}s.",
                    )
                )
            elif gap > 6.0:
                findings.append(
                    QAFinding(
                        check_name="audio_silence_gap",
                        severity="warning",
                        shot_id=speech_segs[idx].shot_id,
                        message=f"Large {gap:.1f}s speech gap before {speech_segs[idx].segment_id}.",
                    )
                )

        has_critical = any(f.severity == "critical" for f in findings)
        qa_status: QAStatus = "failed" if has_critical else "passed"
        return LongformQAReport(
            qa_status=qa_status,
            passed=(qa_status == "passed"),
            approval_required=(qa_status != "passed"),
            export_approved=(qa_status == "passed"),
            actual_runtime_seconds=round(actual_dur, 2),
            target_runtime_seconds=target_dur,
            tolerance_seconds=tol,
            failed_shot_ids=sorted(set(failed_shots)),
            questionable_shot_ids=sorted(set(questionable_shots)),
            sampled_frame_paths=sampled_frames,
            findings=findings,
            max_audio_db=max_db,
            mean_audio_db=mean_db,
        )
