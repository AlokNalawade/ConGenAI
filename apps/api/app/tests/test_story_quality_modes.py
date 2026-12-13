"""Regression tests for local story QA and narration-free music-led reels."""

from unittest.mock import AsyncMock, patch

import pytest

from app.models.ai_contracts import Scene, ScenePlan, ScriptResult
from app.quality.evaluator import QualityAgent, _evaluate_story_quality as _REAL_EVALUATE_STORY_QUALITY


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


@pytest.mark.asyncio
async def test_music_led_story_prompt_omits_spoken_script_and_narration(tmp_path):
    import json
    from unittest.mock import MagicMock

    payload = {"message": {"content": json.dumps({
        "story_score": 78,
        "hook_strength": 80,
        "narrative_arc": 76,
        "scene_progression": 78,
        "payoff": 78,
        "feedback": [],
        "suggestions": [],
    })}}
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = payload
    response.raise_for_status = MagicMock()
    client = AsyncMock()
    client.post.return_value = response

    script = ScriptResult(
        hook="You don't need the world to be ready.",
        body="You just need to be.",
        cta="Stand firm.",
        estimated_duration=10,
    )
    plan = _scene_plan(narration="Spoken audio placeholder that is muted")
    with patch("app.quality.evaluator.httpx.AsyncClient") as client_cls:
        client_cls.return_value.__aenter__.return_value = client
        result = await _REAL_EVALUATE_STORY_QUALITY(
            script, plan,
            "Motivational quote with Warriors waiting in rain",
            None,
            audio_mode="music-led",
        )

    assert result["enabled"] is True
    assert result["score"] == 78.0
    sent_prompt = client.post.call_args.kwargs["json"]["messages"][0]["content"]
    assert "Spoken audio placeholder" not in sent_prompt
    assert "Script:" not in sent_prompt


@pytest.mark.asyncio
async def test_brief_music_led_quote_reel_allows_human_review_above_floor(tmp_path):
    video = tmp_path / "quote.mp4"
    video.write_bytes(b"placeholder")
    with (
        patch("app.core.config.settings.ENABLE_VISUAL_QA", False),
        patch("app.quality.evaluator.run_ffprobe_inspection", new_callable=AsyncMock,
              return_value={"valid": True, "has_video": True, "has_audio": True,
                            "duration": 10.0, "width": 1080, "height": 1920}),
        patch("app.quality.evaluator._evaluate_story_quality", new_callable=AsyncMock,
              return_value={"enabled": True, "score": 48.0, "feedback": ["Subjective quote critique"], "suggestions": []}),
    ):
        passed_res = await QualityAgent().evaluate(
            script=None,
            scene_plan=_scene_plan(),
            scene_assets={},
            final_video_path=str(video),
            require_audio=True,
            audio_mode="music-led",
        )
    assert passed_res.passed is True
    assert passed_res.overall_score == 87.0

    with (
        patch("app.core.config.settings.ENABLE_VISUAL_QA", False),
        patch("app.quality.evaluator.run_ffprobe_inspection", new_callable=AsyncMock,
              return_value={"valid": True, "has_video": True, "has_audio": True,
                            "duration": 10.0, "width": 1080, "height": 1920}),
        patch("app.quality.evaluator._evaluate_story_quality", new_callable=AsyncMock,
              return_value={"enabled": True, "score": 25.0, "feedback": ["Incoherent"], "suggestions": []}),
    ):
        failed_res = await QualityAgent().evaluate(
            script=None,
            scene_plan=_scene_plan(),
            scene_assets={},
            final_video_path=str(video),
            require_audio=True,
            audio_mode="music-led",
        )
    assert failed_res.passed is False


@pytest.mark.asyncio
async def test_quote_reel_story_qa_evaluates_delivered_scenes_without_penalizing_brief_drift():
    import json
    from unittest.mock import MagicMock

    payload = {"message": {"content": json.dumps({
        "story_score": 82,
        "hook_strength": 84,
        "narrative_arc": 80,
        "scene_progression": 82,
        "payoff": 82,
        "feedback": [],
        "suggestions": [],
    })}}
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = payload
    response.raise_for_status = MagicMock()
    client = AsyncMock()
    client.post.return_value = response

    plan = ScenePlan(scenes=[
        Scene(
            scene_number=1,
            duration=4,
            narration="",
            visual_description="Tight dark monochrome close-up of a man's thumb hovering over a dim phone screen.",
            visual_prompt="Dark monochrome close-up, man hesitating over phone",
            onscreen_text="DO NOT PRAY FOR AN EASY LIFE",
        ),
        Scene(
            scene_number=2,
            duration=5,
            narration="",
            visual_description="Same room easing warmer as he sets the phone down and exhales calmly.",
            visual_prompt="Same man exhaling calmly in subtle warm light",
            onscreen_text="PRAY FOR THE STRENGTH TO ENDURE A DIFFICULT ONE",
        ),
    ])
    with patch("app.quality.evaluator.httpx.AsyncClient") as client_cls:
        client_cls.return_value.__aenter__.return_value = client
        result = await _REAL_EVALUATE_STORY_QUALITY(
            None,
            plan,
            "The 'Strong Silent Type'. Text overlay: 'You don't need to be unbothered.' Voiceover (calm) + three beats.",
            None,
            audio_mode="music-led",
        )

    assert result["enabled"] is True
    assert result["score"] == 82.0
    sent_prompt = client.post.call_args.kwargs["json"]["messages"][0]["content"]
    assert "do NOT penalize absent voiceover" in sent_prompt
    assert "thematic context fit" in sent_prompt


@pytest.mark.asyncio
async def test_script_agent_honors_explicit_brief_overlay_instead_of_overwriting_with_curated_quote():
    import json
    from app.agents.script import ScriptAgent

    agent = ScriptAgent(model="test-model")
    captured = {}

    async def _fake_run(system_prompt, user_prompt, json_mode=True, temperature=None):
        captured["user_prompt"] = user_prompt
        return json.dumps({
            "hook": "You don't need to be unbothered. You need to be processed.",
            "body": "Silence isn't strength. It's a debt you keep compounding.",
            "cta": "",
            "estimated_duration": 9,
            "word_count": 19,
        })

    agent.run = _fake_run
    brief = (
        "Slow zoom on a man in a dim room staring at his phone. "
        "Text overlay: 'You don't need to be unbothered. You need to be processed.' "
        "Ends on a single line: 'Silence isn't strength. It's a debt you keep compounding.'"
    )
    res = await agent.generate_script(
        research_data={"summary": "Psychological avoidance thesis."},
        platform="Reels",
        topic="The 'Strong Silent Type' Is Just a Coping Mechanism",
        description=brief,
        reel_format="quote_reel",
        target_duration=9,
        candidate_quotes=[{"quote": "Do not pray for an easy life; pray for strength.", "author": "Bruce Lee"}],
    )

    assert "BRIEF OVERLAY LOCK" in captured["user_prompt"]
    assert "CURATED REAL QUOTES" not in captured["user_prompt"]
    assert "unbothered" in res.hook.lower()
    assert "compounding" in res.body.lower()


@pytest.mark.asyncio
async def test_visual_qa_rejects_out_of_context_music_reel_instead_of_inflating_score(tmp_path):
    video = tmp_path / "out_of_context.mp4"
    video.write_bytes(b"placeholder")
    with (
        patch("app.core.config.settings.ENABLE_VISUAL_QA", True),
        patch("app.quality.evaluator.run_ffprobe_inspection", new_callable=AsyncMock,
              return_value={"valid": True, "has_video": True, "has_audio": True,
                            "duration": 9.0, "width": 1080, "height": 1920}),
        patch("app.quality.evaluator._evaluate_story_quality", new_callable=AsyncMock,
              return_value={"enabled": True, "score": 45.0, "feedback": ["Static chair disconnected from quote"], "suggestions": []}),
        patch("app.quality.evaluator._evaluate_visual_semantics", new_callable=AsyncMock,
              return_value=(42.0, ["Scene 1: static chair unrelated to courage quote"])),
    ):
        result = await QualityAgent().evaluate(
            script=None,
            scene_plan=_scene_plan(),
            scene_assets={1: {"video_path": str(video), "duration": 4.5, "onscreen_text": "COURAGE IS GRACE"}},
            final_video_path=str(video),
            description="The Empty Chair in the Rain",
            require_audio=True,
            audio_mode="music-led",
        )

    assert result.visual_qa_enabled is True
    assert result.overall_score < 65.0
    assert result.passed is False


@pytest.mark.asyncio
async def test_script_agent_preserves_quote_author_attribution():
    import json
    from app.agents.script import ScriptAgent

    agent = ScriptAgent(model="test-model")

    async def _fake_run(system_prompt, user_prompt, json_mode=True, temperature=None):
        return json.dumps({
            "hook": "Courage is grace",
            "body": "under pressure.",
            "cta": "",
            "estimated_duration": 9,
            "word_count": 5,
        })

    agent.run = _fake_run
    res = await agent.generate_script(
        research_data={"summary": "Resilience under pressure."},
        platform="Reels",
        topic="Standing strong under storm pressure",
        description="A climber pushing forward through heavy mountain wind",
        reel_format="quote_reel",
        target_duration=9,
        candidate_quotes=[{"quote": "Courage is grace under pressure.", "author": "Ernest Hemingway"}],
    )

    assert "Courage is grace" in res.hook
    assert "under pressure." in res.body
    assert "— Ernest Hemingway" in res.body


@pytest.mark.asyncio
async def test_script_agent_does_not_append_duplicate_author_attribution():
    import json
    from app.agents.script import ScriptAgent

    agent = ScriptAgent(model="test-model")

    async def _fake_run(system_prompt, user_prompt, json_mode=True, temperature=None):
        return json.dumps({
            "hook": "Success is not final, failure is not fatal:",
            "body": "It is the courage to continue that counts.\n— W. Churchill",
            "cta": "",
            "estimated_duration": 10,
            "word_count": 17,
        })

    agent.run = _fake_run
    res = await agent.generate_script(
        research_data={"summary": "Resilience under pressure."},
        platform="Reels",
        topic="Keep moving forward",
        description="A runner pushing across a bridge at sunrise",
        reel_format="quote_reel",
        target_duration=10,
        candidate_quotes=[
            {"quote": "Courage is not the absence of fear, but rather the assessment that something else is more important.", "author": "Franklin D. Roosevelt"},
            {"quote": "Success is not final, failure is not fatal: it is the courage to continue that counts.", "author": "Winston Churchill"},
        ],
    )

    assert "— W. Churchill" in res.body
    assert "Franklin D. Roosevelt" not in res.body
    assert res.body.count("—") == 1

