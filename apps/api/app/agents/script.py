from typing import Dict, List, Optional
from app.agents.base import BaseAgent
from app.core.logging import log_manager
from app.models.ai_contracts import ScriptResult, validate_ai_response
import json
import re


_AI_SLOP_QUOTE_MARKERS = (
    "the whole world",
    "the world demands",
    "you don't need the world",
    "you were not made to",
    "no one is coming to save you",
    "work in complete silence",
    "if not you, then who",
    "quiet step answered",
    "silence doesn't break first",
)


def _brief_has_explicit_quote_or_overlay(description: Optional[str], title: Optional[str] = None) -> bool:
    """Detect whether a user/channel brief already supplies explicit quote or overlay lines."""
    desc = str(description or "").strip()
    ttl = str(title or "").strip()
    if not desc and not ttl:
        return False
    desc_lower = desc.lower()
    quoted_segments = [
        m.strip() for m in re.findall(r'["\']([^"\']{8,140})["\']', desc)
        if len(m.strip().split()) >= 3
    ]
    has_overlay_directive = any(
        marker in desc_lower
        for marker in (
            "text overlay",
            "on-screen text",
            "on screen text",
            "on-screen quote",
            "on screen quote",
            "ends on",
            "line 1",
            "line 2",
            "quote:",
            "overlay:",
            "caption:",
        )
    )
    has_clip_script = any(m in desc_lower for m in ("clip 1", "scene 1", "shot 1"))
    title_words = [w for w in re.sub(r"\([^)]*\)", "", ttl).split() if w]
    if has_overlay_directive or quoted_segments:
        return True
    if has_clip_script and len(title_words) >= 4:
        return True
    return False


def _split_quote_two_lines(quote_text: str) -> tuple[str, str]:
    """Split a real curated quote cleanly into two balanced visual lines."""
    clean = " ".join(str(quote_text or "").split()).strip()
    if not clean:
        return "", ""
    # Prefer natural clause punctuation near the middle
    for sep in (". ", "; ", "—", " - ", ", "):
        if sep in clean:
            parts = [p.strip() for p in clean.split(sep, 1)]
            if len(parts) == 2 and len(parts[0].split()) >= 2 and len(parts[1].split()) >= 2:
                line1 = parts[0] + ("." if sep == ". " and not parts[0].endswith((".", "!", "?")) else "")
                return line1, parts[1]
    words = clean.split()
    if len(words) <= 3:
        return clean, ""
    mid = len(words) // 2
    return " ".join(words[:mid]), " ".join(words[mid:])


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
        from app.services.story_pacing import build_reel_story_blueprint
        from app.services.visual_dna_service import VisualDNAService

        blueprint = build_reel_story_blueprint(target_duration, reel_format=reel_format)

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
            q_dur = blueprint.target_duration
            lens = random.choice([
                "Use a concrete physical or elemental metaphor (time, iron, tide, shadow, weight, echo) — NOT a 'you don't need X' contrast.",
                "Use a blunt, unexpected one-breath truth followed by a calm consequence.",
                "Use an inverted expectation or paradox where stillness/restraint proves louder than force.",
                "Use a stark, memorable imperative addressed directly to craft, mastery, or endurance.",
                "Use an unsentimental observation about price, patience, or unseen preparation.",
            ])
            has_batch_quote = any(c.get("source") == "channel-batch" for c in (candidate_quotes or []))
            explicit_brief_quote = False if has_batch_quote else _brief_has_explicit_quote_or_overlay(description, title=topic)
            quote_rules = (
                f"REEL FORMAT: ORIGINAL SHORT QUOTE REEL ({q_dur}s · {blueprint.target_clips} clip(s) · ON-SCREEN TEXT ONLY — ZERO VOICEOVER, ZERO CTA).\n"
                f"- Write ONE vivid 2-line quote ({blueprint.quote_word_min}-{blueprint.quote_word_max} words total across hook + body) rooted in the Topic and User Brief.\n"
                f"{blueprint.script_directive}\n"
                f"- CREATIVE ANGLE FOR THIS REEL: {lens}\n"
                "- ANTI-CLICHE RULE: NEVER use recycled AI stoic formulas or templates like "
                "'You don't need...', 'You just need...', 'No one is coming to save you', "
                "'You were not made to...', 'The world demands...', 'Work in silence', or 'If not you, then who?'.\n"
                "- Vary sentence syntax and imagery from generic hustle slogans, while keeping the words crisp enough to read in seconds.\n"
                "- CRITICAL: Do NOT narrate background props/weather (NEVER use words like 'blades', 'ridge', 'armor', 'chainmail', 'rain', 'spear', 'helmet', 'mud', or 'fog' inside hook or body — let the visuals show the scene while the quote captures its meaning).\n"
                "- Put Line 1 in 'hook', Line 2 (the punchline/turn) in 'body', and set 'cta' to \"\" (EMPTY STRING — NEVER write 'Save this.' or social CTAs).\n"
                "- If the User Brief supplies an explicit quote or on-screen overlay text verbatim, use/adapt those exact lines.\n"
                f"- Set \"estimated_duration\": {q_dur}."
            )
            if explicit_brief_quote:
                quote_rules += (
                    "\n- BRIEF OVERLAY LOCK: The User Brief specifies explicit on-screen text/quote lines. "
                    "Honor those exact lines/thesis cleanly split across 'hook' (Line 1) and 'body' (Line 2) instead of substituting an unrelated canned quote."
                )
            elif candidate_quotes:
                formatted_candidates = "\n".join(
                    f"  {idx}. \"{c.get('quote', '')}\" — {c.get('author', 'Unknown')}"
                    for idx, c in enumerate(candidate_quotes[:10], 1)
                    if c.get("quote")
                )
                if formatted_candidates:
                    quote_rules += (
                        "\n- CURATED REAL QUOTES FOR THIS TOPIC (REQUIRED — SELECT ONE VERBATIM OR SPLIT CLEANLY):\n"
                        + formatted_candidates
                        + "\n  Choose the SINGLE best-fitting real quote above for the Topic/User Brief. Copy its exact words cleanly split across 'hook' (Line 1) and 'body' (Line 2), and append '\\n— Author' at the end of 'body' when the author is known — do NOT invent your own generic motivational cliché when real quotes are listed above."
                    )
            if avoid_quotes:
                formatted_avoid = "\n".join(f"  - {q}" for q in avoid_quotes[:10])
                quote_rules += (
                    "\n- DO NOT REUSE OR CLOSELY PARAPHRASE ANY RECENT QUOTE BELOW (write a completely new structure and idea):\n"
                    + formatted_avoid
                )
            sections.append(quote_rules)
        elif target_duration and target_duration > 0:
            short_note = (
                " For <= 6s reels, write ONE smooth 5-8 word sentence in 'hook', keep 'body' minimal or '', and 'cta' 0-3 words."
                if target_duration <= 6
                else " Use smooth flowing clauses instead of choppy fragment periods (periods add long TTS pauses)."
            )
            sections.append(
                f"STRICT TARGET DURATION OVERRIDE: {target_duration} SECONDS ({blueprint.target_clips} scenes · OVERRIDES DEFAULT 40-50s WORD COUNT).\n"
                f"- Write a complete narration totaling AT MOST {blueprint.word_min}-{blueprint.word_max} words combined ({blueprint.words_per_clip}) so Edge TTS spoken audio fits {target_duration} seconds cleanly without dead air or clip looping.{short_note}\n"
                f"{blueprint.script_directive}\n"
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
            # Guard against the LLM reverting to synthetic AI slop when curated real quotes exist
            # (unless the brief itself supplied explicit quote/overlay lines).
            if candidate_quotes and not explicit_brief_quote:
                combined_low = f"{validated.hook} {validated.body}".lower()
                is_slop = any(marker in combined_low for marker in _AI_SLOP_QUOTE_MARKERS)
                gen_tokens = set(re.findall(r"[a-z]{3,}", combined_low))
                best_match = None
                best_hits = 0
                for cq in candidate_quotes:
                    q_txt = str(cq.get("quote") or "").strip()
                    if not q_txt:
                        continue
                    cq_tokens = set(re.findall(r"[a-z]{3,}", q_txt.lower()))
                    hits = len(gen_tokens & cq_tokens)
                    req_hits = max(2, min(4, len(q_txt.split()) // 2))
                    if hits >= req_hits and hits > best_hits:
                        best_hits = hits
                        best_match = cq
                matches_curated = best_match is not None
                chosen_for_author = best_match
                if is_slop or not matches_curated:
                    chosen = next((cq for cq in candidate_quotes if cq.get("quote")), None)
                    if chosen:
                        l1, l2 = _split_quote_two_lines(chosen["quote"])
                        if l1:
                            validated.hook = l1
                            validated.body = l2
                            chosen_for_author = chosen
                existing_attr = bool(
                    re.search(
                        r"(?:^|\n|\s)(?:—|–|--|~)\s*[A-Za-z][A-Za-z .,'’-]{1,50}$",
                        f"{validated.hook}\n{validated.body}".strip(),
                    )
                )
                if chosen_for_author and not existing_attr:
                    author_name = str(chosen_for_author.get("author") or "").strip()
                    if (
                        author_name
                        and author_name.lower() not in {"unknown", "anonymous"}
                        and author_name.lower() not in f"{validated.hook} {validated.body}".lower()
                    ):
                        validated.body = f"{(validated.body or '').rstrip()}\n— {author_name}".strip()
            total_text = f"{validated.hook} {validated.body} {validated.cta}".strip()
            validated.word_count = len(total_text.split())
        if target_duration and target_duration > 0:
            validated.estimated_duration = int(target_duration)
        await log_manager.broadcast(f"Script generated! Estimated duration: {validated.estimated_duration}s ({validated.word_count} words)", agent="ScriptAgent")
        return validated

