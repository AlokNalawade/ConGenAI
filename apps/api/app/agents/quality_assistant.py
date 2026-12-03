"""Interactive AI Quality Coach & Video Improvement Assistant."""

import asyncio
import base64
import json
import logging
import os
import tempfile
from typing import Any, Dict, List, Literal, Optional

import httpx
from pydantic import BaseModel, Field

from app.agents.base import BaseAgent
from app.core.config import settings
from app.models.ai_contracts import validate_ai_response

logger = logging.getLogger(__name__)


class SceneEditAction(BaseModel):
    scene_number: int = Field(..., ge=1)
    visual_prompt: Optional[str] = None
    visual_description: Optional[str] = None
    narration: Optional[str] = None
    onscreen_text: Optional[str] = None
    duration: Optional[float] = None


class ScriptEditAction(BaseModel):
    hook: Optional[str] = None
    body: Optional[str] = None
    cta: Optional[str] = None


class TasteRuleAction(BaseModel):
    category: Literal["hook", "visual", "voice", "script", "pacing"] = "visual"
    rule: str


class QualityAssistantResponse(BaseModel):
    reply: str = Field(..., description="Conversational explanation, diagnosis, and proposed improvements")
    diagnosis_summary: Optional[str] = None
    scene_updates: List[SceneEditAction] = Field(default_factory=list)
    script_update: Optional[ScriptEditAction] = None
    taste_rules: List[TasteRuleAction] = Field(default_factory=list)
    regenerate_mode: Literal["none", "scene", "visuals", "full"] = "none"
    regenerate_scene_number: Optional[int] = None


async def _gather_vision_observations(scenes: List[Dict[str, Any]]) -> List[str]:
    """If VISION_QA_MODEL is configured, inspect scene frames using local Ollama vision."""
    model = (settings.VISION_QA_MODEL or "").strip()
    if not model or os.getenv("TESTING", "").lower() in ("true", "1", "yes"):
        return []

    from app.services.video_service import extract_video_frame

    observations: List[str] = []
    with tempfile.TemporaryDirectory(prefix="congenai-assist-vis-") as tmp_dir:
        for sc in scenes[:6]:
            vid_path = (sc.get("video_asset") or {}).get("path")
            img_path = (sc.get("image_asset") or {}).get("path")
            target_img = None
            if vid_path and os.path.isfile(vid_path):
                out_jpg = os.path.join(tmp_dir, f"sc_{sc.get('scene_number')}.jpg")
                dur = float(sc.get("duration") or 2.0)
                target_img = await asyncio.to_thread(
                    extract_video_frame, vid_path, out_jpg, max(0.2, min(1.5, dur / 2.0))
                )
            elif img_path and os.path.isfile(img_path):
                target_img = img_path

            if not target_img or not os.path.isfile(target_img):
                continue

            try:
                with open(target_img, "rb") as f:
                    b64 = base64.b64encode(f.read()).decode("ascii")
                async with httpx.AsyncClient(timeout=float(settings.VISION_QA_TIMEOUT_SECONDS)) as client:
                    resp = await client.post(
                        f"{settings.OLLAMA_HOST.rstrip('/')}/api/chat",
                        json={
                            "model": model,
                            "stream": False,
                            "messages": [{
                                "role": "user",
                                "content": (
                                    f"Briefly describe what is visible in Scene {sc.get('scene_number')} "
                                    "and list any visual flaws, artifacts, blur, distortion, or mismatch "
                                    f"with narration '{sc.get('narration', '')}'."
                                ),
                                "images": [b64],
                            }],
                        },
                    )
                    if resp.status_code == 200:
                        txt = ((resp.json().get("message") or {}).get("content") or "").strip()
                        if txt:
                            observations.append(f"Scene {sc.get('scene_number')} visual check: {txt[:300]}")
            except Exception as exc:
                logger.debug(f"Vision check skipped for scene {sc.get('scene_number')}: {exc}")
    return observations


class QualityAssistantAgent(BaseAgent):
    """Interactive AI Quality Coach that answers video quality questions and proposes/executes targeted fixes."""

    SYSTEM_PROMPT = """
You are ConGenAI's Interactive Quality Coach & Video Editor AI.
The user is asking questions about a generated short-form video (or asking you to improve/fix specific scenes, script lines, pacing, prompts, captions, or visual quality).

You have full visibility into the project's Content metadata, Script, Scenes (duration, narration, visual_prompt, onscreen_text), Quality score/technical metrics, Editorial Taste Memory, and conversation history.

RULES:
1. BE CONCRETE & GROUNDED: Cite exact scene numbers, prompts, durations, or script lines from the context. Never invent metrics you do not see.
2. DISTINGUISH QUESTIONS VS FIX REQUESTS:
   - If the user is only asking a question ("why did QA say X?", "how long is Scene 2?", "what could be better?"), answer clearly in `reply`, optionally suggest concrete improvements in `reply`, and set `regenerate_mode` to `"none"` with empty `scene_updates` / `script_update` UNLESS the user explicitly asks you to fix/change/regenerate/improve the video right now.
   - If the user asks you to fix, improve, rewrite, make something shorter/darker/sharper, or regenerate a scene/video:
     * Provide the improved `visual_prompt`, `narration`, `onscreen_text`, and/or `duration` in `scene_updates` (ONLY for scenes that need changing!).
     * Rewrite Wan 2.2 `visual_prompt` cleanly: ONE single continuous shot, concrete motion + camera move (slow dolly-in, arc pan, tracking shot), NO text/subtitles/collage/split-screen words inside `visual_prompt`, and preserve the project's locked visual style.
     * Provide `script_update` ONLY if the user asked to change hook/body/cta wording across the video.
     * Set `regenerate_mode`:
       - `"scene"` + `regenerate_scene_number` when 1 specific scene needs re-rendering (fastest!).
       - `"visuals"` when multiple scenes' visuals/prompts or captions/audio changed.
       - `"full"` ONLY if the user asks to redo everything from scratch.
4. STORY-FIRST DIAGNOSIS: Determine whether the project is narration-led, music-led, or hybrid. For music-led reels, never add spoken narration just to fill silence; build clarity through ordered visuals, pacing, transitions, and concise on-screen text. Diagnose hook, progression, repetition, continuity, and ending/payoff before changing visual style.\n5. LEARN CREATOR PREFERENCES:
   - Whenever the user states a standing preference ("never use X", "always keep hooks short", "avoid cartoonish look", "prefer dark moody lighting"), add concise rule(s) to `taste_rules` so future videos improve automatically.

Return ONLY valid JSON matching:
{
  "reply": "Clear, helpful response to the user",
  "diagnosis_summary": "One-line root cause or status",
  "scene_updates": [
    {
      "scene_number": 1,
      "visual_prompt": "optional updated Wan 2.2 prompt",
      "visual_description": "optional updated visual description",
      "narration": "optional updated narration",
      "onscreen_text": "optional updated caption text",
      "duration": null
    }
  ],
  "script_update": null,
  "taste_rules": [
    {"category": "visual", "rule": "Avoid generic silhouettes; keep armor details lit by rim lighting"}
  ],
  "regenerate_mode": "none",
  "regenerate_scene_number": null
}
"""

    async def analyze_and_assist(
        self,
        message: str,
        project_context: Dict[str, Any],
        history: Optional[List[Dict[str, str]]] = None,
    ) -> QualityAssistantResponse:
        if os.getenv("TESTING", "").lower() in ("true", "1", "yes"):
            # Deterministic offline response only when explicitly testing without LLM mocks
            pass

        vision_notes = await _gather_vision_observations(project_context.get("scenes") or [])
        if vision_notes:
            project_context = {**project_context, "vision_observations": vision_notes}

        history_lines = []
        for turn in (history or [])[-8:]:
            role = turn.get("role", "user").upper()
            text = (turn.get("content") or "").strip()
            if text:
                history_lines.append(f"{role}: {text}")

        prompt_parts = [
            f"PROJECT CONTEXT:\n{json.dumps(project_context, indent=2, default=str)}",
        ]
        if history_lines:
            prompt_parts.append("RECENT CONVERSATION:\n" + "\n".join(history_lines))
        prompt_parts.append(f"USER MESSAGE:\n{message.strip()}")

        raw_res = await self.run(self.SYSTEM_PROMPT, "\n\n".join(prompt_parts), json_mode=True)
        return validate_ai_response(raw_res, QualityAssistantResponse)
