"""End-to-end tests for optional Drama Series Studio (Story Bible, Sheets, Episode Director, ComfyUI Render, HITL Approvals)."""

import json
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.db.init_db import init_db
from app.main import app


@pytest.mark.asyncio
async def test_drama_series_full_hitl_lifecycle(tmp_path):
    await init_db()

    fake_img = tmp_path / "sheet.jpg"
    fake_img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 512)
    fake_clip = tmp_path / "scene.mp4"
    fake_clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1024)
    fake_audio = tmp_path / "voice.mp3"
    fake_audio.write_bytes(b"ID3" + b"\x00" * 1024)
    fake_final = tmp_path / "episode_final.mp4"
    fake_final.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)

    bible_json = json.dumps({
        "title": "Moonlit Fang",
        "logline": "A werewolf in Seoul falls for the hunter sworn to end his pack.",
        "tone": "K-pop neon noir",
        "characters": [
            {"name": "Jae-Min", "role": "main", "appearance": "Silver-haired K-pop idol look", "voice_profile": "male_calm", "sheet_prompt": "K-pop male portrait"},
            {"name": "Sora", "role": "villain", "appearance": "Dark trench coat hunter", "voice_profile": "female_crisp", "sheet_prompt": "Female hunter portrait"},
        ],
        "episodes_outline": [
            {"episode_number": 1, "title": "Blood Under Neon", "hook": "Crossbow meets fang", "synopsis": "They lock eyes on a rainy rooftop.", "cliffhanger": "She lowers her blade."},
            {"episode_number": 2, "title": "The Pact", "hook": "Broken silver", "synopsis": "They team up.", "cliffhanger": "Sirens approach."},
        ],
    })

    ep_plan_json = json.dumps({
        "locations": [{"name": "Seoul Rooftop", "description": "Rainy neon rooftop", "prompt": "Empty rainy Seoul rooftop"}],
        "props": [{"name": "Silver Crossbow", "description": "Engraved crossbow", "prompt": "Silver crossbow on neutral backdrop"}],
        "scenes": [
            {
                "scene_number": 1,
                "duration": 5.5,
                "location_name": "Seoul Rooftop",
                "props": ["Silver Crossbow"],
                "characters": ["Jae-Min", "Sora"],
                "dialogue_speaker": "Sora",
                "dialogue_line": "You shouldn't be alive.",
                "action": "Sora aims the crossbow at Jae-Min in the rain.",
                "camera": "medium close-up",
                "visual_prompt": "Sora aiming silver crossbow at Jae-Min on rainy rooftop",
            }
        ],
    })

    sid = None
    with (
        patch("app.services.drama_series_service.LLMService.generate", new_callable=AsyncMock, side_effect=[bible_json, ep_plan_json, ep_plan_json]),
        patch("app.services.drama_series_service.ComfyUIService.generate_image", new_callable=AsyncMock, return_value={"path": str(fake_img)}),
        patch("app.services.drama_series_service.ComfyUIService.supports_video_generation", new_callable=AsyncMock, return_value=True),
        patch("app.services.drama_series_service.ComfyUIService.generate_video", new_callable=AsyncMock, return_value={"path": str(fake_clip)}),
        patch("app.services.tts_service.TTSService.generate_voice", new_callable=AsyncMock, return_value=str(fake_audio)) as tts_mock,
        patch("app.services.video_service.VideoService.mux_audio", return_value=str(fake_clip)) as mux_mock,
        patch("app.services.video_service.VideoService.concatenate_videos", return_value=str(fake_final)),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            try:
                # 1. Create series & Story Bible
                r1 = await client.post("/api/v1/series/", json={
                    "premise": "A werewolf falls in love with a beautiful hunter",
                    "style_theme": "K-pop",
                    "episode_count": 2,
                    "episode_duration": 45,
                    "cooldown_seconds": 30,
                    "enable_tts": True,
                    "enable_subtitles": True,
                    "enable_music": False,
                })
                assert r1.status_code == 200
                series = r1.json()
                sid = series["id"]
                assert series["title"] == "Moonlit Fang"
                assert len(series["episodes"]) == 2

                # 2. Edit & approve Story Bible
                edited_bible = dict(series["story_bible"])
                edited_bible["characters"][0]["sheet_prompt"] = "Updated K-pop hero portrait"
                r2 = await client.put(f"/api/v1/series/{sid}/bible", json={"story_bible": edited_bible, "approve": True})
                assert r2.status_code == 200
                assert r2.json()["status"] == "sheets_review"

                # 3. Generate & approve Character Sheet 0
                r3 = await client.post(f"/api/v1/series/{sid}/character-sheets", json={"character_index": 0})
                assert r3.status_code == 200
                assert r3.json()["story_bible"]["characters"][0]["image_path"] == str(fake_img)

                r3a = await client.post(f"/api/v1/series/{sid}/character-sheets/0/approve")
                assert r3a.status_code == 200
                assert r3a.json()["story_bible"]["characters"][0]["approved"] is True

                # 4. Plan Episode 1 + Edit & approve Script
                r4 = await client.post(f"/api/v1/series/{sid}/episodes/1/plan")
                assert r4.status_code == 200
                ep1 = r4.json()
                assert len(ep1["script_json"]["scenes"]) == 1

                r4a = await client.put(f"/api/v1/series/{sid}/episodes/1/script", json={"script_json": ep1["script_json"], "approve": True})
                assert r4a.status_code == 200
                assert r4a.json()["status"] == "sheets_review"

                # 5. Generate & approve Location & Prop Sheets
                r5_loc = await client.post(f"/api/v1/series/{sid}/episodes/1/sheets", json={"kind": "location", "item_index": 0})
                assert r5_loc.status_code == 200
                r5_loc_ok = await client.post(f"/api/v1/series/{sid}/episodes/1/sheets/approve", json={"kind": "location", "item_index": 0})
                assert r5_loc_ok.status_code == 200

                # 6. Render before sheet approval must fail with 409
                r6_early = await client.post(
                    f"/api/v1/series/{sid}/episodes/1/render",
                    json={"scene_numbers": [1]},
                )
                assert r6_early.status_code == 409

                r5_prop = await client.post(f"/api/v1/series/{sid}/episodes/1/sheets", json={"kind": "prop", "item_index": 0})
                assert r5_prop.status_code == 200
                r5_prop_ok = await client.post(f"/api/v1/series/{sid}/episodes/1/sheets/approve", json={"kind": "prop", "item_index": 0})
                assert r5_prop_ok.status_code == 200
                assert r5_prop_ok.json()["status"] == "scenes_review"

                # 6. Render Scene 1 (with edited prompt) + verify Assemble blocked before scene approval + Approve + Assemble
                r6 = await client.post(
                    f"/api/v1/series/{sid}/episodes/1/render",
                    json={"scene_numbers": [1], "edited_prompt": "Sora lowers crossbow in neon rain"},
                )
                assert r6.status_code == 200
                assert r6.json()["script_json"]["scenes"][0]["video_path"] == str(fake_clip)

                r7_early = await client.post(f"/api/v1/series/{sid}/episodes/1/assemble")
                assert r7_early.status_code == 409

                r6a = await client.post(f"/api/v1/series/{sid}/episodes/1/scenes/1/approve")
                assert r6a.status_code == 200
                assert r6a.json()["script_json"]["scenes"][0]["approved"] is True

                r7 = await client.post(f"/api/v1/series/{sid}/episodes/1/assemble")
                assert r7.status_code == 200
                assert r7.json()["status"] == "completed"
                assert r7.json()["final_video_path"] == str(fake_final)
                assert tts_mock.call_args.kwargs["voice"] == "female_crisp"
                assert mux_mock.call_args.args[3] == "You shouldn't be alive."

                # 6b. 1-click Full Episode E2E gated behind ALLOW_DRAMA_AUTO_E2E
                from app.core.config import settings as _cfg
                prev_auto = _cfg.ALLOW_DRAMA_AUTO_E2E
                try:
                    _cfg.ALLOW_DRAMA_AUTO_E2E = False
                    r_e2e_blocked = await client.post(f"/api/v1/series/{sid}/episodes/2/run-e2e")
                    assert r_e2e_blocked.status_code == 403

                    _cfg.ALLOW_DRAMA_AUTO_E2E = True
                    r_e2e = await client.post(f"/api/v1/series/{sid}/episodes/2/run-e2e")
                    assert r_e2e.status_code == 200
                    assert r_e2e.json()["status"] == "completed"
                    assert r_e2e.json()["final_video_path"] == str(fake_final)
                finally:
                    _cfg.ALLOW_DRAMA_AUTO_E2E = prev_auto

                # 6c. Admin API key enforcement when ADMIN_API_KEY is configured
                prev_key = _cfg.ADMIN_API_KEY
                _cfg.ADMIN_API_KEY = "test-secret-key"
                try:
                    r_unauth = await client.post("/api/v1/series/", json={"premise": "Unauthorized test series"})
                    assert r_unauth.status_code == 401
                finally:
                    _cfg.ADMIN_API_KEY = prev_key

                # 7. Create Season 2 continuing from Season 1
                season2_json = json.dumps({
                    "season_title": "Season 2: Silver Eclipse",
                    "season_arc": "The hunter guild discovers their alliance.",
                    "episodes_outline": [
                        {"episode_number": 1, "title": "Hunted Together", "hook": "Guild ambush", "synopsis": "They escape.", "cliffhanger": "Betrayal."}
                    ],
                })
                with patch("app.services.drama_series_service.LLMService.generate", new_callable=AsyncMock, return_value=season2_json):
                    rs2 = await client.post(f"/api/v1/series/{sid}/seasons", json={"episode_count": 1, "season_premise": "Guild hunts them both"})
                assert rs2.status_code == 200
                s2_eps = [e for e in rs2.json()["episodes"] if e["season_number"] == 2]
                assert len(s2_eps) == 1
                assert s2_eps[0]["title"] == "Hunted Together"

                # 8. Delete all drama series content
                r_del_all = await client.delete("/api/v1/series/")
                assert r_del_all.status_code == 200
                assert r_del_all.json()["deleted_series"] >= 1
                r_list = await client.get("/api/v1/series/")
                assert r_list.status_code == 200
                assert r_list.json() == []
                sid = None
            finally:
                if sid:
                    await client.delete(f"/api/v1/series/{sid}")


@pytest.mark.asyncio
async def test_qwen_studio_rules_live_update_and_reset():
    qwen_resp = json.dumps({
        "updates": {
            "visual_style_directive": "Evening glamour dresses, 85mm close-up, warm golden rim light",
            "drama_scene_cooldown_seconds": 90,
        },
        "summary": "Applied glamour wardrobe and 85mm golden lighting directive.",
    })
    with patch("app.services.llm_service.LLMService.generate", new_callable=AsyncMock, return_value=qwen_resp):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post(
                "/api/v1/system/rules/ask-qwen",
                json={"instruction": "Focus on evening glamour dresses and 85mm close-ups"},
            )
            assert res.status_code == 200
            data = res.json()
            assert "evening glamour dresses" in data["rules"]["visual_style_directive"].lower()
            assert "visual_style_directive" in data["changed_keys"]

            rst = await client.post("/api/v1/system/rules/reset")
            assert rst.status_code == 200
            assert rst.json()["rules"]["visual_style_directive"] == ""
