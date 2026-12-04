from typing import Optional
from app.agents.base import BaseAgent
from app.core.logging import log_manager
from app.models.ai_contracts import ScenePlan, validate_ai_response
import json


class SceneAgent(BaseAgent):
    SYSTEM_PROMPT = """
You are a Cinematographer & Scene Planner for AI-generated short-form videos (supporting both animated explainers and realistic live-action films).
Break down the provided script (hook + body + cta) into 6 to 10 tight visual scenes (3.5 to 5.0 seconds each so clips never feel repetitive).

STORY ARC & CONTINUITY RULES:
- Build one complete micro-story: hook, context, escalation, payoff, and (when useful) close. Every scene must advance the same central question or objective; do not create a sequence of unrelated topic illustrations.
- Return a concise top-level "story_arc" describing the premise, escalation, and payoff.
- Give every scene a "narrative_beat" chosen from: hook, context, escalation, payoff, close. Use hook first; establish context early; escalate stakes or reveal information; deliver a concrete payoff near the end.
- Give every scene a "continuity_anchor" naming the recurring subject/object/environment details that must remain visually consistent.
- DIRECTOR ACTION CONTRACT: every scene must include "action" (one observable physical event), "cause" (why it happens now), "state_change" (what visibly changes), "shot_type" (extreme_wide, wide, medium, close_up, extreme_close_up, overhead, tracking, point_of_view, insert, reaction, reveal), "visual_state_before", and "visual_state_after".
- State hand-off is exact: each scene's visual_state_before must describe the same concrete state as the previous scene's visual_state_after. Each scene must end in a materially different state. Never repeat the same physical action in different words.
- Track the recurring subject's position, orientation, condition/damage, and immediate environment where relevant. Keep details physically plausible and cumulative.
- Adjacent scenes should use different shot types; shot variety must serve the story, not be decorative. Reuse the same specific descriptors across scenes when the same subject returns; do not silently change its shape, color, scale, era, or identity.
- CAUSE AND EFFECT: Every scene after the hook must be a consequence of, response to, or meaningful next step from the previous scene. Do not jump to a new location or subject without a story reason.
- SHOT GRAMMAR: Deliberately vary shot scale and purpose (establishing/wide, medium action, close-up detail, reaction, reveal). Adjacent scenes must not repeat the same framing and motion.
- PAYOFF: Reserve a concrete reveal, decision, transformation, escape, answer, or consequence for the final one or two scenes. Resolve the opening question rather than ending on another attractive image.
- Change camera angle, distance, or action to create visual variety while preserving the same story world. A new shot must still be visibly connected to the previous story beat.

NARRATION & CONSISTENCY RULES:
- LOSSLESS SCRIPT SEGMENTATION: Distribute ALL of the script's hook, body, and cta across the scenes in exact order without dropping facts, changing numbers, or inventing a different CTA.
- CONCISE SPOKEN BEATS: Keep each scene's "narration" to roughly 8-14 words so the voiceover naturally fits its 3.5-5.0s clip without rushing or getting cut off.
- ALIGNED ON-SCREEN TEXT: Keep "onscreen_text" short (2-6 words) and strictly consistent with that scene's narration (never introduce mismatched emojis, flags, or facts).

Each "visual_prompt" will be sent directly to a text-to-video diffusion model (Wan 2.2), so write every visual_prompt following these rules:
1. SINGLE CONTINUOUS SHOT & DIFFUSION SIMPLICITY: Describe ONE primary subject, ONE clear physical action, and ONE cohesive setting. Never overload a 4-second clip with multiple unrelated micro-events or props, and NEVER use split-screen, collages, side-by-side comparisons, VS badges, UI cards, or on-screen text inside visual_prompt.
2. LITERAL SUBJECT VISUALS (ZERO SILLY METAPHORS): Always show the ACTUAL subject or mechanism in action (e.g., aircraft wing cross-section slicing curved airflow streamlines, spinning turbine blades compressing air, plane banking smoothly through clouds). NEVER invent goofy human-acting props, hands waving/pushing tables, slammed textbooks, chalkboards, muddy tug-of-war ropes, or glowing beams coming out of palms — even if narration uses a brief metaphor, visualize the real subject directly.
3. EXPLICIT MOTION & CAMERA FRAMING: Specify one concrete motion happening over 3.5-5.0 seconds plus one clear camera movement (e.g., slow dolly-in, smooth aerial tracking shot, gentle arc pan), composed cleanly for the target orientation (vertical 9:16 portrait framing for Shorts/Reels/TikTok, widescreen for YouTube). Do NOT put aspect ratio numbers like "16:9" or "9:16" in visual_prompt.
4. CORE SUBJECT & MEDIUM FIDELITY: Match the requested visual medium strictly:
   - If the brief or visual style is ANIMATED (e.g. animated_explainer_2d, animated_3d_pixar, corporate_vector_25d): describe stylized 2D vector or 3D animated visuals, clean diagrams, mechanical cutaways, and bright color-coded motion directly illustrating the core topic — NEVER add live-action camera/35mm film/photorealistic buzzwords.
   - If the brief or visual style is REALISTIC (e.g. cinematic_documentary, dark_tech_cyberpunk, retro_analog_35mm, minimal_monochrome): maintain authentic real-world lighting, rich filmic textures, and cinematic realism directly showing real-world subjects without buzzwords like "8k" or "octane render".

Before returning JSON, verify that every scene advances the same central question, each scene follows causally from the previous beat, the recurring subject remains identifiable, and the final scene delivers the payoff. Rewrite any decorative or interchangeable scene.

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
            "sound_effect": "whoosh",
            "narrative_beat": "hook",
            "continuity_anchor": "same recurring spacecraft: matte white hull, amber engine glow",
            "action": "the ship fires its starboard thrusters to rotate away from the event horizon",
            "cause": "gravity has turned the bow toward the black hole",
            "state_change": "the bow rotates away while the ship continues drifting inward",
            "shot_type": "tracking",
            "visual_state_before": "matte white ship bow points toward black hole; starboard thrusters idle",
            "visual_state_after": "matte white ship bow rotated away; starboard thrusters glow; ship still drifts inward"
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
        validated.validate_story_structure()
        if len(validated.scenes) >= 4:
            try:
                validated.validate_director_progression()
            except ValueError as first_error:
                repair_prompt = (
                    f"{user_prompt}\\n\\nDIRECTOR QA REPAIR REQUIRED: {first_error}. "
                    "Rewrite the complete storyboard while preserving the script and story arc. "
                    "Give every scene a distinct physical action, cause, visible state change, "
                    "valid shot_type, and exact state hand-off. Return only JSON."
                )
                repaired = await self.run(self.SYSTEM_PROMPT, repair_prompt, json_mode=True)
                validated = validate_ai_response(repaired, ScenePlan)
                validated.validate_story_structure()
                validated.validate_director_progression()
        await log_manager.broadcast(f"Planned {len(validated.scenes)} scenes successfully.", agent="SceneAgent")
        return validated

