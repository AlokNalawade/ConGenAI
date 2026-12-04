import os
import json
import asyncio
import logging
import shutil
import re
from difflib import SequenceMatcher
from typing import Optional, Dict, Any
from app.models.ai_contracts import QualityResult, ScriptResult, ScenePlan

logger = logging.getLogger(__name__)

async def run_ffprobe_inspection(file_path: str, allow_fallback: Optional[bool] = None) -> Dict[str, Any]:
    """
    Executes ffprobe (or bundled ffmpeg inspection) to extract technical video/audio metadata.
    Fail-closed: if inspection tools are unavailable or fail, technical QA is rejected
    unless ALLOW_QA_FALLBACK is explicitly enabled for development.
    """
    if not file_path or not os.path.exists(file_path):
        return {"valid": False, "error": "File does not exist"}

    from app.core.config import settings
    fallback_enabled = allow_fallback if allow_fallback is not None else settings.ALLOW_QA_FALLBACK

    # 1. Try ffprobe if available
    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin:
        cmd = [
            ffprobe_bin,
            "-v", "error",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            file_path
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await proc.communicate()
            if proc.returncode == 0:
                data = json.loads(stdout.decode())
                streams = data.get("streams", [])
                format_info = data.get("format", {})

                has_video = any(s.get("codec_type") == "video" for s in streams)
                has_audio = any(s.get("codec_type") == "audio" for s in streams)
                duration = float(format_info.get("duration", 0.0))
                size = int(format_info.get("size", 0))

                v_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
                width = int(v_stream.get("width", 0))
                height = int(v_stream.get("height", 0))

                return {
                    "valid": has_video,
                    "has_video": has_video,
                    "has_audio": has_audio,
                    "duration": duration,
                    "size": size,
                    "width": width,
                    "height": height,
                    "format": format_info.get("format_name"),
                    "streams_count": len(streams),
                    "is_fallback": False,
                }
        except Exception as ex:
            logger.warning(f"FFprobe execution error: {ex}")

    # 2. Try bundled FFmpeg inspection (-i metadata) if ffprobe was absent
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        try:
            import imageio_ffmpeg
            ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ffmpeg_bin = None

    if ffmpeg_bin:
        try:
            proc = await asyncio.create_subprocess_exec(
                ffmpeg_bin,
                "-i",
                file_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await proc.communicate()
            out = stderr.decode()
            has_video = "Video:" in out
            has_audio = "Audio:" in out
            dur_m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", out)
            duration = 0.0
            if dur_m:
                duration = int(dur_m.group(1)) * 3600 + int(dur_m.group(2)) * 60 + float(dur_m.group(3))
            res_m = re.search(r"Video:.*?(\d{3,4})x(\d{3,4})", out)
            width = int(res_m.group(1)) if res_m else 0
            height = int(res_m.group(2)) if res_m else 0
            size = os.path.getsize(file_path)

            if has_video:
                return {
                    "valid": True,
                    "has_video": True,
                    "has_audio": has_audio,
                    "duration": duration,
                    "size": size,
                    "width": width,
                    "height": height,
                    "format": "mp4",
                    "streams_count": (1 if has_video else 0) + (1 if has_audio else 0),
                    "is_fallback": False,
                }
        except Exception as e:
            logger.warning(f"FFmpeg inspection error: {e}")

    # 3. Fail-closed or dev fallback
    if not fallback_enabled:
        return {
            "valid": False,
            "error": "FFprobe and FFmpeg inspection unavailable or failed. Technical QA rejected."
        }
    logger.warning("ALLOW_QA_FALLBACK=True: using dev-only inspection fallback.")
    size = os.path.getsize(file_path)
    return {
        "valid": size > 1000,
        "has_video": True,
        "has_audio": True,
        "duration": 0.0,
        "size": size,
        "width": 1080,
        "height": 1920,
        "format": "mp4",
        "streams_count": 2,
        "is_fallback": True,
    }

class QualityAgent:
    def __init__(self):
        pass

    async def evaluate(
        self,
        script: Optional[ScriptResult] = None,
        scene_plan: Optional[ScenePlan] = None,
        scene_assets: Optional[dict] = None,
        final_video_path: Optional[str] = None,
        research: Optional[Any] = None,
        description: Optional[str] = None,
        require_audio: bool = True,
        background_music_path: Optional[str] = None,
        require_narration: bool = True,
    ) -> QualityResult:
        feedback = []
        suggestions = []

        # 1. Script Quality, Grounding & Consistency Evaluation
        script_score = 0.0
        story_gate_passed = True
        if script:
            script_score = 35.0
            if script.hook and len(script.hook.strip()) > 5:
                script_score += 20.0
            else:
                feedback.append("Script hook is weak or missing.")
                suggestions.append("Ensure the hook grabs attention in the first 3 seconds.")

            if script.body and len(script.body.strip()) > 20:
                script_score += 20.0
            else:
                feedback.append("Script body is too brief.")

            if script.cta and len(script.cta.strip()) > 3:
                script_score += 15.0
            else:
                suggestions.append("Add a clearer Call to Action at the end.")

            full_script = f"{script.hook or ''} {script.body or ''} {script.cta or ''}".strip()
            script_words = len(full_script.split())
            lower_script = full_script.lower()
            cliches = [p for p in ("in this video", "game changer", "let's dive in") if p in lower_script]
            if cliches:
                suggestions.append(f"Avoid generic filler phrases: {', '.join(cliches)}")
            else:
                script_score += 10.0

            # Only compare script words with scene narration when voice narration is enabled.
            if require_narration and scene_plan and scene_plan.scenes and script_words >= 20:
                scene_words = sum(len((s.narration or "").split()) for s in scene_plan.scenes)
                if scene_words < int(0.55 * script_words):
                    script_score = max(0.0, script_score - 20.0)
                    feedback.append(
                        f"Scene narration ({scene_words} words) dropped substantial parts of the script ({script_words} words)."
                    )

            # Deterministic director's QA: no external model or service required.
            if scene_plan and len(scene_plan.scenes) >= 4:
                beats = [(getattr(scene, "narrative_beat", None) or "").strip().lower() for scene in scene_plan.scenes]
                has_arc = bool(getattr(scene_plan, "story_arc", None) and scene_plan.story_arc.strip())
                valid_beats = bool(beats and beats[0] == "hook" and "payoff" in beats and beats[-1] in {"payoff", "close"})
                has_director_contract = any(
                    getattr(scene, "action", None)
                    or getattr(scene, "cause", None)
                    or getattr(scene, "visual_state_before", None)
                    or getattr(scene, "visual_state_after", None)
                    for scene in scene_plan.scenes
                )
                try:
                    if has_director_contract:
                        scene_plan.validate_director_progression()
                except ValueError as director_error:
                    script_score = max(0.0, script_score - 15.0)
                    story_gate_passed = False
                    feedback.append(f"Director progression failed: {director_error}")
                    suggestions.append("Rewrite with distinct physical actions, causal state changes, exact scene-to-scene state hand-offs, and varied shot types.")
                if not has_arc:
                    script_score = max(0.0, script_score - 12.0)
                    story_gate_passed = False
                    feedback.append("Scene plan is missing its one-sentence story arc.")
                if not valid_beats:
                    script_score = max(0.0, script_score - 15.0)
                    story_gate_passed = False
                    feedback.append("Scene sequence does not have a complete hook-to-payoff story structure.")
                anchors = [(getattr(scene, "continuity_anchor", None) or "").strip().casefold() for scene in scene_plan.scenes]
                populated_anchors = [value for value in anchors if value]
                if len(populated_anchors) < max(2, len(scene_plan.scenes) - 1):
                    script_score = max(0.0, script_score - 8.0)
                    story_gate_passed = False
                    feedback.append("Visual continuity is under-specified: most scenes need a recurring-subject continuity anchor.")
                prompts = [" ".join((getattr(scene, "visual_prompt", "") or getattr(scene, "visual_description", "") or "").casefold().split()) for scene in scene_plan.scenes]
                prompts = [prompt for prompt in prompts if prompt]
                duplicate_pairs = sum(
                    1 for i in range(len(prompts)) for j in range(i + 1, len(prompts))
                    if SequenceMatcher(None, prompts[i], prompts[j]).ratio() >= 0.88
                )
                max_pairs = max(1, len(prompts) * (len(prompts) - 1) // 2)
                if duplicate_pairs / max_pairs > 0.20:
                    script_score = max(0.0, script_score - 10.0)
                    story_gate_passed = False
                    feedback.append("Storyboard repeats near-identical visual prompts instead of advancing the action.")
                    suggestions.append("Replace repeated shots with purposeful establishing, action, detail, reaction, and payoff shots.")
            if research is not None and not getattr(research, "sources", None):
                suggestions.append("Research returned no external sources; verify numerical claims manually.")
        else:
            feedback.append("No script data found.")

        # 2. Audio Quality & Coverage Evaluation
        audio_score = 0.0
        total_scenes = len(scene_plan.scenes) if scene_plan and scene_plan.scenes else 0
        audio_count = 0
        expected_audio_duration = 0.0

        if not require_audio:
            audio_score = 100.0
        elif background_music_path and os.path.isfile(background_music_path) and os.path.getsize(background_music_path) > 0:
            audio_score = 100.0
        elif scene_assets and total_scenes > 0:
            for scene_num, assets in scene_assets.items():
                audio_path = assets.get("audio_path")
                if audio_path and os.path.exists(audio_path) and os.path.getsize(audio_path) > 0:
                    audio_count += 1
                    expected_audio_duration += float(assets.get("duration") or 0.0)
            
            coverage = audio_count / total_scenes
            audio_score = round(coverage * 100.0, 1)
            if audio_count < total_scenes:
                feedback.append(f"Audio missing for {total_scenes - audio_count} of {total_scenes} scenes.")
        elif total_scenes == 0:
            feedback.append("No planned scenes found for audio validation.")

        # 3. Technical Video Quality Evaluation (FFprobe)
        video_score = 0.0
        tech_info = {}
        if final_video_path and os.path.exists(final_video_path):
            tech_info = await run_ffprobe_inspection(final_video_path)
            if tech_info.get("valid"):
                video_score = 60.0
                if tech_info.get("has_video"):
                    video_score += 20.0
                if tech_info.get("has_audio") or not require_audio:
                    video_score += 20.0
                if tech_info.get("width", 0) > 0 and tech_info.get("height", 0) > 0:
                    video_score = min(100.0, video_score + 10.0)

                rendered_dur = float(tech_info.get("duration") or 0.0)
                if require_audio and rendered_dur > 0 and expected_audio_duration > 0 and rendered_dur + 2.0 < expected_audio_duration:
                    video_score = max(0.0, video_score - 25.0)
                    feedback.append(
                        f"Rendered video ({rendered_dur:.1f}s) is shorter than total scene audio ({expected_audio_duration:.1f}s); narration may be truncated."
                    )
            else:
                feedback.append(f"Technical video validation failed: {tech_info.get('error', 'corrupt file')}")
                suggestions.append("Re-render video using clean H.264 settings.")
        else:
            feedback.append("Final video file missing or non-existent.")

        # Fail-closed overall evaluation logic
        overall = round((script_score * 0.30) + (audio_score * 0.35) + (video_score * 0.35), 1)
        passed = (overall >= 60.0) and (video_score >= 60.0) and ((not require_audio) or audio_score >= 50.0) and story_gate_passed

        return QualityResult(
            overall_score=overall,
            script_score=script_score,
            audio_score=audio_score,
            video_score=video_score,
            passed=passed,
            feedback=feedback,
            suggestions=suggestions
        )
