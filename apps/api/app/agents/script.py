from typing import Dict, List, Optional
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
        avoid_quotes: Optional[List[str]] = None,
        candidate_quotes: Optional[List[Dict[str, str]]] = None,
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
            import random
            q_dur = int(target_duration) if (target_duration and target_duration > 0) else 6
            lens = random.choice([
                "Use a concrete physical or elemental metaphor (time, iron, tide, shadow, weight, echo) — NOT a 'you don't need X' contrast.",
                "Use a blunt, unexpected one-breath truth followed by a calm consequence.",
                "Use an inverted expectation or paradox where stillness/restraint proves louder than force.",
                "Use a stark, memorable imperative addressed directly to craft, mastery, or endurance.",
                "Use an unsentimental observation about price, patience, or unseen preparation.",
            ])
            quote_rules = (
                f"REEL FORMAT: ORIGINAL SHORT QUOTE REEL ({q_dur}s ON-SCREEN TEXT ONLY — ZERO VOICEOVER, ZERO CTA).\n"
                "- Write ONE original, vivid 2-line quote specifically rooted in the Topic and User Brief (6-16 words total across hook + body).\n"
                f"- CREATIVE ANGLE FOR THIS REEL: {lens}\n"
                "- ANTI-CLICHE RULE: NEVER use recycled AI stoic formulas or templates like "
                "'You don't need...', 'You just need...', 'No one is coming to save you', "
                "'You were not made to...', 'The world demands...', 'Work in silence', or 'If not you, then who?'.\n"
                "- Vary sentence syntax and imagery from generic hustle slogans, while keeping the words crisp enough to read in seconds.\n"
                "- CRITICAL: Do NOT narrate background props/weather (NEVER use words like 'blades', 'ridge', 'armor', 'chainmail', 'rain', 'spear', 'helmet', 'mud', or 'fog' inside hook or body — let the visuals show the scene while the quote captures its meaning).\n"
                "- Put Line 1 in 'hook', Line 2 (the punchline/turn) in 'body', and set 'cta' to \"\" (EMPTY STRING — NEVER write 'Save this.' or social CTAs).\n"
                "- If the User Brief supplies an explicit quote verbatim, use that exact quote.\n"
                f"- Set \"estimated_duration\": {q_dur}."
            )
            if candidate_quotes:
                formatted_candidates = "\n".join(
                    f"  {idx}. \"{c.get('quote', '')}\" — {c.get('author', 'Unknown')}"
                    for idx, c in enumerate(candidate_quotes[:10], 1)
                    if c.get("quote")
                )
                if formatted_candidates:
                    quote_rules += (
                        "\n- REAL CURATED ONLINE QUOTES RETRIEVED FOR THIS TOPIC (STRONGLY PREFER PICKING ONE BELOW):\n"
                        + formatted_candidates
                        + "\n  Pick the single strongest quote above matching the Topic/Brief (you may split it cleanly across Line 1 'hook' and Line 2 'body', or condense slightly to <= 18 words without losing its authentic voice). Do NOT substitute generic AI clichés when a real quote above fits."
                    )
            if avoid_quotes:
                formatted_avoid = "\n".join(f"  - {q}" for q in avoid_quotes[:10])
                quote_rules += (
                    "\n- DO NOT REUSE OR CLOSELY PARAPHRASE ANY RECENT QUOTE BELOW (write a completely new structure and idea):\n"
                    + formatted_avoid
                )
            sections.append(quote_rules)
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
        if reel_format == "quote_reel":
            raw_res = await self.run(self.SYSTEM_PROMPT, user_prompt, json_mode=True, temperature=0.85)
        else:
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

