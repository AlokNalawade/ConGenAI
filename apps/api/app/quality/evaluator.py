import os
import json
import asyncio
import logging
import shutil
import re
import base64
import tempfile
import httpx
from typing import Optional, Dict, Any
from app.models.ai_contracts import QualityResult, ScriptResult, ScenePlan

logger = logging.getLogger(__name__)


async def _evaluate_visual_semantics(scene_assets: dict, scene_plan: Optional[ScenePlan]) -> tuple[float, list[str]]:
    """Score rendered scene frames against their narration using a local vision model."""
    from app.core.config import settings

    model = (settings.VISION_QA_MODEL or "").strip()
    if not model:
        raise RuntimeError("ENABLE_VISUAL_QA is true but VISION_QA_MODEL is empty.")
    scenes = {s.scene_number: s for s in (scene_plan.scenes if scene_plan else [])}
    if not scene_assets:
        raise RuntimeError("Visual QA has no rendered scene assets to inspect.")

    from app.services.video_service import extract_video_frame
    scores: list[float] = []
    notes: list[str] = []

    with tempfile.TemporaryDirectory(prefix="congenai-visual-qa-") as temp_dir:
        for scene_number, assets in sorted(scene_assets.items()):
            video_path = assets.get("video_path")
            scene = scenes.get(int(scene_number))
            narration = (assets.get("narration") or (scene.narration if scene else "") or "").strip()
            visual_brief = ((scene.visual_description if scene else "") or assets.get("visual_prompt") or "").strip()
            if not video_path or not os.path.isfile(video_path):
                raise RuntimeError(f"Visual QA missing rendered video for scene {scene_number}.")
            if not narration and not visual_brief:
                raise RuntimeError(f"Visual QA has no narration or visual brief for scene {scene_number}.")

            frame_path = os.path.join(temp_dir, f"scene_{scene_number}.jpg")
            duration = float(assets.get("duration") or 1.0)
            frame_path = await asyncio.to_thread(
                extract_video_frame, video_path, frame_path, max(0.1, min(1.5, duration / 2.0))
            )
            if not frame_path:
                raise RuntimeError(f"Visual QA could not extract a frame for scene {scene_number}.")
            with open(frame_path, "rb") as image_file:
                encoded = base64.b64encode(image_file.read()).decode("ascii")

            prompt = (
                "You are a strict video editor performing visual-to-narration quality control. "
                "Judge only what is visible. Score relevance 0-100: 90-100 directly depicts the narration; "
                "60-89 relevant but generic; 30-59 weak/ambiguous; 0-29 unrelated. Score clarity 0-100. "
                "If this is merely generic atmosphere rather than the stated subject/action, relevance must be below 50. "
                "Return ONLY JSON: {relevance_score, clarity_score, reason}.\n"
                f"Scene narration: {narration}\nVisual direction: {visual_brief}"
            )
            try:
                async with httpx.AsyncClient(timeout=float(settings.VISION_QA_TIMEOUT_SECONDS)) as client:
                    response = await client.post(
                        f"{settings.OLLAMA_HOST.rstrip('/')}/api/chat",
                        json={
                            "model": model,
                            "stream": False,
                            "format": "json",
                            "messages": [{
                                "role": "user",
                                "content": prompt,
                                "images": [encoded],
                            }],
                        },
                    )
                    response.raise_for_status()
                    payload = response.json()
            except httpx.HTTPError as exc:
                raise RuntimeError(
                    f"Local Ollama vision request failed for scene {scene_number} at {settings.OLLAMA_HOST}"
                ) from exc
            raw = (payload.get("message") or {}).get("content", "")
            match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
            if not match:
                raise RuntimeError(f"Vision QA returned non-JSON output for scene {scene_number}.")
            result = json.loads(match.group(0))
            relevance = max(0.0, min(100.0, float(result["relevance_score"])))
            clarity = max(0.0, min(100.0, float(result["clarity_score"])))
            if relevance < 50.0:
                raise RuntimeError(
                    f"Scene {scene_number} visual relevance is below the publish threshold "
                    f"({relevance:.0f}/100): {result.get('reason', 'weak visual match')}"
                )
            scores.append(0.85 * relevance + 0.15 * clarity)
            notes.append(
                f"Scene {scene_number}: relevance {relevance:.0f}/100, clarity {clarity:.0f}/100 — "
                f"{str(result.get('reason', 'No explanation'))[:240]}"
            )
    if not scores:
        raise RuntimeError("Visual QA did not evaluate any scenes.")
    return round(sum(scores) / len(scores), 1), notes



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
    ) -> QualityResult:
        feedback = []
        suggestions = []
        from app.core.config import settings
        visual_qa_enabled = bool(settings.ENABLE_VISUAL_QA)
        visual_score = 0.0
        if visual_qa_enabled:
            try:
                visual_score, visual_notes = await _evaluate_visual_semantics(scene_assets or {}, scene_plan)
                feedback.extend(visual_notes)
            except Exception as visual_error:
                feedback.append(f"Visual semantic QA failed closed: {visual_error}")
                suggestions.append("Check the local vision model, Ollama endpoint, and rendered scene assets; do not publish until visual QA passes.")
        else:
            suggestions.append("Visual semantic QA is disabled; this run checks technical validity, not whether frames match narration. Enable it with a local vision model before publishing.")

        # 1. Script Quality, Grounding & Consistency Evaluation
        script_score = 0.0
        if script:
            script_score = 35.0
            if script.hook and len(script.hook.strip()) > 5:
                script_score += 20.0
            else:
                feedback.append("Script hook is weak or missing.")
                suggestions.append("Ensure the hook grabs attention in the first 3 seconds.")

            is_short_reel = bool(getattr(script, "estimated_duration", None) and script.estimated_duration <= 12)
            body_len = len((script.body or "").strip())
            if (script.body and body_len > 20) or (is_short_reel and (body_len > 3 or len((script.hook or "").strip()) > 12)):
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

            # Check lossless narration alignment against planned scenes
            if scene_plan and scene_plan.scenes and script_words >= 20:
                scene_words = sum(len((s.narration or "").split()) for s in scene_plan.scenes)
                if scene_words < int(0.55 * script_words):
                    script_score = max(0.0, script_score - 20.0)
                    feedback.append(
                        f"Scene narration ({scene_words} words) dropped substantial parts of the script ({script_words} words)."
                    )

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
        if visual_qa_enabled:
            overall = round((script_score * 0.25) + (audio_score * 0.25) + (video_score * 0.25) + (visual_score * 0.25), 1)
            passed = (overall >= 65.0) and (video_score >= 60.0) and (visual_score >= 65.0) and ((not require_audio) or audio_score >= 50.0)
        else:
            overall = round((script_score * 0.30) + (audio_score * 0.35) + (video_score * 0.35), 1)
            passed = (overall >= 60.0) and (video_score >= 60.0) and ((not require_audio) or audio_score >= 50.0)

        return QualityResult(
            overall_score=overall,
            script_score=script_score,
            audio_score=audio_score,
            video_score=video_score,
            visual_score=visual_score,
            visual_qa_enabled=visual_qa_enabled,
            passed=passed,
            feedback=feedback,
            suggestions=suggestions
        )
