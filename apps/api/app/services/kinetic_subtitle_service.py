"""Kinetic Subtitle & Micro-SFX Injection Service (Submagic / Captions.ai style).

Transforms plain subtitles into high-retention kinetic captions:
- Injects dynamic emojis above or next to high-impact keywords (e.g., 💸 for money, 🔥 for growth, ⚠️ for risk)
- Generates synchronized sound effect (SFX) cue points (whoosh, pop, ding, cash) at exact word timestamps
"""

import os
import re
from typing import List, Dict, Optional
from pydantic import BaseModel, Field
from app.services.subtitle_service import SubtitleService
from app.core.config import settings


# Semantic dictionary mapping keyword roots to emojis and sound effects
KEYWORD_EMOJI_MAP: Dict[str, str] = {
    "money": "💸", "dollar": "💵", "profit": "📈", "revenue": "💰", "cash": "💸", "cost": "💳",
    "fire": "🔥", "insane": "🤯", "growth": "🚀", "scale": "🚀", "massive": "💥",
    "crash": "📉", "fail": "❌", "broken": "🛠️", "died": "☠️", "error": "⚠️", "bug": "🐛",
    "secret": "🤫", "hidden": "🔍", "truth": "💡", "reality": "👁️", "proven": "✅",
    "warning": "⚠️", "danger": "🚨", "stop": "🛑", "risk": "⚠️", "avoid": "⛔",
    "fast": "⚡", "speed": "⚡", "quick": "⏱️", "instant": "⚡", "boost": "🚀",
    "brain": "🧠", "smart": "🧠", "ai": "🤖", "agent": "🤖", "model": "🧬",
    "code": "💻", "dev": "👨‍💻", "engineer": "⚙️", "build": "🔨", "deploy": "🚢",
}

KEYWORD_SFX_MAP: Dict[str, str] = {
    "💸": "cash",
    "🔥": "whoosh",
    "📉": "glitch",
    "⚠️": "warning_ding",
    "⚡": "whoosh_fast",
    "🧠": "pop",
    "🚀": "riser",
    "✅": "ding",
}


class SoundCue(BaseModel):
    sfx_name: str
    timestamp: float
    volume: float = 0.8
    triggered_by_word: str


class KineticSubtitleResult(BaseModel):
    ass_file_path: str
    sfx_cues: List[SoundCue] = Field(default_factory=list)
    injected_emoji_count: int = 0


class KineticSubtitleService:
    _HANDLE_STYLE_LINE = (
        "Style: Handle,Inter,20,&H45FFFFFF,&H00000000,&H99000000,&H00000000,"
        "0,0,0,0,100,100,6,0,1,1,1,2,40,40,125,1"
    )
    _KINETIC_AUTHOR_STYLE_LINE = (
        "Style: QuoteAuthor,Georgia,28,&H00D4D4D8,&H00000000,&H99000000,&H99000000,"
        "0,1,0,0,100,100,1.5,0,1,1.5,1.2,2,40,40,285,1"
    )

    @classmethod
    def _build_brand_handle_line(cls, brand_handle: Optional[str], duration: float) -> Optional[str]:
        clean_handle = (brand_handle or "").strip().upper()
        if not clean_handle:
            return None
        spaced_handle = " ".join(list(clean_handle.replace(" ", ""))).replace("{", "").replace("}", "")
        if not spaced_handle:
            return None
        end_str = cls._fmt_time(max(1.0, float(duration or 5.0)))
        return f"Dialogue: 0,0:00:00.00,{end_str},Handle,,0,0,0,,{spaced_handle}"

    @staticmethod
    def detect_keyword_emoji(word: str) -> Optional[str]:
        """Check if a word matches a trigger keyword (exact or prefix root) and return the corresponding emoji."""
        clean = re.sub(r"[^\w]", "", word.lower())
        if not clean:
            return None
        for keyword, emoji in KEYWORD_EMOJI_MAP.items():
            if clean == keyword or (len(keyword) >= 4 and clean.startswith(keyword)):
                return emoji
        return None

    @staticmethod
    def _fmt_time(seconds: float) -> str:
        seconds = max(0.0, float(seconds))
        hrs = int(seconds // 3600)
        mins = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        cs = int((seconds - int(seconds)) * 100)
        return f"{hrs:01d}:{mins:02d}:{secs:02d}.{cs:02d}"

    @classmethod
    def _build_kinetic_dialogue_lines(
        cls,
        text: str,
        start_offset: float,
        duration: float,
        highlight_color: str = "&H0000FFFF",
        main_color: str = "&H00FFFFFF",
    ) -> tuple[list[str], list[SoundCue], int]:
        quote_lines, author = cls._split_quote_and_author(text)
        body_text = " ".join(quote_lines) if quote_lines else ("" if author else (text or ""))
        words = body_text.split()
        if not words and not author:
            return [], [], 0

        sfx_cues: List[SoundCue] = []
        injected_emoji_count = 0
        lines: list[str] = []

        if words:
            time_per_word = max(0.1, float(duration)) / len(words)
            burst_size = 3
            chunks = [words[i : i + burst_size] for i in range(0, len(words), burst_size)]
            if len(chunks) > 1 and len(chunks[-1]) == 1:
                chunks[-2].extend(chunks.pop())

            word_global_index = 0
            for chunk in chunks:
                for j, word in enumerate(chunk):
                    start = start_offset + word_global_index * time_per_word
                    end = start_offset + min(duration, (word_global_index + 1) * time_per_word)

                    emoji = cls.detect_keyword_emoji(word)
                    if emoji:
                        injected_emoji_count += 1
                        sfx_name = KEYWORD_SFX_MAP.get(emoji, "pop")
                        sfx_cues.append(
                            SoundCue(
                                sfx_name=sfx_name,
                                timestamp=round(start, 2),
                                triggered_by_word=word,
                            )
                        )

                    burst_display = []
                    for k, w in enumerate(chunk):
                        w_emoji = cls.detect_keyword_emoji(w)
                        display_w = f"{w_emoji} {w}" if w_emoji else w
                        if k == j:
                            burst_display.append(f"{{\\c{highlight_color}}}{display_w}{{\\c{main_color}}}")
                        else:
                            burst_display.append(display_w)

                    line_text = " ".join(burst_display)
                    lines.append(f"Dialogue: 0,{cls._fmt_time(start)},{cls._fmt_time(end)},Default,,0,0,0,,{line_text}")
                    word_global_index += 1

        if author:
            clean_author = cls._format_author_name(author).replace("{", "(").replace("}", ")")
            lines.append(
                f"Dialogue: 0,{cls._fmt_time(start_offset)},{cls._fmt_time(start_offset + duration)},QuoteAuthor,,0,0,0,,— {clean_author}"
            )

        return lines, sfx_cues, injected_emoji_count

    @classmethod
    def generate_kinetic_ass(
        cls,
        text: str,
        duration: float,
        output_path: str,
        highlight_color: str = "&H0000FFFF",  # Bright Yellow
        main_color: str = "&H00FFFFFF",       # Pure White
        brand_handle: Optional[str] = None,
    ) -> KineticSubtitleResult:
        """Generate styled ASS subtitle file with dynamic keyword emojis and optional brand watermark."""
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        lines, sfx_cues, injected_emoji_count = cls._build_kinetic_dialogue_lines(
            text=text,
            start_offset=0.0,
            duration=duration,
            highlight_color=highlight_color,
            main_color=main_color,
        )
        handle_line = cls._build_brand_handle_line(brand_handle, duration)
        if not lines and not handle_line:
            return KineticSubtitleResult(ass_file_path=output_path)

        events = list(lines)
        if handle_line:
            events.append(handle_line)

        ass_header = f"""[Script Info]
Title: ConGen Kinetic Animated Subtitles
ScriptType: v4.00+
WrapStyle: 0
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Inter-Bold,52,{main_color},&H00000000,&H00000000,&H90000000,1,0,0,0,100,100,0,0,1,4,3,2,40,40,360,1
{cls._KINETIC_AUTHOR_STYLE_LINE}
{cls._HANDLE_STYLE_LINE}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(ass_header + "\n".join(events))

        return KineticSubtitleResult(
            ass_file_path=output_path,
            sfx_cues=sfx_cues,
            injected_emoji_count=injected_emoji_count,
        )

    @classmethod
    def generate_timeline_ass(
        cls,
        segments: list[dict],
        output_path: str,
        highlight_color: str = "&H0000FFFF",
        main_color: str = "&H00FFFFFF",
        brand_handle: Optional[str] = None,
    ) -> Optional[str]:
        """Build a multi-scene ASS subtitle track for optional post-render caption overlays."""
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        all_lines: list[str] = []
        max_end = 0.0
        for seg in segments:
            start_off = float(seg.get("start_seconds") or 0.0)
            seg_dur = float(seg.get("duration") or 5.0)
            max_end = max(max_end, start_off + seg_dur)
            text = (seg.get("text") or "").strip()
            if not text:
                continue
            lines, _, _ = cls._build_kinetic_dialogue_lines(
                text=text,
                start_offset=start_off,
                duration=seg_dur,
                highlight_color=highlight_color,
                main_color=main_color,
            )
            all_lines.extend(lines)
        handle_line = cls._build_brand_handle_line(brand_handle, max_end or 5.0)
        if not all_lines and not handle_line:
            return None
        if handle_line:
            all_lines.append(handle_line)

        ass_header = f"""[Script Info]
Title: ConGen Kinetic Animated Subtitles
ScriptType: v4.00+
WrapStyle: 0
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Inter-Bold,52,{main_color},&H00000000,&H00000000,&H90000000,1,0,0,0,100,100,0,0,1,4,3,2,40,40,360,1
{cls._KINETIC_AUTHOR_STYLE_LINE}
{cls._HANDLE_STYLE_LINE}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(ass_header + "\n".join(all_lines))
        return output_path

    @staticmethod
    def _split_quote_and_author(quote_text: str) -> tuple[list[str], Optional[str]]:
        """Separate quote body lines from an optional trailing attribution (e.g. '— Author')."""
        clean = (quote_text or "").strip()
        if not clean:
            return [], None

        raw_lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
        author: Optional[str] = None
        quote_lines: list[str] = []

        attr_line_re = re.compile(r"^(?:—|–|--|-|~)\s*([A-Za-z][A-Za-z0-9 .,'’()\-]{1,75})$")
        inline_attr_re = re.compile(r"^(.*?)\s+(?:—|–|--)\s*([A-Za-z][A-Za-z0-9 .,'’()\-]{1,65})$")

        for idx, ln in enumerate(raw_lines):
            if idx == len(raw_lines) - 1 and idx >= 1:
                m_line = attr_line_re.match(ln)
                if m_line:
                    author = m_line.group(1).strip()
                    continue
            if idx == len(raw_lines) - 1:
                m_inline = inline_attr_re.match(ln)
                if m_inline and m_inline.group(1).strip():
                    quote_lines.append(m_inline.group(1).strip())
                    author = m_inline.group(2).strip()
                    continue
            quote_lines.append(ln)

        return quote_lines, author

    @staticmethod
    def _format_author_name(author: str) -> str:
        """Render author attribution cleanly in readable Title Case while keeping initials/parentheticals."""
        words = [w for w in str(author or "").strip().split() if w]
        formatted = []
        for w in words:
            m = re.match(r"^(\(?)(.*?)(\)?)$", w)
            prefix, inner, suffix = m.groups() if m else ("", w, "")
            if "." in inner and len(inner) <= 5:
                formatted.append(f"{prefix}{inner.upper()}{suffix}")
            else:
                formatted.append(f"{prefix}{inner.capitalize()}{suffix}")
        return " ".join(formatted)

    @classmethod
    def generate_minimal_quote_ass(
        cls,
        quote_text: str,
        duration: float,
        output_path: str,
        brand_handle: Optional[str] = None,
    ) -> KineticSubtitleResult:
        """Generate clean centered editorial quote typography with smaller italic author attribution."""
        import textwrap

        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        quote_lines, author = cls._split_quote_and_author(quote_text)
        if len(quote_lines) <= 1 and quote_lines:
            wrapped = textwrap.wrap(quote_lines[0].upper(), width=26)
            formatted_lines = wrapped[:3]
        else:
            formatted_lines = [ln.upper() for ln in quote_lines[:3]]

        formatted_quote = r"\N".join(formatted_lines)
        formatted_quote = formatted_quote.replace("{", "(").replace("}", ")")
        if author:
            clean_author = cls._format_author_name(author).replace("{", "(").replace("}", ")")
            author_suffix = rf"\N{{\rQuoteAuthor}}— {clean_author}"
            formatted_quote = f"{formatted_quote}{author_suffix}" if formatted_quote else rf"{{\rQuoteAuthor}}— {clean_author}"

        dur = max(1.0, float(duration or 6.0))

        ass_header = f"""[Script Info]
Title: ConGen Minimal Quote Overlay
ScriptType: v4.00+
WrapStyle: 0
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Quote,Georgia,36,&H00F4F4F5,&H00000000,&H99000000,&H99000000,1,0,0,0,100,100,2,0,1,1.0,1.5,5,90,90,40,1
Style: QuoteAuthor,Georgia,22,&H00D4D4D8,&H00000000,&H99000000,&H99000000,0,1,0,0,100,100,1.5,0,1,1.0,1.2,5,90,90,40,1
{cls._HANDLE_STYLE_LINE}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
        events = []
        end_str = cls._fmt_time(dur)
        if formatted_quote:
            events.append(f"Dialogue: 0,0:00:00.00,{end_str},Quote,,0,0,0,,{{\\fad(350,250)}}{formatted_quote}")

        handle_line = cls._build_brand_handle_line(brand_handle, dur)
        if handle_line:
            events.append(handle_line)

        with open(output_path, "w", encoding="utf-8") as f:
            f.write(ass_header + "\n".join(events))

        return KineticSubtitleResult(ass_file_path=output_path)
