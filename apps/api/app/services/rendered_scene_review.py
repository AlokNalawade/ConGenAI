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
            for label, path in image_paths:
                with open(path, "rb") as handle:
                    import base64
                    images.append(base64.b64encode(handle.read()).decode("ascii"))
                labels.append(label)

            prompt = (
                "You are reviewing frames from a 5-second local AI-generated video clip (Wan 2.2 5B). "
                "Judge only visible evidence. The first three images are opening, middle and ending frames "
                "from the CURRENT scene. A fourth image, if present, is the PREVIOUS scene for comparison. "
                "Check: (1) does the clip clearly show the intended subject/setting and support the Video Topic / On-screen Quote, "
                "(2) is it visibly distinct with real motion compared to the previous scene (not a static frozen object), and "
                "(3) is it free of severe distortion, morphed anatomy, blank/frozen frames, baked-in garbled AI text, or off-context props? "
                "Be practical for a 5B video model: PASS (score 60+) whenever the main subject/setting clearly fits the scene prompt AND topic/quote with real motion. "
                "Do NOT fail for missing micro-details, exact window/object geometry (e.g. round vs hexagonal glass), subtle swirl patterns, "
                "or elements physically out of frame for that camera angle. "
                "Fail (score below 60) for major subject mismatch, out-of-context/generic still objects disconnected from the quote/topic, frozen/blank/garbled frames, or near-duplicate repetition of the previous scene. "
                "If failed, provide a standalone, simple 20-35 word concrete repair_prompt with ONE subject, ONE setting, and ONE clear camera action that fits the Topic/Quote. "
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
