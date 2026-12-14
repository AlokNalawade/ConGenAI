"""Local rendered-scene inspection and one-retry repair decisions using Ollama vision."""

import asyncio
import json
import logging
import os
import re
import tempfile
from typing import Any, Dict, Optional

import httpx

from app.core.config import settings
from app.services.video_service import extract_video_frame

logger = logging.getLogger(__name__)


def _measure_frame_luma(image_path: str) -> Optional[float]:
    """Return average grayscale luminance (0-255) for an extracted frame, or None if unreadable."""
    try:
        from PIL import Image, ImageStat
        with Image.open(image_path) as img:
            return float(ImageStat.Stat(img.convert("L")).mean[0])
    except Exception:
        return None


class RenderedSceneReviewService:
    """Compare sampled frames with the scene brief and adjacent-scene continuity."""

    def __init__(self, model: Optional[str] = None):
        self.model = (model or settings.VISION_QA_MODEL or settings.DEFAULT_MODEL).strip()
        self.timeout = float(settings.VISION_QA_TIMEOUT_SECONDS)
        self.threshold = 60.0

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
                    import base64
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

            prompt = (
                "You are reviewing frames from a 5-second local AI-generated video clip (Wan 2.2 5B). "
                "Judge only visible evidence. The first three images are opening, middle and ending frames "
                "from the CURRENT scene. A fourth image, if present, is the PREVIOUS scene for comparison. "
                "Check STRICTLY: (1) does the actual physical activity and subject match the prompt and Video Topic / Quote "
                "(e.g. if the prompt specifies running/walking/training and the clip instead shows snowboarding, skiing, sitting, or a wrong sport, Fail (score below 60)), "
                "(2) HALLUCINATION & ANATOMY CHECK (FAIL IMMEDIATELY WITH SCORE BELOW 50 IF ANY APPEAR): melted, warped, or duplicated clone faces; extra, fused, or mangled limbs/hands; unreadable tangled body piles; impossible physics or floating/hovering objects (e.g., shovels standing upright in mid-air, instruments fused onto lying people); era-breaking anachronisms in historical scenes (modern outdoor umbrellas, modern tourists, cars, smartphones); severe underexposure; or baked-in AI gibberish text, and "
                "(3) if PREVIOUS SCENE is shown, does it preserve consistent clothing/headwear (fail if armor/helmet/hood appears or vanishes inexplicably) while still having distinct progression? "
                "PASS (score 60+) ONLY when the activity clearly matches the prompt & topic, anatomy and physics look natural, era matches, lighting reveals the subject cleanly, and motion progresses across frames. "
                "Do NOT fail for missing micro-details, exact window/object geometry, or elements physically out of frame. "
                "If failed, provide a simple, concrete 18-28 word repair_prompt describing AT MOST 1-2 clearly separated well-lit people performing ONE natural, physically grounded action (no body piles, no skeletons, no floating props, no crowds, no modern objects in historical scenes). "
                "Return ONLY JSON with keys score, passed, summary, issues (array), repair_prompt.\n"
                f"Frame labels: {json.dumps(labels)}\n"
                f"Video Topic: {topic[:300]}\n"
                f"On-screen Text / Quote: {onscreen_text[:400]}\n"
                f"Scene number: {scene_number}\nNarration: {narration[:1200]}\n"
                f"Required visual action: {visual_prompt[:1800]}"
            )
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(
                    f"{settings.OLLAMA_HOST.rstrip('/')}/api/chat",
                    json={
                        "model": self.model,
                        "stream": False,
                        "format": "json",
                        "messages": [{"role": "user", "content": prompt, "images": images}],
                    },
                )
                response.raise_for_status()
            raw = (response.json().get("message") or {}).get("content", "")
            match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
            if not match:
                raise RuntimeError(f"Local vision model returned invalid review JSON for Scene {scene_number}.")
            result = json.loads(match.group(0))
            score = max(0.0, min(100.0, float(result.get("score", 0))))
            passed = bool(result.get("passed", False)) and score >= self.threshold
            issues = result.get("issues") or []
            return {
                "passed": passed,
                "score": score,
                "summary": str(result.get("summary") or ("passed" if passed else "visual review failed"))[:400],
                "issues": [str(item)[:240] for item in issues[:6]],
                "repair_prompt": str(result.get("repair_prompt") or "")[:1200],
            }
