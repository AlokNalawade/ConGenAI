"""Phase 3: Scene-to-shot planning with distinct action-driven shots, continuity, and reference asset binding."""

import json
import math
import re
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from app.services.llm_service import LLMService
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
    character_state: str = ""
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


class _LLMShotItem(BaseModel):
    camera_direction: str
    character_action: str
    character_state: str
    visual_prompt: str
    sfx_prompt: str = ""
    sfx_trigger_offset_s: float = 0.2


class _LLMSceneStoryboard(BaseModel):
    shots: List[_LLMShotItem] = Field(min_length=1)


class LongformShotPlanner:
    """Divides a validated LongformScreenplay into distinct, action-driven, reference-bound shots."""

    SHOT_GRAMMAR = (
        ("24mm wide establishing shot, gentle push-in", "arrives and surveys the surroundings", "alert, scanning the environment", "ambient spatial bed"),
        ("35mm medium tracking shot at eye level", "moves closer to engage the focal subject", "focused, leaning forward", "footsteps and cloth movement"),
        ("85mm tight close-up, shallow depth of field", "interacts directly with the key object or detail", "tense, concentrated expression", "crisp tactile contact sound"),
        ("50mm reaction close-up", "reacts visibly to the unfolding shift", "emotional shift registered on face", "subtle breath or room tone shift"),
        ("35mm over-the-shoulder framing, slow lateral pan", "turns toward the next objective or companion", "resolved, preparing next move", "directional movement cue"),
    )

    @staticmethod
    def _slug(value: str) -> str:
        cleaned = re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")
        return cleaned or "ref"

    @staticmethod
    def _match_scene_characters(sc: ScreenplayScene, char_ref_by_name: Dict[str, str]) -> List[str]:
        """Match characters present in this scene using word boundaries and explicit dialogue speakers."""
        matched: List[str] = []
        # 1. Explicit speakers in dialogue
        for dl in sc.dialogue:
            sp_key = dl.speaker.strip().lower()
            if sp_key in char_ref_by_name and char_ref_by_name[sp_key] not in matched:
                matched.append(char_ref_by_name[sp_key])
        # 2. Word-boundary mentions in description & narration
        text = f"{sc.scene_description} {sc.narration}"
        for cname, ref_id in char_ref_by_name.items():
            if ref_id in matched:
                continue
            if re.search(rf"\b{re.escape(cname)}\b", text, re.IGNORECASE):
                matched.append(ref_id)
        return matched

    @classmethod
    def _build_references(
        cls,
        config: LongformConfig,
        screenplay: LongformScreenplay,
    ) -> tuple[List[ReferenceAssetSpec], Dict[str, str], Dict[str, ReferenceAssetSpec]]:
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
        return char_refs, char_ref_by_name, env_refs_map

    @classmethod
    def build_shot_plan(
        cls,
        project_id: str,
        config: LongformConfig,
        screenplay: LongformScreenplay,
        llm_storyboards: Optional[Dict[int, List[_LLMShotItem]]] = None,
    ) -> LongformShotPlan:
        char_refs, char_ref_by_name, env_refs_map = cls._build_references(config, screenplay)
        shots: List[LongformShot] = []
        seen_ids: set[str] = set()
        max_clip_s = 5.0

        for sc in sorted(screenplay.scenes, key=lambda s: s.scene_number):
            env_key = f"{sc.location.strip().lower()}_{sc.time_of_day.strip().lower()}"
            env_ref_id = env_refs_map[env_key].ref_id
            n_shots = max(1, int(math.ceil(float(sc.estimated_duration_s) / max_clip_s)))
            per_shot_dur = round(float(sc.estimated_duration_s) / n_shots, 2)
            sc_char_refs = cls._match_scene_characters(sc, char_ref_by_name)
            narr_words = sc.narration.split()
            sb_items = (llm_storyboards or {}).get(sc.scene_number)

            for sh_idx in range(n_shots):
                shot_num = sh_idx + 1
                shot_id = f"S{sc.scene_number:02d}_SH{shot_num:02d}"
                if shot_id in seen_ids:
                    raise ValueError(f"Duplicate shot ID generated: {shot_id}")
                seen_ids.add(shot_id)

                lighting = f"{sc.time_of_day} natural key light, consistent color temperature"
                if sb_items and sh_idx < len(sb_items):
                    item = sb_items[sh_idx]
                    cam = item.camera_direction
                    action = item.character_action
                    char_state = item.character_state
                    visual_prompt = item.visual_prompt
                    sfx_prompt = item.sfx_prompt
                    sfx_offset = float(item.sfx_trigger_offset_s or 0.2)
                else:
                    cam, act_verb, state_desc, sfx_base = cls.SHOT_GRAMMAR[sh_idx % len(cls.SHOT_GRAMMAR)]
                    dial_hint = ""
                    assigned_dials = [sc.dialogue[d_i] for d_i in range(len(sc.dialogue)) if (d_i % n_shots) == sh_idx]
                    if assigned_dials:
                        dial_hint = f" while {assigned_dials[0].speaker} expresses ({assigned_dials[0].emotion}): '{assigned_dials[0].line[:60]}'"
                    action = f"Shot {shot_num}/{n_shots}: Subject {act_verb} in {sc.location} — {sc.scene_description.strip()}{dial_hint}"
                    char_state = f"{state_desc} (beat={sc.story_beat})"
                    visual_prompt = (
                        f"{config.visual_style}, {cam}, {sc.location} ({sc.time_of_day}), "
                        f"{action}, {lighting}"
                    )
                    sfx_prompt = f"{sfx_base} in {sc.location}"
                    sfx_offset = 0.25 if sh_idx == 0 else 0.35

                continuity = (
                    f"Preserve {sc.location} layout and character wardrobe from previous shot; "
                    f"state={char_state}; screenplay beat '{sc.story_beat}'."
                )

                if narr_words:
                    chunk_sz = max(1, math.ceil(len(narr_words) / n_shots))
                    narr_slice = " ".join(narr_words[sh_idx * chunk_sz : (sh_idx + 1) * chunk_sz])
                else:
                    narr_slice = ""

                dial_indices = [d_idx for d_idx in range(len(sc.dialogue)) if (d_idx % n_shots) == sh_idx]
                gen_mode: GenerationMode = "r2v" if sc_char_refs else ("i2v" if sh_idx == 0 else "t2v")

                shots.append(
                    LongformShot(
                        shot_id=shot_id,
                        scene_number=sc.scene_number,
                        shot_index=shot_num,
                        screenplay_beat=sc.story_beat,
                        target_duration_s=per_shot_dur,
                        camera_direction=cam,
                        character_action=action,
                        character_state=char_state,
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
                        sfx_prompt=sfx_prompt,
                        sfx_trigger_offset_s=sfx_offset,
                    )
                )

        return LongformShotPlan(
            project_id=project_id,
            character_refs=char_refs,
            environment_refs=list(env_refs_map.values()),
            shots=shots,
        )

    @staticmethod
    def validate_scene_storyboard(
        sc: ScreenplayScene,
        sb_shots: List[_LLMShotItem],
        expected_count: int,
    ) -> List[str]:
        """Validate LLM storyboard has exact shot count, distinct actions, and screenplay grounding."""
        from difflib import SequenceMatcher

        errors: List[str] = []
        if len(sb_shots) != expected_count:
            errors.append(f"Expected {expected_count} shots for Scene {sc.scene_number}, got {len(sb_shots)}.")
            return errors

        norm_actions = [" ".join(re.findall(r"[a-z0-9]+", s.character_action.lower())) for s in sb_shots]
        for i in range(len(norm_actions)):
            if len(norm_actions[i].split()) < 3:
                errors.append(f"Scene {sc.scene_number} shot {i + 1} action is too vague.")
            for j in range(i + 1, len(norm_actions)):
                if SequenceMatcher(None, norm_actions[i], norm_actions[j]).ratio() >= 0.72:
                    errors.append(
                        f"Scene {sc.scene_number} shots {i + 1} and {j + 1} repeat the same action instead of advancing the scene."
                    )

        grounding_tokens = {
            t for t in re.findall(r"[a-z0-9]+", f"{sc.location} {sc.scene_description}".lower()) if len(t) >= 4
        }
        combined_prompts = " ".join(f"{s.character_action} {s.visual_prompt}".lower() for s in sb_shots)
        if grounding_tokens and not any(tok in combined_prompts for tok in grounding_tokens):
            errors.append(f"Scene {sc.scene_number} storyboard is not grounded in screenplay scene/location.")
        return errors

    @classmethod
    async def build_shot_plan_with_llm(
        cls,
        project_id: str,
        config: LongformConfig,
        screenplay: LongformScreenplay,
        model: Optional[str] = None,
        strict: bool = False,
        max_attempts: int = 2,
    ) -> LongformShotPlan:
        """Use LLM to direct distinct storyboard shots per scene, validating and retrying weak storyboards."""
        llm = LLMService()
        storyboards: Dict[int, List[_LLMShotItem]] = {}
        for sc in sorted(screenplay.scenes, key=lambda s: s.scene_number):
            n_shots = max(1, int(math.ceil(float(sc.estimated_duration_s) / 5.0)))
            feedback = ""
            accepted = False
            for _ in range(max(1, max_attempts)):
                prompt = (
                    f"Break Scene {sc.scene_number} ('{sc.title}', beat={sc.story_beat}, location={sc.location}) "
                    f"into EXACTLY {n_shots} DISTINCT sequential shots.\n"
                    f"Scene description: {sc.scene_description}\n"
                    f"Narration: {sc.narration}\n"
                    f"Dialogue: {[d.model_dump() for d in sc.dialogue]}\n"
                    "Do NOT repeat the same action across shots. Progress visually: wide establishing -> approach -> close-up detail -> reaction -> turn.\n"
                    f"{feedback}"
                    'Return ONLY valid JSON matching:\n'
                    '{"shots": [{"camera_direction": "24mm wide shot", "character_action": "distinct action", '
                    '"character_state": "emotional/physical state", "visual_prompt": "detailed visual prompt", '
                    '"sfx_prompt": "sound effect cue", "sfx_trigger_offset_s": 0.2}]}'
                )
                try:
                    raw = await llm.generate(
                        system_prompt="You are an expert Film Storyboard Director. Return ONLY valid JSON with key 'shots'.",
                        user_prompt=prompt,
                        model=model,
                        json_mode=True,
                    )
                    if isinstance(raw, _LLMSceneStoryboard):
                        sb = raw
                    elif isinstance(raw, dict):
                        sb = _LLMSceneStoryboard.model_validate(raw)
                    else:
                        txt = str(raw or "").strip()
                        m = re.search(r"\{.*\}", txt, flags=re.DOTALL)
                        sb = _LLMSceneStoryboard.model_validate(json.loads(m.group(0) if m else txt))
                    errs = cls.validate_scene_storyboard(sc, sb.shots, n_shots)
                    if not errs:
                        storyboards[sc.scene_number] = sb.shots
                        accepted = True
                        break
                    feedback = "PREVIOUS ATTEMPT REJECTED — FIX THESE ISSUES: " + "; ".join(errs) + "\n"
                except Exception as exc:
                    feedback = f"PREVIOUS ATTEMPT FAILED ({exc}). Return valid JSON.\n"
                    if strict:
                        last_err = exc
            if strict and not accepted:
                raise ValueError(f"Weak or invalid storyboard for Scene {sc.scene_number}: {feedback.strip()}")
        return cls.build_shot_plan(project_id, config, screenplay, llm_storyboards=storyboards)
