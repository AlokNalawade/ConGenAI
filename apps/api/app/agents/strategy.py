from app.agents.base import BaseAgent
from app.core.logging import log_manager
from app.models.ai_contracts import StrategyResult, validate_ai_response
import json
import re

class StrategyAgent(BaseAgent):
    SYSTEM_PROMPT = """
You are an expert Content Strategist for clear, high-retention educational and storytelling videos.
Based on verified research data and the user's creative brief, formulate a strategy focused on visual clarity and real subject fidelity.

STRICT RULES:
- GROUNDED IN THE ACTUAL SUBJECT: Keep the angle and visual plan anchored directly to the real topic and characters/mechanisms (e.g., historic leaders, forts, aircraft wings, jet turbines — NEVER invent cheesy prop analogies like hands out car windows, tug-of-war ropes, slamming textbooks, tiny pulsing dots on maps, or static black text cards).
- OBEY THE LOCKED VISUAL STYLE: Follow the provided Locked Visual Style strictly. If realistic (e.g., cinematic_documentary), plan rich real-world historical/cinematic visuals and NEVER propose "2D flat-design" or "no photorealism". If animated (e.g., animated_explainer_2d, animated_3d_pixar), plan expressive full-scene animated storytelling or cutaways.
- DIRECTOR'S PLAN: Define one central question, the stakes, progression from context to escalation, and a specific payoff. Every beat must create curiosity, answer part of the question, raise stakes, or deliver the payoff. Remove scenes that do none of these.
- NO READABLE TEXT IN VIDEO SCENES: Never ask video generation scenes to render readable words, Devanagari script, titles, or labels on parchment/screens; keep text overlays solely in short 2-4 word UI captions.
- CREDIBLE HOOK: Avoid cheap clickbait ("teachers lied to you", "one weird trick"); open with a powerful visual scene, fascinating question, or compelling historical/technical tension.

Return ONLY valid JSON with the following structure:
{
    "content_angle": "Core perspective or clear explanatory arc grounded in the topic",
    "target_audience_analysis": "Key preferences and pain points of the audience",
    "hook_strategy": "Framework used to hook the viewer visually in the first 3s",
    "format_guidelines": ["Show real subject scenes and action cleanly", "Strictly match the locked visual style", "Keep on-screen labels concise without putting readable text inside generated video prompts"]
}
"""

    async def develop_strategy(
        self,
        topic: str,
        research_data: dict,
        platform: str = "Shorts",
        strategy_dna: dict | None = None,
        description: str = "",
        visual_style: str | None = None,
        reel_format: str = "standard",
        target_duration: int | None = None,
    ) -> StrategyResult:
        import math

        from app.services.story_pacing import build_reel_story_blueprint
        from app.services.visual_dna_service import VisualDNAService

        await log_manager.broadcast(f"Developing content strategy for topic '{topic}' on {platform}...", agent="StrategyAgent")
        directives = ""
        if VisualDNAService.is_visual_scene_request(topic, description):
            directives += (
                f"\nLITERAL VISUAL SUBJECT LOCK: The creator asked for a visual depiction of '{topic}'.\n"
                "- Depict that exact subject, era, and scene faithfully from frame 1. NEVER contradict, debunk, swap vehicles/characters, or turn it into a trivia twist.\n"
            )
        blueprint = build_reel_story_blueprint(target_duration, reel_format=reel_format)
        if target_duration and target_duration > 0:
            directives += (
                f"\nTARGET DURATION CONSTRAINT: {target_duration} SECONDS (~{blueprint.target_clips} visual scene(s) max, up to 5s each).\n"
                f"{blueprint.strategy_directive}\n"
            )
        else:
            directives += f"\n{blueprint.strategy_directive}\n"
        if reel_format == "quote_reel":
            requested_armor = bool(re.search(
                r"\b(?:armor|armour|armored|armoured|knight|knights|warrior|warriors|sword|swords|shield|weapon|weapons|samurai|spartan|gladiator|viking)\b",
                f"{topic} {description}".lower(),
            ))
            subject_guidance = (
                "- Pair an authentic, memorable 2-line quote with EPIC MEDIEVAL WAR / BATTLE visuals when battle/war is requested: 1-2 clearly separated hero warriors in forged heavy steel plate armor clashing swords or charging with shield & sword in the foreground, backed by an atmospheric castle siege, flaming arrows, siege smoke, and distant armies in warm torchlight or golden-hour/overcast light (heroic game-cinematic scale — NEVER quiet chapels, sci-fi corridors, horror/skulls, or tangled foreground body piles).\n"
                if requested_armor
                else "- Pair an authentic, memorable 2-line quote matched to the exact theme and mood of the topic with simple, well-lit, real-world human discipline visuals (clearly visible face/outfit, natural daylight or warm key lighting — NEVER crushed black silhouettes, medieval armor/swords, or extreme snow slopes).\n"
            )
            directives += (
                "\nREEL FORMAT: TIMELESS QUOTE REEL (TEXT-ONLY OVER CINEMATIC VISUALS)\n"
                + subject_guidance
                + "- Keep the exact same character clothing/headwear across all scenes (never add a helmet or hood in Scene 1 and drop it in Scene 2).\n"
                "- Prefer real timeless wisdom from retrieved sources/quotes over generic self-help clichés ('the world tensed', 'you were not made to', 'work in silence').\n"
                "- NEVER write quote text that describes visual props in the scene, and NEVER propose social CTAs like 'Save this' or 'Follow'.\n"
                "- Keep format_guidelines focused on centered crisp uppercase quote typography and clean, simple action visuals supporting the quote.\n"
            )
        if visual_style:
            directives += f"\nLOCKED VISUAL STYLE (DO NOT OVERRIDE OR CONTRADICT): {visual_style}\n"
        if description:
            directives += f"\nUSER CREATIVE BRIEF (MUST RESPECT STYLE & FORMAT): {description}\n"
        if strategy_dna:
            directives += (
                f"\nSTRATEGIC BATCH DIRECTIVES (MUST ADHERE TO):\n"
                f"- Assigned Angle: {strategy_dna.get('angle', 'N/A')}\n"
                f"- Hook Strategy Framework: {strategy_dna.get('hook_strategy', 'Pattern Interrupt')}\n"
                f"- Visual Style Pack: {strategy_dna.get('visual_style_pack', 'Auto')}\n"
                f"- Differentiator: {strategy_dna.get('differentiator', 'Unique perspective')}\n"
                f"- Avoid Overlapping With: {strategy_dna.get('avoid_overlap_with', [])}\n"
            )
        user_prompt = f"Topic: {topic}\nPlatform: {platform}\nResearch Data: {json.dumps(research_data)}{directives}"
        raw_res = await self.run(self.SYSTEM_PROMPT, user_prompt, json_mode=True)
        validated = validate_ai_response(raw_res, StrategyResult)
        await log_manager.broadcast(f"Strategy formulated: Angle '{validated.content_angle}', Hook '{validated.hook_strategy}'", agent="StrategyAgent")
        return validated
