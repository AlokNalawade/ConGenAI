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


class RenderedSceneReviewService:
    """Compare sampled frames with the scene brief and adjacent-scene continuity."""

    def __init__(self, model: Optional[str] = None):
        self.model = (model or settings.VISION_QA_MODEL or settings.DEFAULT_MODEL).strip()
        self.timeout = float(settings.VISION_QA_TIMEOUT_SECONDS)
        self.threshold = 70.0

    async def review_clip(
        self,
        video_path: str,
        scene_number: int,
        narration: str,
        visual_prompt: str,
        previous_video_path: Optional[str] = None,
        previous_scene_number: Optional[int] = None,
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
            for label, path in image_paths:
                with open(path, "rb") as handle:
                    import base64
                    images.append(base64.b64encode(handle.read()).decode("ascii"))
                labels.append(label)

            prompt = (
                "You are a strict continuity editor reviewing frames from a rendered short video. "
                "Judge only visible evidence. The first three images are opening, middle and ending frames "
                "from the CURRENT scene. A fourth image, if present, is the PREVIOUS scene for comparison. "
                "Check: (1) does the current clip visibly depict the requested subject and physical action, "
                "(2) does the action visibly progress rather than remain a static establishing shot, "
                "(3) is it logically distinct from the previous scene's composition/action, and "
                "(4) are there obvious artifacts or incoherent content? Do not fail solely because camera "
                "motion is subtle. Score 0-100. Pass only at 70 or above and when there is no major subject/action "
                "mismatch or obvious repetition. If failed, provide a concise concrete repair_prompt describing "
                "what Wan should visibly show instead; preserve subject identity and story facts. "
                "Return ONLY JSON with keys score, passed, summary, issues (array), repair_prompt.\n"
                f"Frame labels: {json.dumps(labels)}\n"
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
