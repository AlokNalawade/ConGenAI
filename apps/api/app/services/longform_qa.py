"""Phase 7: Long-form Quality Assurance, frame sampling, audio/runtime/shot/continuity checks, and approval gate."""

import os
import re
import subprocess
from typing import List, Literal, Optional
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


class LongformQAReport(BaseModel):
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
    ) -> LongformQAReport:
        report = cls.evaluate(config, screenplay, shot_plan, audio_plan, timeline, export_pkg)

        # Optional local vision-model review on sampled shot frames when enabled outside tests
        if getattr(settings, "ENABLE_RENDERED_SCENE_REVIEW", False) and not os.getenv("TESTING"):
            try:
                from app.services.rendered_scene_review import RenderedSceneReviewService
                reviewer = RenderedSceneReviewService()
                prev_vid = None
                for sh in shot_plan.shots:
                    if not sh.video_path or not os.path.isfile(sh.video_path):
                        continue
                    res = await reviewer.review_scene(
                        video_path=sh.video_path,
                        visual_prompt=sh.visual_prompt,
                        narration=sh.narration_segment,
                        continuity_anchor=sh.continuity_instructions,
                        previous_video_path=prev_vid,
                    )
                    prev_vid = sh.video_path
                    if res and not res.passed:
                        sev: Severity = "critical" if res.severity == "critical" else "warning"
                        report.findings.append(
                            QAFinding(
                                check_name="vision_continuity_review",
                                severity=sev,
                                shot_id=sh.shot_id,
                                message=res.reason or "Visual review flagged continuity or script mismatch.",
                            )
                        )
                        if sev == "critical" and sh.shot_id not in report.failed_shot_ids:
                            report.failed_shot_ids.append(sh.shot_id)
                        elif sh.shot_id not in report.questionable_shot_ids:
                            report.questionable_shot_ids.append(sh.shot_id)
            except Exception as exc:
                report.findings.append(
                    QAFinding(check_name="vision_review_skipped", severity="warning", message=f"Vision QA skipped: {exc}")
                )

        has_critical = any(f.severity == "critical" for f in report.findings)
        report.passed = not has_critical
        report.approval_required = has_critical
        report.export_approved = not has_critical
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
        return LongformQAReport(
            passed=(not has_critical),
            approval_required=has_critical,
            export_approved=(not has_critical),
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
