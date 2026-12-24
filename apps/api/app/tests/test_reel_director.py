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


def test_music_cues_drop_silence_and_sting_ffmpeg(tmp_path):
    import subprocess
    from app.services.audio_design_service import synthesize_music_wav
    from app.services.video_service import VideoService

    vs = VideoService()
    src_vid = str(tmp_path / "src.mp4")
    subprocess.run(
        [
            vs.ffmpeg_cmd, "-y",
            "-f", "lavfi", "-i", "color=c=black:s=320x240:d=4",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
            "-c:v", "libx264", "-c:a", "aac", "-shortest", src_vid,
        ],
        check=True,
        capture_output=True,
    )
    bgm = synthesize_music_wav(4.0, "lofi_chill")
    try:
        out = vs.mix_final_background_music(
            src_vid,
            bgm,
            has_voice=True,
            music_cues=[
                {"start": 0.0, "end": 1.0, "cue": "build"},
                {"start": 1.0, "end": 2.0, "cue": "tension_pulse"},
                {"start": 2.0, "end": 3.0, "cue": "drop_silence"},
                {"start": 3.0, "end": 4.0, "cue": "sting"},
            ],
        )
        assert out != src_vid and os.path.isfile(out)
        os.remove(out)
    finally:
        if os.path.isfile(bgm):
            os.remove(bgm)


def test_sfx_semantic_alias_matching(tmp_path, monkeypatch):
    from app.services import audio_design_service as ads

    sfx_dir = tmp_path / "sfx"
    sfx_dir.mkdir()
    bell = sfx_dir / "notify_bell.wav"
    bell.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
    monkeypatch.setattr(ads, "_assets_sfx_dirs", lambda: [str(sfx_dir)])

    matched = ads.find_matching_local_sfx("phone_notification_chime")
    assert matched == str(bell)


def test_tts_delivery_eq_chains():
    assert TTSService._delivery_af_chain("whisper") is not None
    assert TTSService._delivery_af_chain("sarcastic") is not None
    assert TTSService._delivery_af_chain("tense") is not None
    assert TTSService._delivery_af_chain("neutral") is None


def test_mux_audio_respects_zero_sfx_volume(tmp_path):
    import subprocess
    from app.services.audio_design_service import render_scene_sfx
    from app.services.video_service import VideoService

    vs = VideoService()
    src_vid = str(tmp_path / "src_mute.mp4")
    subprocess.run(
        [
            vs.ffmpeg_cmd, "-y",
            "-f", "lavfi", "-i", "color=c=black:s=320x240:d=2",
            "-c:v", "libx264", src_vid,
        ],
        check=True,
        capture_output=True,
    )
    sfx = render_scene_sfx("camera_shutter", duration=2.0, seed=5)
    assert sfx is not None
    try:
        out = vs.mux_audio(src_vid, duration=2.0, target_size=(320, 240), sfx_path=sfx, sfx_volume=0.0)
        assert os.path.isfile(out)
        # Verify muted sfx_volume=0.0 does not attach an audio stream
        probe = subprocess.run([vs.ffmpeg_cmd, "-i", out], capture_output=True, text=True)
        assert "Audio:" not in (probe.stderr or "")
        os.remove(out)
    finally:
        if os.path.isfile(sfx):
            os.remove(sfx)


def test_reel_direction_plan_normalizes_llm_aliases():
    raw = {
        "concept_hook": "Caught looking",
        "emotional_payoff": "Funny bust",
        "story_arc": "Look -> bust",
        "continuity_anchor": "Living room couple",
        "beats": [
            {
                "beat_number": 1,
                "duration": 12.0,
                "beat_type": "punchline",
                "visual_action": "He looks surprised",
                "visual_prompt": "Young man looking surprised on couch",
                "speech_type": "spoken",
                "speaker": "him",
                "spoken_line": "I was just checking the time!",
                "delivery": "panicked",
                "music_cue": "swell",
            }
        ],
    }
    plan = ReelDirectionPlan.model_validate(raw)
    b = plan.beats[0]
    assert b.duration == 8.0
    assert b.beat_type == "payoff"
    assert b.speech_type == "dialogue"
    assert b.speaker == "he"
    assert b.delivery == "tense"
    assert b.music_cue == "build"
