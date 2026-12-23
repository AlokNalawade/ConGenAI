import os
import json
import asyncio
import logging
import shutil
import re
import base64
import tempfile
import httpx
from difflib import SequenceMatcher
from typing import Optional, Dict, Any
from app.models.ai_contracts import QualityResult, ScriptResult, ScenePlan

logger = logging.getLogger(__name__)


async def _evaluate_visual_semantics(
    scene_assets: dict,
    scene_plan: Optional[ScenePlan],
    topic_context: Optional[str] = None,
) -> tuple[float, list[str]]:
    """Score rendered scene frames against narration, quote text, and topic context using local vision QA."""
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
            onscreen_text = (assets.get("onscreen_text") or (scene.onscreen_text if scene else "") or "").strip()
            visual_brief = ((scene.visual_description if scene else "") or assets.get("visual_prompt") or "").strip()
            if not video_path or not os.path.isfile(video_path):
                raise RuntimeError(f"Visual QA missing rendered video for scene {scene_number}.")
            if not narration and not onscreen_text and not visual_brief:
                raise RuntimeError(f"Visual QA has no narration, quote text, or visual brief for scene {scene_number}.")

            frame_path = os.path.join(temp_dir, f"scene_{scene_number}.jpg")
            duration = float(assets.get("duration") or 1.0)
            frame_path = await asyncio.to_thread(
                extract_video_frame, video_path, frame_path, max(0.1, min(1.5, duration / 2.0))
            )
            if not frame_path:
                raise RuntimeError(f"Visual QA could not extract a frame for scene {scene_number}.")
            try:
                from PIL import Image, ImageStat
                with Image.open(frame_path) as img:
                    mean_luma = float(ImageStat.Stat(img.convert("L")).mean[0])
                if mean_luma < 24.0:
                    raise RuntimeError(
                        f"Scene {scene_number} rendered frame is severely underexposed / nearly black (luma {mean_luma:.1f}/255)."
                    )
            except RuntimeError:
                raise
            except Exception:
                pass
            with open(frame_path, "rb") as image_file:
                encoded = base64.b64encode(image_file.read()).decode("ascii")

            prompt = (
                "You are a strict video editor performing visual-to-story and context quality control. "
                "Judge only what is visible in the frame. Score relevance 0-100: "
                "85-100 clearly depicts dynamic action/subjects supporting the Topic, Quote/On-screen Text, and Narration; "
                "65-84 relevant visual fit with acceptable AI realism; "
                "40-64 weak, static/boring prop, or disconnected from the quote/topic; "
                "0-39 completely unrelated, garbled anatomy/artifacts, or frozen blank still. "
                "Score clarity 0-100 (sharpness, natural motion look, absence of visual glitches or garbled text artifacts). "
                "If the frame shows merely a static unrelated object (e.g. an empty chair or unlit candle) disconnected from "
                "the quote/topic/narration, relevance MUST be below 50. "
                "Return ONLY JSON: {relevance_score, clarity_score, reason}.\n"
                f"Video Topic/Brief: {(topic_context or '')[:400]}\n"
                f"On-screen Text / Quote: {onscreen_text}\n"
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



async def _evaluate_story_quality(
    script: Optional[ScriptResult],
    scene_plan: Optional[ScenePlan],
    description: Optional[str],
    research: Optional[Any],
    audio_mode: str,
) -> Dict[str, Any]:
    """Evaluate narrative structure with the configured local Ollama model."""
    from app.core.config import settings

    if not scene_plan or not scene_plan.scenes:
        return {
            "enabled": False, "score": 0.0, "feedback": ["Story QA has no scene plan to evaluate."],
            "suggestions": ["Generate a scene plan before evaluating story quality."],
        }

    is_non_spoken = audio_mode in {"music-led", "silent"}
    scenes = []
    for scene in sorted(scene_plan.scenes, key=lambda item: item.scene_number):
        entry = {
            "scene": scene.scene_number,
            "duration_seconds": scene.duration,
            "visual_description": scene.visual_description,
            "visual_prompt": scene.visual_prompt,
            "on_screen_text": scene.onscreen_text,
            "transition": scene.transition,
        }
        if not is_non_spoken:
            entry["narration"] = scene.narration
        if getattr(scene, "sound_effect", None):
            entry["sound_effect"] = scene.sound_effect
        scenes.append(entry)

    script_text = None
    if script and not is_non_spoken:
        script_text = {"hook": script.hook, "body": script.body, "cta": script.cta}
    research_summary = ""
    if research is not None:
        research_summary = str(getattr(research, "summary", "") or "")[:3000]

    is_quote_or_atmospheric = is_non_spoken and len(scenes) <= 2
    mode_rules = (
        "This is a 1-2 scene music-led/silent Quote or Atmospheric Reel (NO voiceover). "
        "Note that the production pipeline condenses channel briefs into 1-2 continuous visual scenes paired with "
        "a standalone 2-line quote under the channel's visual style pack, so do NOT penalize absent voiceover or "
        "upstream draft copy differences. However, DO enforce genuine story & visual cohesion: "
        "1) visual progression, dynamism, and continuity across the 1-2 scenes (reject score < 50 if both scenes "
        "are static/repetitive inanimate props like empty chairs, unlit candles, or pedestals with no story turn); "
        "2) thematic context fit — whether the rendered visual subjects & action genuinely embody and elevate the "
        "delivered on-screen quote and Topic (reject score < 50 if the visuals feel random or out-of-context with the quote); "
        "3) clear emotional hook -> payoff line pairing. "
        if is_quote_or_atmospheric
        else (
            "Honour the user's Creative brief/topic faithfully: score visual continuity, pacing, and narrative payoff. "
            "For narration-led or hybrid content, assess narration flow and narration/visual alignment. "
            "For music-led or silent content, there is NO spoken voiceover by design: do NOT penalize absent narration and "
            "do NOT claim on-screen text duplicates spoken lines. "
        )
    )

    prompt = (
        "You are a senior short-form reel director & audio-visual editor. Evaluate the video and audio together as a directed reel. "
        "Score each dimension from 0 to 100: hook_strength, narrative_arc, scene_progression, payoff. "
        "A strong reel has an immediate 0-3s hook, purposeful visual progression, and a sharp payoff; every beat "
        "must advance or heighten the central idea. Penalize: (1) redundant narration that mechanically describes what "
        "viewers can already see on screen, (2) unrelated filler beats or abrupt logic jumps, (3) absurd/mismatched props "
        "or sound cues that do not belong to the scene, and (4) awkward pacing or missing payoff. "
        "Do NOT penalize silent/reaction beats (empty narration) when facial expressions, action, or sound cues carry the beat. "
        "Be specific and identify scene numbers in feedback. "
        + mode_rules +
        "Do not assume a music track's beat sync from text alone; only assess whether scene durations/transitions suggest coherent pacing. "
        "Return ONLY JSON with keys: story_score, hook_strength, "
        "narrative_arc, scene_progression, payoff, feedback (array of concise strings), "
        "suggestions (array of actionable strings).\n"
        f"Audio/story mode: {audio_mode}\n"
        f"Creative brief/topic: {description or ''}\n"
        f"Verified research context: {research_summary}\n"
        + (f"Script: {json.dumps(script_text, ensure_ascii=False)}\n" if script_text else "")
        + f"Ordered scenes: {json.dumps(scenes, ensure_ascii=False)}"
    )

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                f"{settings.OLLAMA_HOST.rstrip('/')}/api/chat",
                json={
                    "model": settings.DEFAULT_MODEL,
                    "stream": False,
                    "format": "json",
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            response.raise_for_status()
            payload = response.json()
        raw = (payload.get("message") or {}).get("content", "")
        match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        if not match:
            raise ValueError("Local story evaluator returned non-JSON output.")
        result = json.loads(match.group(0))
        dimensions = [
            max(0.0, min(100.0, float(result[key])))
            for key in ("hook_strength", "narrative_arc", "scene_progression", "payoff")
        ]
        score = max(0.0, min(100.0, float(result.get("story_score", sum(dimensions) / 4.0))))
        feedback = [str(item)[:300] for item in result.get("feedback", [])[:8]]
        suggestions = [str(item)[:300] for item in result.get("suggestions", [])[:8]]
        return {"enabled": True, "score": round(score, 1), "feedback": feedback, "suggestions": suggestions}
    except Exception as exc:
        logger.warning("Local story QA unavailable: %s", exc)
        return {
            "enabled": False, "score": 0.0,
            "feedback": [f"Story QA unavailable: {type(exc).__name__}."],
            "suggestions": [
                "Check the local Ollama service and configured DEFAULT_MODEL; story quality was not scored."
            ],
        }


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
        audio_mode: Optional[str] = None,
        background_music_path: Optional[str] = None,
        require_narration: Optional[bool] = None,
    ) -> QualityResult:
        if require_narration is None:
            require_narration = require_audio
        feedback = []
        suggestions = []
        from app.core.config import settings
        visual_qa_enabled = bool(settings.ENABLE_VISUAL_QA)
        audio_mode = (audio_mode or ("narration-led" if require_audio else "silent")).strip().lower()
        if audio_mode not in {"narration-led", "music-led", "hybrid", "silent"}:
            audio_mode = "narration-led" if require_audio else "silent"
        story_result = await _evaluate_story_quality(script, scene_plan, description, research, audio_mode=audio_mode)
        story_score = float(story_result.get("score", 0.0)) if story_result.get("enabled") else 0.0
        feedback.extend(story_result.get("feedback", []))
        suggestions.extend(story_result.get("suggestions", []))
        visual_score = 0.0
        if visual_qa_enabled:
            try:
                visual_score, visual_notes = await _evaluate_visual_semantics(
                    scene_assets or {},
                    scene_plan,
                    topic_context=description,
                )
                feedback.extend(visual_notes)
            except Exception as visual_error:
                feedback.insert(0, f"Visual semantic QA failed closed: {visual_error}")
                suggestions.append("Check the local vision model, Ollama endpoint, and rendered scene assets; do not publish until visual QA passes.")
        else:
            suggestions.append("Visual semantic QA is disabled; this run checks technical validity, not whether frames match narration. Enable it with a local vision model before publishing.")

        # 1. Script Quality, Grounding & Consistency Evaluation
        script_score = 0.0
        story_gate_passed = True
        if script and audio_mode != "music-led":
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
        elif audio_mode == "music-led":
            # Music-led reels intentionally have no spoken script; story is judged from the scene sequence.
            script_score = 100.0
        else:
            feedback.append("No script data found.")

        # 2. Audio Quality & Coverage Evaluation
        audio_score = 0.0
        total_scenes = len(scene_plan.scenes) if scene_plan and scene_plan.scenes else 0
        audio_count = 0
        expected_audio_duration = 0.0

        expects_audio = require_audio or audio_mode in {"music-led", "hybrid"}
        if audio_mode == "silent":
            audio_score = 100.0
        elif audio_mode == "music-led":
            audio_score = 100.0 if (background_music_path and os.path.isfile(background_music_path) and os.path.getsize(background_music_path) > 0) else 0.0  # Verified against rendered stream below.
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
                if tech_info.get("has_audio") or not expects_audio:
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

        # When evaluating a standalone muxed MP4 without per-scene asset entries, rely on FFprobe's audio check.
        if not scene_assets and audio_score == 0.0 and tech_info.get("has_audio"):
            audio_score = 100.0

        # A music-led reel must contain an actual music/audio stream even though it has no narration.
        if audio_mode in {"music-led", "hybrid"}:
            if tech_info.get("has_audio") or (background_music_path and os.path.isfile(background_music_path) and os.path.getsize(background_music_path) > 0):
                audio_score = 100.0 if audio_mode == "music-led" else round((audio_score * 0.70) + 30.0, 1)
            else:
                audio_score = 0.0
                feedback.append("Expected music/audio track is missing from the rendered video.")
                suggestions.append("Add or restore the selected music track and verify the final muxed audio stream.")

        # Story contributes to the overall score only when the local evaluator returned a valid assessment.
        is_brief_or_music = audio_mode in {"music-led", "silent"} or total_scenes <= 2
        story_min = 55.0 if (visual_qa_enabled and is_brief_or_music) else (40.0 if is_brief_or_music else 50.0)
        if story_result.get("enabled"):
            if visual_qa_enabled:
                overall = round(
                    (story_score * 0.35)
                    + (visual_score * 0.35)
                    + (script_score * 0.10)
                    + (audio_score * 0.10)
                    + (video_score * 0.10),
                    1,
                )
                passed = (overall >= 65.0) and (video_score >= 60.0) and (visual_score >= 65.0) and (story_score >= story_min) and (audio_score >= 50.0) and story_gate_passed
            else:
                overall = round((script_score * 0.25) + (audio_score * 0.25) + (video_score * 0.25) + (story_score * 0.25), 1)
                passed = (overall >= 60.0) and (video_score >= 60.0) and (story_score >= story_min) and (audio_score >= 50.0) and story_gate_passed
        elif visual_qa_enabled:
            overall = round((visual_score * 0.45) + (script_score * 0.20) + (audio_score * 0.15) + (video_score * 0.20), 1)
            passed = (overall >= 65.0) and (video_score >= 60.0) and (visual_score >= 65.0) and (audio_score >= 50.0) and story_gate_passed
        else:
            overall = round((script_score * 0.30) + (audio_score * 0.35) + (video_score * 0.35), 1)
            passed = (overall >= 60.0) and (video_score >= 60.0) and (audio_score >= 50.0) and story_gate_passed

        return QualityResult(
            overall_score=overall,
            script_score=script_score,
            audio_score=audio_score,
            video_score=video_score,
            visual_score=visual_score,
            visual_qa_enabled=visual_qa_enabled,
            story_score=story_score,
            story_qa_enabled=bool(story_result.get("enabled")),
            story_feedback=story_result.get("feedback", []),
            audio_mode=audio_mode,
            passed=passed,
            feedback=feedback,
            suggestions=suggestions
        )
