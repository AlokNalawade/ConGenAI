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

    import contextlib
    fake_torch = SimpleNamespace(
        Generator=lambda device="cuda": SimpleNamespace(manual_seed=lambda s: MagicMock()),
        cuda=SimpleNamespace(empty_cache=lambda: None, is_available=lambda: False),
        inference_mode=contextlib.nullcontext,
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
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

    # SceneAgent preserves distinct visual beats instead of silently merging mismatched counts;
    # exact-count scenes normalize cleanly to target duration (<=5.0s per clip).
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
        with pytest.raises(ValueError, match="instead of merging scenes"):
            await scene_agent.plan_scenes(
                script_data=script_dict,
                platform="Reels",
                visual_style="dark_monochrome_epic",
                topic="Discipline",
                target_duration=5,
            )

    single_scene = {
        "scenes": [
            {
                "scene_number": 1,
                "duration": 4.0,
                "narration": "Discipline beats motivation every single morning. Keep showing up. Follow.",
                "visual_description": "Armored warrior standing at dawn",
                "visual_prompt": "Armored warrior standing steady in misty battlefield dawn",
                "onscreen_text": "Discipline",
                "narrative_beat": "hook",
            }
        ]
    }
    with patch.object(scene_agent, "run", new_callable=AsyncMock, return_value=single_scene):
        plan_5s = await scene_agent.plan_scenes(
            script_data=script_dict,
            platform="Reels",
            visual_style="dark_monochrome_epic",
            topic="Discipline",
            target_duration=5,
        )
    assert len(plan_5s.scenes) == 1
    assert plan_5s.scenes[0].duration == 5.0

    two_scenes = {
        "scenes": [
            {
                "scene_number": 1,
                "duration": 3.0,
                "narration": "Discipline beats motivation every single morning.",
                "visual_description": "Warrior preparing at dawn",
                "visual_prompt": "Armored warrior gripping sword in misty dawn light",
                "onscreen_text": "Discipline",
                "narrative_beat": "hook",
            },
            {
                "scene_number": 2,
                "duration": 4.0,
                "narration": "Keep showing up. Follow.",
                "visual_description": "Warrior marching forward",
                "visual_prompt": "Armored warrior marching across muddy field at sunrise",
                "onscreen_text": "",
                "narrative_beat": "payoff",
            },
        ]
    }
    with patch.object(scene_agent, "run", new_callable=AsyncMock, return_value=two_scenes):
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


@pytest.mark.asyncio
async def test_hydrate_context_restores_story_arc_beats_and_anchors():
    from app.workflows.workflow_context import WorkflowContext

    await init_db()
    pipeline = ContentPipeline(
        model_manager=ModelManager.for_profile("5090"),
        model_router=ModelRouter.for_profile("5090"),
    )

    async with AsyncSessionLocal() as db:
        content = DBContent(
            title="Black Hole Escape",
            description="Ship escapes black hole gravity",
            content_type="Educational",
            platform="Reels",
            status="failed",
            metadata_json={
                "story_arc": "A stranded ship pushes past event-horizon pull and escapes.",
                "scene_story_meta": {
                    "1": {"narrative_beat": "hook", "continuity_anchor": "matte-white starship"},
                    "2": {"narrative_beat": "context", "continuity_anchor": "matte-white starship"},
                    "3": {"narrative_beat": "escalation", "continuity_anchor": "matte-white starship"},
                    "4": {"narrative_beat": "payoff", "continuity_anchor": "matte-white starship"},
                },
            },
        )
        db.add(content)
        await db.commit()
        await db.refresh(content)
        cid = content.id

        run = DBPipelineRun(content_id=cid, status="failed", current_stage="QUALITY_CHECK", is_current=True)
        db.add(run)
        await db.flush()
        for num in range(1, 5):
            db.add(
                DBScene(
                    content_id=cid,
                    pipeline_run_id=run.id,
                    scene_number=num,
                    duration=5.0,
                    narration=f"Beat {num}",
                    visual_description=f"Scene {num} desc",
                    visual_prompt=f"Distinct visual shot {num}",
                    status="completed",
                )
            )
        await db.commit()

        ctx = WorkflowContext(
            content_id=cid,
            title=content.title,
            pipeline_run_id=run.id,
            strategy_dna=content.metadata_json,
        )
        await pipeline.hydrate_context(ctx, db)
        assert ctx.scene_plan is not None
        assert ctx.scene_plan.story_arc == "A stranded ship pushes past event-horizon pull and escapes."
        assert [s.narrative_beat for s in ctx.scene_plan.scenes] == ["hook", "context", "escalation", "payoff"]
        assert all(s.continuity_anchor == "matte-white starship" for s in ctx.scene_plan.scenes)

        # Verify legacy scenes lacking scene_story_meta also recover cleanly on resume
        ctx_legacy = WorkflowContext(
            content_id=cid,
            title=content.title,
            pipeline_run_id=run.id,
            strategy_dna={},
        )
        await pipeline.hydrate_context(ctx_legacy, db)
        assert ctx_legacy.scene_plan is not None
        assert ctx_legacy.scene_plan.story_arc == "Black Hole Escape"
        assert ctx_legacy.scene_plan.scenes[0].narrative_beat == "hook"
        assert ctx_legacy.scene_plan.scenes[-1].narrative_beat == "payoff"
        assert all(s.continuity_anchor for s in ctx_legacy.scene_plan.scenes)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.delete(f"/api/v1/content/{cid}")


@pytest.mark.asyncio
async def test_live_render_progress_exposed_by_content_api():
    from app.db.models import PipelineJobDB
    from app.workflows.workflow_context import WorkflowContext

    await init_db()
    pipeline = ContentPipeline(
        model_manager=ModelManager.for_profile("5090"),
        model_router=ModelRouter.for_profile("5090"),
    )

    async with AsyncSessionLocal() as db:
        content = DBContent(
            title="Live Progress Check",
            description="Test incremental render progress",
            content_type="Educational",
            platform="Reels",
            status="rendering_video",
        )
        db.add(content)
        await db.commit()
        await db.refresh(content)
        cid = content.id

        run = DBPipelineRun(content_id=cid, status="running", current_stage="RENDER", is_current=True)
        db.add(run)
        await db.flush()

        job = PipelineJobDB(
            id=f"job_prog_{cid.hex[:8]}",
            content_id=cid,
            pipeline_run_id=run.id,
            status="running",
            current_stage="NEW",
            progress_percent=0,
        )
        db.add(job)
        await db.commit()

        ctx = WorkflowContext(content_id=cid, title=content.title, pipeline_run_id=run.id)
        await pipeline._update_job_progress(db, ctx, 52, "RENDER · Scene 2/3 (step 14/28)")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/api/v1/content/")
        assert res.status_code == 200
        rows = [r for r in res.json() if r["id"] == str(cid)]
        assert len(rows) == 1
        assert rows[0]["progress_percent"] == 52
        assert rows[0]["stage_detail"] == "RENDER · Scene 2/3 (step 14/28)"

        await client.delete(f"/api/v1/content/{cid}")


@pytest.mark.asyncio
async def test_quote_reel_anti_cliche_and_avoid_quotes():
    agent = ScriptAgent(model="qwen3.8:27b")
    with patch.object(
        agent,
        "run",
        new_callable=AsyncMock,
        return_value={
            "hook": "Rust settles only on iron left idle.",
            "body": "Keep the edge sharp.",
            "cta": "",
            "estimated_duration": 10,
        },
    ) as mock_run:
        res = await agent.generate_script(
            research_data={"summary": "Resilience under pressure"},
            platform="Reels",
            topic="Warriors waiting in rain",
            reel_format="quote_reel",
            target_duration=10,
            avoid_quotes=["You don't need the world to be ready. / You just need to be."],
        )

    assert res.cta == ""
    _, usr_prompt = mock_run.call_args.args[:2]
    assert mock_run.call_args.kwargs.get("temperature") == 0.85
    assert "ANTI-CLICHE RULE" in usr_prompt
    assert "You don't need the world to be ready." in usr_prompt


@pytest.mark.asyncio
async def test_collect_quotes_filters_cliches_and_feeds_script_agent(monkeypatch):
    from unittest.mock import MagicMock
    from app.core.config import settings
    from app.services.research_collector import collect_quotes

    monkeypatch.setattr(settings, "ALLOW_EXTERNAL_QUOTES", True)

    dummy_payload = {
        "quotes": [
            {"id": 1, "quote": "You don't need the world to be ready.", "author": "AI Bot"},
            {"id": 2, "quote": "He who conquers himself is the mightiest warrior.", "author": "Confucius"},
            {"id": 3, "quote": "Short.", "author": "Too Short"},
        ]
    }
    stoic_payload = [
        {"text": "Difficulties strengthen the mind, as labor does the body.", "author": "Seneca"},
    ]

    async def fake_get(url, params=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = stoic_payload if "stoic-quotes" in url else dummy_payload
        return resp

    mock_client = AsyncMock()
    mock_client.get.side_effect = fake_get
    with patch("app.services.research_collector.httpx.AsyncClient") as client_cls:
        client_cls.return_value.__aenter__.return_value = mock_client
        picked = await collect_quotes(
            "Warriors waiting in rain",
            avoid_quotes=["Difficulties strengthen the mind, as labor does the body."],
            allow_live_network=True,
        )

    texts = [q["quote"] for q in picked]
    assert texts == ["He who conquers himself is the mightiest warrior."]

    agent = ScriptAgent(model="qwen3.8:27b")
    with patch.object(
        agent,
        "run",
        new_callable=AsyncMock,
        return_value={
            "hook": "He who conquers himself",
            "body": "is the mightiest warrior.",
            "cta": "",
            "estimated_duration": 10,
        },
    ) as mock_run:
        await agent.generate_script(
            research_data={"summary": "Warriors"},
            platform="Reels",
            topic="Motivational quote of warriors",
            reel_format="quote_reel",
            target_duration=10,
            candidate_quotes=picked,
        )
    _, prompt = mock_run.call_args.args[:2]
    assert "He who conquers himself is the mightiest warrior." in prompt
    assert "Confucius" in prompt


@pytest.mark.asyncio
async def test_external_research_and_quotes_opt_in_local_only_default(monkeypatch):
    from app.core.config import settings
    from app.services.research_collector import collect_grounded_facts, collect_quotes

    monkeypatch.delenv("TESTING", raising=False)
    monkeypatch.setattr(settings, "ALLOW_EXTERNAL_RESEARCH", False)
    monkeypatch.setattr(settings, "ALLOW_EXTERNAL_QUOTES", False)

    with patch("app.services.research_collector.httpx.AsyncClient") as client_cls:
        facts = await collect_grounded_facts("Aztec Empire", "History of Tenochtitlan")
        quotes = await collect_quotes("Warriors waiting in rain")

    assert facts == []
    assert quotes == []
    client_cls.assert_not_called()


@pytest.mark.asyncio
async def test_quote_reel_retrieves_quotes_once_and_reuses_in_script_step(monkeypatch):
    from unittest.mock import MagicMock
    from app.core.config import settings
    from app.models.ai_contracts import ResearchResult, ScriptResult
    from app.workflows.workflow_context import WorkflowContext

    monkeypatch.setattr(settings, "ALLOW_EXTERNAL_QUOTES", True)

    sample_quotes = [
        {"quote": "Still water runs deeper than any storm.", "author": "Proverb", "source": "dummyjson", "url": "https://dummyjson.com/quotes"}
    ]
    mock_db = AsyncMock()
    mock_db.add = MagicMock()
    pipeline = ContentPipeline(
        model_manager=ModelManager.for_profile("5090"),
        model_router=ModelRouter.for_profile("5090"),
    )
    ctx = WorkflowContext(
        content_id=uuid.uuid4(),
        title="Motivational quote of warriors waiting",
        description="motivational video",
        reel_format="quote_reel",
        target_duration=10,
        enable_voice=False,
    )

    with (
        patch("app.workflows.content_pipeline.update_workflow_state", new_callable=AsyncMock),
        patch.object(pipeline, "_update_job_progress", new_callable=AsyncMock),
        patch.object(pipeline, "_load_recent_quotes", new_callable=AsyncMock, return_value=["Prior quote"]) as mock_load_recent,
        patch.object(pipeline.model_manager, "ensure_loaded", new_callable=AsyncMock),
        patch("app.services.research_collector.collect_grounded_facts", new_callable=AsyncMock, return_value=[]),
        patch("app.services.research_collector.collect_quotes", new_callable=AsyncMock, return_value=sample_quotes) as mock_collect_quotes,
        patch("app.workflows.content_pipeline.ResearchAgent.research_topic", new_callable=AsyncMock, return_value=ResearchResult(summary="Ok", key_points=[])) as mock_research_topic,
        patch("app.workflows.content_pipeline.ScriptAgent.generate_script", new_callable=AsyncMock, return_value=ScriptResult(hook="Still water runs deeper", body="than any storm.", cta="", estimated_duration=10)) as mock_gen_script,
        patch("app.workflows.content_pipeline.AgentTracker", return_value=MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock())),
    ):
        await pipeline._run_research_step(ctx, mock_db)
        await pipeline._run_script_step(ctx, mock_db)

    assert mock_collect_quotes.await_count == 1
    assert mock_load_recent.await_count == 1
    assert "PINNED QUOTE ANCHOR" in mock_research_topic.await_args.kwargs["description"]
    assert "Still water runs deeper than any storm." in mock_research_topic.await_args.kwargs["description"]
    assert mock_gen_script.await_args.kwargs["candidate_quotes"] == sample_quotes
    assert mock_gen_script.await_args.kwargs["avoid_quotes"] == ["Prior quote"]


@pytest.mark.asyncio
async def test_local_curated_quotes_replace_ai_slop_in_local_only_mode():
    from app.services.quote_bank import pick_curated_local_quotes

    curated = pick_curated_local_quotes(
        "A motivational quote with Hanuman video",
        "Realistic Hanuman flying over a sea",
        max_quotes=5,
    )
    assert len(curated) == 5
    assert all(q["source"] == "local-anthology" and q["author"] for q in curated)

    agent = ScriptAgent(model="qwen3.8:27b")
    with patch.object(
        agent,
        "run",
        new_callable=AsyncMock,
        return_value={
            "hook": "The whole world tensed.",
            "body": "One quiet step answered it all.",
            "cta": "",
            "estimated_duration": 5,
        },
    ):
        res = await agent.generate_script(
            research_data={"summary": "Hanuman crossing the sea"},
            platform="Shorts",
            topic="A motivational quote with Hanuman video",
            description="Realistic Hanuman flying over a sea",
            reel_format="quote_reel",
            target_duration=5,
            candidate_quotes=curated,
        )

    assert "whole world tensed" not in res.hook.lower()
    assert f"{res.hook} {res.body}".strip().lower() in curated[0]["quote"].lower() or len(res.hook) >= 5


def test_kinetic_ass_and_mux_audio_preserve_brand_watermark(tmp_path, monkeypatch):
    import os
    import subprocess
    from app.core.config import settings
    from app.services.kinetic_subtitle_service import KineticSubtitleService
    from app.services.video_service import VideoService, resolve_ffmpeg_exe

    ass_kinetic = tmp_path / "kinetic_brand.ass"
    KineticSubtitleService.generate_kinetic_ass(
        "Discipline beats regret.",
        4.0,
        str(ass_kinetic),
        brand_handle="@monkandmuscle",
    )
    content = ass_kinetic.read_text(encoding="utf-8")
    assert "Style: Handle," in content
    assert "@ M O N K A N D M U S C L E" in content
    assert "Discipline" in content

    ass_watermark_only = tmp_path / "watermark_only.ass"
    KineticSubtitleService.generate_kinetic_ass(
        "",
        3.0,
        str(ass_watermark_only),
        brand_handle="@monkandmuscle",
    )
    wm_content = ass_watermark_only.read_text(encoding="utf-8")
    assert "Dialogue:" in wm_content and "@ M O N K A N D M U S C L E" in wm_content

    ass_timeline = tmp_path / "timeline_wm.ass"
    KineticSubtitleService.generate_timeline_ass(
        [{"start_seconds": 0.0, "duration": 2.0, "text": "Stay steady"}],
        str(ass_timeline),
        brand_handle="@monkandmuscle",
    )
    tl_content = ass_timeline.read_text(encoding="utf-8")
    assert "Style: Handle," in tl_content
    assert "@ M O N K A N D M U S C L E" in tl_content

    # End-to-end FFmpeg mux_audio smoke test with kinetic style + watermark only
    monkeypatch.setattr(type(settings), "ASSETS_DIR", property(lambda self: str(tmp_path)))
    ffmpeg_bin = resolve_ffmpeg_exe()
    raw_vid = tmp_path / "raw_scene.mp4"
    subprocess.run(
        [
            ffmpeg_bin, "-y",
            "-f", "lavfi", "-i", "color=c=#181824:s=320x576:d=2.0",
            "-vcodec", "libx264", "-pix_fmt", "yuv420p",
            str(raw_vid),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    vs = VideoService()
    muxed = vs.mux_audio(
        str(raw_vid),
        duration=2.0,
        text=None,
        target_size=(320, 576),
        caption_style="kinetic",
        brand_handle="@monkandmuscle",
    )
    assert os.path.isfile(muxed)


@pytest.mark.asyncio
async def test_channel_audio_text_metadata_inheritance_and_hydration(monkeypatch):
    from app.db.models import Channel as DBChannel
    from app.models.ai_contracts import ScriptResult

    await init_db()
    async with AsyncSessionLocal() as db:
        ch = DBChannel(
            name=f"Monk & Muscle {uuid.uuid4().hex[:6]}",
            niche="Stoic Discipline",
            platform="Reels",
            content_type="Entertainment",
            brand_handle="@monkandmuscle",
            metadata_json={
                "enable_voice": False,
                "enable_music": True,
                "enable_sfx": True,
                "enable_text": True,
                "music_style": "lofi_chill",
                "voice_name": "en-US-AndrewNeural",
            },
        )
        db.add(ch)
        await db.flush()

        content = DBContent(
            channel_id=ch.id,
            title="Morning Silence",
            description="Train while the city sleeps.",
            content_type="Entertainment",
            platform="Reels",
            status="idea",
            metadata_json={},
        )
        db.add(content)
        await db.commit()
        await db.refresh(content)
        cid = content.id

        pipeline = ContentPipeline(
            model_manager=ModelManager.for_profile("5090"),
            model_router=ModelRouter.for_profile("5090"),
        )
        captured = {}

        async def _capture_research(ctx, _db):
            captured["ctx"] = ctx
            raise RuntimeError("stop_after_hydrate")

        monkeypatch.setattr(pipeline, "_run_research_step", _capture_research)
        with pytest.raises(RuntimeError, match="stop_after_hydrate"):
            await pipeline.run(cid, db, resume=False, raise_on_failure=True)

        ctx = captured["ctx"]

    assert ctx.brand_handle == "@monkandmuscle"
    assert ctx.enable_voice is False
    assert ctx.enable_music is True
    assert ctx.enable_sfx is True
    assert ctx.enable_text is True
    assert ctx.music_style == "lofi_chill"
    assert ctx.voice_name == "en-US-AndrewNeural"

    ctx.script = ScriptResult(
        hook="Discipline is choosing the harder right.",
        body="Every morning counts.",
        cta="",
        estimated_duration=6,
    )
    assert (
        ContentPipeline._resolve_scene_display_text(ctx, {"onscreen_text": None, "narration": None}, is_first_scene=True)
        == "Discipline is choosing the harder right."
    )


def test_story_pacing_blueprint_scales_by_reel_size():
    from app.services.story_pacing import build_reel_story_blueprint

    b5 = build_reel_story_blueprint(5)
    b10 = build_reel_story_blueprint(10)
    b15 = build_reel_story_blueprint(15)
    b30 = build_reel_story_blueprint(30)
    b60 = build_reel_story_blueprint(60)

    assert b5.tier == "micro" and b5.target_clips == 1 and b5.beat_sequence == ["hook"]
    assert b10.tier == "compact" and b10.target_clips == 2 and b10.beat_sequence == ["hook", "payoff"]
    assert b15.tier == "punch_arc" and b15.target_clips == 3 and b15.beat_sequence == ["hook", "escalation", "payoff"]
    assert b30.tier == "standard_arc" and b30.target_clips == 6
    assert b60.tier == "extended_arc" and b60.target_clips == 12
    assert b60.midpoint_scene == 7
    assert "MIDPOINT" in b60.strategy_directive
    assert "MIDPOINT TURN" in b60.scene_directive
    assert b5.word_max < b15.word_min < b30.word_min < b60.word_min
    assert b5.quote_word_max <= b60.quote_word_max


@pytest.mark.asyncio
async def test_quote_bank_and_agents_scale_with_reel_duration():
    from app.agents.strategy import StrategyAgent
    from app.services.quote_bank import pick_curated_local_quotes

    short_quotes = pick_curated_local_quotes("Discipline & Focus", target_duration=5, max_quotes=5)
    long_quotes = pick_curated_local_quotes("Discipline & Focus", target_duration=45, max_quotes=5)
    assert len(short_quotes) == 5 and len(long_quotes) == 5
    assert any(len(q["quote"].split()) <= 12 for q in short_quotes)

    strat = StrategyAgent(model="qwen3.8:27b")
    with patch.object(
        strat,
        "run",
        new_callable=AsyncMock,
        return_value={
            "content_angle": "Escalating mastery",
            "target_audience_analysis": "Builders",
            "hook_strategy": "Visual contrast",
            "format_guidelines": ["Show clear progression"],
        },
    ) as mock_strat_run:
        await strat.develop_strategy("Why Empires Collapse", {"summary": "Logistics"}, target_duration=45)
    strat_prompt = mock_strat_run.call_args.args[1]
    assert "EXTENDED MULTI-ACT VIRAL STORY" in strat_prompt
    assert "MIDPOINT REVERSAL" in strat_prompt

    scene_agent = SceneAgent(model="qwen3.8:27b")
    three_scene_quote = {
        "scenes": [
            {"scene_number": 1, "duration": 5.0, "narration": "Silence builds", "visual_description": "A", "visual_prompt": "Runner on misty bridge", "onscreen_text": "SILENCE BUILDS"},
            {"scene_number": 2, "duration": 5.0, "narration": "what noise", "visual_description": "B", "visual_prompt": "Same runner climbing stairs", "onscreen_text": "NO SHORTCUTS"},
            {"scene_number": 3, "duration": 5.0, "narration": "cannot break.", "visual_description": "C", "visual_prompt": "Same runner reaching summit light", "onscreen_text": "WHAT NOISE CANNOT BREAK\n— Marcus Aurelius"},
        ]
    }
    with patch.object(scene_agent, "run", new_callable=AsyncMock, return_value=three_scene_quote) as mock_scene_run:
        await scene_agent.plan_scenes(
            script_data={"hook": "Silence builds", "body": "what noise cannot break.", "cta": ""},
            platform="Reels",
            topic="Discipline Quote",
            reel_format="quote_reel",
            target_duration=15,
        )
    scene_prompt = mock_scene_run.call_args.args[1]
    assert "PROGRESSIVE QUOTE STORYTELLING (3 clips" in scene_prompt


def test_quote_bank_covers_historians_leaders_sages_entrepreneurs_movies():
    from app.services.quote_bank import pick_curated_local_quotes

    for category_query in (
        "Lessons from great historians",
        "Iconic leader and politician courage",
        "Ancient sage wisdom and calm mind",
        "Entrepreneur focus and building wealth",
        "Inspiring movie hero comebacks",
    ):
        quotes = pick_curated_local_quotes(category_query, target_duration=20, max_quotes=5)
        assert len(quotes) == 5
        assert all(q["quote"] and q["author"] for q in quotes)

    diverse_25 = pick_curated_local_quotes("Motivation Stoic Leaders", target_duration=10, max_quotes=25)
    distinct_authors = {q["author"].strip().lower() for q in diverse_25 if q.get("author")}
    assert len(diverse_25) == 25 and len(distinct_authors) >= 20


@pytest.mark.asyncio
async def test_motivation_entertainment_text_only_channel_uses_real_quotes(monkeypatch):
    from app.db.models import Channel as DBChannel

    await init_db()
    async with AsyncSessionLocal() as db:
        ch = DBChannel(
            name=f"Motivation Channel {uuid.uuid4().hex[:6]}",
            niche="Motivation, Stoic Mindset & Discipline",
            platform="Reels",
            content_type="Entertainment",
            brand_handle="@monkandmuscle",
            target_duration=10,
            metadata_json={
                "enable_voice": False,
                "enable_music": True,
                "enable_sfx": True,
                "enable_text": True,
                "reel_format": "standard",
            },
        )
        db.add(ch)
        await db.flush()

        content = DBContent(
            channel_id=ch.id,
            title="The Water Keeps Score",
            description="Runner crosses stone bridge at dawn.",
            content_type="Entertainment",
            platform="Reels",
            target_duration=10,
            status="idea",
            metadata_json={
                "selected_quote": "Waste no more time arguing about what a good man should be. Be one.",
                "selected_author": "Marcus Aurelius",
                "batch_sequence": 1,
            },
        )
        db.add(content)
        await db.commit()
        await db.refresh(content)
        cid = content.id

        pipeline = ContentPipeline(
            model_manager=ModelManager.for_profile("5090"),
            model_router=ModelRouter.for_profile("5090"),
        )
        captured = {}

        async def _stop_at_strategy(ctx, _db):
            captured["ctx"] = ctx
            raise RuntimeError("stop_after_research")

        monkeypatch.setattr(pipeline, "_run_strategy_step", _stop_at_strategy)
        monkeypatch.setattr(
            "app.workflows.content_pipeline.ResearchAgent.research_topic",
            AsyncMock(return_value=ResearchResult(summary="Ok", key_points=[])),
        )
        monkeypatch.setattr(
            "app.workflows.content_pipeline.AgentTracker",
            lambda *a, **kw: MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock()),
        )
        with pytest.raises(RuntimeError, match="stop_after_research"):
            await pipeline.run(cid, db, resume=False, raise_on_failure=True)

        ctx = captured["ctx"]
        assert ctx.reel_format == "quote_reel"
        assert ctx.quotes_fetched is True
        assert ctx.candidate_quotes[0]["quote"] == "Waste no more time arguing about what a good man should be. Be one."
        assert ctx.candidate_quotes[0]["author"] == "Marcus Aurelius"


@pytest.mark.asyncio
async def test_social_caption_generation_and_api_exposure(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.services.social_caption_service import SocialCaptionService

    caption = await SocialCaptionService.generate_caption(
        title="The Fight You Can't Show Anyone",
        selected_quote="Do not take someone's silence as his pride, perhaps he is busy fighting with his self.",
        selected_author="Ali ibn Abi Talib (R.A)",
        brand_handle="@monkandmuscle",
        platform="Reels",
        niche="Motivation, Stoic Mindset & Discipline",
        content_type="Quote Reel",
    )
    assert "Do not take someone's silence as his pride" in caption
    assert "Ali ibn Abi Talib" in caption
    assert "@monkandmuscle" in caption
    assert "#" in caption

    await init_db()
    monkeypatch.setattr(type(settings), "ASSETS_DIR", property(lambda self: str(tmp_path)))
    vid_file = tmp_path / "videos" / "cap_demo.mp4"
    vid_file.parent.mkdir(parents=True, exist_ok=True)
    vid_file.write_bytes(b"placeholder")

    async with AsyncSessionLocal() as db:
        content = DBContent(
            title="Discipline Caption Test",
            description="Daily discipline reel",
            content_type="Quote Reel",
            platform="Reels",
            status="awaiting_approval",
            metadata_json={
                "selected_quote": "Fortune favors the bold.",
                "selected_author": "Virgil",
                "brand_handle": "@monkandmuscle",
            },
        )
        db.add(content)
        await db.flush()
        cid = content.id
        db.add(DBAsset(content_id=cid, asset_type="video", path=str(vid_file), duration=10.0, status="completed"))
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        v_resp = await client.get("/api/v1/content/videos")
        assert v_resp.status_code == 200
        items = [x for x in v_resp.json() if x["id"] == str(cid)]
        assert len(items) == 1
        assert "Fortune favors the bold." in items[0]["social_caption"]
        assert "Virgil" in items[0]["social_caption"]
        assert "@monkandmuscle" in items[0]["social_caption"]

        c_resp = await client.get(f"/api/v1/content/{cid}")
        assert c_resp.status_code == 200
        assert "Fortune favors the bold." in c_resp.json()["social_caption"]
        await client.delete(f"/api/v1/content/{cid}")


def test_quote_author_with_parentheses_and_kinetic_style_are_smaller_and_italic(tmp_path):
    from app.services.kinetic_subtitle_service import KineticSubtitleService

    ass_min = tmp_path / "min_paren_author.ass"
    KineticSubtitleService.generate_minimal_quote_ass(
        "PERHAPS HE IS BUSY FIGHTING WITH HIS SELF\n— Ali ibn Abi Talib (R.A)",
        5.0,
        str(ass_min),
        brand_handle="@monkandmuscle",
    )
    min_txt = ass_min.read_text(encoding="utf-8")
    assert "Style: Quote,Georgia,36," in min_txt
    assert "Style: QuoteAuthor,Georgia,22," in min_txt
    assert r"{\rQuoteAuthor}— Ali Ibn Abi Talib (R.A)" in min_txt

    ass_kin = tmp_path / "kin_author.ass"
    KineticSubtitleService.generate_kinetic_ass(
        "Why do we fall? So we can learn to pick ourselves up.\n— Alfred Pennyworth (Batman Begins)",
        5.0,
        str(ass_kin),
    )
    kin_txt = ass_kin.read_text(encoding="utf-8")
    assert "Style: Default,Inter-Bold,52," in kin_txt
    assert "Style: QuoteAuthor,Georgia,28," in kin_txt
    assert ",QuoteAuthor,,0,0,0,,— Alfred Pennyworth" in kin_txt


def test_anti_hallucination_guards_emoji_word_match_and_clean_prompt_trim():
    from app.models.ai_contracts import Scene, ScenePlan
    from app.services.kinetic_subtitle_service import KineticSubtitleService
    from app.services.story_director import StoryDirectorService
    from app.services.visual_dna_service import STYLE_PACKS

    # 'ai' should match 'AI' but NOT substrings inside 'Again' or 'Train'
    assert KineticSubtitleService.detect_keyword_emoji("AI") == "🤖"
    assert KineticSubtitleService.detect_keyword_emoji("Again") is None
    assert KineticSubtitleService.detect_keyword_emoji("Train") is None
    assert KineticSubtitleService.detect_keyword_emoji("crashed") == "📉"

    neg = STYLE_PACKS["cinematic_documentary"].negative_prompt
    for token in ("extra limbs", "melted faces", "floating objects", "modern cafe umbrella"):
        assert token in neg

    # StoryDirector must trim long visual prompts cleanly without dangling prepositions
    director = StoryDirectorService(model="qwen3.8:27b")
    plan = ScenePlan(
        story_arc="Physician seals a medieval decree.",
        scenes=[
            Scene(scene_number=1, duration=5.0, narration="Line one.", visual_description="A", visual_prompt="One", narrative_beat="hook"),
            Scene(scene_number=2, duration=5.0, narration="Line two.", visual_description="B", visual_prompt="Two", narrative_beat="payoff"),
        ],
    )
    out = {
        "story_arc": "A physician seals a decree in warm oil-lamp light.",
        "scenes": [
            {
                "scene_number": 1,
                "narrative_beat": "hook",
                "cause": "Council meets",
                "action": "Physician leans forward over parchment",
                "state_before": "Blank oak desk with unrolled parchment",
                "state_after": "Physician holds red wax seal above parchment",
                "continuity_anchor": "Elderly medieval physician in dark wool robe, warm amber oil lamp on dark oak desk, parchment",
                "camera_plan": "Slow Steadicam pushing gently forward toward the table through the warm glow of",
                "visual_description": "Physician leans over parchment",
                "visual_prompt": "An elderly medieval physician in a dark wool robe leans carefully over a heavy oak desk holding a heavy iron seal stamp above unrolled parchment",
            },
            {
                "scene_number": 2,
                "narrative_beat": "payoff",
                "cause": "He stamps the decree",
                "action": "Physician presses iron seal flat into wax",
                "state_before": "Physician holds red wax seal above parchment",
                "state_after": "Crimson wax seal pressed onto parchment",
                "continuity_anchor": "Elderly medieval physician in dark wool robe, warm amber oil lamp on dark oak desk, parchment",
                "camera_plan": "Tight medium static frame above the oak table",
                "visual_description": "Crimson seal stamped onto parchment",
                "visual_prompt": "The elderly medieval physician presses the iron stamp firmly into red wax on the parchment, then lifts his hand cleanly",
            },
        ],
    }
    directed = director._apply(plan, out)
    p1_words = directed.scenes[0].visual_prompt.split()
    assert len(p1_words) <= 58
    assert p1_words[-1].lower().strip(",.") not in {"of", "the", "a", "in", "on", "through"}
