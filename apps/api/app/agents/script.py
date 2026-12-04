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
3. SPOKEN CLARITY & NATURAL TONE: Write natural, engaging, grammatically clean English directly explaining the real subject step-by-step. Never use cliché filler ("in this video", "game changer", "let's dive in"), fake contrarian gimmicks ("here's the lie you learned in school"), bracketed stage directions (NEVER write `[pause]`, `[1.5 second silence]`, or `(beat)` inside hook/body/cta), or cheesy recurring physical metaphors.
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
        reel_format: str = "standard",
        target_duration: Optional[int] = None,
    ) -> ScriptResult:
        from app.services.visual_dna_service import VisualDNAService

        await log_manager.broadcast(f"Writing script based on strategy & grounded research for {platform}...", agent="ScriptAgent")
        sections = [f"Platform: {platform}"]
        if topic and VisualDNAService.is_visual_scene_request(topic, description or ""):
            sections.append(
                f"LITERAL VISUAL SUBJECT LOCK: The user wants a visual scene depicting '{topic}'.\n"
                "- Support the exact requested scene/era/vehicles verbally instead of debunking or switching subjects.\n"
                "- Do NOT invent contrary trivia twists or replace the subject with something else."
            )
        if reel_format == "quote_reel":
            q_dur = int(target_duration) if (target_duration and target_duration > 0) else 6
            sections.append(
                f"REEL FORMAT: TIMELESS MOTIVATIONAL / STOIC QUOTE REEL ({q_dur}s ON-SCREEN TEXT ONLY — ZERO VOICEOVER, ZERO CTA).\n"
                "- Write ONE iconic, punchy 2-line quote about HUMAN COURAGE, DISCIPLINE, URGENCY, SILENT WORK, OR SELF-MASTERY (6-16 words total across hook + body).\n"
                "- CRITICAL: Do NOT narrate or describe the background video props/weather in the quote (NEVER use words like 'blades', 'ridge', 'armor', 'chainmail', 'rain', 'spear', 'helmet', 'mud', or 'fog' inside hook or body — let the visuals carry the storm while the words speak directly to the viewer's life and discipline).\n"
                "- Model the cadence and impact on sharp rhetorical contrast like:\n"
                "  * hook: \"If not you, then who?\" | body: \"If not now, then when?\"\n"
                "  * hook: \"No one is coming to save you.\" | body: \"Become the person who does.\"\n"
                "  * hook: \"Work in complete silence.\" | body: \"Let discipline make the noise.\"\n"
                "- Put Line 1 in 'hook', Line 2 (the punchline) in 'body', and set 'cta' to \"\" (EMPTY STRING — NEVER write 'Save this.', 'Follow for more.', or any social CTA).\n"
                "- If the User Brief supplies an explicit quote, use that exact quote verbatim.\n"
                f"- Set \"estimated_duration\": {q_dur}."
            )
        elif target_duration and target_duration > 0:
            word_min = max(3, int(round(target_duration * 1.25)))
            word_max = max(word_min + 2, int(round(target_duration * 1.75)))
            short_note = (
                " For <= 6s reels, write ONE smooth 5-8 word sentence in 'hook', keep 'body' minimal or '', and 'cta' 0-3 words."
                if target_duration <= 6
                else " Use smooth flowing clauses instead of choppy fragment periods (periods add long TTS pauses)."
            )
            sections.append(
                f"STRICT TARGET DURATION OVERRIDE: {target_duration} SECONDS (OVERRIDES DEFAULT 40-50s WORD COUNT).\n"
                f"- Write a complete narration totaling AT MOST {word_min}-{word_max} words combined across hook + body + cta so Edge TTS spoken audio finishes INSIDE {target_duration} seconds without looping video clips.{short_note}\n"
                f"- Set \"estimated_duration\": {int(target_duration)}."
            )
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
        if reel_format == "quote_reel":
            # Keep quote reels free of generic social CTAs so 'SAVE THIS.' never gets burned over quotes
            cta_lower = (validated.cta or "").strip().lower()
            if not cta_lower or any(k in cta_lower for k in ("save", "follow", "share", "like", "subscribe", "comment")):
                validated.cta = ""
            total_text = f"{validated.hook} {validated.body} {validated.cta}".strip()
            validated.word_count = len(total_text.split())
        if target_duration and target_duration > 0:
            validated.estimated_duration = int(target_duration)
        await log_manager.broadcast(f"Script generated! Estimated duration: {validated.estimated_duration}s ({validated.word_count} words)", agent="ScriptAgent")
        return validated

