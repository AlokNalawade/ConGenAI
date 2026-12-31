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

    async def generate_screenplay(self, config: LongformConfig) -> LongformScreenplay:
        """Generate a complete long-form screenplay using the local LLM and validate it."""
        target_s = config.target_runtime_seconds
        # Aim for ~15-35s per screenplay scene depending on format
        avg_scene_s = 10.0 if config.video_format == "shorts" else (18.0 if config.video_format == "standard" else 28.0)
        scene_count = max(7 if config.video_format == "longform" else 4, int(round(target_s / avg_scene_s)))

        prompt = (
            f"Create a complete {config.video_format} screenplay for topic: {config.topic}\n"
            f"Target runtime: {target_s:.0f}s (±{config.tolerance_seconds:.0f}s), ~{scene_count} scenes.\n"
            f"Visual style: {config.visual_style}, Audience: {config.audience}, Language: {config.language}.\n"
            "REQUIREMENTS:\n"
            "1. Include all 7 story beats across the scenes: beginning, character_introduction, central_problem, "
            "development, complication, climax, resolution (ending on resolution).\n"
            "2. Narration must NEVER repeat or paraphrase what characters say in dialogue.\n"
            "3. Zero filler, zero repetitive padding; every scene must advance the story causally.\n"
            "4. Give each character a clear appearance, motivation, and distinct voice_profile.\n"
            "Return ONLY valid JSON matching LongformScreenplay."
        )
        raw = await self.llm.generate(
            system_prompt="You are an expert Long-Form Story Director & Screenwriter. Return ONLY valid JSON matching LongformScreenplay.",
            user_prompt=prompt,
            model=self.model,
            json_mode=True,
        )
        if isinstance(raw, LongformScreenplay):
            screenplay = raw
        elif isinstance(raw, dict):
            screenplay = LongformScreenplay.model_validate(raw)
        else:
            screenplay = LongformScreenplay.model_validate(json.loads(str(raw)))

        validation = self.validate_screenplay(screenplay)
        if not validation.valid:
            raise ValueError("Screenplay failed Story Director validation: " + "; ".join(validation.errors))
        return screenplay
