"""Editorial Memory & Taste Learning Loop.

Captures human corrections (edited hooks, rejected visuals, voice feedback)
and builds a persistent creator taste profile that dynamically enriches future agent prompts:
- Hook preferences (e.g. Contrarian vs Question vs Story)
- Visual style constraints (e.g. Reject generic stock art, prefer dark tech diagrams)
- Voice cadence & energy adjustments
- Negative phrase blacklists
"""

import json
import logging
import os
from enum import Enum
from pathlib import Path
from typing import List, Dict, Optional, Any
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class FeedbackCategory(str, Enum):
    HOOK = "hook"
    VISUAL = "visual"
    VOICE = "voice"
    SCRIPT = "script"
    PACING = "pacing"


class FeedbackEvent(BaseModel):
    category: FeedbackCategory
    original_value: Optional[str] = None
    corrected_value: Optional[str] = None
    rejection_reason: Optional[str] = None
    context_topic: Optional[str] = None


class EditorialTasteProfile(BaseModel):
    preferred_hook_styles: List[str] = Field(default_factory=lambda: ["Direct Visual Hook", "Curiosity gap"])
    banned_visual_tropes: List[str] = Field(
        default_factory=lambda: [
            "Generic stock office photos",
            "Gimmicky prop metaphors unrelated to the subject (hands waving, slamming books, tug-of-war ropes)",
        ]
    )
    voice_guidance: List[str] = Field(default_factory=lambda: ["Natural conversational tone", "Avoid robotic cadence"])
    banned_phrases: List[str] = Field(default_factory=lambda: ["game changer", "revolutionary", "in this video"])
    pacing_preferences: List[str] = Field(default_factory=list)
    total_feedback_count: int = 0


class EditorialMemoryService:
    _instance = None
    _profile = EditorialTasteProfile()
    _events: List[FeedbackEvent] = []

    def __init__(self):
        self._load_from_disk()

    @staticmethod
    def _storage_path() -> Optional[Path]:
        if os.getenv("TESTING", "").lower() in ("true", "1", "yes") or os.getenv("PYTEST_CURRENT_TEST"):
            return None
        try:
            from app.core.config import settings
            base = Path(settings.ASSETS_DIR).parent
            base.mkdir(parents=True, exist_ok=True)
            return base / "editorial_memory.json"
        except Exception:
            return None

    def _load_from_disk(self) -> None:
        path = self._storage_path()
        if not path or not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data.get("profile"), dict):
                self._profile = EditorialTasteProfile(**data["profile"])
            if isinstance(data.get("events"), list):
                self._events = [FeedbackEvent(**e) for e in data["events"][-100:]]
        except Exception as exc:
            logger.warning(f"Failed to load editorial memory from {path}: {exc}")

    def _save_to_disk(self) -> None:
        path = self._storage_path()
        if not path:
            return
        try:
            payload = {
                "profile": self._profile.model_dump(),
                "events": [e.model_dump(mode="json") for e in self._events[-100:]],
            }
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning(f"Failed to save editorial memory to {path}: {exc}")

    @classmethod
    def get_instance(cls) -> "EditorialMemoryService":
        if cls._instance is None:
            cls._instance = EditorialMemoryService()
        return cls._instance

    def record_hook_correction(self, original_hook: str, user_hook: str, topic: Optional[str] = None):
        """Record when a creator overrides an AI-generated hook."""
        event = FeedbackEvent(
            category=FeedbackCategory.HOOK,
            original_value=original_hook,
            corrected_value=user_hook,
            context_topic=topic,
        )
        self._events.append(event)
        self._profile.total_feedback_count += 1
        
        # Learn from contrast
        if any(w in (user_hook or "").lower() for w in ["why", "stop", "fail", "useless", "broke", "never"]):
            if "Contrarian / High-conflict" not in self._profile.preferred_hook_styles:
                self._profile.preferred_hook_styles.append("Contrarian / High-conflict")
        self._save_to_disk()

    def record_visual_rejection(self, reason: str, topic: Optional[str] = None):
        """Record when a visual is rejected and update negative prompt constraints."""
        event = FeedbackEvent(
            category=FeedbackCategory.VISUAL,
            rejection_reason=reason,
            context_topic=topic,
        )
        self._events.append(event)
        self._profile.total_feedback_count += 1
        if reason and reason not in self._profile.banned_visual_tropes:
            self._profile.banned_visual_tropes.append(reason)
        self._save_to_disk()

    def record_voice_feedback(self, feedback: str):
        """Record adjustments to voice tone or pacing."""
        event = FeedbackEvent(
            category=FeedbackCategory.VOICE,
            rejection_reason=feedback,
        )
        self._events.append(event)
        self._profile.total_feedback_count += 1
        if feedback and feedback not in self._profile.voice_guidance:
            self._profile.voice_guidance.append(feedback)
        self._save_to_disk()

    def record_script_or_pacing_rule(
        self,
        rule: str,
        category: FeedbackCategory = FeedbackCategory.PACING,
        topic: Optional[str] = None,
    ):
        """Record a creator style, pacing, or script rule from interactive review."""
        cleaned = (rule or "").strip()
        if not cleaned:
            return
        self._events.append(
            FeedbackEvent(category=category, rejection_reason=cleaned, context_topic=topic)
        )
        self._profile.total_feedback_count += 1
        if category == FeedbackCategory.VISUAL:
            if cleaned not in self._profile.banned_visual_tropes:
                self._profile.banned_visual_tropes.append(cleaned)
        elif category == FeedbackCategory.VOICE:
            if cleaned not in self._profile.voice_guidance:
                self._profile.voice_guidance.append(cleaned)
        elif category == FeedbackCategory.HOOK:
            if cleaned not in self._profile.preferred_hook_styles:
                self._profile.preferred_hook_styles.append(cleaned)
        else:
            if cleaned not in self._profile.pacing_preferences:
                self._profile.pacing_preferences.append(cleaned)
        self._save_to_disk()

    def get_editorial_guidelines(self) -> str:
        """Construct prompt injection text containing the creator's learned taste profile."""
        lines = ["--- LEARNED CREATOR EDITORIAL TASTE GUIDELINES ---"]
        if self._profile.preferred_hook_styles:
            lines.append(f"Preferred Hook Styles: {', '.join(self._profile.preferred_hook_styles)}")
        if self._profile.banned_visual_tropes:
            lines.append(f"Banned Visual Tropes (Avoid): {', '.join(self._profile.banned_visual_tropes)}")
        if self._profile.voice_guidance:
            lines.append(f"Voice & Delivery Preferences: {', '.join(self._profile.voice_guidance)}")
        if self._profile.pacing_preferences:
            lines.append(f"Pacing & Framing Rules: {', '.join(self._profile.pacing_preferences)}")
        if self._profile.banned_phrases:
            lines.append(f"Strictly Banned Phrasing: {', '.join(self._profile.banned_phrases)}")
        lines.append("--------------------------------------------------")
        return "\n".join(lines)

    def get_profile(self) -> EditorialTasteProfile:
        return self._profile
