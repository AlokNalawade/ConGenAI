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

from pydantic import BaseModel, Field

from app.agents.base import BaseAgent
from app.models.ai_contracts import Scene, ScenePlan, ScriptResult, validate_ai_response

logger = logging.getLogger(__name__)


class ReelBeatDirection(BaseModel):
    beat_number: int = Field(..., ge=1)
    duration: float = Field(default=4.0, ge=2.5, le=8.0)
    beat_type: Literal["hook", "escalation", "reaction", "reveal", "payoff"] = "escalation"
    visual_action: str = Field(..., min_length=5)
    camera_direction: str = Field(default="Medium shot, 35mm lens, subtle handheld")
    visual_prompt: str = Field(..., min_length=10)
    speech_type: Literal["none", "dialogue", "narration"] = "none"
    speaker: Literal["none", "she", "he", "narrator"] = "none"
    spoken_line: str = ""
    delivery: Literal["neutral", "deadpan", "whisper", "sarcastic", "excited", "tense", "warm"] = "neutral"
    pause_before_ms: int = Field(default=0, ge=0, le=1500)
    pause_after_ms: int = Field(default=0, ge=0, le=1500)
    onscreen_text: str = ""
    sound_cue: str = ""
    sfx_offset_s: float = Field(default=0.0, ge=0.0, le=6.0)
    sfx_volume: float = Field(default=0.32, ge=0.0, le=1.0)
    music_cue: Literal["none", "build", "drop_silence", "sting", "warm_groove", "tension_pulse"] = "warm_groove"


class ReelDirectionPlan(BaseModel):
    concept_hook: str = Field(..., min_length=3)
    emotional_payoff: str = Field(..., min_length=3)
    story_arc: str = Field(..., min_length=5)
    continuity_anchor: str = Field(..., min_length=5)
    music_mood: str = Field(default="warm_groove")
    beats: List[ReelBeatDirection] = Field(..., min_length=2)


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
