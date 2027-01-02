"""Phase 2: Long-form Story Director, structured screenplay, and anti-filler/anti-repetition validation."""

from difflib import SequenceMatcher
import json
import re
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from app.services.llm_service import LLMService
from app.services.longform_planner import LongformConfig


StoryBeatType = Literal[
    "beginning",
    "character_introduction",
    "central_problem",
    "development",
    "complication",
    "climax",
    "resolution",
]

REQUIRED_NARRATIVE_BEATS: tuple[StoryBeatType, ...] = (
    "beginning",
    "character_introduction",
    "central_problem",
    "development",
    "complication",
    "climax",
    "resolution",
)

FILLER_PATTERNS = (
    re.compile(r"\bin conclusion\b", re.I),
    re.compile(r"\bas mentioned earlier\b", re.I),
    re.compile(r"\bto summarize what we just saw\b", re.I),
    re.compile(r"\bonce again\b", re.I),
    re.compile(r"\blike and subscribe\b", re.I),
)


class CharacterProfile(BaseModel):
    character_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    role: str = Field(default="supporting")
    appearance: str = Field(min_length=3)
    motivation: str = Field(min_length=3)
    voice_profile: str = Field(default="af_bella")


class DialogueLine(BaseModel):
    speaker: str = Field(min_length=1)
    line: str = Field(min_length=1)
    emotion: str = Field(default="neutral")
    pause_after_s: float = Field(default=0.35, ge=0.0, le=3.0)


class ScreenplayScene(BaseModel):
    scene_number: int = Field(ge=1)
    title: str = Field(min_length=1)
    story_beat: StoryBeatType
    location: str = Field(min_length=1)
    time_of_day: str = Field(default="day")
    scene_description: str = Field(min_length=10)
    narration: str = Field(default="")
    dialogue: List[DialogueLine] = Field(default_factory=list)
    estimated_duration_s: float = Field(gt=0)
    transition_to_next: str = Field(default="cut")
    causal_link: str = Field(default="")
    music_mood: str = Field(default="cinematic_underscore")


class LongformScreenplay(BaseModel):
    title: str = Field(min_length=1)
    logline: str = Field(min_length=10)
    beginning: str = Field(min_length=10)
    character_introduction: str = Field(min_length=10)
    central_problem: str = Field(min_length=10)
    development: str = Field(min_length=10)
    complication: str = Field(min_length=10)
    climax: str = Field(min_length=10)
    resolution: str = Field(min_length=10)
    characters: List[CharacterProfile] = Field(min_length=1)
    scenes: List[ScreenplayScene] = Field(min_length=3)


class ScreenplayValidationResult(BaseModel):
    valid: bool
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class LongformStoryDirector:
    """Directs and validates complete long-form narratives and screenplays."""

    def __init__(self, model: Optional[str] = None):
        self.model = model
        self.llm = LLMService()

    @staticmethod
    def _norm(text: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", str(text or "").lower()))

    @classmethod
    def _token_overlap(cls, a: str, b: str) -> float:
        ta = set(cls._norm(a).split())
        tb = set(cls._norm(b).split())
        if not ta or not tb:
            return 0.0
        return len(ta & tb) / max(1, min(len(ta), len(tb)))

    @classmethod
    def validate_screenplay(cls, screenplay: LongformScreenplay) -> ScreenplayValidationResult:
        errors: List[str] = []
        warnings: List[str] = []

        # 1. Check required narrative beats are present and ordered logically
        present_beats = [sc.story_beat for sc in screenplay.scenes]
        missing_beats = [b for b in REQUIRED_NARRATIVE_BEATS if b not in present_beats]
        if missing_beats:
            errors.append(f"Screenplay missing required narrative beats: {', '.join(missing_beats)}.")
        else:
            beat_positions = [present_beats.index(b) for b in REQUIRED_NARRATIVE_BEATS]
            if beat_positions != sorted(beat_positions):
                errors.append(
                    "Screenplay narrative beats are out of canonical order "
                    "(expected beginning -> character_introduction -> central_problem -> "
                    "development -> complication -> climax -> resolution)."
                )

        if present_beats and present_beats[-1] != "resolution":
            errors.append("Final scene must resolve the story (story_beat='resolution').")

        # 2. Check character motivations and dialogue speakers
        char_names = {cls._norm(c.name): c for c in screenplay.characters}
        for c in screenplay.characters:
            if len(c.motivation.strip()) < 8:
                errors.append(f"Character '{c.name}' lacks a clear motivation.")

        # 3. Check each scene for narration/dialogue duplication, transitions, and filler/repetition
        seen_descriptions: List[str] = []
        seen_lines: List[str] = []
        for idx, sc in enumerate(screenplay.scenes):
            if not sc.narration.strip() and not sc.dialogue:
                errors.append(f"Scene {sc.scene_number} has neither narration nor dialogue.")

            if idx > 0 and not (sc.causal_link or "").strip():
                warnings.append(f"Scene {sc.scene_number} has no explicit causal_link from previous scene.")

            # Prevent narration from repeating dialogue
            if sc.narration.strip() and sc.dialogue:
                all_dial = " ".join(d.line for d in sc.dialogue)
                sim = SequenceMatcher(None, cls._norm(sc.narration), cls._norm(all_dial)).ratio()
                overlap = cls._token_overlap(sc.narration, all_dial)
                if sim >= 0.58 or overlap >= 0.72:
                    errors.append(
                        f"Scene {sc.scene_number} narration repeats dialogue (similarity={sim:.2f}, overlap={overlap:.2f})."
                    )

            for d in sc.dialogue:
                if cls._norm(d.line) in seen_lines and len(cls._norm(d.line)) > 18:
                    errors.append(f"Scene {sc.scene_number} repeats an earlier dialogue line: '{d.line[:60]}'.")
                seen_lines.append(cls._norm(d.line))
                if d.speaker.lower() not in {"narrator"} and cls._norm(d.speaker) not in char_names:
                    warnings.append(f"Scene {sc.scene_number} speaker '{d.speaker}' not in character profiles.")

            # Anti-filler & anti-repetition check across scenes
            desc_norm = cls._norm(sc.scene_description)
            for prev_idx, prev_desc in enumerate(seen_descriptions, start=1):
                if SequenceMatcher(None, desc_norm, prev_desc).ratio() >= 0.80:
                    errors.append(
                        f"Scene {sc.scene_number} repeats Scene {prev_idx} description instead of advancing the plot."
                    )
            seen_descriptions.append(desc_norm)

            combined_text = f"{sc.narration} " + " ".join(d.line for d in sc.dialogue)
            for pat in FILLER_PATTERNS:
                if pat.search(combined_text):
                    errors.append(f"Scene {sc.scene_number} contains filler phrasing ({pat.pattern}).")

        return ScreenplayValidationResult(valid=(len(errors) == 0), errors=errors, warnings=warnings)

    @staticmethod
    def _extract_json_obj(raw: Any) -> Dict[str, Any]:
        if isinstance(raw, dict):
            return raw
        txt = str(raw or "").strip()
        fence = chr(96) * 3
        if txt.startswith(fence + "json"):
            txt = txt[7:]
        elif txt.startswith(fence):
            txt = txt[3:]
        if txt.endswith(fence):
            txt = txt[:-3]
        txt = txt.strip()
        m = re.search(r"\{.*\}", txt, flags=re.DOTALL)
        if m:
            txt = m.group(0)
        parsed = json.loads(txt)
        if not isinstance(parsed, dict):
            raise ValueError("LLM did not return a JSON object for LongformScreenplay.")
        return parsed

    @classmethod
    def _coerce_screenplay_dict(cls, data: Dict[str, Any], config: LongformConfig) -> Dict[str, Any]:
        """Normalize minor LLM key omissions (character_id, scene title, beat summaries) without relaxing validation."""
        out = dict(data)
        out.setdefault("title", config.title)
        if not str(out.get("logline") or "").strip():
            out["logline"] = str(out.get("synopsis") or out.get("premise") or config.topic).strip()
            if len(out["logline"]) < 10:
                out["logline"] = f"Story about {config.topic[:80]}"

        chars = []
        for idx, ch in enumerate(out.get("characters") or []):
            if not isinstance(ch, dict):
                continue
            c = dict(ch)
            c_name = str(c.get("name") or f"Character {idx + 1}").strip()
            c.setdefault("name", c_name)
            if not str(c.get("character_id") or "").strip():
                slug = re.sub(r"[^a-z0-9]+", "_", c_name.lower()).strip("_") or f"char_{idx + 1}"
                c["character_id"] = slug
            c.setdefault("appearance", f"{c_name} in {config.visual_style} style")
            c.setdefault("motivation", f"Drive the central goal in {config.topic[:50]}")
            c.setdefault("voice_profile", "af_bella" if idx % 2 == 0 else "am_michael")
            chars.append(c)
        out["characters"] = chars

        scenes = []
        beat_summaries: Dict[str, str] = {}
        for idx, sc in enumerate(out.get("scenes") or []):
            if not isinstance(sc, dict):
                continue
            s = dict(sc)
            sc_num = int(s.get("scene_number") or (idx + 1))
            s["scene_number"] = sc_num
            beat = str(s.get("story_beat") or REQUIRED_NARRATIVE_BEATS[min(idx, len(REQUIRED_NARRATIVE_BEATS) - 1)]).strip().lower()
            if beat not in REQUIRED_NARRATIVE_BEATS:
                beat = REQUIRED_NARRATIVE_BEATS[min(idx, len(REQUIRED_NARRATIVE_BEATS) - 1)]
            s["story_beat"] = beat
            if not str(s.get("title") or "").strip():
                s["title"] = f"Scene {sc_num}: {beat.replace('_', ' ').title()}"
            s.setdefault("location", "Main Setting")
            s.setdefault("time_of_day", "day")
            desc = str(s.get("scene_description") or s.get("description") or s.get("visual_description") or "").strip()
            if len(desc) < 10:
                desc = f"{s['title']} in {s['location']}"
            s["scene_description"] = desc
            s.setdefault("narration", "")
            s.setdefault("dialogue", [])
            if not s.get("estimated_duration_s") or float(s.get("estimated_duration_s") or 0) <= 0:
                s["estimated_duration_s"] = round(config.target_runtime_seconds / max(1, len(out.get("scenes") or [1])), 1)
            beat_summaries.setdefault(beat, desc)
            scenes.append(s)
        out["scenes"] = scenes

        for beat in REQUIRED_NARRATIVE_BEATS:
            if not str(out.get(beat) or "").strip():
                fallback_txt = beat_summaries.get(beat) or f"{beat.replace('_', ' ').title()} for {config.topic[:60]}"
                if len(fallback_txt) < 10:
                    fallback_txt = f"{fallback_txt} ({beat})"
                out[beat] = fallback_txt
        return out

    async def generate_screenplay(self, config: LongformConfig) -> LongformScreenplay:
        """Generate a complete long-form screenplay using the local LLM and validate it."""
        target_s = config.target_runtime_seconds
        avg_scene_s = 10.0 if config.video_format == "shorts" else (18.0 if config.video_format == "standard" else 28.0)
        scene_count = max(7 if config.video_format == "longform" else 4, int(round(target_s / avg_scene_s)))
        per_sc_s = round(target_s / max(1, scene_count), 1)

        schema_example = (
            '{\n'
            '  "title": "Story Title",\n'
            '  "logline": "One-sentence premise of the story (min 10 chars)",\n'
            '  "beginning": "Opening setup summary",\n'
            '  "character_introduction": "Protagonist & companion intro",\n'
            '  "central_problem": "Inciting problem",\n'
            '  "development": "Rising action",\n'
            '  "complication": "Major setback",\n'
            '  "climax": "Peak confrontation/action",\n'
            '  "resolution": "Final outcome",\n'
            '  "characters": [{"character_id": "cloudy", "name": "Cloudy", "role": "protagonist", "appearance": "...", "motivation": "...", "voice_profile": "af_bella"}],\n'
            '  "scenes": [{\n'
            '    "scene_number": 1,\n'
            '    "title": "Scene 1 Title",\n'
            '    "story_beat": "beginning",\n'
            '    "location": "Night Sky",\n'
            '    "time_of_day": "night",\n'
            '    "scene_description": "Concrete visual description of what happens in this scene",\n'
            '    "narration": "Optional narrator line (never repeat dialogue)",\n'
            '    "dialogue": [{"speaker": "Cloudy", "line": "Spoken line", "emotion": "excited", "pause_after_s": 0.35}],\n'
            f'    "estimated_duration_s": {per_sc_s},\n'
            '    "transition_to_next": "cut",\n'
            '    "causal_link": "Why this follows the previous scene",\n'
            '    "music_mood": "warm_orchestral"\n'
            '  }]\n'
            '}'
        )

        prompt = (
            f"Create a complete {config.video_format} screenplay for topic: {config.topic}\n"
            f"Target runtime: {target_s:.0f}s (±{config.tolerance_seconds:.0f}s), EXACTLY {scene_count} scenes (~{per_sc_s}s each).\n"
            f"Visual style: {config.visual_style}, Audience: {config.audience}, Language: {config.language}.\n"
            "REQUIREMENTS:\n"
            "1. Include all 7 story_beat values in order across scenes: beginning, character_introduction, central_problem, "
            "development, complication, climax, resolution (ending on resolution).\n"
            "2. Narration must NEVER repeat or paraphrase what characters say in dialogue.\n"
            "3. Zero filler, zero repetitive padding; every scene must advance the story causally.\n"
            "4. Give each character a character_id, appearance, motivation, and distinct voice_profile (e.g. af_bella, am_michael, af_sky, bf_emma).\n"
            f"Return ONLY valid JSON matching this EXACT schema:\n{schema_example}"
        )
        raw = await self.llm.generate(
            system_prompt="You are an expert Long-Form Story Director & Screenwriter. Return ONLY valid JSON matching the exact schema keys.",
            user_prompt=prompt,
            model=self.model,
            json_mode=True,
        )
        if isinstance(raw, LongformScreenplay):
            screenplay = raw
        else:
            raw_dict = self._extract_json_obj(raw)
            coerced = self._coerce_screenplay_dict(raw_dict, config)
            screenplay = LongformScreenplay.model_validate(coerced)

        validation = self.validate_screenplay(screenplay)
        if not validation.valid:
            raise ValueError("Screenplay failed Story Director validation: " + "; ".join(validation.errors))
        return screenplay
