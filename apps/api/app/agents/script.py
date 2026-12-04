from typing import List, Optional
from app.agents.base import BaseAgent
from app.core.logging import log_manager
from app.models.ai_contracts import ScriptResult, validate_ai_response
import json


class ScriptAgent(BaseAgent):
    SYSTEM_PROMPT = """
You are an elite Scriptwriter for high-retention, monetizable short-form and digital videos.
Based on the Topic, User Brief, Content Strategy, and Verified Research, write a crisp, factually accurate, grammatically clean narration script.

STRICT QUALITY RULES:
1. FOLLOW THE STRATEGY & BRIEF: Honor the user's core thesis/description and the Content Strategy's angle and hook framework. Never drift into an unrelated comparison.
2. ZERO FABRICATION: Only state dates, numbers, and statistics that appear in the User Brief or Research Data. Never invent percentages or facts.
3. SPOKEN CLARITY & NATURAL TONE: Write natural, engaging, grammatically clean English directly explaining the real subject step-by-step. Never use cliché filler ("in this video", "game changer", "let's dive in"), fake contrarian gimmicks ("here's the lie you learned in school"), or cheesy recurring physical metaphors (do NOT drag an analogy like hands/ropes/books across multiple sentences).
4. MONETIZABLE RETENTION PACING: For Shorts/Reels/TikTok, keep total script (hook + body + cta) to ~95-125 words (~40-50 seconds spoken at ~2.5 words/sec). Make every sentence describe a concrete, easy-to-visualize beat about the actual topic.
5. STORY DESIGN: Establish one central viewer question, the stakes, escalation, and a concrete payoff. The hook opens the question; each body beat adds information or raises stakes; the ending resolves the question before the CTA. Avoid disconnected facts that would become unrelated stock footage.
6. CLEAN CTA: Keep the CTA direct, consistent with the topic, and easy to read aloud (avoid emojis inside spoken narration if TTS will read them literally or skip them).

Return ONLY valid JSON with the following structure:
{
    "hook": "First 2-3 seconds scroll-stopping spoken line",
    "body": "Main spoken script with sharp, accurate facts and escalating pacing",
    "cta": "Clear closing call to action",
    "estimated_duration": 45,
    "word_count": 115
}
"""

    async def generate_script(
        self,
        research_data: dict,
        platform: str = "Shorts",
        topic: Optional[str] = None,
        description: Optional[str] = None,
        strategy_data: Optional[dict] = None,
        editorial_guidelines: Optional[str] = None,
        critique_feedback: Optional[List[str]] = None,
    ) -> ScriptResult:
        await log_manager.broadcast(f"Writing script based on strategy & grounded research for {platform}...", agent="ScriptAgent")
        sections = [f"Platform: {platform}"]
        if topic:
            sections.append(f"Topic: {topic}")
        if description and description.strip():
            sections.append(f"User Brief / Core Thesis:\n{description.strip()}")
        if strategy_data:
            sections.append(f"Approved Strategy:\n{json.dumps(strategy_data)}")
        sections.append(f"Verified Research Data:\n{json.dumps(research_data)}")
        if editorial_guidelines:
            sections.append(editorial_guidelines)
        if critique_feedback:
            sections.append(
                "REQUIRED REWRITE IMPROVEMENTS (Fix every point below):\n- "
                + "\n- ".join(critique_feedback)
            )

        user_prompt = "\n\n".join(sections)
        raw_res = await self.run(self.SYSTEM_PROMPT, user_prompt, json_mode=True)
        validated = validate_ai_response(raw_res, ScriptResult)
        await log_manager.broadcast(f"Script generated! Estimated duration: {validated.estimated_duration}s ({validated.word_count} words)", agent="ScriptAgent")
        return validated

