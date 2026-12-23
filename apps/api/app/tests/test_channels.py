"""Tests for Channel Streams, reference channels, overnight cooldown batches, and grouped downloads."""

import io
import uuid
import zipfile
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.db.database import AsyncSessionLocal
from app.db.init_db import init_db
from app.db.models import Asset as DBAsset, Content as DBContent, ContentBatch as DBContentBatch, Channel as DBChannel
from app.main import app


@pytest.mark.asyncio
async def test_channel_crud_single_video_inheritance_and_grouped_zip_download(tmp_path):
    await init_db()

    mp4_a = tmp_path / "weird_1.mp4"
    mp4_b = tmp_path / "funny_1.mp4"
    mp4_a.write_bytes(b"fake-mp4-history")
    mp4_b.write_bytes(b"fake-mp4-comedy")

    created_channel_ids = []
    created_content_ids = []

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Create channels with reference channels (Weird History & Funny News Cartoon)
        r1 = await client.post("/api/v1/channels/", json={
            "name": "Weird History Test",
            "niche": "Bizarre True History",
            "description": "Fast weird true historical stories",
            "platform": "Shorts",
            "content_type": "Educational",
            "visual_style_pack": "cinematic_documentary",
            "target_duration": 30,
            "default_cooldown_seconds": 180,
            "reference_channels": [
                {"name": "Weird History", "handle_or_url": "@WeirdHistory", "notes": "Quirky historical hooks"},
                {"name": "History Matters", "handle_or_url": "@HistoryMatters", "notes": "Crisp humor & pacing"},
            ],
        })
        assert r1.status_code == 201
        ch_hist = r1.json()
        created_channel_ids.append(ch_hist["id"])
        assert len(ch_hist["reference_channels"]) == 2
        assert ch_hist["default_cooldown_seconds"] == 180

        r2 = await client.post("/api/v1/channels/", json={
            "name": "Funny News Cartoon Test",
            "niche": "Cartoon Satire News",
            "platform": "Reels",
            "content_type": "Entertainment",
            "visual_style_pack": "animated_explainer_2d",
            "target_duration": 20,
            "reference_channels": [{"name": "Cartoon Desk", "handle_or_url": "@CartoonDesk", "notes": "2D satire"}],
        })
        assert r2.status_code == 201
        ch_news = r2.json()
        created_channel_ids.append(ch_news["id"])

        # 2. Create content linked to Weird History channel and confirm metadata & defaults inherit
        c1 = await client.post("/api/v1/content/", json={
            "channel_id": ch_hist["id"],
            "title": "The Emperor Who Declared War on the Sea",
            "description": "Caligula ordered legions to collect seashells",
        })
        assert c1.status_code == 200
        d1 = c1.json()
        created_content_ids.append(d1["id"])
        assert d1["channel_id"] == ch_hist["id"]
        assert d1["channel_name"] == "Weird History Test"
        assert d1["target_duration"] == 30
        assert d1["metadata_json"]["visual_style_pack"] == "cinematic_documentary"
        assert len(d1["metadata_json"]["reference_channels"]) == 2

        c2 = await client.post("/api/v1/content/", json={
            "channel_id": ch_news["id"],
            "title": "City Council Bans Pigeons From Attending Meetings",
            "description": "Cartoon news segment",
        })
        assert c2.status_code == 200
        d2 = c2.json()
        created_content_ids.append(d2["id"])

        # Mark both as awaiting_approval with completed final video assets
        async with AsyncSessionLocal() as db:
            for cid, vid_path in ((d1["id"], str(mp4_a)), (d2["id"], str(mp4_b))):
                row = await db.get(DBContent, uuid.UUID(cid))
                row.status = "awaiting_approval"
                row.quality_score = 91.0
                db.add(DBAsset(
                    content_id=row.id,
                    asset_type="video",
                    path=vid_path,
                    filename=vid_path.split("\\")[-1],
                    mime_type="video/mp4",
                    duration=30.0,
                    status="completed",
                ))
            await db.commit()

        # 3. Verify channel stats & grouped video listings
        ch_list_res = await client.get("/api/v1/channels/")
        assert ch_list_res.status_code == 200
        by_id = {c["id"]: c for c in ch_list_res.json()}
        assert by_id[ch_hist["id"]]["total_videos"] == 1
        assert by_id[ch_hist["id"]]["ready_videos"] == 1

        ch_vids_res = await client.get(f"/api/v1/channels/{ch_hist['id']}/videos")
        assert ch_vids_res.status_code == 200
        assert len(ch_vids_res.json()["videos"]) == 1
        assert ch_vids_res.json()["videos"][0]["channel_name"] == "Weird History Test"

        all_vids_res = await client.get("/api/v1/content/videos")
        assert all_vids_res.status_code == 200
        hist_entries = [v for v in all_vids_res.json() if v["id"] == d1["id"]]
        assert hist_entries and hist_entries[0]["channel_id"] == ch_hist["id"]

        # 4. Verify ZIP download bundles only the requested channel's videos
        zip_res = await client.get(f"/api/v1/channels/{ch_hist['id']}/download-zip")
        assert zip_res.status_code == 200
        assert zip_res.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(zip_res.content), "r") as zf:
            names = zf.namelist()
            assert len(names) == 1
            assert zf.read(names[0]) == b"fake-mp4-history"

        # Cleanup
        for cid in created_content_ids:
            await client.delete(f"/api/v1/content/{cid}")
        for ch_id in created_channel_ids:
            await client.delete(f"/api/v1/channels/{ch_id}")


@pytest.mark.asyncio
async def test_channel_batch_research_generates_10_unique_videos_with_3m_cooldown():
    await init_db()

    fake_llm_videos = {
        "videos": [
            {
                "title": f"Stoic Lesson #{i}: Control What You Can",
                "description": f"Motivation clip {i}",
                "angle": f"Angle {i}",
                "hook_strategy": "Pattern Interrupt",
                "target_audience": "Self-improvement",
                "trend_signal": "Trending discipline challenge",
                "differentiator": f"Unique story {i}",
            }
            for i in range(1, 11)
        ]
    }

    async with AsyncSessionLocal() as db:
        ch = DBChannel(
            name="Night Motivation Batch Test",
            niche="Motivation",
            description="Dark storm motivation reels",
            platform="Shorts",
            content_type="Quote Reel",
            visual_style_pack="dark_monochrome_epic",
            target_duration=10,
            default_cooldown_seconds=180,
            reference_channels=[{"name": "Motiversity", "handle_or_url": "@Motiversity", "notes": "Epic voice"}],
        )
        db.add(ch)
        await db.commit()
        await db.refresh(ch)
        ch_id = str(ch.id)

    enqueued = []

    async def fake_enqueue(**kwargs):
        enqueued.append(kwargs)
        return kwargs["job_id"]

    with (
        patch("app.agents.research.ResearchAgent.run", new_callable=AsyncMock, return_value=fake_llm_videos) as mock_research_run,
        patch("app.api.v1.channels.enqueue_pipeline_job", side_effect=fake_enqueue),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post(
                f"/api/v1/channels/{ch_id}/generate-batch",
                json={"count": 10, "cooldown_seconds": 180},
            )
            assert res.status_code == 202
            data = res.json()
            assert data["count"] == 10
            assert data["cooldown_seconds"] == 180
            assert len(enqueued) == 10
            titles = [j["title"] for j in data["queued_jobs"]]
            assert len(set(titles)) == 10

            # Research prompt referenced saved reference channel and Quote Reel format lock
            research_sys, research_prompt = mock_research_run.call_args.args[:2]
            assert "FORMAT & DURATION LOCK (10s Quote/Atmospheric Reel" in research_sys
            assert "Motiversity" in research_prompt

            # Verify batch row in DB persists cooldown_seconds=180 and channel_id
            async with AsyncSessionLocal() as db:
                batch_row = await db.get(DBContentBatch, data["batch_id"])
                assert batch_row is not None
                assert batch_row.cooldown_seconds == 180
                assert str(batch_row.channel_id) == ch_id

            for j in data["queued_jobs"]:
                await client.delete(f"/api/v1/content/{j['content_id']}")
            await client.delete(f"/api/v1/channels/{ch_id}")


@pytest.mark.asyncio
async def test_worker_cooldown_waits_remaining_180s_between_batch_videos(monkeypatch):
    from app.workflows import task_queue

    # Simulate previous batch video finished 20s ago -> must wait ~160s of 180s cooldown
    monkeypatch.setattr(task_queue, "_last_batch_video_finished_at", 100.0)
    slept = []
    times = iter([120.0, 120.0, 122.0, 280.1])

    async def fake_sleep(dt):
        slept.append(dt)

    monkeypatch.setattr(task_queue.time, "monotonic", lambda: next(times, 280.1))
    with (
        patch("app.workflows.task_queue.ensure_not_cancelled", new_callable=AsyncMock),
        patch("app.workflows.task_queue.asyncio.sleep", side_effect=fake_sleep),
    ):
        await task_queue._wait_for_inter_video_cooldown("job_test", "content-1", 180)

    assert len(slept) >= 1
    assert slept[0] == 2.0


def test_worker_disallows_parallel_pipelines(monkeypatch):
    from app.core.compute_config import load_compute_config
    from app.workflows.task_queue import WorkerSettings

    monkeypatch.setenv("PROFILE", "5090")
    cfg = load_compute_config()
    assert cfg.max_concurrent_jobs == 1
    assert WorkerSettings.max_jobs == 1


@pytest.mark.asyncio
async def test_channel_blueprint_from_prompt_links_and_character_sheets():
    import json as _json
    from httpx import ASGITransport, AsyncClient
    from app.main import app

    llm_blueprint = _json.dumps({
        "name": "Hanuman Chronicles",
        "niche": "Mythological Warrior Motivation",
        "description": "High-contrast mythological storytelling reels centered on courage, devotion, and discipline.",
        "platform": "Reels",
        "content_type": "Storytelling",
        "visual_style_pack": "cinematic_documentary",
        "target_duration": 30,
        "brand_handle": "@hanumanchronicles",
        "reference_channels": [
            {"name": "EpicMyth", "handle_or_url": "https://instagram.com/epicmyth", "notes": "Fast mythological hooks"}
        ],
        "starter_reel_ideas": ["The Leap Across the Ocean", "Strength Through Devotion"],
    })

    with (
        patch("app.api.v1.channels.collect_reference_link_context", new_callable=AsyncMock, return_value=[{"url": "https://instagram.com/epicmyth", "title": "EpicMyth Reels", "description": "Hanuman & ancient warrior discipline shorts"}]),
        patch("app.services.llm_service.LLMService.generate", new_callable=AsyncMock, return_value=llm_blueprint) as llm_mock,
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post(
                "/api/v1/channels/blueprint",
                json={
                    "prompt": "Create a mythological warrior motivation channel about Hanuman.",
                    "reference_links": ["https://instagram.com/epicmyth"],
                    "reference_sheets": {"hero": {"description": "Hanuman with golden crown and gada mace"}},
                    "platform": "Reels",
                },
            )
    assert res.status_code == 200
    data = res.json()
    assert data["name"] == "Hanuman Chronicles"
    assert data["channel_prompt"].startswith("Create a mythological warrior")
    assert data["fetched_reference_count"] == 1
    assert len(data["starter_reel_ideas"]) == 2
    assert any("epicmyth" in r["handle_or_url"].lower() for r in data["reference_channels"])
    assert "Hanuman with golden crown" in llm_mock.call_args.args[1]
    assert "EpicMyth Reels" in llm_mock.call_args.args[1]
