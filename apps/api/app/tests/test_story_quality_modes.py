"""Regression tests for local story QA and narration-free music-led reels."""

from unittest.mock import AsyncMock, patch

import pytest

from app.models.ai_contracts import Scene, ScenePlan, ScriptResult
from app.quality.evaluator import QualityAgent


def _scene_plan(narration: str = "") -> ScenePlan:
    return ScenePlan(scenes=[
        Scene(
            scene_number=1,
            duration=5,
            narration=narration,
            visual_description="A clear opening visual that establishes the subject.",
            visual_prompt="A cinematic establishing shot of the subject.",
            onscreen_text="The beginning",
        )
    ])


@pytest.mark.asyncio
async def test_music_led_reel_does_not_require_or_score_spoken_script(tmp_path):
    video = tmp_path / "music-led.mp4"
    video.write_bytes(b"placeholder")
    story_result = {
        "enabled": True,
        "score": 88.0,
        "feedback": [],
        "suggestions": [],
    }
    with (
        patch("app.core.config.settings.ENABLE_VISUAL_QA", False),
        patch("app.quality.evaluator._evaluate_story_quality", new_callable=AsyncMock,
              return_value=story_result) as story_qa,
        patch("app.quality.evaluator.run_ffprobe_inspection", new_callable=AsyncMock,
              return_value={"valid": True, "has_video": True, "has_audio": True,
                            "duration": 5.0, "width": 1080, "height": 1920}),
    ):
        result = await QualityAgent().evaluate(
            script=None,
            scene_plan=_scene_plan(),
            scene_assets={},
            final_video_path=str(video),
            require_audio=False,
            audio_mode="music-led",
        )

    assert story_qa.await_args.kwargs["audio_mode"] == "music-led"
    assert result.audio_mode == "music-led"
    assert result.script_score == 100.0
    assert result.audio_score == 100.0
    assert result.story_score == 88.0
    assert result.story_qa_enabled is True
    assert result.passed is True


@pytest.mark.asyncio
async def test_hybrid_mode_requires_voice_coverage_and_music_stream(tmp_path):
    video = tmp_path / "hybrid.mp4"
    video.write_bytes(b"placeholder")
    story_result = {
        "enabled": True,
        "score": 82.0,
        "feedback": [],
        "suggestions": [],
    }
    script = ScriptResult(
        hook="A compelling opening hook.",
        body="A sufficiently detailed explanation for this short video.",
        cta="Follow for more.",
        estimated_duration=20,
    )
    with (
        patch("app.core.config.settings.ENABLE_VISUAL_QA", False),
        patch("app.quality.evaluator._evaluate_story_quality", new_callable=AsyncMock,
              return_value=story_result),
        patch("app.quality.evaluator.run_ffprobe_inspection", new_callable=AsyncMock,
              return_value={"valid": True, "has_video": True, "has_audio": True,
                            "duration": 5.0, "width": 1080, "height": 1920}),
    ):
        result = await QualityAgent().evaluate(
            script=script,
            scene_plan=_scene_plan(narration="A narrated scene."),
            scene_assets={1: {"audio_path": None, "duration": 5.0}},
            final_video_path=str(video),
            require_audio=True,
            audio_mode="hybrid",
        )

    assert result.audio_mode == "hybrid"
    assert result.audio_score == 30.0
    assert result.passed is False
    assert any("Audio missing" in item for item in result.feedback)
