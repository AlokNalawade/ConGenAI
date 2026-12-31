"""Phase 3: Scene-to-shot planning, unique shot IDs, continuity, and reference asset binding."""

import math
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from app.services.longform_director import LongformScreenplay, ScreenplayScene, StoryBeatType
from app.services.longform_planner import LongformConfig


GenerationMode = Literal["t2v", "i2v", "r2v"]


class ReferenceAssetSpec(BaseModel):
    ref_id: str
    ref_type: Literal["character", "environment"]
    name: str
    prompt: str
    image_path: Optional[str] = None


class LongformShot(BaseModel):
    shot_id: str
    scene_number: int
    shot_index: int
    screenplay_beat: StoryBeatType
    target_duration_s: float = Field(gt=0, le=10.0)
    actual_duration_s: Optional[float] = None
    camera_direction: str
    character_action: str
    environment: str
    lighting: str
    continuity_instructions: str
    visual_prompt: str
    character_ref_ids: List[str] = Field(default_factory=list)
    environment_ref_id: str
    generation_mode: GenerationMode = "i2v"
    is_key_shot: bool = False
    narration_segment: str = ""
    dialogue_indices: List[int] = Field(default_factory=list)
    sfx_prompt: str = ""
    sfx_trigger_offset_s: float = 0.0
    # Produced artifact state (for Phase 5 resumability)
    keyframe_path: Optional[str] = None
    video_path: Optional[str] = None
    approved: bool = False
    attempts: int = 0
    last_error: Optional[str] = None


class LongformShotPlan(BaseModel):
    project_id: str
    character_refs: List[ReferenceAssetSpec] = Field(default_factory=list)
    environment_refs: List[ReferenceAssetSpec] = Field(default_factory=list)
    shots: List[LongformShot] = Field(default_factory=list)


class LongformShotPlanner:
    """Divides a validated LongformScreenplay into continuous, reference-bound video shots."""

    CAMERA_ROTATION = (
        "24mm wide establishing shot, gentle push-in",
        "35mm medium tracking shot at eye level",
        "50mm medium close-up, subtle handheld steadicam",
        "85mm tight reaction close-up, shallow depth of field",
        "35mm over-the-shoulder framing, slow lateral pan",
    )

    @staticmethod
    def _slug(value: str) -> str:
        import re
        cleaned = re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")
        return cleaned or "ref"

    @classmethod
    def build_shot_plan(
        cls,
        project_id: str,
        config: LongformConfig,
        screenplay: LongformScreenplay,
    ) -> LongformShotPlan:
        char_refs: List[ReferenceAssetSpec] = [
            ReferenceAssetSpec(
                ref_id=f"char_{cls._slug(c.character_id or c.name)}",
                ref_type="character",
                name=c.name,
                prompt=f"{config.visual_style}, character reference sheet of {c.name}, {c.appearance}, neutral studio backdrop, sharp facial details",
            )
            for c in screenplay.characters
        ]
        char_ref_by_name = {c.name.lower(): r.ref_id for c, r in zip(screenplay.characters, char_refs)}

        env_refs_map: Dict[str, ReferenceAssetSpec] = {}
        for sc in screenplay.scenes:
            env_key = f"{sc.location.strip().lower()}_{sc.time_of_day.strip().lower()}"
            if env_key not in env_refs_map:
                env_id = f"env_{cls._slug(sc.location)}_{cls._slug(sc.time_of_day)}"
                env_refs_map[env_key] = ReferenceAssetSpec(
                    ref_id=env_id,
                    ref_type="environment",
                    name=f"{sc.location} ({sc.time_of_day})",
                    prompt=f"{config.visual_style}, wide establishing environment reference of {sc.location}, {sc.time_of_day} lighting, no people, architectural continuity",
                )

        shots: List[LongformShot] = []
        seen_ids: set[str] = set()
        max_clip_s = 5.0

        for sc in sorted(screenplay.scenes, key=lambda s: s.scene_number):
            env_key = f"{sc.location.strip().lower()}_{sc.time_of_day.strip().lower()}"
            env_ref_id = env_refs_map[env_key].ref_id
            n_shots = max(1, int(math.ceil(float(sc.estimated_duration_s) / max_clip_s)))
            per_shot_dur = round(float(sc.estimated_duration_s) / n_shots, 2)

            # Determine character refs appearing in this scene
            sc_text_lower = f"{sc.scene_description} {sc.narration} " + " ".join(
                f"{d.speaker} {d.line}" for d in sc.dialogue
            )
            sc_char_refs = [
                ref_id for cname, ref_id in char_ref_by_name.items() if cname in sc_text_lower.lower()
            ]
            if not sc_char_refs and char_refs:
                sc_char_refs = [char_refs[0].ref_id]

            narr_words = sc.narration.split()
            for sh_idx in range(n_shots):
                shot_num = sh_idx + 1
                shot_id = f"S{sc.scene_number:02d}_SH{shot_num:02d}"
                if shot_id in seen_ids:
                    raise ValueError(f"Duplicate shot ID generated: {shot_id}")
                seen_ids.add(shot_id)

                cam = cls.CAMERA_ROTATION[(sc.scene_number + sh_idx) % len(cls.CAMERA_ROTATION)]
                lighting = f"{sc.time_of_day} natural key light, consistent color temperature"
                continuity = (
                    f"Preserve {sc.location} layout and character wardrobe from previous shot; "
                    f"screenplay beat '{sc.story_beat}'."
                )

                # Distribute narration slice cleanly across shots in the scene
                if narr_words:
                    chunk_sz = max(1, math.ceil(len(narr_words) / n_shots))
                    narr_slice = " ".join(narr_words[sh_idx * chunk_sz : (sh_idx + 1) * chunk_sz])
                else:
                    narr_slice = ""

                dial_indices = [
                    d_idx for d_idx in range(len(sc.dialogue)) if (d_idx % n_shots) == sh_idx
                ]
                action = (
                    f"{sc.scene_description.strip()} (Beat {shot_num}/{n_shots}: {sc.story_beat})"
                )
                gen_mode: GenerationMode = "r2v" if sc_char_refs else ("i2v" if sh_idx == 0 else "t2v")
                visual_prompt = (
                    f"{config.visual_style}, {cam}, {sc.location} ({sc.time_of_day}), "
                    f"{sc.scene_description.strip()}, {lighting}"
                )

                shots.append(
                    LongformShot(
                        shot_id=shot_id,
                        scene_number=sc.scene_number,
                        shot_index=shot_num,
                        screenplay_beat=sc.story_beat,
                        target_duration_s=per_shot_dur,
                        camera_direction=cam,
                        character_action=action,
                        environment=f"{sc.location} ({sc.time_of_day})",
                        lighting=lighting,
                        continuity_instructions=continuity,
                        visual_prompt=visual_prompt,
                        character_ref_ids=sc_char_refs,
                        environment_ref_id=env_ref_id,
                        generation_mode=gen_mode,
                        is_key_shot=(sh_idx == 0 or sc.story_beat in {"climax", "resolution"}),
                        narration_segment=narr_slice,
                        dialogue_indices=dial_indices,
                        sfx_prompt=f"subtle {sc.location} ambience" if sh_idx == 0 else "",
                        sfx_trigger_offset_s=0.25 if sh_idx == 0 else 0.0,
                    )
                )

        return LongformShotPlan(
            project_id=project_id,
            character_refs=char_refs,
            environment_refs=list(env_refs_map.values()),
            shots=shots,
        )
