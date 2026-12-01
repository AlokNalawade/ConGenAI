from typing import Optional
from app.agents.base import BaseAgent
from app.core.logging import log_manager
from app.models.ai_contracts import ScenePlan, validate_ai_response
import json


class SceneAgent(BaseAgent):
    SYSTEM_PROMPT = """
You are a Cinematographer & Scene Planner for AI-generated short-form videos (supporting both animated explainers and realistic live-action films).
Break down the provided script (hook + body + cta) into 6 to 10 tight visual scenes (3.5 to 5.0 seconds each so clips never feel repetitive). The Core Topic and User Creative Brief are binding constraints. Every scene must depict the exact subject, entity, process, place, or event named in its own narration. Do not substitute a generic technology, science, business, or cinematic visual.

NARRATION & CONSISTENCY RULES:
- LOSSLESS SCRIPT SEGMENTATION: Distribute ALL of the script's hook, body, and cta across the scenes in exact order without dropping facts, changing numbers, or inventing a different CTA.
- CONCISE SPOKEN BEATS: Keep each scene's "narration" to roughly 8-14 words so the voiceover naturally fits its 3.5-5.0s clip without rushing or getting cut off.
- ALIGNED ON-SCREEN TEXT: Keep "onscreen_text" short (2-6 words) and strictly consistent with that scene's narration (never introduce mismatched emojis, flags, or facts).

Each "visual_prompt" will be sent directly to a text-to-video diffusion model (Wan 2.2), so write every visual_prompt following these rules. Before returning, verify scene-by-scene that the visual_description and visual_prompt match the narration and Core Topic. A prompt that is cinematic but unrelated is invalid:
1. SINGLE CONTINUOUS SHOT & DIFFUSION SIMPLICITY: Describe ONE primary subject, ONE clear physical action, and ONE cohesive setting. Never overload a 4-second clip with multiple unrelated micro-events or props, and NEVER use split-screen, collages, side-by-side comparisons, VS badges, UI cards, or on-screen text inside visual_prompt.
2. LITERAL SUBJECT VISUALS (ZERO SILLY METAPHORS): Show the literal subject named in this scene's narration. Never borrow example subjects from this system prompt or another scene. Never replace a named person, place, product, animal, historical event, scientific mechanism, or object with generic futuristic technology, aircraft, laboratories, city skylines, charts, or abstract stock footage unless the narration is specifically about that subject. If the exact subject cannot be depicted reliably, use a neutral, clearly relevant establishing shot rather than inventing details. Avoid metaphors and human-acting props.
3. EXPLICIT MOTION & CAMERA FRAMING: Specify one concrete motion happening over 3.5-5.0 seconds plus one clear camera movement (e.g., slow dolly-in, smooth aerial tracking shot, gentle arc pan), composed cleanly for the target orientation (vertical 9:16 portrait framing for Shorts/Reels/TikTok, widescreen for YouTube). Do NOT put aspect ratio numbers like "16:9" or "9:16" in visual_prompt.
4. CORE SUBJECT & MEDIUM FIDELITY: Match the requested visual medium strictly:
   - If the brief or visual style is ANIMATED (e.g. animated_explainer_2d, animated_3d_pixar, corporate_vector_25d): describe stylized 2D vector or 3D animated visuals, clean diagrams, mechanical cutaways, and bright color-coded motion directly illustrating the core topic — NEVER add live-action camera/35mm film/photorealistic buzzwords.
   - If the brief or visual style is REALISTIC (e.g. cinematic_documentary, dark_tech_cyberpunk, retro_analog_35mm, minimal_monochrome): maintain authentic real-world lighting, rich filmic textures, and cinematic realism directly showing real-world subjects without buzzwords like "8k" or "octane render".

Return ONLY valid JSON with this structure:
{
    "scenes": [
        {
            "scene_number": 1,
            "duration": 4.0,
            "narration": "What is said in this scene",
            "visual_description": "What we see",
            "visual_prompt": "Smooth slow dolly-in toward a sleek aircraft wing cross-section in flight, glowing blue streamlines sweeping over the curved top surface and deflecting downward, fluid motion",
            "onscreen_text": "Short punchy caption text",
            "transition": "none",
            "sound_effect": "whoosh"
        }
    ]
}
"""

    async def plan_scenes(
        self,
        script_data: dict,
        platform: str = "Shorts",
        visual_style: Optional[str] = None,
        topic: str = "",
        description: str = "",
        strategy_data: Optional[dict] = None,
    ) -> ScenePlan:
        await log_manager.broadcast("Breaking script down into video scenes...", agent="SceneAgent")
        is_vertical = str(platform or "Shorts").lower() in {"shorts", "reels", "tiktok"}
        orientation = "vertical 9:16 portrait framing (keep main subject centered)" if is_vertical else "horizontal 16:9 widescreen framing"
        style_hint = f" Visual style direction: {visual_style}." if visual_style else ""
        context_lines = [
            f"Target Platform: {platform} ({orientation}).{style_hint}",
            "Keep each scene duration between 3.0 and 5.0 seconds.",
        ]
        if topic:
            context_lines.append(f"Core Topic: {topic}")
        if description:
            context_lines.append(f"User Creative Brief (STRICTLY FOLLOW STYLE & SUBJECT): {description}")
        if strategy_data:
            angle = strategy_data.get("content_angle")
            guidelines = strategy_data.get("format_guidelines")
            if angle:
                context_lines.append(f"Strategy Angle: {angle}")
            if guidelines:
                context_lines.append(f"Visual/Format Guidelines: {json.dumps(guidelines)}")
        context_lines.append(f"Script Data: {json.dumps(script_data)}")
        user_prompt = "\n".join(context_lines)
        raw_res = await self.run(self.SYSTEM_PROMPT, user_prompt, json_mode=True)
        validated = validate_ai_response(raw_res, ScenePlan)
        coverage = validated.validate_script_coverage(script_data)
        await log_manager.broadcast(f"Planned {len(validated.scenes)} scenes successfully; narration sequence coverage {coverage:.0%}.", agent="SceneAgent")
        return validated

