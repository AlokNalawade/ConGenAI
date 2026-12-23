"""Tests for ReelDirectorAgent, expressive TTS delivery, and contextual sound design."""

import os
from unittest.mock import AsyncMock, patch

import pytest

from app.agents.reel_director import ReelBeatDirection, ReelDirectionPlan, ReelDirectorAgent
from app.services.audio_design_service import render_scene_sfx
from app.services.tts_service import TTSService


@pytest.mark.asyncio
async def test_reel_director_silent_and_spoken_beats():
    sample_plan = ReelDirectionPlan(
        concept_hook="She catches him staring and turns the camera on him",
        emotional_payoff="Busted silence + her deadpan smirk",
        story_arc="Catch -> fake innocence -> camera reveal -> punchline",
        continuity_anchor="Indian couple in modern apartment living room, natural daylight",
        music_mood="playful_groove",
        beats=[
            ReelBeatDirection(
                beat_number=1,
                duration=3.5,
                beat_type="hook",
                visual_action="Woman catches partner glancing sideways at his phone",
                camera_direction="Medium close-up, 50mm lens, static locked-off",
                visual_prompt="Woman glances over shoulder narrowing eyes at partner on couch",
                speech_type="none",
                speaker="none",
                spoken_line="",
                sound_cue="phone_notification_chime",
                music_cue="build",
            ),
            ReelBeatDirection(
                beat_number=2,
                duration=4.0,
                beat_type="reveal",
                visual_action="She turns her phone screen toward him showing she recorded it",
                camera_direction="Close-up, 85mm lens, slow dolly-in",
                visual_prompt="Woman smirks holding up phone recording screen toward surprised man",
                speech_type="dialogue",
                speaker="she",
                spoken_line="Say cheese, detective.",
                delivery="sarcastic",
                pause_before_ms=250,
                pause_after_ms=300,
                sound_cue="camera_shutter",
                music_cue="drop_silence",
            ),
        ],
    )

    with patch.object(ReelDirectorAgent, "run", new=AsyncMock(return_value=sample_plan.model_dump())):
        agent = ReelDirectorAgent(model="qwen2.5:14b")
        plan = await agent.direct_reel(topic="Caught looking", target_duration=15)

    script, scene_plan, directions = ReelDirectorAgent.to_script_and_scene_plan(plan)
    assert len(scene_plan.scenes) == 2
    assert scene_plan.scenes[0].narration == ""
    assert scene_plan.scenes[1].narration == "Say cheese, detective."
    assert directions[1]["speech_type"] == "none"
    assert directions[2]["speaker"] == "she"
    assert directions[2]["delivery"] == "sarcastic"
    assert directions[2]["pause_before_ms"] == 250
    assert "Say cheese" in script.hook


def test_tts_delivery_speed_mapping():
    v_she, sp_sarcastic = TTSService._select_kokoro_voice_and_speed("Say cheese.", "female", emotion="sarcastic")
    v_he, sp_deadpan = TTSService._select_kokoro_voice_and_speed("Nothing happened.", "male", emotion="deadpan")
    assert v_she.startswith("af_")
    assert v_he.startswith("am_")
    assert sp_sarcastic < sp_deadpan


def test_contextual_sfx_respects_silence_and_foley():
    assert render_scene_sfx("awkward_silence", duration=3.0) is None
    assert render_scene_sfx("none", duration=3.0) is None
    chime_path = render_scene_sfx("phone_notification_chime", duration=2.0, seed=7)
    assert chime_path and os.path.isfile(chime_path)
    os.remove(chime_path)
