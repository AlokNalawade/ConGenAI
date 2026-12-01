"""Regression tests for narration grounding and local visual QA gates."""

from unittest.mock import AsyncMock, patch

import pytest

from app.models.ai_contracts import Scene, ScenePlan, ScriptResult
from app.quality.evaluator import QualityAgent


def test_scene_plan_script_coverage_tokenizes_words():
    script = {
        "hook": "The city was founded in 1325.",
        "body": "Its island location shaped the history of the region.",
        "cta": "Follow for more history.",
    }
    plan = ScenePlan(scenes=[
        Scene(
            scene_number=1,
            narration="The city was founded in 1325. Its island location shaped the history of the region. Follow for more history.",
            visual_prompt="A historically accurate aerial view of the island city.",
        )
    ])
    assert plan.validate_script_coverage(script) >= 0.78


def test_scene_plan_script_coverage_rejects_unrelated_narration():
    plan = ScenePlan(scenes=[
        Scene(
            scene_number=1,
            narration="A beautiful sunset over the ocean.",
            visual_prompt="Sunset over ocean.",
        )
    ])
    with pytest.raises(ValueError, match="does not preserve the script"):
        plan.validate_script_coverage({
            "hook": "The city was founded in 1325.",
            "body": "Its island location shaped the history of the region.",
            "cta": "Follow for more history.",
        })


@pytest.mark.asyncio
async def test_visual_qa_enabled_fails_closed_when_local_vision_qa_fails(tmp_path):
    video = tmp_path / "final.mp4"
    video.write_bytes(b"placeholder")
    script = ScriptResult(
        hook="A useful hook for this video.",
        body="This is a sufficiently long educational script about a historical event.",
        cta="Follow for more.",
        estimated_duration=30,
    )
    plan = ScenePlan(scenes=[
        Scene(
            scene_number=1,
            duration=5,
            narration=f"{script.hook} {script.body} {script.cta}",
            visual_description="A historically relevant scene.",
            visual_prompt="A historically accurate cinematic scene.",
        )
    ])
    with (
        patch("app.core.config.settings.ENABLE_VISUAL_QA", True),
        patch("app.quality.evaluator._evaluate_visual_semantics", new_callable=AsyncMock,
              side_effect=RuntimeError("local vision model unavailable")),
        patch("app.quality.evaluator.run_ffprobe_inspection", new_callable=AsyncMock,
              return_value={"valid": True, "has_video": True, "has_audio": True,
                            "duration": 5.0, "width": 1080, "height": 1920}),
    ):
        result = await QualityAgent().evaluate(
            script=script,
            scene_plan=plan,
            scene_assets={1: {"audio_path": None, "duration": 5.0, "video_path": str(video)}},
            final_video_path=str(video),
        )
    assert result.visual_qa_enabled is True
    assert result.visual_score == 0.0
    assert result.passed is False
    assert any("failed closed" in item for item in result.feedback)
