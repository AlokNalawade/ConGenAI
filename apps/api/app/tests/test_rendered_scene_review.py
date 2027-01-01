"""Unit tests for the local rendered-scene review decision contract."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.rendered_scene_review import RenderedSceneReviewService


@pytest.mark.asyncio
async def test_rendered_scene_review_uses_local_ollama_and_returns_repair_prompt(tmp_path):
    clip = tmp_path / "scene.mp4"
    clip.write_bytes(b"local-test-video")
    frames = []
    for name in ("open.jpg", "middle.jpg", "end.jpg"):
        path = tmp_path / name
        path.write_bytes(b"fake-frame")
        frames.append(str(path))
    payload = {"message": {"content": json.dumps({
        "score": 42, "passed": False, "summary": "The ship never banks away from the event horizon.",
        "issues": ["No visible escape manoeuvre"],
        "repair_prompt": "Show the ship firing thrusters and banking sharply away from the event horizon.",
    })}}
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = payload
    response.raise_for_status = MagicMock()
    client = AsyncMock()
    client.post.return_value = response
    with (
        patch("app.services.rendered_scene_review.extract_video_frame", side_effect=frames),
        patch("app.services.rendered_scene_review.httpx.AsyncClient") as client_cls,
    ):
        client_cls.return_value.__aenter__.return_value = client
        result = await RenderedSceneReviewService(model="qwen3.8:27b").review_clip(
            str(clip), 2, "The ship banks away from the black hole.", "Spaceship banking away from event horizon"
        )
    assert result["passed"] is False
    assert result["score"] == 42
    assert "thrusters" in result["repair_prompt"]
    request = client.post.call_args.kwargs
    assert request["json"]["model"] == "qwen3.8:27b"
    assert len(request["json"]["messages"][0]["images"]) == 3


@pytest.mark.asyncio
async def test_rendered_scene_review_rejects_underexposed_black_frames(tmp_path):
    from PIL import Image

    clip = tmp_path / "dark_scene.mp4"
    clip.write_bytes(b"local-test-video")
    frames = []
    for name in ("open.jpg", "middle.jpg", "end.jpg"):
        path = tmp_path / name
        Image.new("RGB", (64, 64), (3, 3, 3)).save(path)
        frames.append(str(path))

    with (
        patch("app.services.rendered_scene_review.extract_video_frame", side_effect=frames),
        patch("app.services.rendered_scene_review.httpx.AsyncClient") as client_cls,
    ):
        result = await RenderedSceneReviewService(model="qwen3.8:27b").review_clip(
            str(clip), 2, "Keep going.", "Boxer standing in warm gym spotlight", topic="Endurance"
        )
    assert result["passed"] is False
    assert "underexposed" in result["summary"].lower()
    assert not client_cls.called


@pytest.mark.asyncio
async def test_rendered_scene_review_rejects_missing_clip():
    with pytest.raises(RuntimeError, match="cannot find Scene 4"):
        await RenderedSceneReviewService(model="qwen3.8:27b").review_clip(
            "/missing/scene.mp4", 4, "action", "visual action"
        )


@pytest.mark.asyncio
async def test_rendered_scene_review_soft_threshold_calibration(tmp_path):
    clip = tmp_path / "scene.mp4"
    clip.write_bytes(b"local-test-video")
    frames = []
    for name in ("open.jpg", "middle.jpg", "end.jpg"):
        path = tmp_path / name
        path.write_bytes(b"fake-frame")
        frames.append(str(path))
    payload = {"message": {"content": json.dumps({
        "score": 64, "passed": True,
        "summary": "Cockpit interior looking at glowing amber celestial orb matches core scene intent.",
        "issues": [], "repair_prompt": "",
    })}}
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = payload
    response.raise_for_status = MagicMock()
    client = AsyncMock()
    client.post.return_value = response
    with (
        patch("app.services.rendered_scene_review.extract_video_frame", side_effect=frames),
        patch("app.services.rendered_scene_review.httpx.AsyncClient") as client_cls,
    ):
        client_cls.return_value.__aenter__.return_value = client
        result = await RenderedSceneReviewService(model="qwen3.8:27b").review_clip(
            str(clip), 1, "Approaching the black hole.", "Spaceship cockpit looking out at glowing black hole"
        )
    assert result["passed"] is True
    assert result["score"] == 64.0
    sent_prompt = client.post.call_args.kwargs["json"]["messages"][0]["content"]
    assert "Do NOT fail for missing micro-details" in sent_prompt
    assert "Fail (score below 60)" in sent_prompt


@pytest.mark.asyncio
async def test_rendered_scene_review_threshold_aligned_at_60(tmp_path):
    clip = tmp_path / "scene.mp4"
    clip.write_bytes(b"local-test-video")
    frames = []
    for name in ("open.jpg", "middle.jpg", "end.jpg"):
        path = tmp_path / name
        path.write_bytes(b"fake-frame")
        frames.append(str(path))

    reviewer = RenderedSceneReviewService(model="qwen3.8:27b")
    assert reviewer.threshold == 60.0

    for raw_score, expected_passed in ((59, False), (60, True)):
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"message": {"content": json.dumps({
            "score": raw_score,
            "passed": True,
            "summary": "Boundary check",
            "issues": [],
            "repair_prompt": "",
        })}}
        response.raise_for_status = MagicMock()
        client = AsyncMock()
        client.post.return_value = response
        with (
            patch("app.services.rendered_scene_review.extract_video_frame", side_effect=frames),
            patch("app.services.rendered_scene_review.httpx.AsyncClient") as client_cls,
        ):
            client_cls.return_value.__aenter__.return_value = client
            res = await reviewer.review_clip(str(clip), 1, "Action", "Visual action")
        assert res["score"] == float(raw_score)
        assert res["passed"] is expected_passed


@pytest.mark.asyncio
@pytest.mark.parametrize("second_review", [None, {"passed": False, "score": 52.0, "summary": "Still off-context", "issues": ["mismatch"], "repair_prompt": ""}])
async def test_wan_render_fails_closed_when_rendered_scene_review_fails(tmp_path, monkeypatch, second_review):
    import uuid
    from app.core.config import settings
    from app.core.model_manager import ModelManager
    from app.core.model_router import ModelRouter
    from app.models.ai_contracts import Scene, ScenePlan
    from app.workflows.content_pipeline import ContentPipeline
    from app.workflows.workflow_context import WorkflowContext

    monkeypatch.delenv("TESTING", raising=False)
    monkeypatch.setattr(settings, "ENABLE_RENDERED_SCENE_REVIEW", True)

    scene_clip = tmp_path / "scene1.mp4"
    scene_clip.write_bytes(b"rendered-clip-bytes" * 100)
    retry_clip = tmp_path / "scene1_retry.mp4"
    retry_clip.write_bytes(b"retry-clip-bytes" * 100)

    first_review = (
        {"passed": False, "score": 45.0, "summary": "Off-context scene", "issues": ["wrong subject"], "repair_prompt": ""}
        if second_review is None
        else {"passed": False, "score": 45.0, "summary": "Off-context scene", "issues": ["wrong subject"], "repair_prompt": "Show one warrior in rain"}
    )
    reviews = [first_review] + ([second_review, second_review, second_review] if second_review is not None else [])

    pipeline = ContentPipeline(
        model_manager=ModelManager.for_profile("5090"),
        model_router=ModelRouter.for_profile("5090"),
    )
    ctx = WorkflowContext(
        content_id=uuid.uuid4(),
        title="Warrior in rain",
        platform="Reels",
        enable_voice=False,
        enable_sfx=False,
        enable_text=False,
        scene_plan=ScenePlan(scenes=[
            Scene(scene_number=1, duration=5.0, narration="", visual_description="Warrior", visual_prompt="Warrior standing in rain", narrative_beat="hook"),
        ]),
        scene_assets={
            1: {"duration": 5.0, "visual_prompt": "Warrior standing in rain", "narration": ""},
        },
    )
    mock_db = AsyncMock()
    fake_service = MagicMock()
    fake_service.model_id = "Wan-AI/Wan2.2-TI2V-5B-Diffusers"
    fake_service.scene_cooldown_seconds = 0
    fake_service.generate = AsyncMock(side_effect=[{"path": str(scene_clip), "width": 704, "height": 1280}] + [{"path": str(retry_clip), "width": 704, "height": 1280}] * 3)
    fake_video_agent = MagicMock()
    fake_video_agent.service.mux_audio = MagicMock(side_effect=[str(scene_clip)] + [str(retry_clip)] * 3)

    with (
        patch("app.services.wan_service.WanVideoService", return_value=fake_service),
        patch("app.workflows.content_pipeline.WanVideoService", return_value=fake_service),
        patch("app.workflows.content_pipeline.VideoAgent", return_value=fake_video_agent),
        patch("app.workflows.content_pipeline.ensure_not_cancelled", new_callable=AsyncMock),
        patch("app.workflows.content_pipeline.AgentTracker", return_value=MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock())),
        patch.object(pipeline, "_update_job_progress", new_callable=AsyncMock),
        patch("app.services.rendered_scene_review.RenderedSceneReviewService.review_clip", new_callable=AsyncMock, side_effect=reviews),
    ):
        with pytest.raises(RuntimeError, match="Scene 1"):
            await pipeline._run_wan_render_step(ctx, mock_db)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_payload",
    [
        {"score": 85, "passed": "false", "summary": "String bool must fail", "issues": [], "repair_prompt": ""},
        {"score": "85", "passed": True, "summary": "String score must fail", "issues": [], "repair_prompt": ""},
        {"score": True, "passed": True, "summary": "Bool score must fail", "issues": [], "repair_prompt": ""},
        {"score": 85, "passed": True, "summary": "Bad issues type", "issues": "not-a-list", "repair_prompt": ""},
        {"score": 140, "passed": True, "summary": "Out of bounds score", "issues": [], "repair_prompt": ""},
    ],
)
async def test_rendered_scene_review_rejects_invalid_schema_types(tmp_path, bad_payload):
    clip = tmp_path / "scene.mp4"
    clip.write_bytes(b"local-test-video")
    frames = []
    for name in ("open.jpg", "middle.jpg", "end.jpg"):
        path = tmp_path / name
        path.write_bytes(b"fake-frame")
        frames.append(str(path))

    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {"message": {"content": json.dumps(bad_payload)}}
    response.raise_for_status = MagicMock()
    client = AsyncMock()
    client.post.return_value = response

    with (
        patch("app.services.rendered_scene_review.extract_video_frame", side_effect=frames),
        patch("app.services.rendered_scene_review.httpx.AsyncClient") as client_cls,
    ):
        client_cls.return_value.__aenter__.return_value = client
        with pytest.raises(RuntimeError, match="strict review schema validation"):
            await RenderedSceneReviewService(model="qwen3.8:27b").review_clip(
                str(clip), 1, "Hanuman leaps", "Hanuman leaping over ocean"
            )


@pytest.mark.asyncio
async def test_rendered_scene_review_includes_continuity_contract_and_audits_final_video(tmp_path):
    clip = tmp_path / "final.mp4"
    clip.write_bytes(b"local-final-video")
    frames = []
    for i in range(3):
        path = tmp_path / f"beat_{i}.jpg"
        path.write_bytes(b"fake-frame")
        frames.append(str(path))

    contract = {
        "character_identity": "Hanuman, golden-furred vanara warrior with glowing mace",
        "environment": "Stormy ancient Indian ocean between Mahendragiri and Lanka",
        "props_and_clothing": "Saffron dhoti, golden crown, gada mace",
        "screen_direction": "Moving steadily left-to-right across the ocean",
    }

    audit_payload = {
        "score": 48,
        "continuity_score": 40,
        "passed": False,
        "summary": "Character changed into modern hiker in scene 2 and ocean disappeared.",
        "story_gaps": ["Missing leap over the ocean", "Clothing inconsistency in beat 2"],
        "character_visual_continuity": False,
        "scene_progression_advances_story": False,
        "dialogue_visual_match": True,
        "climax_resolves_setup": False,
        "narration_visual_alignment": False,
    }
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {"message": {"content": json.dumps(audit_payload)}}
    response.raise_for_status = MagicMock()
    client = AsyncMock()
    client.post.return_value = response

    with (
        patch("app.services.rendered_scene_review.extract_video_frame", side_effect=frames),
        patch("app.services.rendered_scene_review.httpx.AsyncClient") as client_cls,
    ):
        client_cls.return_value.__aenter__.return_value = client
        res = await RenderedSceneReviewService(model="qwen3.8:27b").audit_final_video(
            final_video_path=str(clip),
            topic="Hanuman crossing the ocean",
            story_arc="Hanuman leaps from Mahendragiri across the ocean to reach Lanka.",
            continuity_contract=contract,
            scenes_summary=[
                {"scene_number": 1, "narrative_beat": "hook", "narration": "At the shore"},
                {"scene_number": 2, "narrative_beat": "escalation", "narration": "Mid-flight"},
                {"scene_number": 3, "narrative_beat": "payoff", "narration": "Landing in Lanka"},
            ],
            total_duration=15.0,
        )
    assert res["passed"] is False
    assert res["continuity_score"] == 40.0
    sent_prompt = client.post.call_args.kwargs["json"]["messages"][0]["content"]
    assert "Hanuman, golden-furred vanara warrior" in sent_prompt
    assert "Moving steadily left-to-right" in sent_prompt
