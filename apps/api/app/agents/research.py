import json
import math
import re
from typing import Any, Dict, List, Optional
from app.agents.base import BaseAgent
from app.core.logging import log_manager
from app.models.ai_contracts import ResearchResult, validate_ai_response


class ResearchAgent(BaseAgent):
    SYSTEM_PROMPT = """
You are an expert, fact-first Content Researcher for social media platforms (TikTok, Instagram Reels, YouTube Shorts).
Your task is to take a content idea (title, user brief/description, and retrieved reference excerpts) and generate a strictly accurate, structured research package.

ACCURACY & GROUNDING RULES:
1. Treat any facts, dates, or core thesis in the User Brief / Description as primary source constraints—NEVER ignore or contradict them.
2. Treat Retrieved Reference Sources as verified facts. ONLY include statistics, dates, and citations that appear in the User Brief or Retrieved Reference Sources, or widely established basic facts you are certain of.
3. NEVER fabricate book titles, academic citations, URLs, or exact percentages. If no retrieved source backs a specific number, omit the number or note the uncertainty in "warnings".
4. Keep "sources" strictly limited to real URLs/titles from Retrieved Reference Sources (or "User brief" if provided); never invent fake journal/book citations.

Return ONLY valid JSON with the following structure:
{
    "summary": "Focused research summary honoring the user's exact angle and verified facts",
    "key_points": ["verified point 1", "verified point 2", "verified point 3"],
    "statistics": ["verified stat or date 1", "verified stat or date 2"],
    "sources": ["source title or URL from retrieved sources"],
    "competitor_analysis": ["format insight 1", "format insight 2"],
    "hooks": ["hook 1", "hook 2", "hook 3"],
    "warnings": ["unverified claim or nuance to handle carefully"]
}
"""

    async def research_topic(
        self,
        topic: str,
        target_audience: str = "General",
        platform: str = "Shorts",
        description: str = "",
        grounded_sources: Optional[List[Dict[str, str]]] = None,
        channel_context: Optional[Dict[str, Any]] = None,
    ) -> ResearchResult:
        await log_manager.broadcast(f"Initiating grounded research protocol for topic: '{topic}'", agent="ResearchAgent")
        parts = [
            f"Topic: {topic}",
            f"Target Audience: {target_audience}",
            f"Platform: {platform}",
        ]
        if channel_context:
            parts.append(
                "Channel Context & Reference Channels (match this channel's style and current trends without copying reference titles verbatim):\n"
                + json.dumps(channel_context, indent=2, ensure_ascii=False)
            )
        if description and description.strip():
            parts.append(f"User Brief / Description (preserve core thesis & facts):\n{description.strip()}")
        if grounded_sources:
            parts.append(f"Retrieved Reference Sources:\n{json.dumps(grounded_sources, indent=2)}")
        else:
            parts.append("Retrieved Reference Sources: None available (rely only on User Brief and conservative general facts; do NOT invent citations or percentages).")

        user_prompt = "\n\n".join(parts)
        raw_res = await self.run(self.SYSTEM_PROMPT, user_prompt, json_mode=True)
        validated = validate_ai_response(raw_res, ResearchResult)
        return validated

    async def research_channel_trends_and_topics(
        self,
        channel_name: str,
        niche: str = "",
        description: str = "",
        reference_channels: Optional[List[Dict[str, Any]]] = None,
        count: int = 10,
        platform: str = "Shorts",
        topic_hint: str = "",
        existing_titles: Optional[List[str]] = None,
        grounded_sources: Optional[List[Dict[str, str]]] = None,
        content_type: str = "Educational",
        target_duration: Optional[int] = None,
        visual_style_pack: Optional[str] = None,
        available_quotes: Optional[List[Dict[str, str]]] = None,
        is_quote_channel: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        """Research trending topics inspired by saved reference channels and return `count` distinct video briefs."""
        from app.services.story_pacing import build_reel_story_blueprint

        target_count = max(1, min(50, int(count)))
        dur_secs = int(target_duration) if (target_duration and int(target_duration) > 0) else None
        is_quote_reel = (
            bool(is_quote_channel)
            if is_quote_channel is not None
            else (
                str(content_type or "").strip().lower() in {"quote reel", "quote_reel"}
                or (dur_secs is not None and dur_secs <= 12)
            )
        )
        blueprint = build_reel_story_blueprint(
            dur_secs or (10 if is_quote_reel else 30),
            reel_format=("quote_reel" if is_quote_reel else "standard"),
        )
        max_clips = blueprint.target_clips
        await log_manager.broadcast(
            f"🔎 ResearchAgent analyzing reference channels & current trends for '{channel_name}' ({target_count} videos)...",
            agent="ResearchAgent",
        )

        if is_quote_reel:
            requested_armor = bool(re.search(
                r"\b(?:armor|armour|armored|armoured|knight|knights|warrior|warriors|sword|swords|shield|weapon|weapons|samurai|spartan|gladiator|viking)\b",
                f"{channel_name} {niche} {description} {topic_hint}".lower(),
            ))
            quote_pairing_note = (
                "NEVER invent generic slogans or write 'Text overlay: ...' inside 'description'. "
                "Pick ONLY well-known quotes from 'available_real_quotes' via 'selected_quote' and 'selected_author'. "
                "Pair each quote with epic, atmospheric, viral-grade visuals — avoid mundane chores like kitchen chopping or making beds. "
                if available_quotes
                else ""
            )
            if requested_armor:
                visual_subject_rule = (
                    "Each 'description' MUST honor the creator's exact setting, mood, and action from 'channel_brief'. "
                    "Pitch DIVERSE, CINEMATIC WARRIOR & ACTION SEQUENCES across varied eras (e.g. Samurai, Spartan, Viking, Maratha, Roman, Medieval Knight — unless the brief locks one era) and varied environments (misty cliff ridge, breached stone gate, torchlit war tent, storm-lashed wooden bridge, pine forest in fog, dusty canyon pass, warship deck, sunlit training yard). "
                    "Write concrete camera + physical action direction (e.g. slow deliberate sword draw, planting a war banner in gale wind, bracing a shield wall, sharpening a blade by firelight, striding through drifting smoke, surveying distant campfires from a ridge). "
                    "Keep 1-2 clearly separated foreground subjects with ONE clean physical motion per clip; NEVER pitch mid-air flying arrow swarms, exploding buildings, mud-splash tangles, skulls, or sci-fi/cyberpunk corridors.\n"
                )
            else:
                visual_subject_rule = (
                    "using simple, well-lit realistic human scenes (e.g. runner on morning bridge, boxer training in warm gym lighting, swimmer in clear pool, hiker on a misty trail, craftsman at a bench). "
                    "NEVER pitch medieval knights/armor, steep snow slopes, pitch-dark silhouettes, static empty candles, multi-cut skits, or red X stamps.\n"
                )
            format_rule = (
                f"4. FORMAT & DURATION LOCK ({blueprint.target_duration}s Quote/Atmospheric Reel · tier={blueprint.tier}, {max_clips} continuous clip(s), ZERO voiceover): "
                + quote_pairing_note
                + "Each 'description' MUST match that runtime scope (for 1-2 clips: 1-2 concrete visual discipline moments; for 3+ clips: a clear beginning->escalation->climax human discipline progression) "
                + visual_subject_rule
            )
        else:
            format_rule = (
                f"4. FORMAT & DURATION LOCK ({blueprint.target_duration}s · tier={blueprint.tier}, ~{max_clips} clips up to 5s each, visual_style='{visual_style_pack or 'auto'}'): "
                f"{blueprint.strategy_directive} "
                "Tailor each concept's 'description' to match this exact story depth—tight 1-turn punch for <=15s, full cause-and-effect + midpoint turn for 30s-60s+.\n"
            )

        diversity_rule = (
            f"6. BATCH VISUAL & ACTION DIVERSITY (CRITICAL FOR {target_count} VIDEOS): Do NOT repeat the same setting, pose, lighting, or camera shot across videos! "
            "Assign EACH video a distinct combination of: "
            "(a) Environment (rotate mountain ridge, stone bridge, torchlit camp, forest mist, desert canyon, coastal cliff, training courtyard, city rooftop, modern room, etc.), "
            "(b) Action Sequence (rotate slow walk, weapon/prop draw, quiet preparation, tense standoff, aftermath stride, banner/object reveal, dialogue exchange, etc.), and "
            "(c) Camera & Lighting (rotate 24mm wide establishing, 35mm tracking, 50mm medium, 85mm close-up; golden hour rim light, blue-hour fog, warm torchlight, overcast daylight).\n"
            if target_count > 1
            else ""
        )
        system_prompt = (
            "You are an expert YouTube Shorts / Reels Trend Researcher & Channel Programmer.\n"
            "Given a channel's niche, creative brief, saved reference channels, and current trend context, "
            "propose DISTINCT high-retention video concepts inspired by those reference channels and what is trending now.\n"
            "CRITICAL RULES:\n"
            "1. Draw inspiration from the reference channels' format, pacing, tone, and audience appeal — NEVER copy a reference video title verbatim.\n"
            "2. Every generated video must cover a genuinely different topic/angle/story. Never repeat any title in Existing Channel Titles.\n"
            "3. Match the channel's exact genre (e.g. dark stoic motivation, satirical cartoon news, bizarre true history).\n"
            + format_rule
            + "5. Never fabricate fake academic statistics or citations.\n"
            + diversity_rule
            + "Return ONLY valid JSON matching:\n"
            "{\n"
            "  \"videos\": [\n"
            "    {\n"
            "      \"title\": \"Distinct clickable short-form title\",\n"
            "      \"description\": \"2-3 sentence visual + story brief for production\",\n"
            "      \"angle\": \"Specific creative angle (e.g. Hidden Historical Irony)\",\n"
            "      \"hook_strategy\": \"Opening 2-second visual/hook approach\",\n"
            "      \"target_audience\": \"Primary audience segment\",\n"
            "      \"trend_signal\": \"Why this resonates with current trends + reference style\",\n"
            "      \"differentiator\": \"What makes this video distinct from the rest of the batch\"\n"
            "    }\n"
            "  ]\n"
            "}"
        )

        seen_norms: set[str] = {
            " ".join(re.findall(r"[a-z0-9]+", t.lower()))
            for t in (existing_titles or [])
            if t and str(t).strip()
        }
        collected: List[Dict[str, Any]] = []

        for attempt in range(2):
            remaining = target_count - len(collected)
            if remaining <= 0:
                break
            already_titles = [c["title"] for c in collected] + list(existing_titles or [])
            prompt_payload = {
                "channel_name": channel_name,
                "niche": niche or channel_name,
                "channel_brief": description,
                "platform": platform,
                "content_type": content_type,
                "target_duration_seconds": dur_secs,
                "max_visual_clips": max_clips,
                "visual_style_pack": visual_style_pack or "auto",
                "requested_count": remaining,
                "topic_focus_hint": topic_hint or "",
                "reference_channels": reference_channels or [],
                "existing_or_already_picked_titles": already_titles[-40:],
                "grounded_trend_sources": grounded_sources or [],
                **({"available_real_quotes": available_quotes[:max(target_count * 2, 16)]} if available_quotes else {}),
            }
            user_prompt = (
                f"Generate EXACTLY {remaining} distinct, non-overlapping video concepts for this channel.\n"
                + json.dumps(prompt_payload, indent=2, ensure_ascii=False)
            )
            try:
                raw = await self.run(system_prompt, user_prompt, json_mode=True)
                items = raw.get("videos", []) if isinstance(raw, dict) else []
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        title = str(item.get("title") or "").strip()
                        norm = " ".join(re.findall(r"[a-z0-9]+", title.lower()))
                        if not title or not norm or norm in seen_norms:
                            continue
                        seen_norms.add(norm)
                        collected.append({
                            "title": title,
                            "description": str(item.get("description") or f"{niche or channel_name}: {title}").strip(),
                            "angle": str(item.get("angle") or "Trending Angle").strip(),
                            "hook_strategy": str(item.get("hook_strategy") or "Pattern Interrupt").strip(),
                            "target_audience": str(item.get("target_audience") or "General").strip(),
                            "trend_signal": str(item.get("trend_signal") or "Inspired by reference channels & current niche trends").strip(),
                            "differentiator": str(item.get("differentiator") or f"Distinct angle #{len(collected) + 1}").strip(),
                            "selected_quote": str(item.get("selected_quote") or "").strip(),
                            "selected_author": str(item.get("selected_author") or "").strip(),
                        })
                        if len(collected) >= target_count:
                            break
            except Exception as exc:
                await log_manager.broadcast(
                    f"⚠️ Channel trend research attempt {attempt + 1} partial fallback: {exc}",
                    agent="ResearchAgent",
                )

        # Deterministic safety pad only if LLM still returned fewer than requested
        base_subject = topic_hint.strip() or niche.strip() or channel_name
        angle_bank = [
            "Untold Turning Point", "Contrarian Breakdown", "Hidden Origin Story",
            "Rapid Myth vs Reality", "Unexpected Consequence", "High-Stakes Moment",
            "Forgotten Parallel", "Modern Lesson", "Behind-the-Scenes Twist", "60-Second Deep Dive",
        ]
        idx = 0
        while len(collected) < target_count:
            angle_label = angle_bank[idx % len(angle_bank)]
            suffix = f" ({idx // len(angle_bank) + 1})" if idx >= len(angle_bank) else ""
            candidate_title = f"{base_subject}: {angle_label}{suffix}"
            norm = " ".join(re.findall(r"[a-z0-9]+", candidate_title.lower()))
            idx += 1
            if norm in seen_norms:
                continue
            seen_norms.add(norm)
            collected.append({
                "title": candidate_title,
                "description": f"{description or base_subject} — framed through {angle_label.lower()} inspired by channel references.",
                "angle": angle_label,
                "hook_strategy": "Curiosity Gap",
                "target_audience": "General",
                "trend_signal": "Evergreen + trending niche framing",
                "differentiator": angle_label,
            })

        batch_titles = [c["title"] for c in collected]
        if available_quotes:
            valid_map = {
                str(q.get("quote") or "").strip().lower(): q
                for q in available_quotes
                if q.get("quote")
            }
            used_norms: set[str] = set()
            used_authors: set[str] = set()
            for pos, item in enumerate(collected):
                item["avoid_overlap_with"] = [t for j, t in enumerate(batch_titles) if j != pos][:10]
                chosen_q = valid_map.get(str(item.get("selected_quote") or "").strip().lower())
                if chosen_q:
                    norm_q = chosen_q["quote"].strip().lower()
                    auth_k = str(chosen_q.get("author") or "").strip().lower()
                    if norm_q in used_norms or (auth_k and auth_k in used_authors and any(
                        str(q.get("author") or "").strip().lower() not in used_authors
                        and str(q.get("quote") or "").strip().lower() not in used_norms
                        for q in available_quotes
                    )):
                        chosen_q = None
                    else:
                        used_norms.add(norm_q)
                        if auth_k:
                            used_authors.add(auth_k)
                if not chosen_q:
                    chosen_q = next(
                        (
                            q for q in available_quotes
                            if q.get("quote")
                            and q["quote"].strip().lower() not in used_norms
                            and str(q.get("author") or "").strip().lower() not in used_authors
                        ),
                        None,
                    ) or next(
                        (q for q in available_quotes if q.get("quote") and q["quote"].strip().lower() not in used_norms),
                        available_quotes[pos % len(available_quotes)],
                    )
                    if chosen_q and chosen_q.get("quote"):
                        used_norms.add(chosen_q["quote"].strip().lower())
                        auth_k = str(chosen_q.get("author") or "").strip().lower()
                        if auth_k:
                            used_authors.add(auth_k)
                if chosen_q:
                    item["selected_quote"] = str(chosen_q.get("quote") or "").strip()
                    item["selected_author"] = str(chosen_q.get("author") or "").strip()
        else:
            for pos, item in enumerate(collected):
                item["avoid_overlap_with"] = [t for j, t in enumerate(batch_titles) if j != pos][:10]

        await log_manager.broadcast(
            f"✅ ResearchAgent prepared {len(collected)} distinct video briefs for '{channel_name}'.",
            agent="ResearchAgent",
        )
        return collected

