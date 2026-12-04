from app.agents.base import BaseAgent
from app.core.logging import log_manager
from app.models.ai_contracts import StrategyResult, validate_ai_response
import json

class StrategyAgent(BaseAgent):
    SYSTEM_PROMPT = """
You are an expert Content Strategist for clear, high-retention educational and storytelling videos.
Based on verified research data and the user's creative brief, formulate a strategy focused on visual clarity and real subject fidelity.

STRICT RULES:
- GROUNDED IN THE ACTUAL SUBJECT: Keep the angle and visual plan anchored directly to the real topic (e.g., for aeroplanes: wings, airflow streamlines, pressure difference, jet engines, flight control surfaces — NEVER build the whole video around cheesy physical gimmicks like hands out car windows, tug-of-war ropes, slamming textbooks, or glowing hand beams).
- RESPECT VISUAL FORMAT: If the user asks for an animated video, specify clean 2D/3D explainer animation, diagrams, or mechanical cutaways in "format_guidelines". If realistic/documentary, specify authentic real-world cinematography of the subject.
- DIRECTOR'S PLAN: Define one central question, the stakes, progression from context to escalation, and a specific payoff. Every beat must create curiosity, answer part of the question, raise stakes, or deliver the payoff. Remove scenes that do none of these.
- CREDIBLE HOOK: Avoid cheap clickbait ("teachers lied to you", "one weird trick"); open with a fascinating visual question or direct demonstration of the subject in action.

Return ONLY valid JSON with the following structure:
{
    "content_angle": "Core perspective or clear explanatory arc grounded in the topic",
    "target_audience_analysis": "Key preferences and pain points of the audience",
    "hook_strategy": "Framework used to hook the viewer visually in the first 3s",
    "format_guidelines": ["Show real subject mechanisms cleanly", "Match requested medium (animated cutaway vs realistic footage)", "Keep on-screen labels concise"]
}
"""

    async def develop_strategy(
        self,
        topic: str,
        research_data: dict,
        platform: str = "Shorts",
        strategy_dna: dict | None = None,
        description: str = "",
    ) -> StrategyResult:
        await log_manager.broadcast(f"Developing content strategy for topic '{topic}' on {platform}...", agent="StrategyAgent")
        directives = ""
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
