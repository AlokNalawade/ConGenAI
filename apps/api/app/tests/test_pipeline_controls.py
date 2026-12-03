import asyncio
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.agents.scene import SceneAgent
from app.agents.script import ScriptAgent
from app.core.model_manager import ModelManager
from app.core.model_router import ModelRouter
from app.db.database import AsyncSessionLocal
from app.db.init_db import init_db
from app.db.models import (
    AgentRun,
    Asset as DBAsset,
    Content as DBContent,
    PipelineJobDB,
    PipelineRun as DBPipelineRun,
    Research as DBResearch,
    Scene as DBScene,
    Script as DBScript,
)
from app.main import app
from app.models.ai_contracts import ResearchResult
from app.services.wan_service import WanVideoService
from app.workflows.cancellation import (
    PipelineCancelledError,
    clear_cancellation,
    request_pipeline_cancellation,
)
from app.workflows.content_pipeline import ContentPipeline
from app.workflows.workflow_state import WorkflowState


@pytest.mark.asyncio
async def test_cancel_endpoint_halts_pipeline_mid_stage():
    await init_db()
    async with AsyncSessionLocal() as db:
        content = DBContent(
            title="Cancellable Pipeline Job",
            description="Test immediate stop mid-pipeline",
            content_type="Educational",
            platform="Shorts",
            target_duration=10,
            status=WorkflowState.IDEA.value,
        )
        db.add(content)
        await db.commit()
        await db.refresh(content)
        content_id = content.id

        run_id = uuid.uuid4()
        db_run = DBPipelineRun(
            id=run_id,
            content_id=content_id,
            status="queued",
            current_stage="INIT",
            is_current=True,
        )
        db.add(db_run)
        await db.flush()

        job_id = f"job_{uuid.uuid4().hex[:8]}"
        db_job = PipelineJobDB(
            id=job_id,
            content_id=content_id,
            status="running",
            current_stage="RESEARCH",
            pipeline_run_id=run_id,
        )
        db.add(db_job)
        await db.commit()

        pipeline = ContentPipeline(
            model_manager=ModelManager.for_profile("5090"),
            model_router=ModelRouter.for_profile("5090"),
        )

        async def _research_and_trigger_kill(ctx, session):
            ctx.research = ResearchResult(summary="Facts", key_points=["A"])
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                resp = await client.post(f"/api/v1/content/{content_id}/cancel")
                assert resp.status_code == 200
                payload = resp.json()
                assert payload["status"] == "cancelled"
                assert job_id in payload["cancelled_jobs"]

        try:
            with (
                patch.object(pipeline, "_run_research_step", side_effect=_research_and_trigger_kill),
                patch.object(pipeline, "_run_strategy_step", new_callable=AsyncMock) as mock_strategy,
            ):
                with pytest.raises(PipelineCancelledError):
                    await pipeline.run(
                        content_id=content_id,
                        db=db,
                        resume=False,
                        pipeline_run_id=run_id,
                        raise_on_failure=True,
                    )
                mock_strategy.assert_not_awaited()

            await db.refresh(content)
            await db.refresh(db_job)
            await db.refresh(db_run)
            assert content.status == WorkflowState.CANCELLED.value
            assert db_job.status == "cancelled"
            assert db_run.status == "cancelled"
        finally:
            await clear_cancellation(str(content_id))
            await db.execute(delete(AgentRun).where(AgentRun.content_id == content_id))
            await db.execute(delete(DBResearch).where(DBResearch.content_id == content_id))
            await db.execute(delete(PipelineJobDB).where(PipelineJobDB.content_id == content_id))
            await db.execute(delete(DBPipelineRun).where(DBPipelineRun.content_id == content_id))
            await db.execute(delete(DBContent).where(DBContent.id == content_id))
            await db.commit()


def test_wan_step_callback_interrupts_and_unloads(monkeypatch, tmp_path):
    svc = WanVideoService()
    unload_calls = []

    class FakeInterruptPipe:
        def __init__(self):
            self._interrupt = False

        def __call__(
            self,
            prompt=None,
            negative_prompt=None,
            width=480,
            height=832,
            num_frames=81,
            num_inference_steps=20,
            guidance_scale=5.0,
            generator=None,
            callback_on_step_end=None,
        ):
            assert callback_on_step_end is not None
            callback_on_step_end(self, 0, None, {})
            return SimpleNamespace(frames=[["frame0"]])

    fake_pipe = FakeInterruptPipe()
    monkeypatch.setitem(sys.modules, "diffusers", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "diffusers.utils", SimpleNamespace(export_to_video=lambda *a, **k: None))
    monkeypatch.setattr(svc, "_get_or_load_pipeline", lambda: fake_pipe)
    monkeypatch.setattr("app.services.wan_service.unload_wan_pipeline", lambda: unload_calls.append(True))

    checks = [False, False, True]
    svc._cancel_check = lambda: checks.pop(0) if checks else True
    svc._cancel_event = None

    with patch("torch.Generator") as mock_gen, patch("torch.cuda.empty_cache"):
        mock_gen.return_value.manual_seed.return_value = MagicMock()
        with pytest.raises(PipelineCancelledError):
            svc._generate_sync(
                prompt="Armored warrior in mist",
                width=480,
                height=832,
                num_frames=81,
                seed=42,
                negative_prompt="blurry",
                output_path=tmp_path / "aborted.mp4",
            )

    assert fake_pipe._interrupt is True
    assert len(unload_calls) == 1


@pytest.mark.asyncio
async def test_target_duration_5s_and_10s_planning_and_normalization():
    script_agent = ScriptAgent(model="qwen3.8:27b")
    with patch.object(
        script_agent,
        "run",
        new_callable=AsyncMock,
        return_value={
            "hook": "Discipline beats motivation every single morning.",
            "body": "Keep showing up.",
            "cta": "Follow.",
            "estimated_duration": 30,
        },
    ) as mock_script_run:
        script_5s = await script_agent.generate_script(
            research_data={"summary": "Habit consistency"},
            platform="Reels",
            topic="Discipline",
            target_duration=5,
        )
    assert script_5s.estimated_duration == 5
    _, usr_prompt_5s = mock_script_run.call_args.args[:2]
    assert "STRICT TARGET DURATION OVERRIDE: 5 SECONDS" in usr_prompt_5s

    # Even if LLM proposes 4 scenes totaling 16s for a 5s reel, normalizer merges down to 1 scene x 5.0s cleanly
    scene_agent = SceneAgent(model="qwen3.8:27b")
    oversized_scenes = {
        "scenes": [
            {"scene_number": 1, "duration": 4.0, "narration": "Discipline beats", "visual_description": "A", "visual_prompt": "Slow dolly-in on warrior", "onscreen_text": "Discipline"},
            {"scene_number": 2, "duration": 4.0, "narration": "motivation", "visual_description": "B", "visual_prompt": "Misty battlefield dawn", "onscreen_text": ""},
            {"scene_number": 3, "duration": 4.0, "narration": "every single morning.", "visual_description": "C", "visual_prompt": "Steel helmet close-up", "onscreen_text": ""},
            {"scene_number": 4, "duration": 4.0, "narration": "Keep showing up. Follow.", "visual_description": "D", "visual_prompt": "Banner waving in fog", "onscreen_text": ""},
        ]
    }
    script_dict = script_5s.model_dump()
    with patch.object(scene_agent, "run", new_callable=AsyncMock, return_value=oversized_scenes):
        plan_5s = await scene_agent.plan_scenes(
            script_data=script_dict,
            platform="Reels",
            visual_style="dark_monochrome_epic",
            topic="Discipline",
            target_duration=5,
        )
    assert len(plan_5s.scenes) == 1
    assert plan_5s.scenes[0].duration == 5.0

    with patch.object(scene_agent, "run", new_callable=AsyncMock, return_value=oversized_scenes):
        plan_10s = await scene_agent.plan_scenes(
            script_data=script_dict,
            platform="Reels",
            visual_style="dark_monochrome_epic",
            topic="Discipline",
            target_duration=10,
        )
    assert len(plan_10s.scenes) == 2
    assert round(sum(s.duration for s in plan_10s.scenes), 1) == 10.0
    assert all(s.duration <= 5.0 for s in plan_10s.scenes)


@pytest.mark.asyncio
async def test_delete_content_and_videos_removes_db_and_disk_files(tmp_path, monkeypatch):
    import os
    from sqlalchemy.future import select
    from app.core.config import settings

    await init_db()
    monkeypatch.setattr(type(settings), "ASSETS_DIR", property(lambda self: str(tmp_path)))

    videos_dir = tmp_path / "videos"
    wan_dir = videos_dir / "wan"
    thumbs_dir = tmp_path / "thumbnails"
    music_dir = tmp_path / "music"
    for d in (wan_dir, thumbs_dir, music_dir):
        d.mkdir(parents=True, exist_ok=True)

    final_vid = videos_dir / "final_clip.mp4"
    scene_vid = wan_dir / "wan_scene_1.mp4"
    thumb_img = thumbs_dir / "thumb_1.jpg"
    user_music = music_dir / "custom_track.mp3"
    orphan_vid = wan_dir / "orphan_unmuxed.mp4"
    for f in (final_vid, scene_vid, thumb_img, user_music, orphan_vid):
        f.write_bytes(b"test-bytes")

    async with AsyncSessionLocal() as db:
        content = DBContent(
            title="Delete Me Reel",
            description="Verify DB and disk cleanup",
            content_type="Quote Reel",
            platform="Reels",
            status="awaiting_approval",
        )
        db.add(content)
        await db.commit()
        await db.refresh(content)
        cid = content.id

        run = DBPipelineRun(content_id=cid, status="completed", current_stage="DONE", is_current=True)
        db.add(run)
        await db.flush()
        db.add(PipelineJobDB(id=f"job_{uuid.uuid4().hex[:8]}", content_id=cid, status="completed", current_stage="DONE", pipeline_run_id=run.id))
        db.add(DBResearch(content_id=cid, pipeline_run_id=run.id, summary="Research summary"))
        db.add(DBScript(content_id=cid, pipeline_run_id=run.id, hook="Hook", body="Body", cta="CTA"))
        scene = DBScene(content_id=cid, pipeline_run_id=run.id, scene_number=1, narration="Line", visual_prompt="Prompt", duration=5.0)
        db.add(scene)
        await db.flush()
        db.add(AgentRun(content_id=cid, pipeline_run_id=run.id, stage="RENDER", agent="WanVideoAgent", status="completed"))
        db.add(DBAsset(content_id=cid, scene_id=scene.id, pipeline_run_id=run.id, asset_type="scene_video", path=str(scene_vid), metadata_json={"preview_thumbnail": str(thumb_img)}))
        db.add(DBAsset(content_id=cid, pipeline_run_id=run.id, asset_type="video", path=str(final_vid)))
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        del_resp = await client.delete(f"/api/v1/content/{cid}")
        assert del_resp.status_code == 200
        payload = del_resp.json()
        assert payload["ok"] is True
        assert payload["deleted_contents"] == 1
        assert payload["deleted_files"] == 3

        get_resp = await client.get(f"/api/v1/content/{cid}")
        assert get_resp.status_code == 404

    assert not final_vid.exists()
    assert not scene_vid.exists()
    assert not thumb_img.exists()
    assert user_music.exists()

    # Now create another video record and test bulk DELETE /api/v1/content/videos (must not collide with UUID route)
    bulk_vid = videos_dir / "bulk_clip.mp4"
    bulk_vid.write_bytes(b"bulk-bytes")
    async with AsyncSessionLocal() as db:
        c2 = DBContent(
            title="Bulk Delete Video",
            description="Bulk video removal",
            content_type="Quote Reel",
            platform="Shorts",
            status="completed",
        )
        db.add(c2)
        await db.commit()
        await db.refresh(c2)
        c2_id = c2.id
        db.add(DBAsset(content_id=c2_id, asset_type="video", path=str(bulk_vid)))
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        bulk_resp = await client.delete("/api/v1/content/videos")
        assert bulk_resp.status_code == 200
        bulk_payload = bulk_resp.json()
        assert bulk_payload["ok"] is True
        assert bulk_payload["deleted_contents"] >= 1
        assert bulk_payload["deleted_files"] >= 2  # bulk_clip.mp4 + orphan_unmuxed.mp4

    assert not bulk_vid.exists()
    assert not orphan_vid.exists()
    assert user_music.exists()

    async with AsyncSessionLocal() as db:
        remaining = (await db.execute(select(DBContent).filter(DBContent.id.in_([cid, c2_id])))).scalars().all()
        assert remaining == []

        # Also test reset_all_data recursive cleanup
        leftover = wan_dir / "leftover_reset.mp4"
        leftover.write_bytes(b"reset")
        headers = {"X-API-Key": settings.ADMIN_API_KEY} if settings.ADMIN_API_KEY else {}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            reset_resp = await client.delete("/api/v1/ideas/reset/", headers=headers)
            assert reset_resp.status_code == 200
        assert not leftover.exists()
        assert user_music.exists()


@pytest.mark.asyncio
async def test_audio_options_and_remix_endpoint(tmp_path, monkeypatch):
    import os
    import subprocess
    from app.core.config import settings
    from app.quality.evaluator import run_ffprobe_inspection
    from app.services.audio_design_service import synthesize_music_wav
    from app.services.video_service import resolve_ffmpeg_exe

    await init_db()
    monkeypatch.setattr(type(settings), "ASSETS_DIR", property(lambda self: str(tmp_path)))

    videos_dir = tmp_path / "videos"
    audio_dir = tmp_path / "audio"
    music_dir = tmp_path / "music"
    for d in (videos_dir, audio_dir, music_dir):
        d.mkdir(parents=True, exist_ok=True)
    (music_dir / "custom_ambient.mp3").write_bytes(b"ID3")

    ffmpeg_bin = resolve_ffmpeg_exe()
    orig_vid = videos_dir / "final_orig_test.mp4"
    subprocess.run(
        [
            ffmpeg_bin, "-y",
            "-f", "lavfi", "-i", "color=c=#0a0a14:s=320x576:d=2.5",
            "-vcodec", "libx264", "-pix_fmt", "yuv420p",
            str(orig_vid),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )

    speech_wav = synthesize_music_wav(duration=1.2, style="dark_pulse")
    monkeypatch.setattr(
        "app.services.tts_service.TTSService.generate_voice",
        AsyncMock(return_value=speech_wav),
    )

    async with AsyncSessionLocal() as db:
        content = DBContent(
            title="Spaceship Near Blackhole",
            description="Sci-fi short",
            content_type="Educational",
            platform="Reels",
            status="awaiting_approval",
            metadata_json={"enable_voice": False, "enable_music": False, "enable_sfx": False},
        )
        db.add(content)
        await db.commit()
        await db.refresh(content)
        cid = content.id

        run = DBPipelineRun(content_id=cid, status="completed", current_stage="DONE", is_current=True)
        db.add(run)
        await db.flush()
        db.add(
            DBScene(
                content_id=cid,
                pipeline_run_id=run.id,
                scene_number=1,
                duration=2.5,
                narration="Your watch still ticks near the horizon.",
                visual_prompt="Dark spaceship approaching glowing accretion disk",
                sound_effect="low mechanical hum, faint console tick, deep sub-bass drone",
            )
        )
        db.add(DBAsset(content_id=cid, pipeline_run_id=run.id, asset_type="video", path=str(orig_vid)))
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        opts_resp = await client.get("/api/v1/content/audio-options")
        assert opts_resp.status_code == 200
        opts = opts_resp.json()
        assert any(s["id"] == "space_ambient" for s in opts["music_styles"])
        assert "custom_ambient.mp3" in opts["custom_tracks"]

        mix_resp = await client.post(
            f"/api/v1/content/{cid}/audio-mix",
            json={
                "enable_voice": True,
                "enable_music": True,
                "enable_sfx": True,
                "music_style": "space_ambient",
                "voice_name": "en-US-ChristopherNeural",
            },
        )
        assert mix_resp.status_code == 200
        mixed = mix_resp.json()
        assert mixed["ok"] is True
        assert mixed["enable_voice"] is True
        assert mixed["enable_music"] is True
        assert mixed["enable_sfx"] is True
        out_path_1 = mixed["video_path"]
        assert os.path.isfile(out_path_1)
        assert not orig_vid.exists()

        probe1 = await run_ffprobe_inspection(out_path_1)
        assert probe1["has_video"] is True
        assert probe1["has_audio"] is True

        # Switch to Realistic SFX only (disable narration & music)
        sfx_resp = await client.post(
            f"/api/v1/content/{cid}/audio-mix",
            json={
                "enable_voice": False,
                "enable_music": False,
                "enable_sfx": True,
                "music_style": "auto",
            },
        )
        assert sfx_resp.status_code == 200
        sfx_data = sfx_resp.json()
        out_path_2 = sfx_data["video_path"]
        assert os.path.isfile(out_path_2)
        assert not os.path.exists(out_path_1)
        probe2 = await run_ffprobe_inspection(out_path_2)
        assert probe2["has_video"] is True
        assert probe2["has_audio"] is True

        # Clean up created test video cleanly via DELETE
        del_resp = await client.delete(f"/api/v1/content/{cid}")
        assert del_resp.status_code == 200
        assert not os.path.exists(out_path_2)


@pytest.mark.asyncio
async def test_optional_onscreen_text_off_by_default_and_remixable(tmp_path, monkeypatch):
    import os
    import subprocess
    from app.core.config import settings
    from app.quality.evaluator import run_ffprobe_inspection
    from app.services.video_service import resolve_ffmpeg_exe
    from app.workflows.workflow_context import WorkflowContext

    # Standard videos default to no burned-in text
    assert WorkflowContext(content_id=uuid.uuid4()).enable_text is False

    await init_db()
    monkeypatch.setattr(type(settings), "ASSETS_DIR", property(lambda self: str(tmp_path)))

    videos_dir = tmp_path / "videos"
    videos_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = resolve_ffmpeg_exe()
    clean_vid = videos_dir / "clean_source.mp4"
    subprocess.run(
        [
            ffmpeg_bin, "-y",
            "-f", "lavfi", "-i", "color=c=#101018:s=320x576:d=2.0",
            "-vcodec", "libx264", "-pix_fmt", "yuv420p",
            str(clean_vid),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )

    async with AsyncSessionLocal() as db:
        content = DBContent(
            title="Clean Space Video",
            description="No captions by default",
            content_type="Educational",
            platform="Reels",
            status="awaiting_approval",
            metadata_json={"enable_voice": False, "enable_music": True, "enable_sfx": True, "enable_text": False},
        )
        db.add(content)
        await db.commit()
        await db.refresh(content)
        cid = content.id

        run = DBPipelineRun(content_id=cid, status="completed", current_stage="DONE", is_current=True)
        db.add(run)
        await db.flush()
        db.add(
            DBScene(
                content_id=cid,
                pipeline_run_id=run.id,
                scene_number=1,
                duration=2.0,
                narration="Silence near the horizon.",
                onscreen_text="Optional Caption Text",
                visual_prompt="Spaceship gliding near black hole",
                sound_effect="deep sub-bass drone",
            )
        )
        db.add(
            DBAsset(
                content_id=cid,
                pipeline_run_id=run.id,
                asset_type="video",
                path=str(clean_vid),
                metadata_json={"has_burned_text": False},
            )
        )
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Default keep text OFF -> stays text-free
        no_text_resp = await client.post(
            f"/api/v1/content/{cid}/audio-mix",
            json={"enable_voice": False, "enable_music": True, "enable_sfx": True, "enable_text": False},
        )
        assert no_text_resp.status_code == 200
        no_text_data = no_text_resp.json()
        assert no_text_data["enable_text"] is False
        assert no_text_data["has_burned_text"] is False
        assert no_text_data["text_removal_requires_regen"] is False

        # 2. Optionally add captions onto the clean video
        add_text_resp = await client.post(
            f"/api/v1/content/{cid}/audio-mix",
            json={"enable_voice": False, "enable_music": True, "enable_sfx": True, "enable_text": True},
        )
        assert add_text_resp.status_code == 200
        add_text_data = add_text_resp.json()
        assert add_text_data["enable_text"] is True
        assert add_text_data["has_burned_text"] is True
        probe = await run_ffprobe_inspection(add_text_data["video_path"])
        assert probe["has_video"] is True and probe["has_audio"] is True

        # Clean up test content
        await client.delete(f"/api/v1/content/{cid}")
