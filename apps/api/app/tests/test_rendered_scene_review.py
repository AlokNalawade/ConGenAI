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
