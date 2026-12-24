"""Reel Director Agent: unified short-form creative direction for 20-45s reels.

Replaces mechanical word-per-scene narration allocation with a single
editorial pass covering:
1. Scroll-stopping concept & single emotional payoff
2. Visual progression across concrete beats (hook -> escalation -> reaction/reveal -> payoff)
3. Performance & audio direction (dialogue only when it improves the reel;
   explicit silence/reaction beats when visuals carry the moment)
4. Scene-specific sound cues & music dynamics
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agents.base import BaseAgent
from app.models.ai_contracts import Scene, ScenePlan, ScriptResult, validate_ai_response

logger = logging.getLogger(__name__)


class ReelBeatDirection(BaseModel):
    model_config = ConfigDict(extra="ignore")
    beat_number: int = Field(default=1, ge=1)
    duration: float = 4.0
    beat_type: str = "escalation"
    visual_action: str = "Subject reacts on camera"
    camera_direction: str = "Medium shot, 35mm lens, subtle handheld"
    visual_prompt: str = "Photorealistic cinematic scene"
    speech_type: str = "none"
    speaker: str = "none"
    spoken_line: str = ""
    delivery: str = "neutral"
    pause_before_ms: int = 0
    pause_after_ms: int = 0
    onscreen_text: str = ""
    sound_cue: str = ""
    sfx_offset_s: float = 0.0
    sfx_volume: float = 0.32
    music_cue: str = "warm_groove"

    @field_validator("duration", mode="before")
    @classmethod
    def _clamp_dur(cls, v: Any) -> float:
        try:
            return max(2.5, min(8.0, float(v or 4.0)))
        except Exception:
            return 4.0

    @field_validator("beat_type", mode="before")
    @classmethod
    def _norm_beat_type(cls, v: Any) -> str:
        s = str(v or "escalation").strip().lower()
        if s in {"hook", "opening", "intro"}:
            return "hook"
        if s in {"reaction", "glance", "pause"}:
            return "reaction"
        if s in {"reveal", "twist", "discovery"}:
            return "reveal"
        if s in {"payoff", "punchline", "ending", "outro", "climax"}:
            return "payoff"
        return "escalation"

    @field_validator("speech_type", mode="before")
    @classmethod
    def _norm_speech_type(cls, v: Any) -> str:
        s = str(v or "none").strip().lower()
        if s in {"none", "silent", "quiet", "no_speech", ""}:
            return "none"
        if s in {"narration", "narrator", "voiceover", "vo"}:
            return "narration"
        return "dialogue"

    @field_validator("speaker", mode="before")
    @classmethod
    def _norm_speaker(cls, v: Any) -> str:
        s = str(v or "none").strip().lower()
        if s in {"none", "", "silent"}:
            return "none"
        if s in {"she", "her", "hers", "woman", "girl", "female", "wife", "girlfriend"}:
            return "she"
        if s in {"he", "him", "his", "man", "boy", "guy", "male", "husband", "boyfriend"}:
            return "he"
        if "female" in s or "woman" in s or "girl" in s:
            return "she"
        if "male" in s or "man" in s or "boy" in s:
            return "he"
        return "narrator"

    @field_validator("delivery", mode="before")
    @classmethod
    def _norm_delivery(cls, v: Any) -> str:
        s = str(v or "neutral").strip().lower()
        if s in {"neutral", "deadpan", "whisper", "sarcastic", "excited", "tense", "warm"}:
            return s
        if "whisper" in s or "soft" in s:
            return "whisper"
        if "sarcas" in s or "teas" in s or "playful" in s:
            return "sarcastic"
        if "deadpan" in s or "dry" in s or "flat" in s:
            return "deadpan"
        if "excit" in s or "happy" in s or "laugh" in s:
            return "excited"
        if "tens" in s or "nervous" in s or "panic" in s:
            return "tense"
        if "warm" in s or "flirt" in s or "gentle" in s:
            return "warm"
        return "neutral"

    @field_validator("music_cue", mode="before")
    @classmethod
    def _norm_music_cue(cls, v: Any) -> str:
        s = str(v or "warm_groove").strip().lower()
        if s in {"none", "build", "drop_silence", "sting", "warm_groove", "tension_pulse"}:
            return s
        if any(k in s for k in ("drop", "silence", "mute", "stop")):
            return "drop_silence"
        if any(k in s for k in ("sting", "hit", "impact", "punch")):
            return "sting"
        if any(k in s for k in ("build", "swell", "rise", "crescendo")):
            return "build"
        if any(k in s for k in ("tension", "pulse", "suspense")):
            return "tension_pulse"
        return "warm_groove"

    @field_validator("pause_before_ms", "pause_after_ms", mode="before")
    @classmethod
    def _clamp_pause(cls, v: Any) -> int:
        try:
            return max(0, min(1500, int(v or 0)))
        except Exception:
            return 0


class ReelDirectionPlan(BaseModel):
    model_config = ConfigDict(extra="ignore")
    concept_hook: str = "Visual hook"
    emotional_payoff: str = "Satisfying payoff"
    story_arc: str = "Hook -> escalation -> payoff"
    continuity_anchor: str = "Consistent characters and setting"
    music_mood: str = "warm_groove"
    beats: List[ReelBeatDirection] = Field(..., min_length=1)


class ReelDirectorAgent(BaseAgent):
    """Designs short-form social reels as directed visual + audio experiences."""

    SYSTEM_PROMPT = """You are an elite Short-Form Reel Director (Instagram Reels / YouTube Shorts / TikTok).
A 15-45 second reel is NOT a miniature movie screenplay. It needs:
- ONE strong idea
- An immediate visual or emotional hook in 0-3 seconds
- Clear cause-and-effect visual progression
- A sharp, satisfying payoff (punchline, twist, reveal, or emotional hit)

CRITICAL RULES:
1. **STOP FORCING NARRATION:**
   - NEVER use a narrator to describe what the viewer can already see on screen.
   - Use `speech_type: "none"` (with `speaker: "none"`, `spoken_line: ""`) on visual reaction, glance, reveal, or silent comedic beats.
   - Use `speech_type: "dialogue"` ONLY when a spoken line adds wit, tension, or payoff. Keep spoken lines natural, punchy, and conversational (not robotic exposition).
2. **ONE ACTION PER BEAT:**
   - Each beat (`3-5s`) must depict ONE clear physical action or facial reaction (`visual_action`) and ONE camera move (`camera_direction`).
   - Lock character appearance, wardrobe, and setting in `continuity_anchor` and carry them into every `visual_prompt`.
3. **PERFORMANCE & SOUND DESIGN BELONG TO THE SCENE:**
   - Set `delivery` (`deadpan`, `whisper`, `sarcastic`, `excited`, `tense`, `warm`, `neutral`) and `pause_before_ms` / `pause_after_ms` for comedic or dramatic timing.
   - Set `sound_cue` to a concrete, scene-grounded sound (`phone_notification_chime`, `camera_shutter`, `cup_clink`, `footsteps_tile`, `door_latch`, `record_scratch_sting`, `awkward_silence`, `cloth_rustle`, etc.).
   - Use `music_cue: "drop_silence"` on punchlines/awkward pauses and `"sting"` on reveals/payoffs so music follows the beat.

Return ONLY valid JSON matching:
{
  "concept_hook": "One-line scroll-stopping premise",
  "emotional_payoff": "What the viewer feels at the end",
  "story_arc": "0-3s hook -> escalation -> reveal -> payoff",
  "continuity_anchor": "Exact characters, outfits, and setting locked across all beats",
  "music_mood": "playful_groove | tension_pulse | warm_ambient | comedic_quirky",
  "beats": [
    {
      "beat_number": 1,
      "duration": 4.0,
      "beat_type": "hook",
      "visual_action": "...",
      "camera_direction": "Medium close-up, 50mm lens, static locked-off",
      "visual_prompt": "...",
      "speech_type": "none",
      "speaker": "none",
      "spoken_line": "",
      "delivery": "neutral",
      "pause_before_ms": 0,
      "pause_after_ms": 0,
      "onscreen_text": "",
      "sound_cue": "phone_notification_chime",
      "music_cue": "build"
    }
  ]
}
"""

    async def direct_reel(
        self,
        *,
        topic: str,
        description: str = "",
        platform: str = "Reels",
        content_type: str = "Comedy",
        target_duration: Optional[int] = 20,
        channel_context: Optional[Dict[str, Any]] = None,
        visual_style: str = "cinematic_realism",
        editorial_guidelines: str = "",
    ) -> ReelDirectionPlan:
        dur = int(target_duration or 20)
        beat_count = max(3, min(7, round(dur / 4.0)))
        payload = {
            "topic": topic,
            "description": description,
            "platform": platform,
            "content_type": content_type,
            "target_duration_seconds": dur,
            "recommended_beat_count": beat_count,
            "visual_style": visual_style,
            "channel_context": channel_context or {},
            "editorial_guidelines": editorial_guidelines,
        }
        user_prompt = (
            f"Direct a {dur}-second {platform} reel ({content_type}) from this brief:\n"
            f"{json.dumps(payload, indent=2, default=str)}\n\n"
            "Remember: do NOT force narration on every beat. Use `speech_type: \"none\"` whenever "
            "a facial expression, action, sound effect, or silence tells the beat better."
        )
        raw = await self.run(self.SYSTEM_PROMPT, user_prompt, json_mode=True, temperature=0.35)
        plan = validate_ai_response(raw, ReelDirectionPlan)

        # Normalize beat numbering and ensure silent beats truly have empty spoken_line
        for idx, b in enumerate(sorted(plan.beats, key=lambda x: x.beat_number), start=1):
            b.beat_number = idx
            if b.speech_type == "none" or not (b.spoken_line or "").strip():
                b.speech_type = "none"
                b.speaker = "none"
                b.spoken_line = ""
        plan.beats = sorted(plan.beats, key=lambda x: x.beat_number)
        return plan

    @staticmethod
    def to_script_and_scene_plan(
        plan: ReelDirectionPlan,
        visual_style: str = "cinematic_realism",
    ) -> Tuple[ScriptResult, ScenePlan, Dict[int, Dict[str, Any]]]:
        """Convert a ReelDirectionPlan into ScriptResult, ScenePlan, and per-scene audio/performance metadata."""
        spoken_lines = [b.spoken_line.strip() for b in plan.beats if b.speech_type != "none" and b.spoken_line.strip()]
        hook_line = spoken_lines[0] if spoken_lines else plan.concept_hook
        body_lines = " ".join(spoken_lines[1:-1]) if len(spoken_lines) > 2 else (spoken_lines[1] if len(spoken_lines) == 2 else plan.story_arc)
        cta_line = spoken_lines[-1] if len(spoken_lines) > 1 else ""

        total_dur = max(5, int(round(sum(b.duration for b in plan.beats))))
        word_count = len((" ".join(spoken_lines)).split())
        script = ScriptResult(
            hook=hook_line,
            body=body_lines or plan.story_arc,
            cta=cta_line,
            estimated_duration=total_dur,
            word_count=word_count,
        )

        scenes: List[Scene] = []
        directions: Dict[int, Dict[str, Any]] = {}
        for b in plan.beats:
            full_prompt = f"{b.camera_direction}. {b.visual_prompt}".strip()
            scenes.append(
                Scene(
                    scene_number=b.beat_number,
                    duration=b.duration,
                    narration=b.spoken_line.strip() if b.speech_type != "none" else "",
                    visual_description=b.visual_action.strip(),
                    visual_prompt=full_prompt,
                    onscreen_text=b.onscreen_text.strip(),
                    transition="cut",
                    sound_effect=b.sound_cue.strip(),
                    narrative_beat=b.beat_type,
                )
            )
            directions[b.beat_number] = {
                "beat_type": b.beat_type,
                "speech_type": b.speech_type,
                "speaker": b.speaker,
                "delivery": b.delivery,
                "pause_before_ms": b.pause_before_ms,
                "pause_after_ms": b.pause_after_ms,
                "sound_cue": b.sound_cue,
                "sfx_offset_s": b.sfx_offset_s,
                "sfx_volume": b.sfx_volume,
                "music_cue": b.music_cue,
                "camera_direction": b.camera_direction,
            }

        scene_plan = ScenePlan(
            visual_style=visual_style,
            story_arc=plan.story_arc,
            continuity_anchor=plan.continuity_anchor,
            scenes=scenes,
        )
        return script, scene_plan, directions
