"""Tests for the Dashboard-level Hermes-style Qwen Studio Agent & Monitor."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.db.database import get_db
from app.db.models import Channel as DBChannel
from app.main import app
from app.services.qwen_monitor_service import (
    MonitorChannelAction,
    MonitorCreateChannelAction,
    MonitorGenerateSheetAction,
    QwenMonitorResponse,
    clear_chat_history,
)


def _mock_db(channels=None):
    db = AsyncMock()
    runs_res = MagicMock()
    runs_res.all.return_value = []
    ch_res = MagicMock()
    ch_res.scalars.return_value.all.return_value = list(channels) if channels else []
    db.execute = AsyncMock(side_effect=[runs_res, ch_res, ch_res])
    db.add = MagicMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    return db


@pytest.mark.asyncio
async def test_qwen_monitor_snapshot_endpoint():
    sample_ch = DBChannel(
        id=uuid.uuid4(),
        name="KartikInternational",
        brand_handle="@KartikInternational",
        content_type="Educational",
        metadata_json={
            "video_engine": "wan",
            "reference_sheets": {"hero": {"image_path": "hero.png"}},
        },
    )
    app.dependency_overrides[get_db] = lambda: _mock_db([sample_ch])
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/api/v1/system/qwen-monitor")
    finally:
        app.dependency_overrides.clear()
    assert res.status_code == 200
    data = res.json()
    assert data["channels"][0]["handle"] == "@KartikInternational"
    assert data["channels"][0]["video_engine"] == "wan"
    assert data["channels"][0]["has_reference_sheets"] is True
    assert any("character sheets attached" in a["message"] for a in data["alerts"])


@pytest.mark.asyncio
async def test_qwen_monitor_conversational_ask_and_history():
    clear_chat_history()
    sample_ch = DBChannel(
        id=uuid.uuid4(),
        name="KartikInternational",
        brand_handle="@KartikInternational",
        content_type="Educational",
        metadata_json={"video_engine": "wan"},
    )
    fake_reply = QwenMonitorResponse(
        reply="Switched @KartikInternational to comfyui and Comedy.",
        severity="ok",
        channel_updates=[
            MonitorChannelAction(
                channel_handle_or_name="@KartikInternational",
                video_engine="comfyui",
                content_type="Comedy",
            )
        ],
        studio_rule_updates={},
        cancel_active_jobs=False,
    )
    app.dependency_overrides[get_db] = lambda: _mock_db([sample_ch])
    try:
        with patch(
            "app.services.qwen_monitor_service.QwenRuntimeMonitorAgent.ask",
            new=AsyncMock(return_value=fake_reply),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                res = await client.post(
                    "/api/v1/system/qwen-monitor/ask",
                    json={"question": "Switch @KartikInternational to comfyui and Comedy", "auto_apply": True},
                )
                assert res.status_code == 200
                body = res.json()
                assert body["severity"] == "ok"
                assert body["applied"]["channels_updated"] == ["@KartikInternational: video_engine=comfyui, content_type=Comedy"]
                assert len(body["history"]) == 2
                assert body["history"][1]["actions_taken"][0]["tool"] == "update_channel"

                hist_res = await client.get("/api/v1/system/qwen-monitor/history")
                assert hist_res.status_code == 200
                assert len(hist_res.json()["history"]) == 2

                del_res = await client.delete("/api/v1/system/qwen-monitor/history")
                assert del_res.status_code == 200
                assert del_res.json()["history"] == []
    finally:
        app.dependency_overrides.clear()
        clear_chat_history()


@pytest.mark.asyncio
async def test_qwen_monitor_guided_channel_and_comfy_sheet(tmp_path):
    clear_chat_history()
    fake_img = tmp_path / "hero_sheet.png"
    fake_img.write_bytes(b"pngdata")

    fake_reply = QwenMonitorResponse(
        reply="Created @CoupleVibes and generated your hero sheet via ComfyUI. Ready to plan scenes and queue the video?",
        severity="ok",
        quick_replies=["Yes, plan scenes & queue video", "Generate environment sheet first"],
        create_channel=MonitorCreateChannelAction(
            name="CoupleVibes",
            brand_handle="@CoupleVibes",
            niche="Couple Comedy",
            content_type="Comedy",
            video_engine="comfyui",
        ),
        generate_sheets=[
            MonitorGenerateSheetAction(
                channel_handle_or_name="@CoupleVibes",
                role="hero",
                description="Stylish young woman in black dress",
                prompt="Young woman in sleek black dress, studio turnaround sheet",
            )
        ],
    )
    app.dependency_overrides[get_db] = lambda: _mock_db([])
    try:
        with patch(
            "app.services.qwen_monitor_service.QwenRuntimeMonitorAgent.ask",
            new=AsyncMock(return_value=fake_reply),
        ), patch(
            "app.services.comfyui_service.ComfyUIService.generate_image",
            new=AsyncMock(return_value={"path": str(fake_img)}),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                res = await client.post(
                    "/api/v1/system/qwen-monitor/ask",
                    json={"question": "Create @CoupleVibes and a hero sheet", "auto_apply": True},
                )
    finally:
        app.dependency_overrides.clear()
        clear_chat_history()

    assert res.status_code == 200
    body = res.json()
    assert len(body["applied"]["channels_created"]) == 1
    assert len(body["applied"]["sheets_generated"]) == 1
    assert body["applied"]["preview_images"][0]["url"].endswith("hero_sheet.png")
    assert body["history"][-1]["quick_replies"] == [
        "Yes, plan scenes & queue video",
        "Generate environment sheet first",
    ]


@pytest.mark.asyncio
async def test_qwen_monitor_upload_reference_image():
    import base64
    import io
    from PIL import Image

    clear_chat_history()
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(120, 40, 200)).save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    app.dependency_overrides[get_db] = lambda: _mock_db([])
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post(
                "/api/v1/system/qwen-monitor/upload",
                json={"image_base64": b64, "filename": "hero_test.png", "role": "hero"},
            )
    finally:
        app.dependency_overrides.clear()
        clear_chat_history()

    assert res.status_code == 200
    body = res.json()
    assert body["role"] == "hero"
    assert body["url"].startswith("/assets/reference_sheets/hero_")
    assert len(body["history"]) == 1
    assert body["history"][0]["preview_images"][0]["url"] == body["url"]


@pytest.mark.asyncio
async def test_qwen_monitor_upload_audio_and_tts(tmp_path):
    import base64

    clear_chat_history()
    fake_mp3 = b"ID3" + b"\x00" * 64
    b64 = base64.b64encode(fake_mp3).decode("ascii")
    fake_tts = tmp_path / "reply.mp3"
    fake_tts.write_bytes(fake_mp3)

    app.dependency_overrides[get_db] = lambda: _mock_db([])
    try:
        with patch(
            "app.services.tts_service.TTSService.generate_voice",
            new=AsyncMock(return_value=str(fake_tts)),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                up = await client.post(
                    "/api/v1/system/qwen-monitor/upload",
                    json={"file_base64": b64, "filename": "beat.mp3", "role": "music"},
                )
                assert up.status_code == 200
                up_body = up.json()
                assert up_body["role"] == "music"
                assert up_body["url"].startswith("/assets/music/beat_")
                assert up_body["history"][0]["preview_audio"][0]["url"] == up_body["url"]

                tts_res = await client.post(
                    "/api/v1/system/qwen-monitor/tts",
                    json={"text": "Ready to render your reel.", "voice": "af_heart"},
                )
                assert tts_res.status_code == 200
                assert tts_res.json()["url"] == "/assets/audio/reply.mp3"
    finally:
        app.dependency_overrides.clear()
        clear_chat_history()


@pytest.mark.asyncio
async def test_qwen_monitor_approved_direction_preserved_on_create_reel():
    from app.services.qwen_monitor_service import MonitorCreateReelAction

    clear_chat_history()
    draft = {
        "duration": 15,
        "atmosphere": "Warm golden hour balcony, light breeze",
        "music_mood": "playful_groove",
        "beats": [
            {
                "beat_number": 1,
                "duration": 4.0,
                "camera_direction": "35mm wide shot, slow pan",
                "visual_action": "Couple leans on balcony laughing",
                "speech_type": "none",
                "sound_cue": "phone_notification_chime",
                "music_cue": "build",
            },
            {
                "beat_number": 2,
                "duration": 4.0,
                "camera_direction": "85mm close-up, static",
                "visual_action": "She whispers in his ear",
                "speech_type": "dialogue",
                "speaker": "she",
                "spoken_line": "Caught you looking.",
                "delivery": "whisper",
                "music_cue": "drop_silence",
            },
        ],
    }
    turn1 = QwenMonitorResponse(
        reply="Updated camera to 35mm wide shot and beat 2 to whisper + music drop. Ready to render?",
        quick_replies=["Approve & Render Video"],
        draft_direction=draft,
    )
    turn2 = QwenMonitorResponse(
        reply="Queueing your reel with the approved direction.",
        create_reel=MonitorCreateReelAction(
            title="Balcony Tease",
            description="Couple balcony tease",
            target_duration=15,
            audio_mode="voice",
            voice_name="af_heart",
            music_style="lofi_chill",
            start_pipeline=False,
        ),
    )

    app.dependency_overrides[get_db] = lambda: _mock_db([])
    try:
        with patch(
            "app.services.qwen_monitor_service.QwenRuntimeMonitorAgent.ask",
            new=AsyncMock(side_effect=[turn1, turn2]),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                r1 = await client.post(
                    "/api/v1/system/qwen-monitor/ask",
                    json={"question": "Change camera to 35mm wide shot", "auto_apply": True},
                )
                assert r1.status_code == 200
                r2 = await client.post(
                    "/api/v1/system/qwen-monitor/ask",
                    json={"question": "Approve & Render Video", "auto_apply": True},
                )
                assert r2.status_code == 200
                assert len(r2.json()["applied"]["reels_queued"]) == 1
                assert r2.json()["history"][-1]["draft_direction"]["beats"][0]["camera_direction"] == "35mm wide shot, slow pan"
    finally:
        app.dependency_overrides.clear()
        clear_chat_history()
