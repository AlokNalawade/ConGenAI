"""Local viral social-caption & hashtag generator for short-form reels and shorts."""

import json
import os
import re
from typing import Any, Dict, List, Optional


def _clean_tag(raw: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "", str(raw or "").lower())
    return f"#{slug}" if len(slug) >= 3 else ""


def _build_hashtags(
    title: str = "",
    niche: str = "",
    content_type: str = "",
    platform: str = "Reels",
    brand_handle: Optional[str] = None,
    quote_author: Optional[str] = None,
) -> List[str]:
    blob = f"{title} {niche} {content_type}".lower()
    tags: List[str] = []

    def _add(*items: str) -> None:
        for t in items:
            clean = _clean_tag(t)
            if clean and clean not in tags:
                tags.append(clean)

    if any(k in blob for k in ("motivat", "stoic", "discipline", "quote", "mindset", "wisdom", "philosophy")):
        _add(
            "stoicmindset", "dailystoic", "discipline", "silentstrength",
            "selfmastery", "mindsetshift", "timelesswisdom", "mentalstrength",
        )
    elif any(k in blob for k in ("history", "empire", "ancient", "war", "king", "roman", "aztec")):
        _add("weirdhistory", "historyfacts", "untoldhistory", "ancienthistory", "didyouknow", "historytok")
    elif any(k in blob for k in ("business", "entrepreneur", "wealth", "startup", "money")):
        _add("entrepreneurmindset", "wealthbuilding", "founderlife", "businesswisdom", "focus")
    elif any(k in blob for k in ("cartoon", "funny", "news", "comedy", "satire")):
        _add("funnynews", "satire", "dailyhumor", "animatedshorts", "trendingnow")
    else:
        _add("mindset", "growth", "storytime", "learnontiktok", "dailyinspiration")

    if quote_author and quote_author.strip().lower() not in {"unknown", "anonymous"}:
        _add(quote_author)

    if brand_handle:
        _add(brand_handle.lstrip("@"))

    plat = str(platform or "Reels").lower()
    if "reel" in plat:
        _add("reels", "quotesreels")
    elif "tiktok" in plat:
        _add("tiktok", "fyp")
    else:
        _add("shorts", "youtubeshorts")

    return tags[:10]


class SocialCaptionService:
    """Generate scroll-stopping, save/follow-optimized post captions locally."""

    @staticmethod
    def build_fallback_caption(
        title: str,
        hook: Optional[str] = None,
        body: Optional[str] = None,
        selected_quote: Optional[str] = None,
        selected_author: Optional[str] = None,
        brand_handle: Optional[str] = None,
        platform: str = "Reels",
        niche: str = "",
        content_type: str = "",
    ) -> str:
        """Assemble a clean copy-paste caption immediately without network or LLM calls."""
        quote_text = (selected_quote or "").strip()
        author_text = (selected_author or "").strip()

        if not quote_text and hook:
            raw_combined = f"{(hook or '').strip()} {(body or '').strip()}".strip()
            attr_match = re.search(r"\n\s*(?:—|–|--)\s*([^\n]+)$", raw_combined)
            if attr_match:
                author_text = author_text or attr_match.group(1).strip()
                quote_text = raw_combined[: attr_match.start()].replace("\n", " ").strip()
            else:
                quote_text = (hook or "").strip()

        clean_title = (title or "").strip()
        handle_str = (brand_handle or "").strip()
        if handle_str and not handle_str.startswith("@"):
            handle_str = f"@{handle_str}"

        is_quote = bool(
            str(content_type or "").lower() in {"quote reel", "quote_reel"}
            or selected_quote
            or (author_text and quote_text)
        )

        lines: List[str] = []
        if is_quote and quote_text:
            opener = f"{clean_title}." if clean_title and clean_title.lower() not in quote_text.lower() else "Read that again."
            lines.append(opener)
            lines.append("")
            attr_suffix = f" — {author_text}" if author_text and author_text.lower() != "unknown" else ""
            lines.append(f'"{quote_text}"{attr_suffix}')
            lines.append("")
            lines.append("Most people scroll right past truth like this — the ones who apply it change their trajectory quietly.")
            lines.append("")
            lines.append('💬 Drop a "🔥" or "🤍" if this hit home today.')
            lines.append("🔖 Save this for a moment when you need the reminder.")
        else:
            lead = (hook or clean_title or "Watch till the end.").strip()
            lines.append(lead)
            if body and body.strip() and body.strip() != lead:
                snippet = " ".join(body.strip().split())
                if len(snippet) > 200:
                    snippet = snippet[:197].rsplit(" ", 1)[0] + "..."
                lines.append("")
                lines.append(snippet)
            lines.append("")
            lines.append("💬 What's your take on this? Drop it below.")
            lines.append("🔖 Save this and share it with someone who needs to see it.")

        if handle_str:
            lines.append(f"➕ Follow {handle_str} for daily timeless wisdom & high-signal reels.")
        else:
            lines.append("➕ Follow for more daily high-signal reels.")

        tags = _build_hashtags(
            title=clean_title,
            niche=niche,
            content_type=content_type,
            platform=platform,
            brand_handle=brand_handle,
            quote_author=author_text,
        )
        if tags:
            lines.append("")
            lines.append(" ".join(tags))

        return "\n".join(lines).strip()

    @classmethod
    async def generate_caption(
        cls,
        *,
        title: str,
        hook: Optional[str] = None,
        body: Optional[str] = None,
        selected_quote: Optional[str] = None,
        selected_author: Optional[str] = None,
        brand_handle: Optional[str] = None,
        platform: str = "Reels",
        niche: str = "",
        content_type: str = "",
        model: Optional[str] = None,
    ) -> str:
        """Generate a high-retention social caption via local Ollama, with crisp deterministic fallback."""
        fallback = cls.build_fallback_caption(
            title=title,
            hook=hook,
            body=body,
            selected_quote=selected_quote,
            selected_author=selected_author,
            brand_handle=brand_handle,
            platform=platform,
            niche=niche,
            content_type=content_type,
        )
        if os.getenv("TESTING"):
            return fallback

        try:
            from app.services.llm_service import LLMService

            handle_str = (brand_handle or "").strip()
            if handle_str and not handle_str.startswith("@"):
                handle_str = f"@{handle_str}"

            sys_prompt = (
                "You are a viral Instagram Reels / YouTube Shorts copywriter focused on follower growth, saves, and shares.\n"
                "Write a punchy, scroll-stopping, authentic post caption tailored strictly to the video's title, quote/script, and brand handle.\n"
                "Rules:\n"
                "1. Line 1: Scroll-stopping hook (<= 14 words) that creates emotional curiosity BEFORE '...more'.\n"
                "2. Include the exact attributed quote (if provided) cleanly with its author.\n"
                "3. 1-2 short reflective sentences connecting the theme to the viewer's real life (no AI buzzwords like 'game-changer' or 'delve').\n"
                "4. Include one low-friction comment trigger, one save trigger, and a follow CTA mentioning the exact brand handle if supplied.\n"
                "5. End with 8-10 high-signal niche hashtags.\n"
                "Return ONLY JSON: {\"caption\": \"...\"}"
            )
            payload = {
                "platform": platform,
                "title": title,
                "niche": niche,
                "content_type": content_type,
                "quote": selected_quote or "",
                "author": selected_author or "",
                "script_hook": hook or "",
                "script_body": (body or "")[:300],
                "brand_handle": handle_str,
            }
            llm = LLMService()
            raw = await llm.generate(sys_prompt, json.dumps(payload, ensure_ascii=False), model=model, json_mode=True)
            if isinstance(raw, str):
                raw = json.loads(raw.strip())
            caption_txt = str((raw or {}).get("caption") or "").strip()
            if len(caption_txt) >= 40:
                return caption_txt
        except Exception:
            pass

        return fallback


def resolve_content_social_caption(
    content: Any,
    *,
    hook: Optional[str] = None,
    body: Optional[str] = None,
    brand_handle: Optional[str] = None,
    niche: str = "",
) -> str:
    """Return persisted social_caption from metadata_json or synthesize one on the fly."""
    meta: Dict[str, Any] = dict(getattr(content, "metadata_json", None) or {})
    existing = str(meta.get("social_caption") or "").strip()
    if existing:
        return existing
    return SocialCaptionService.build_fallback_caption(
        title=getattr(content, "title", "") or "",
        hook=hook,
        body=body,
        selected_quote=meta.get("selected_quote"),
        selected_author=meta.get("selected_author"),
        brand_handle=brand_handle or meta.get("brand_handle"),
        platform=getattr(content, "platform", "Reels") or "Reels",
        niche=niche or str(meta.get("channel_niche") or ""),
        content_type=getattr(content, "content_type", "") or "",
    )
