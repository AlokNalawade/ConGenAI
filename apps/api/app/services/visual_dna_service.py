"""Visual DNA & Style Consistency Locks (Runway style).

Enforces visual coherence across an entire video batch:
- Curated Visual Style Packs with locked prompt prefixes and negative suites
- Color palette anchors and texture descriptors
- Seed mode coordination so scenes in the same story share identical aesthetic DNA
"""

import re
from typing import Dict, List, Optional
from pydantic import BaseModel, Field


class VisualStylePack(BaseModel):
    name: str
    display_name: str
    description: str
    prompt_prefix: str
    prompt_suffix: str
    negative_prompt: str
    color_palette: List[str]
    default_seed: int = 42


STYLE_PACKS: Dict[str, VisualStylePack] = {
    "dark_tech_cyberpunk": VisualStylePack(
        name="dark_tech_cyberpunk",
        display_name="Dark Tech Cyberpunk",
        description="Moody volumetric lighting, dark slate background, emerald/cyan circuit accents, matte textures.",
        prompt_prefix="cinematic film still, dark slate atmosphere, glowing cyan and emerald terminal accents, high contrast,",
        prompt_suffix="octane render, 8k resolution, photorealistic, cinematic depth of field, sharp focus",
        negative_prompt="cartoon, 3d plastic render, oversaturated rainbow colors, distorted limbs, blurry background, watermark",
        color_palette=["#0b0f19", "#00cec9", "#00b894", "#1e293b"],
        default_seed=1337,
    ),
    "minimal_monochrome": VisualStylePack(
        name="minimal_monochrome",
        display_name="Minimalist Monochrome",
        description="Clean architectural minimalism, stark black & white contrast, geometric elegance.",
        prompt_prefix="minimalist architectural photography, clean studio monochrome, harsh clean shadows,",
        prompt_suffix="leica monochrome lens, fine art photography, clean negative space, 8k",
        negative_prompt="cluttered, vibrant color, neon, messy, low quality, artifacting, blur",
        color_palette=["#000000", "#ffffff", "#718096"],
        default_seed=2026,
    ),
    "dark_monochrome_epic": VisualStylePack(
        name="dark_monochrome_epic",
        display_name="Dark Monochrome Epic",
        description="Moody desaturated charcoal monochrome, atmospheric mist, subtle slow motion for visual quote reels.",
        prompt_prefix="cinematic monochrome film photography, natural diffused daylight and crisp rim lighting, clearly visible subject and facial detail,",
        prompt_suffix="smooth natural motion, balanced midtone exposure, shallow depth of field, cinematic film still",
        negative_prompt="pitch black, crushed shadows, underexposed, solid black silhouette, horror, scary, demonic, skull face, monster, zombie, gore, glowing red eyes, melted face, fused armor, extra weapons, floating sword, tangled limbs, duplicate clones, snowboard, skis, extra limbs, distorted face, bright neon colors, cartoon, anime, text overlay, subtitles, watermark, split-screen, static frame, blurry, modern smartphone",
        color_palette=["#09090b", "#18181b", "#d4d4d8", "#71717a"],
        default_seed=2029,
    ),
    "retro_analog_35mm": VisualStylePack(
        name="retro_analog_35mm",
        display_name="Retro Analog 35mm",
        description="Warm Kodachrome film grain, tungsten light flares, nostalgic documentary look.",
        prompt_prefix="35mm analog photograph, kodak portra 400 grain, warm nostalgic tungsten lighting,",
        prompt_suffix="natural film texture, anamorphic lens flare, authentic archival documentary style",
        negative_prompt="digital cgi, plastic render, sharp vector, oversaturated, modern digital look",
        color_palette=["#2c1810", "#d4a373", "#faedcd"],
        default_seed=1984,
    ),
    "corporate_vector_25d": VisualStylePack(
        name="corporate_vector_25d",
        display_name="Corporate Vector 2.5D",
        description="Polished isometric tech infographics, clean drop shadows, enterprise SaaS aesthetic.",
        prompt_prefix="isometric 2.5d clean tech illustration, crisp vector lines, subtle soft gradients,",
        prompt_suffix="dribbble trending, behance feature, polished enterprise product design aesthetic",
        negative_prompt="photorealistic, messy, grunge, noise, human faces, grainy, low resolution",
        color_palette=["#4f46e5", "#06b6d4", "#f8fafc"],
        default_seed=5000,
    ),
    "cinematic_documentary": VisualStylePack(
        name="cinematic_documentary",
        display_name="Cinematic Documentary (Realistic)",
        description="Rich natural film lighting, historical/real-world textures, atmospheric depth, smooth motion.",
        prompt_prefix="cinematic live-action film shot, natural volumetric lighting, rich authentic textures,",
        prompt_suffix="shallow depth of field, subtle film grain, 24fps, 180-degree shutter, natural skin texture with sweat and dust, natural colour grading, photorealistic",
        negative_prompt="split-screen, collage, text overlay, watermark, vs badge, cartoon, CGI game look, plastic skin, airbrushed, oversaturated, distorted faces, morphing face, extra limbs, extra fingers, fused bodies, tangled limbs, melted faces, deformed hands, duplicate clones, duplicate people, floating objects, cyberpunk, sci-fi, neon, glowing cyan circuits, holographic screen, computer monitor, command console, industrial metal corridor, horror, scary, demonic, skull face, glowing red eyes, modern cafe umbrella, streetlights, modern clothes, modern buildings, subtitles, text, static frame, blurry",
        color_palette=["#1c1917", "#d97706", "#fef3c7", "#44403c"],
        default_seed=3042,
    ),
    "animated_explainer_2d": VisualStylePack(
        name="animated_explainer_2d",
        display_name="2D Animated Explainer",
        description="Stylized colorful 2D educational motion graphics and animated visual diagrams.",
        prompt_prefix="stylized 2D vector explainer animation, clean bold shapes, vibrant educational illustration, smooth animated diagram motion,",
        prompt_suffix="crisp 2D animation keyframes, clean Kurzgesagt-inspired motion graphics aesthetic, fluid visual storytelling",
        negative_prompt="photorealistic, live-action photograph, 35mm film grain, camera lens flare, raw real-world photo, split-screen, vs badge, watermark, blurry",
        color_palette=["#0f172a", "#38bdf8", "#f59e0b", "#10b981"],
        default_seed=4100,
    ),
    "animated_3d_pixar": VisualStylePack(
        name="animated_3d_pixar",
        display_name="3D Animated Cutaway",
        description="Stylized 3D animated models, glowing mechanical cutaways, and smooth Pixar-inspired shading.",
        prompt_prefix="stylized 3D animated explainer render, clean soft studio lighting, vivid educational 3D cutaway animation,",
        prompt_suffix="smooth 3D CGI animation, rich stylized materials, fluid motion, crisp animated look",
        negative_prompt="live-action film, raw camera photograph, 35mm film grain, gritty realism, split-screen, vs badge, watermark, blurry",
        color_palette=["#1e1b4b", "#06b6d4", "#f97316", "#f8fafc"],
        default_seed=4200,
    ),
}


_ANIMATION_3D_PHRASES = (
    "3d animation", "3d animated", "pixar", "blender animation", "3d cutaway", "cgi animation",
)
_ANIMATION_KEYWORDS = (
    "animated", "animation", "2d", "cartoon", "anime", "illustration", "illustrated",
    "motion graphics", "explainer video", "infographic", "diagram",
)
_REALISTIC_PHRASES = (
    "live action", "live-action", "photorealistic", "documentary", "real life", "realistic video",
)
_TECH_KEYWORDS = (
    "ai", "llm", "code", "coding", "software", "gpu", "nvidia", "server",
    "cyber", "tech", "algorithm", "robot", "neural", "data", "cloud", "api",
)
_ANIMATED_PACKS = {"animated_explainer_2d", "animated_3d_pixar", "corporate_vector_25d"}


class VisualDNAService:
    @staticmethod
    def is_visual_scene_request(title: str, description: str = "") -> bool:
        """Return True when the prompt describes a direct visual depiction rather than an explainer Q&A."""
        combined = f"{title or ''} {description or ''}".strip().lower()
        if not combined:
            return False
        if "?" in combined or re.search(
            r"\b(?:how|why|what|when|where|who|explain|tutorial|guide|history\s+of|facts\s+about|myth|debunk|vs\.?|versus|top\s+\d+)\b",
            combined,
        ):
            return False
        return True

    @staticmethod
    def is_animated_pack(pack_name: Optional[str]) -> bool:
        return bool(pack_name and pack_name in _ANIMATED_PACKS)

    @staticmethod
    def choose_style_pack(
        topic_or_prompt: str = "",
        requested_pack: Optional[str] = None,
        description: str = "",
        reel_format: str = "standard",
    ) -> str:
        """Select a topic-and-brief-appropriate style pack when none is explicitly configured."""
        if requested_pack and requested_pack in STYLE_PACKS:
            return requested_pack
        combined = f"{topic_or_prompt or ''} {description or ''}".lower()
        tokens = combined.replace("?", " ").replace(",", " ").replace(".", " ").split()
        if any(phrase in combined for phrase in _ANIMATION_3D_PHRASES):
            return "animated_3d_pixar"
        if any(phrase in combined for phrase in ("2d animation", "2d animated", "motion graphics", "explainer video")) or any(
            kw in tokens for kw in _ANIMATION_KEYWORDS
        ):
            return "animated_explainer_2d"
        if reel_format == "quote_reel" or "quote reel" in combined:
            if any(kw in tokens for kw in ("medieval", "castle", "knight", "knights", "sword", "swords", "armor", "armour", "armored", "warrior", "warriors")):
                return "cinematic_documentary"
            if any(kw in tokens for kw in _TECH_KEYWORDS):
                return "dark_tech_cyberpunk"
            if any(kw in tokens for kw in ("stoic", "monochrome", "dark", "shadow", "night")):
                return "dark_monochrome_epic"
            return "cinematic_documentary"
        if any(kw in tokens for kw in ("medieval", "castle", "knight", "knights", "sword", "swords", "armor", "armour", "armored")):
            return "cinematic_documentary"
        if any(phrase in combined for phrase in _REALISTIC_PHRASES):
            if any(kw in tokens for kw in _TECH_KEYWORDS):
                return "dark_tech_cyberpunk"
            return "cinematic_documentary"
        if any(kw in tokens for kw in _TECH_KEYWORDS):
            return "dark_tech_cyberpunk"
        return "cinematic_documentary"

    @staticmethod
    def get_style_pack(pack_name: str) -> VisualStylePack:
        """Retrieve style pack by name, with fallback to dark_tech_cyberpunk."""
        return STYLE_PACKS.get(pack_name, STYLE_PACKS["dark_tech_cyberpunk"])

    @classmethod
    def decorate_prompt(
        cls,
        base_prompt: str,
        style_pack_name: str = "dark_tech_cyberpunk",
        custom_negative: Optional[str] = None,
    ) -> Dict[str, str]:
        """Put core visual subject first, followed by style pack descriptors and negative prompt locks."""
        pack = cls.get_style_pack(style_pack_name)
        subject = (base_prompt or "").strip().rstrip(" ,.")
        prefix_tags = (pack.prompt_prefix or "").strip().strip(" ,.")
        suffix_tags = (pack.prompt_suffix or "").strip().strip(" ,.")
        parts = [p for p in (subject, prefix_tags, suffix_tags) if p]
        full_positive = ", ".join(parts)
        
        full_negative = pack.negative_prompt
        if custom_negative:
            full_negative = f"{full_negative}, {custom_negative}"

        return {
            "positive_prompt": full_positive,
            "negative_prompt": full_negative,
            "seed": pack.default_seed,
            "style_pack": pack.name,
        }

    @staticmethod
    def append_minimax_audio_line(
        prompt: str,
        dialogue_line: str = "",
        voice_desc: str = "",
        allow_spoken: bool = False,
    ) -> str:
        """Append a MiniMax H3 `Audio:` directive (ambience + foley, plus optional spoken line when TTS is off)."""
        cleaned = (prompt or "").strip()
        if not cleaned or "audio:" in cleaned.lower():
            return cleaned
        low = cleaned.lower()
        if any(k in low for k in ("battle", "war", "sword", "clash", "castle", "shield", "knight", "army")):
            ambience = "wind over stone ramparts, war drums, swords clashing, armour clinking"
        elif any(k in low for k in ("rain", "storm", "monsoon", "wet", "alley", "neon")):
            ambience = "steady rain on wet stone, distant thunder, soft footsteps"
        elif any(k in low for k in ("forest", "mountain", "ocean", "ridge", "mist", "fog")):
            ambience = "wind through mist, distant water, subtle footsteps"
        else:
            ambience = "subtle room tone, cloth rustling, soft natural footsteps"

        if allow_spoken and (dialogue_line or "").strip():
            speaker = (voice_desc or "a calm expressive voice").strip()
            line = dialogue_line.strip().replace('"', "'")
            return f'{cleaned}. Audio: {ambience}, {speaker} says: "{line}"'
        return f"{cleaned}. Audio: {ambience}"
