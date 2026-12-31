"""Phase 1: Long-form project configuration and runtime planning."""

from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field, model_validator

VideoFormat = Literal["shorts", "standard", "longform"]
RuntimeUnit = Literal["seconds", "minutes"]

FORMAT_DURATION_BOUNDS: Dict[str, tuple[int, int, int]] = {
    # format: (min_seconds, max_seconds, default_seconds)
    "shorts": (15, 60, 45),
    "standard": (60, 180, 120),
    "longform": (300, 900, 420),
}

RESOLUTION_PRESETS: Dict[str, tuple[int, int]] = {
    "16:9_1080p": (1920, 1080),
    "16:9_720p": (1280, 720),
    "9:16_1080p": (1080, 1920),
    "9:16_720p": (720, 1280),
    "1:1_1080p": (1080, 1080),
}


class LongformConfig(BaseModel):
    """Project configuration for Shorts, Standard, and Long-form video production."""

    title: str = Field(default="Untitled Long-form Project", min_length=1)
    topic: str = Field(min_length=1)
    video_format: VideoFormat = "longform"
    target_runtime_value: float = Field(default=420.0, gt=0)
    runtime_unit: RuntimeUnit = "seconds"
    tolerance_seconds: float = Field(default=10.0, ge=1.0, le=120.0)

    aspect_ratio: Literal["16:9", "9:16", "1:1"] = "16:9"
    resolution: Literal["1080p", "720p"] = "1080p"
    fps: Literal[24, 25, 30] = 24
    visual_style: str = Field(default="cinematic_documentary", min_length=1)
    audience: str = Field(default="general", min_length=1)
    language: str = Field(default="en", min_length=2)

    @property
    def target_runtime_seconds(self) -> float:
        val = float(self.target_runtime_value)
        return round(val * 60.0 if self.runtime_unit == "minutes" else val, 2)

    @property
    def target_dimensions(self) -> tuple[int, int]:
        key = f"{self.aspect_ratio}_{self.resolution}"
        return RESOLUTION_PRESETS.get(key, (1920, 1080))

    @model_validator(mode="after")
    def _validate_format_bounds(self) -> "LongformConfig":
        min_s, max_s, _ = FORMAT_DURATION_BOUNDS[self.video_format]
        secs = self.target_runtime_seconds
        if secs < min_s or secs > max_s:
            raise ValueError(
                f"Target runtime {secs:.1f}s is outside {self.video_format} range ({min_s}s–{max_s}s)."
            )
        return self


class ShotTimingInput(BaseModel):
    shot_id: str
    duration_s: float = Field(gt=0)
    transition_s: float = Field(default=0.0, ge=0.0)


class SceneTimingInput(BaseModel):
    scene_number: int
    narration: str = ""
    dialogue_lines: List[str] = Field(default_factory=list)
    shots: List[ShotTimingInput] = Field(default_factory=list)
    transition_s: float = Field(default=0.4, ge=0.0)
    pause_s: float = Field(default=0.35, ge=0.0)


class SceneRuntimeBreakdown(BaseModel):
    scene_number: int
    narration_seconds: float
    dialogue_seconds: float
    shot_seconds: float
    transition_seconds: float
    effective_scene_seconds: float


class RuntimePlanResult(BaseModel):
    target_runtime_seconds: float
    tolerance_seconds: float
    planned_runtime_seconds: float
    delta_seconds: float
    within_tolerance: bool
    words_per_second: float
    scene_breakdown: List[SceneRuntimeBreakdown] = Field(default_factory=list)
    recommendation: str = ""


class RuntimePlanner:
    """Calculates expected runtime from script, narration, dialogue, shots, and transitions."""

    DEFAULT_WPS = 2.45  # ~147 words/minute natural speaking pace
    DIALOGUE_PAUSE_S = 0.35

    @classmethod
    def estimate_speech_seconds(cls, text: str, wps: float = DEFAULT_WPS) -> float:
        words = [w for w in str(text or "").split() if w.strip()]
        if not words:
            return 0.0
        return round(len(words) / max(1.2, float(wps)), 2)

    @classmethod
    def calculate_plan(
        cls,
        config: LongformConfig,
        scenes: List[SceneTimingInput],
        wps: float = DEFAULT_WPS,
    ) -> RuntimePlanResult:
        breakdown: List[SceneRuntimeBreakdown] = []
        total_s = 0.0

        for idx, sc in enumerate(scenes):
            narr_s = cls.estimate_speech_seconds(sc.narration, wps=wps)
            dial_s = 0.0
            for line in sc.dialogue_lines:
                line_s = cls.estimate_speech_seconds(line, wps=wps)
                if line_s > 0:
                    dial_s += line_s + cls.DIALOGUE_PAUSE_S
            dial_s = round(dial_s, 2)

            shot_s = round(sum(float(sh.duration_s) + float(sh.transition_s) for sh in sc.shots), 2)
            # Last scene has no outgoing transition
            trans_s = round(float(sc.transition_s) if idx < len(scenes) - 1 else 0.0, 2)
            spoken_total = round(narr_s + dial_s + float(sc.pause_s), 2)
            effective_s = round(max(shot_s, spoken_total) + trans_s, 2)
            total_s += effective_s

            breakdown.append(
                SceneRuntimeBreakdown(
                    scene_number=sc.scene_number,
                    narration_seconds=narr_s,
                    dialogue_seconds=dial_s,
                    shot_seconds=shot_s,
                    transition_seconds=trans_s,
                    effective_scene_seconds=effective_s,
                )
            )

        total_s = round(total_s, 2)
        target_s = config.target_runtime_seconds
        delta_s = round(total_s - target_s, 2)
        within = abs(delta_s) <= float(config.tolerance_seconds)

        if within:
            rec = f"Planned runtime {total_s:.1f}s is within {target_s:.1f}s ± {config.tolerance_seconds:.1f}s."
        elif delta_s < 0:
            rec = f"Script/shots are {abs(delta_s):.1f}s too short; expand story beats or shot pacing."
        else:
            rec = f"Script/shots exceed target by {delta_s:.1f}s; tighten pacing or trim redundant beats."

        return RuntimePlanResult(
            target_runtime_seconds=target_s,
            tolerance_seconds=config.tolerance_seconds,
            planned_runtime_seconds=total_s,
            delta_seconds=delta_s,
            within_tolerance=within,
            words_per_second=wps,
            scene_breakdown=breakdown,
            recommendation=rec,
        )
