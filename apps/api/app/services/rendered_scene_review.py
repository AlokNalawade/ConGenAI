"""Local rendered-scene inspection, continuity enforcement, and final-video story audit."""

import asyncio
import base64
import json
import logging
import math
import os
import re
import tempfile
from typing import Any, Dict, List, Optional, Union

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, ValidationError, field_validator

from app.core.config import settings
from app.services.video_service import extract_video_frame

logger = logging.getLogger(__name__)


class RenderedSceneReviewResponse(BaseModel):
    """Strict schema for local vision scene-review JSON responses."""

    model_config = ConfigDict(extra="ignore")

    score: Union[StrictInt, StrictFloat]
    passed: StrictBool
    summary: StrictStr = Field(min_length=1)
    issues: List[StrictStr] = Field(default_factory=list)
    repair_prompt: StrictStr = Field(default="")

    @field_validator("score")
    @classmethod
    def _validate_score(cls, v: Union[int, float]) -> float:
        val = float(v)
        if not math.isfinite(val) or val < 0.0 or val > 100.0:
            raise ValueError(f"score must be a finite number between 0 and 100, got {v!r}")
        return val

    @field_validator("summary")
    @classmethod
    def _validate_summary(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("summary must not be empty")
        return cleaned


class FinalVideoAuditResponse(BaseModel):
    """Strict schema for final assembled video story & continuity audit."""

    model_config = ConfigDict(extra="ignore")

    score: Union[StrictInt, StrictFloat]
    continuity_score: Union[StrictInt, StrictFloat]
    passed: StrictBool
    summary: StrictStr = Field(min_length=1)
    story_gaps: List[StrictStr] = Field(default_factory=list)
    character_visual_continuity: StrictBool = True
    scene_progression_advances_story: StrictBool = True
    dialogue_visual_match: StrictBool = True
    climax_resolves_setup: StrictBool = True
    narration_visual_alignment: StrictBool = True

    @field_validator("score", "continuity_score")
    @classmethod
    def _validate_scores(cls, v: Union[int, float]) -> float:
        val = float(v)
        if not math.isfinite(val) or val < 0.0 or val > 100.0:
            raise ValueError(f"score must be a finite number between 0 and 100, got {v!r}")
        return val

    @field_validator("summary")
    @classmethod
    def _validate_summary(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("summary must not be empty")
        return cleaned


def _measure_frame_luma(image_path: str) -> Optional[float]:
    """Return average grayscale luminance (0-255) for an extracted frame, or None if unreadable."""
    try:
        from PIL import Image, ImageStat
        with Image.open(image_path) as img:
            return float(ImageStat.Stat(img.convert("L")).mean[0])
    except Exception:
        return None


def _format_continuity_contract(contract: Optional[Dict[str, Any]]) -> str:
    if not isinstance(contract, dict) or not contract:
        return "None provided."
    parts = []
    for key, label in (
        ("character_identity", "Character Identity"),
        ("environment", "Environment & Period"),
        ("props_and_clothing", "Props & Clothing"),
        ("screen_direction", "Screen Direction & Movement"),
    ):
        val = str(contract.get(key) or "").strip()
        if val:
            parts.append(f"- {label}: {val[:260]}")
    beats = contract.get("story_beats_summary")
    if isinstance(beats, list) and beats:
        parts.append("- Story Beats: " + " | ".join(str(b)[:120] for b in beats[:6]))
    return "\n".join(parts) if parts else "None provided."


class RenderedSceneReviewService:
    """Compare sampled frames with the scene brief, visual continuity contract, and final story arc."""

    def __init__(self, model: Optional[str] = None):
        self.model = (model or settings.VISION_QA_MODEL or settings.DEFAULT_MODEL).strip()
        self.timeout = max(180.0, float(settings.VISION_QA_TIMEOUT_SECONDS))
        self.threshold = 60.0

    async def _post_ollama_vision(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        last_exc: Optional[Exception] = None
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(
                        f"{settings.OLLAMA_HOST.rstrip('/')}/api/chat",
                        json=payload,
                    )
                    response.raise_for_status()
                    return response.json()
            except httpx.ReadTimeout as exc:
                last_exc = exc
                logger.warning("Ollama vision request timed out (attempt %d/2, timeout=%.0fs)", attempt + 1, self.timeout)
        raise RuntimeError(f"Ollama vision request timed out after {self.timeout:.0f}s (2 attempts)") from last_exc

    async def review_clip(
        self,
        video_path: str,
        scene_number: int,
        narration: str,
        visual_prompt: str,
        previous_video_path: Optional[str] = None,
        previous_scene_number: Optional[int] = None,
        topic: str = "",
        onscreen_text: str = "",
        continuity_contract: Optional[Dict[str, Any]] = None,
        narrative_beat: str = "",
        intended_outcome: str = "",
    ) -> Dict[str, Any]:
        if not self.model:
            raise RuntimeError("Rendered-scene review requires a local VISION_QA_MODEL.")
        if not video_path or not os.path.isfile(video_path):
            raise RuntimeError(f"Rendered-scene review cannot find Scene {scene_number} video: {video_path}")

        with tempfile.TemporaryDirectory(prefix="congenai-render-review-") as temp_dir:
            image_paths = []
            for label, timestamp in (("opening", 0.35), ("middle", 1.8), ("ending", 3.6)):
                out = os.path.join(temp_dir, f"scene_{scene_number}_{label}.jpg")
                extracted = await asyncio.to_thread(extract_video_frame, video_path, out, timestamp)
                if extracted and os.path.isfile(extracted):
                    image_paths.append((f"CURRENT SCENE {scene_number} {label.upper()} FRAME", extracted))
            if len(image_paths) < 2:
                raise RuntimeError(f"Rendered-scene review could not sample enough frames from Scene {scene_number}.")

            if previous_video_path and os.path.isfile(previous_video_path):
                previous_out = os.path.join(temp_dir, "previous_middle.jpg")
                previous_frame = await asyncio.to_thread(extract_video_frame, previous_video_path, previous_out, 1.8)
                if previous_frame and os.path.isfile(previous_frame):
                    image_paths.append((f"PREVIOUS SCENE {previous_scene_number} MIDDLE FRAME", previous_frame))

            images = []
            labels = []
            lumas = []
            for label, path in image_paths:
                if label.startswith("CURRENT SCENE"):
                    luma = _measure_frame_luma(path)
                    if luma is not None:
                        lumas.append(luma)
                with open(path, "rb") as handle:
                    images.append(base64.b64encode(handle.read()).decode("ascii"))
                labels.append(label)

            if lumas and (sum(lumas) / len(lumas)) < 24.0:
                avg_luma = sum(lumas) / len(lumas)
                clean_subj = (visual_prompt or topic or "the main person").split(",")[0][:120]
                return {
                    "passed": False,
                    "score": 20.0,
                    "summary": f"Scene {scene_number} is severely underexposed / nearly pitch black (mean luma {avg_luma:.1f}/255).",
                    "issues": ["Frame is mostly black with insufficient lighting or visible subject detail."],
                    "repair_prompt": f"Well-lit medium shot of {clean_subj} in clear diffused daylight or warm key light, face and body clearly visible, smooth steady motion",
                }

            contract_text = _format_continuity_contract(continuity_contract)
            prompt = (
                "You are reviewing frames from a 5-second local AI-generated video clip (Wan 2.2 5B). "
                "Judge only visible evidence. The first three images are opening, middle and ending frames "
                "from the CURRENT scene. A fourth image, if present, is the PREVIOUS scene for comparison. "
                "Check STRICTLY: (1) does the actual physical activity and subject match the prompt, Video Topic / Quote, "
                "and Narrative Beat / Intended Outcome "
                "(e.g. if the prompt specifies running/walking/training and the clip instead shows snowboarding, skiing, sitting, or a wrong sport, Fail (score below 60)), "
                "(2) HALLUCINATION & ANATOMY CHECK (FAIL IMMEDIATELY WITH SCORE BELOW 50 IF ANY APPEAR): horror/scary/demonic or skull-like distortions, glowing monster eyes, melted, warped, or duplicated clone faces; fused or melted armor plates; glowing holes, embers, or fire inside chest armor or clothing; extra, fused, or mangled limbs/hands (e.g. 6 fingers, mutated thumbs); multiple weapons emerging from one hand or fused/crossed blades in a single wrist; weapon count changing mid-clip (e.g. 3 swords becoming 2); unreadable tangled body piles; impossible physics or floating/bent/extra weapons or objects (e.g., floating swords, shovels standing upright in mid-air, instruments fused onto lying people); era-breaking anachronisms in historical/medieval scenes (sci-fi glowing chest circuits, computer monitors, holographic screens, cyberpunk LEDs, modern outdoor umbrellas, modern tourists, cars, smartphones); severe underexposure; or baked-in AI gibberish text, and "
                "(3) PERSISTENT CONTINUITY CONTRACT CHECK: verify character identity/appearance, environment/period/location, props/clothing, and screen direction match the Continuity Contract and PREVIOUS SCENE (fail if armor/helmet/hood/character or era changes inexplicably) while still showing clear narrative progression. "
                "PASS (score 60+) ONLY when the activity clearly matches the prompt & topic, anatomy and physics look natural, continuity contract & era match, lighting reveals the subject cleanly, and motion progresses across frames. "
                "Do NOT fail for missing micro-details, exact window/object geometry, or elements physically out of frame. "
                "If failed, provide a simple, concrete 18-28 word repair_prompt describing AT MOST 1-2 clearly separated well-lit people performing ONE natural, physically grounded action preserving the Continuity Contract. "
                "Return ONLY JSON with strict types: score (number 0-100), passed (boolean true/false, NOT a string), summary (string), issues (array of strings), repair_prompt (string).\n"
                f"Frame labels: {json.dumps(labels)}\n"
                f"Video Topic: {topic[:300]}\n"
                f"On-screen Text / Quote: {onscreen_text[:400]}\n"
                f"Visual Continuity Contract:\n{contract_text}\n"
                f"Scene number: {scene_number} (beat={narrative_beat or 'unspecified'})\n"
                f"Intended outcome: {intended_outcome[:300]}\n"
                f"Narration: {narration[:1200]}\n"
                f"Required visual action: {visual_prompt[:1800]}"
            )
            payload_json = {
                "model": self.model,
                "stream": False,
                "format": "json",
                "messages": [{"role": "user", "content": prompt, "images": images}],
            }
            resp_json = await self._post_ollama_vision(payload_json)
            raw = (resp_json.get("message") or {}).get("content", "")
            match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
            if not match:
                raise RuntimeError(f"Local vision model returned invalid review JSON for Scene {scene_number}.")
            try:
                raw_obj = json.loads(match.group(0))
                validated = RenderedSceneReviewResponse.model_validate(raw_obj)
            except (json.JSONDecodeError, ValidationError, ValueError) as exc:
                raise RuntimeError(
                    f"Local vision model failed strict review schema validation for Scene {scene_number}: {exc}"
                ) from exc

            passed = validated.passed and validated.score >= self.threshold
            return {
                "passed": passed,
                "score": validated.score,
                "summary": validated.summary[:400],
                "issues": [item[:240] for item in validated.issues[:6]],
                "repair_prompt": validated.repair_prompt[:1200],
            }

    async def audit_final_video(
        self,
        final_video_path: str,
        topic: str = "",
        story_arc: str = "",
        continuity_contract: Optional[Dict[str, Any]] = None,
        scenes_summary: Optional[List[Dict[str, Any]]] = None,
        total_duration: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Audit the assembled final video end-to-end for narrative coherence and cross-scene continuity."""
        if not self.model:
            raise RuntimeError("Final-video story audit requires a local VISION_QA_MODEL.")
        if not final_video_path or not os.path.isfile(final_video_path):
            raise RuntimeError(f"Final-video story audit cannot find assembled video: {final_video_path}")

        scene_count = max(2, min(8, len(scenes_summary or []) or 4))
        dur = max(4.0, float(total_duration or (scene_count * 5.0)))
        with tempfile.TemporaryDirectory(prefix="congenai-final-audit-") as temp_dir:
            images: List[str] = []
            labels: List[str] = []
            for idx in range(scene_count):
                ts = min(max(0.4, ((idx + 0.5) / scene_count) * dur), max(0.5, dur - 0.4))
                out = os.path.join(temp_dir, f"final_beat_{idx + 1}.jpg")
                extracted = await asyncio.to_thread(extract_video_frame, final_video_path, out, ts)
                if extracted and os.path.isfile(extracted):
                    with open(extracted, "rb") as handle:
                        images.append(base64.b64encode(handle.read()).decode("ascii"))
                    labels.append(f"FINAL VIDEO BEAT {idx + 1} (@{ts:.1f}s)")

            if len(images) < 2:
                raise RuntimeError("Final-video story audit could not extract enough frames from the assembled video.")

            contract_text = _format_continuity_contract(continuity_contract)
            beats_text = json.dumps((scenes_summary or [])[:8], ensure_ascii=False)[:1800]
            prompt = (
                "You are auditing the FINAL ASSEMBLED short-form video across ordered beat frames. "
                "Even if individual clips looked okay, check whether the COMPLETE video communicates one coherent story: "
                "(1) Protagonist archetype, era, and primary outfit/armor category remain consistent across beats; "
                "(2) Environment, period, and screen direction progress logically without jarring resets or unrelated scenes; "
                "(3) The opening hook, middle escalation, and ending payoff visibly deliver the intended Story Arc. "
                "IMPORTANT CALIBRATION FOR AI-GENERATED CLIPS: These beats are rendered as separate 4-5s AI video clips. "
                "Do NOT fail for minor diffusion variations in armor trim, chest-plate details, silhouette thickness, or background wall/panel geometry when the protagonist, setting, and story progression clearly match. "
                "FAIL (score < 60 or continuity_score < 60) ONLY for genuine story/continuity breaks (e.g. different person/gender/species, modern clothes replacing armor, era shift, setting teleporting from pool to street, or broken/unrelated story beats). "
                "PASS (score >= 60 AND continuity_score >= 60) when the assembled sequence tells the requested story cohesively. "
                "Return ONLY JSON with strict types: score (number 0-100), continuity_score (number 0-100), passed (boolean true/false), summary (string), story_gaps (array of strings), "
                "character_visual_continuity (boolean), scene_progression_advances_story (boolean), dialogue_visual_match (boolean), climax_resolves_setup (boolean), narration_visual_alignment (boolean).\n"
                f"Frame labels: {json.dumps(labels)}\n"
                f"Topic: {topic[:300]}\n"
                f"Story Arc: {story_arc[:400]}\n"
                f"Visual Continuity Contract:\n{contract_text}\n"
                f"Planned Scene Beats:\n{beats_text}"
            )
            payload_json = {
                "model": self.model,
                "stream": False,
                "format": "json",
                "messages": [{"role": "user", "content": prompt, "images": images}],
            }
            resp_json = await self._post_ollama_vision(payload_json)
            raw = (resp_json.get("message") or {}).get("content", "")
            match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
            if not match:
                raise RuntimeError("Local vision model returned invalid JSON for final-video story audit.")
            try:
                raw_obj = json.loads(match.group(0))
                validated = FinalVideoAuditResponse.model_validate(raw_obj)
            except (json.JSONDecodeError, ValidationError, ValueError) as exc:
                raise RuntimeError(
                    f"Local vision model failed strict schema validation for final-video story audit: {exc}"
                ) from exc

            criteria = {
                "character_visual_continuity": bool(validated.character_visual_continuity),
                "scene_progression_advances_story": bool(validated.scene_progression_advances_story),
                "dialogue_visual_match": bool(validated.dialogue_visual_match),
                "climax_resolves_setup": bool(validated.climax_resolves_setup),
                "narration_visual_alignment": bool(validated.narration_visual_alignment),
            }
            passed = (
                validated.passed
                and validated.score >= self.threshold
                and validated.continuity_score >= self.threshold
                and all(criteria.values())
            )
            return {
                "passed": passed,
                "score": validated.score,
                "continuity_score": validated.continuity_score,
                "summary": validated.summary[:400],
                "story_gaps": [gap[:240] for gap in validated.story_gaps[:6]],
                "criteria": criteria,
            }
