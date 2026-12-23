import json
import math
import re
from typing import Optional
from app.agents.base import BaseAgent
from app.core.logging import log_manager
from app.models.ai_contracts import ScenePlan, validate_ai_response


class SceneAgent(BaseAgent):
    SYSTEM_PROMPT = """
You are a Cinematographer & Scene Planner for AI-generated short-form videos (supporting both animated explainers and realistic live-action films).
Break down the provided script (hook + body + cta) into the exact number of scenes specified by the target-duration instructions. When no target duration is supplied, choose only as many scenes as the story needs (normally 3 to 10); never pad the storyboard with decorative shots. Each generated clip should be one coherent action, normally 3.5 to 5.0 seconds. The Core Topic and User Creative Brief are binding constraints. Every scene must depict the exact subject, entity, process, place, or event named in its own narration. Do not substitute a generic technology, science, business, or cinematic visual.

STORY ARC & CONTINUITY RULES:
- Build one complete micro-story: hook, context, escalation, payoff, and (when useful) close. Every scene must advance the same central question or objective; do not create a sequence of unrelated topic illustrations.
- Return a concise top-level "story_arc" describing the premise, escalation, and payoff.
- Give every scene a "narrative_beat" chosen from: hook, context, escalation, payoff, close. Use hook first; establish context early; escalate stakes or reveal information; deliver a concrete payoff near the end.
- Give every scene a "continuity_anchor" naming the recurring subject/object/environment details that must remain visually consistent. Reuse the same specific descriptors across scenes when the same subject returns; do not silently change its shape, color, scale, era, or identity.
- CAUSE AND EFFECT: Every scene after the hook must be a consequence of, response to, or meaningful next step from the previous scene. Do not jump to a new location or subject without a story reason.
- SHOT GRAMMAR: Deliberately vary shot scale and purpose (establishing/wide, medium action, close-up detail, reaction, reveal). Adjacent scenes must not repeat the same framing and motion.
- PAYOFF: Reserve a concrete reveal, decision, transformation, escape, answer, or consequence for the final one or two scenes. Resolve the opening question rather than ending on another attractive image.
- Change camera angle, distance, or action to create visual variety while preserving the same story world. A new shot must still be visibly connected to the previous story beat.

NARRATION & CONSISTENCY RULES:
- LOSSLESS SCRIPT SEGMENTATION: Distribute ALL of the script's hook, body, and cta across the scenes in exact order without dropping facts, changing numbers, or inventing a different CTA.
- CONCISE SPOKEN BEATS: Keep each scene's "narration" short (~6-10 flowing words per 4-5s scene, avoiding choppy fragment periods) so Edge TTS voiceover finishes inside its clip duration without forcing clip loops.
- ALIGNED ON-SCREEN TEXT: Keep "onscreen_text" short (2-5 words) and strictly consistent with that scene's narration (never introduce mismatched emojis, flags, or facts).

Each "visual_prompt" will be sent directly to a text-to-video diffusion model (Wan 2.2), so write every visual_prompt following these rules. Before returning, verify scene-by-scene that the visual_description and visual_prompt match the narration and Core Topic. A prompt that is cinematic but unrelated is invalid:
1. SUBJECT FIRST & CONCISE DIFFUSION FOCUS (28-55 WORDS): Start every visual_prompt IMMEDIATELY with the PRIMARY visible subject, its exact action, and its setting in the first 12 words (e.g. "Heavily armored medieval knights standing in pouring rain on a muddy battlefield...", "Space shuttle orbiter gliding silently over the glowing cratered lunar horizon..."). Put camera movement concisely AFTER the subject. Keep total length 28-55 words — NEVER pad with 100+ word lens/color essays, and NEVER open with camera jargon ("Slow dolly-in...", "Extreme close-up shallow depth of field...", "Hard cut to...").
2. ONE CONTINUOUS SHOT, FEW SUBJECTS & NO BODY PILES: Describe 1-3 clearly separated foreground subjects, ONE clear physical motion, ONE camera angle, and ONE cohesive setting over 3.5 to 5.0 seconds. NEVER ask for tangled heaps/piles of bodies, twitching limbs, swarming crowds of dozens/hundreds, complex human skeletons, or unsupported upright objects hovering in mid-air (every tool/weapon must be held or resting flat/leaned). Never stack multi-stage transitions or mix mutually exclusive perspectives in one clip. Scene 1 MUST clearly establish the user's primary requested subject in medium or wide shot — NEVER substitute an extreme close-up of a single raindrop, soil, hooves, or chainmail link.
3. LITERAL CORE SUBJECT & ERA FIDELITY: Match the exact requested subject and era (for historic/armored scenes, keep period stone, wood, parchment, and wool/linen attire, strictly avoiding modern patio umbrellas, tourists, streetlights, cars, or modern clothing; NEVER swap a requested vehicle or setting for an unrelated topic or orbital diagram). NEVER use real or proper character names in visual_prompt — describe the person visually (e.g. "a weathered king in saffron robes and turban" or "a knight in scarred steel armor"). Keep crowds in wide establishing shots only. Include realistic worn textures (sweat, dust, weathered fabric/steel), 1 lighting cue (e.g. golden hour rim light, torchlight flicker), and 1 weather/atmosphere cue (e.g. mist, monsoon rain, drifting smoke). NEVER use split-screen, collages, side-by-side comparisons, VS badges, UI cards, tiny map dots, geometric icons, or on-screen text inside visual_prompt.
4. SHOT SIZE, LENS & MOTION (MINIMAX H3 / WAN REALISM): Use clear cinematography wording: shot size (Extreme close-up, Close-up, Medium close-up, Medium shot, Cowboy shot, Wide shot, Low-angle hero shot, Tracking shot), realism focal length (35mm, 50mm, or 85mm; 14-24mm only for wide landscapes), ONE physical action, and ONE gentle camera move (slow dolly-in, tracking shot from behind, slow pan, tilt up, subtle handheld, static locked-off, or rack focus — never two camera moves in one shot). Do NOT put aspect ratio numbers like "16:9" or "9:16" in visual_prompt.
5. STRICT STYLE LOCK & MEDIUM FIDELITY: Obey the provided "Visual style direction" above any conflicting wording:
   - If Visual style direction is ANIMATED (e.g. animated_explainer_2d, animated_3d_pixar, corporate_vector_25d): describe rich stylized 2D/3D animated scenes, characters, or mechanical cutaways directly illustrating the core topic — NEVER add live-action camera/35mm film/photorealistic buzzwords.
   - If Visual style direction is REALISTIC (e.g. cinematic_documentary, dark_tech_cyberpunk, retro_analog_35mm, minimal_monochrome): maintain authentic real-world lighting, rich filmic textures, and cinematic realism directly showing real-world subjects — NEVER write "2D flat-design", "vector illustration", "no photorealism", "geometric icon", or "8k"/"octane render".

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
            "continuity_anchor": "same recurring spacecraft: matte white hull, amber engine glow"
        }
    ]
}
"""

    @staticmethod
    def _normalize_target_duration(plan: ScenePlan, target_duration: int) -> ScenePlan:
        """Allocate target duration without merging away distinct visual story beats."""
        target_dur = max(1.0, float(target_duration))
        scenes = sorted(plan.scenes, key=lambda s: s.scene_number)
        max_clip = 5.0
        target_count = max(1, math.ceil(target_dur / max_clip))
        if len(scenes) != target_count:
            raise ValueError(
                f"Storyboard must contain exactly {target_count} scenes for {target_dur:.1f}s "
                f"(maximum {max_clip:.1f}s per clip); received {len(scenes)}. "
                "Regenerate the storyboard instead of merging scenes and discarding their visual prompts."
            )
        raw_total = sum(max(1.0, float(s.duration or 4.0)) for s in scenes)
        per_clip_cap = max_clip
        allocated: list[float] = []
        for s in scenes:
            scaled = (max(1.0, float(s.duration or 4.0)) / raw_total) * target_dur
            allocated.append(round(min(per_clip_cap, max(1.0, scaled)), 1))

        diff = round(target_dur - sum(allocated), 1)
        if abs(diff) > 0:
            # Distribute remainder cleanly within per_clip_cap bounds
            for i in range(len(allocated) - 1, -1, -1):
                room = round(per_clip_cap - allocated[i], 1) if diff > 0 else round(allocated[i] - 1.0, 1)
                if room <= 0:
                    continue
                delta = min(abs(diff), room)
                allocated[i] = round(allocated[i] + (delta if diff > 0 else -delta), 1)
                diff = round(diff - (delta if diff > 0 else -delta), 1)
                if abs(diff) < 0.05:
                    break
            if abs(diff) >= 0.05:
                raise ValueError(
                    f"Could not allocate {target_dur:.1f}s across {len(scenes)} clips without exceeding "
                    f"the {max_clip:.1f}s per-clip limit (remaining {diff:.1f}s)."
                )

        for idx, (s, dur) in enumerate(zip(scenes, allocated), start=1):
            s.scene_number = idx
            s.duration = dur
        plan.scenes = scenes
        return plan

    async def plan_scenes(
        self,
        script_data: dict,
        platform: str = "Shorts",
        visual_style: Optional[str] = None,
        topic: str = "",
        description: str = "",
        strategy_data: Optional[dict] = None,
        reel_format: str = "standard",
        target_duration: Optional[int] = None,
        editorial_guidelines: Optional[str] = None,
    ) -> ScenePlan:
        from app.services.story_pacing import build_reel_story_blueprint

        await log_manager.broadcast("Breaking script down into video scenes...", agent="SceneAgent")
        is_vertical = str(platform or "Shorts").lower() in {"shorts", "reels", "tiktok"}
        orientation = "vertical 9:16 portrait framing (keep main subject centered)" if is_vertical else "horizontal 16:9 widescreen framing"
        style_hint = f" Visual style direction: {visual_style}." if visual_style else ""
        if target_duration and target_duration > 0:
            blueprint = build_reel_story_blueprint(target_duration, reel_format=reel_format)
            est_scenes = blueprint.target_clips
            if reel_format == "quote_reel":
                if est_scenes >= 3:
                    quote_overlay_rule = (
                        f"PROGRESSIVE QUOTE STORYTELLING ({est_scenes} clips · DO NOT LEAVE MIDDLE CLIPS BLANK): "
                        "Distribute the tension across EVERY scene's 'onscreen_text' as crisp uppercase micro-beats (Scene 1 poses the opening clause/tension, "
                        "middle escalation scenes deliver 2-5 word escalating truths/struggle lines building momentum, and the final scene delivers the culminating quote punchline + '\\n— Author' if provided). "
                        "NEVER put 'Save this.' or 'Follow' in onscreen_text."
                    )
                else:
                    quote_overlay_rule = (
                        "Keep 'onscreen_text' strictly limited to clean uppercase quote lines (if 1 scene: 'Line 1\\nLine 2'; if 2 scenes: put whole Line 1 in Scene 1 and whole Line 2 punchline in the final scene). "
                        "If Script Data includes an author line (e.g. '— Author'), preserve '\\n— Author' as the final line of the last scene's 'onscreen_text' — NEVER put 'Save this.' or 'Follow' in onscreen_text."
                    )
                context_lines = [
                    f"Target Platform: {platform} ({orientation}).{style_hint}",
                    f"REEL FORMAT: QUOTE REEL — STRICT TOTAL DURATION: {int(target_duration)}s (EXACTLY {est_scenes} dynamic dramatic visual scene(s), up to 5.0s per scene).",
                    quote_overlay_rule,
                    blueprint.scene_directive,
                    "Set each scene's 'narration' cleanly across the quote words so script coverage holds.",
                    "VISUAL-TO-QUOTE COHESION & MODEL CLARITY (CRITICAL): Design visual_prompt with ONE simple realistic person in clear natural or warm key lighting directly dramatizing the quote (progressing from tension/effort to resolve/steady motion). Keep EXACTLY the same clothing/headwear across all scenes, avoid 'crushed black' or 'silhouette' darkness, avoid weapons/swords/steep snow slopes that video models distort or hallucinate, and keep visual_prompt 25-40 simple words with NO text in image.",
                ]
            elif target_duration <= 5:
                context_lines = [
                    f"Target Platform: {platform} ({orientation}).{style_hint}",
                    f"STRICT TARGET DURATION OVERRIDE: {int(target_duration)}.0 SECONDS TOTAL.",
                    f"Return EXACTLY 1 scene with \"duration\": {float(target_duration):.1f}, containing all narration from the script cleanly.",
                    blueprint.scene_directive,
                ]
            else:
                context_lines = [
                    f"Target Platform: {platform} ({orientation}).{style_hint}",
                    f"STRICT TARGET DURATION OVERRIDE: {int(target_duration)}.0 SECONDS TOTAL (overrides default 6-10 scene count).",
                    f"Return EXACTLY {est_scenes} scene(s), no more and no fewer, each no longer than 5.0 seconds, whose durations sum cleanly to {float(target_duration):.1f} seconds. Do not add cutaway or filler scenes.",
                    blueprint.scene_directive,
                ]
        elif reel_format == "quote_reel":
            requested_armor = bool(re.search(
                r"\b(?:armor|armour|armored|armoured|knight|knights|warrior|warriors|sword|swords|shield|weapon|weapons|samurai|spartan|gladiator|viking)\b",
                f"{topic} {description}".lower(),
            ))
            clarity_rule = (
                "VISUAL-TO-QUOTE COHESION & MODEL CLARITY (CRITICAL): Design 'visual_prompt' with ONE foreground warrior in consistent forged armor (same helmet/hair and same weapon across every scene) performing ONE slow, physically grounded motion (e.g. standing firm on stone battlements with cape and war banners snapping in steady wind, slow deliberate walk through mist, or slowly drawing a sword, with distant marching silhouettes and drifting embers behind them, 28-45 words). "
                "PHYSICS & ERA LOCK: NEVER include mid-air flying arrows/projectiles, exploding buildings, chaotic mud splashes, or sudden weapon slams (5B video models freeze or teleport fast ballistics). NEVER turn medieval/samurai warriors into sci-fi tech-plate, glowing chest cores, or neon strips; zero 'crushed black' darkness, and NO text inside the image."
                if requested_armor
                else "VISUAL-TO-QUOTE COHESION & MODEL CLARITY (CRITICAL): Design 'visual_prompt' with ONE simple realistic person in clear natural/warm lighting dramatizing the quote with consistent clothing across scenes, 25-40 simple words, zero 'crushed black' darkness, zero complex medieval armor/weapons, and NO text inside the image."
            )
            context_lines = [
                f"Target Platform: {platform} ({orientation}).{style_hint}",
                "REEL FORMAT: QUOTE REEL — Return EXACTLY 1 dynamic dramatic scene of duration 6.0 seconds (or at most 2 scenes totaling 6-8 seconds).",
                "Put the full 2-line uppercase quote cleanly in 'onscreen_text' (with a newline between the 2 lines) and preserve any '\\n— Author' attribution on the last line; set 'narration' to the exact quote text so script coverage holds. NEVER include 'Save this' or 'Follow' in onscreen_text.",
                clarity_rule,
            ]
        else:
            context_lines = [
                f"Target Platform: {platform} ({orientation}).{style_hint}",
                "Keep each scene duration between 3.0 and 5.0 seconds.",
            ]
        if topic:
            context_lines.append(f"Core Topic: {topic}")
            from app.services.visual_dna_service import VisualDNAService
            if VisualDNAService.is_visual_scene_request(topic, description):
                context_lines.append(
                    f"LITERAL VISUAL FIDELITY: Every scene (especially Scene 1) must visually show '{topic}' clearly on screen right from frame 1. Never substitute unrelated objects or macro raindrop/soil detours."
                )
        if description:
            context_lines.append(f"User Creative Brief (STRICTLY FOLLOW STYLE & SUBJECT): {description}")
        if strategy_data:
            angle = strategy_data.get("content_angle")
            guidelines = strategy_data.get("format_guidelines")
            if angle:
                context_lines.append(f"Strategy Angle: {angle}")
            if guidelines:
                context_lines.append(f"Visual/Format Guidelines: {json.dumps(guidelines)}")
        if editorial_guidelines:
            context_lines.append(editorial_guidelines)
        from app.services.studio_rules_service import get_studio_rules
        studio_rules = get_studio_rules()
        if studio_rules.get("visual_style_directive"):
            context_lines.append(f"Global Visual Style Directive: {studio_rules['visual_style_directive']}")
        context_lines.append(f"Script Data: {json.dumps(script_data)}")
        user_prompt = "\n".join(context_lines)
        last_err: Optional[Exception] = None
        validated: Optional[ScenePlan] = None
        expected_clips = max(1, math.ceil(float(target_duration) / 5.0)) if (target_duration and target_duration > 0) else None
        for attempt in range(3):
            count_hint = (
                f" YOU MUST OUTPUT EXACTLY {expected_clips} SEPARATE SCENE OBJECTS IN 'scenes' (DO NOT COLLAPSE INTO 1 SCENE)."
                if expected_clips
                else ""
            )
            prompt_for_run = user_prompt if not last_err else (
                f"{user_prompt}\nCORRECTION REQUIRED: {last_err}{count_hint} Return valid ScenePlan JSON with exact scene count and only scene objects in 'scenes'."
            )
            raw_res = await self.run(self.SYSTEM_PROMPT, prompt_for_run, json_mode=True)
            try:
                validated = validate_ai_response(raw_res, ScenePlan)
                if reel_format == "quote_reel":
                    for sc in validated.scenes:
                        if sc.onscreen_text:
                            cleaned_overlay = re.sub(
                                r"(?:\n|\s)*\b(?:save\s+this|follow\s+for\s+more|share\s+this|like\s+and\s+follow|subscribe)\.?$",
                                "",
                                sc.onscreen_text,
                                flags=re.IGNORECASE,
                            ).strip()
                            sc.onscreen_text = cleaned_overlay or sc.onscreen_text
                if target_duration and target_duration > 0:
                    validated = self._normalize_target_duration(validated, int(target_duration))
                validated.validate_story_structure()
                coverage = validated.validate_script_coverage(script_data)
                last_err = None
                break
            except ValueError as exc:
                last_err = exc
                if attempt == 2:
                    raise
        assert validated is not None
        await log_manager.broadcast(f"Planned {len(validated.scenes)} scenes successfully; narration sequence coverage {coverage:.0%}.", agent="SceneAgent")
        return validated

