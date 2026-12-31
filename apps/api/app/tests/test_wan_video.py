import os
import uuid
import numpy as np
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.agents.scene import SceneAgent
from app.core.model_manager import ModelManager
from app.core.model_registry import ModelRegistry
from app.core.model_router import ModelRouter
from app.services.visual_dna_service import VisualDNAService
from app.services.wan_service import (
    WanVideoService,
    resolve_dimensions,
    sanitize_video_prompt,
    snap_num_frames,
)
from app.workflows.content_pipeline import ContentPipeline
from app.workflows.workflow_context import WorkflowContext
from app.workflows.workflow_state import WorkflowState
from app.db.database import AsyncSessionLocal
from app.db.models import Content as DBContent, Asset as DBAsset


def test_wan_dimensions_and_frame_snapping():
    w, h = resolve_dimensions("9:16", high_res=False)
    assert (w, h) == (480, 832)
    assert w % 32 == 0 and h % 32 == 0

    w_hd, h_hd = resolve_dimensions("16:9", high_res=True)
    assert (w_hd, h_hd) == (1280, 704)
    assert w_hd % 32 == 0 and h_hd % 32 == 0

    for dur in (1.0, 2.5, 5.0, 8.0):
        frames = snap_num_frames(dur, fps=16, max_frames=81)
        assert 17 <= frames <= 81
        assert (frames - 1) % 4 == 0


def test_wan_registry_and_router_configuration():
    registry = ModelRegistry.for_5090()
    spec = registry.get("wan-2.2")
    assert spec.provider == "torch"
    assert spec.stage == "video"
    assert spec.unload_after_use is True

    router = ModelRouter.for_profile("5090")
    assert router.route("video", overrides={"video": "wan-2.2"}) == "wan-2.2"


def test_wan_prompt_sanitizer_and_style_pack_matching():
    raw = "Cinematic split-screen comparison, Oxford library vs Aztec warrior, VS badge between them, 8k resolution, 16:9"
    cleaned = sanitize_video_prompt(raw, aspect_ratio="9:16")
    assert "split-screen" not in cleaned.lower()
    assert "vs badge" not in cleaned.lower()
    assert "16:9" not in cleaned
    assert "8k resolution" not in cleaned.lower()
    assert "camera push-in" in cleaned.lower()
    assert "vertical framing" in cleaned.lower()

    assert VisualDNAService.choose_style_pack("Oxford vs The Aztecs") == "cinematic_documentary"
    assert VisualDNAService.choose_style_pack("How AI Agents Automate Coding") == "dark_tech_cyberpunk"
    assert VisualDNAService.choose_style_pack("Oxford vs The Aztecs", requested_pack="retro_analog_35mm") == "retro_analog_35mm"


@pytest.mark.asyncio
async def test_scene_agent_passes_platform_and_video_guidance():
    agent = SceneAgent(model="qwen3.8:27b")
    mock_response = {
        "scenes": [
            {
                "scene_number": 1,
                "duration": 4.0,
                "narration": "Test",
                "visual_description": "Eagle warrior on temple steps",
                "visual_prompt": "Low-angle slow dolly-in on an eagle warrior on temple steps, cloak swaying in wind",
                "onscreen_text": "Oxford vs Aztecs",
                "transition": "none",
                "sound_effect": "whoosh",
            }
        ]
    }
    with patch.object(agent, "run", new_callable=AsyncMock, return_value=mock_response) as mock_run:
        plan = await agent.plan_scenes({"hook": "Test"}, platform="Shorts", visual_style="cinematic_documentary")

    assert len(plan.scenes) == 1
    sys_prompt, usr_prompt = mock_run.call_args.args[:2]
    assert "text-to-video" in sys_prompt.lower()
    assert "3.5 to 5.0 seconds" in sys_prompt
    assert "vertical 9:16" in usr_prompt
    assert "cinematic_documentary" in usr_prompt


@pytest.mark.asyncio
async def test_wan_service_generate_with_mocked_pipeline(tmp_path):
    service = WanVideoService()
    service.output_dir = tmp_path

    with pytest.raises(ValueError, match="must not be empty"):
        await service.generate("   ")

    fake_frames = np.zeros((17, 64, 64, 3), dtype=np.float32)

    def fake_generate_sync(prompt, width, height, num_frames, seed, negative_prompt, output_path):
        assert width == 480 and height == 832
        assert num_frames == 81
        output_path.write_bytes(b"FAKE_WAN_MP4_DATA")
        return output_path

    with patch.object(service, "_generate_sync", side_effect=fake_generate_sync):
        res = await service.generate("A neon futuristic city in rain", duration=5.0, aspect_ratio="9:16")

    assert os.path.exists(res["path"])
    assert res["width"] == 480
    assert res["height"] == 832
    assert res["num_frames"] == 81
    assert res["aspect_ratio"] == "9:16"


@pytest.mark.asyncio
async def test_content_pipeline_routes_wan_render_step(tmp_path):
    async with AsyncSessionLocal() as db:
        content = DBContent(
            title="Wan Pipeline Render Test",
            content_type="Shorts",
            platform="Shorts",
            status=WorkflowState.ASSETS.value,
        )
        db.add(content)
        await db.commit()
        await db.refresh(content)
        content_id = content.id

        ctx = WorkflowContext(
            content_id=content_id,
            title=content.title,
            platform="Shorts",
        )
        ctx.current_state = WorkflowState.ASSETS

        scene_img = tmp_path / "scene1.jpg"
        scene_img.write_bytes(b"IMG")
        scene_aud = tmp_path / "scene1.mp3"
        scene_aud.write_bytes(b"AUD")

        ctx.scene_assets[1] = {
            "scene_id": uuid.uuid4(),
            "duration": 4.0,
            "onscreen_text": "Hello Wan",
            "narration": "Hello Wan narration",
            "visual_prompt": "Glowing neural network in dark studio",
            "image_path": str(scene_img),
            "audio_path": str(scene_aud),
        }
        ctx.model_overrides = {"video": "wan-2.2"}

        raw_mp4 = tmp_path / "wan_raw.mp4"
        raw_mp4.write_bytes(b"RAW_WAN_MP4")
        muxed_mp4 = tmp_path / "wan_muxed.mp4"
        muxed_mp4.write_bytes(b"MUXED_WAN_MP4")
        final_mp4 = tmp_path / "wan_final.mp4"
        final_mp4.write_bytes(b"FINAL_WAN_MP4")

        pipeline = ContentPipeline(
            model_manager=ModelManager.for_profile("5090"),
            model_router=ModelRouter.for_profile("5090"),
        )
        mock_wan = MagicMock()
        mock_wan.model_id = "Wan-AI/Wan2.2-TI2V-5B-Diffusers"
        mock_wan.generate = AsyncMock(return_value={"path": str(raw_mp4), "duration": 4.0})
        mock_wan.unload = MagicMock()

        try:
            with (
                patch("app.workflows.content_pipeline.WanVideoService", return_value=mock_wan),
                patch("app.services.video_service.VideoService.mux_audio", return_value=str(muxed_mp4)) as mock_mux,
                patch("app.agents.video.VideoAgent.assemble_final", new_callable=AsyncMock, return_value=str(final_mp4)),
                patch.object(pipeline, "_generate_render_thumbnails", new_callable=AsyncMock),
            ):
                await pipeline._run_render_step(ctx, db)

            mock_wan.generate.assert_awaited_once()
            mock_mux.assert_called_once()
            mock_wan.unload.assert_called_once()
            assert ctx.final_video_path == str(final_mp4)

            asset = await db.get(DBAsset, ctx.final_video_asset_id)
            assert asset is not None
            assert asset.provider == "wan-diffusers"
            assert asset.model == "Wan-AI/Wan2.2-TI2V-5B-Diffusers"
        finally:
            from sqlalchemy import delete
            from app.db.models import AgentRun, PipelineRun
            await db.execute(delete(DBAsset).where(DBAsset.content_id == content_id))
            await db.execute(delete(AgentRun).where(AgentRun.content_id == content_id))
            await db.execute(delete(PipelineRun).where(PipelineRun.content_id == content_id))
            await db.execute(delete(DBContent).where(DBContent.id == content_id))
            await db.commit()


def test_animated_and_realistic_style_selection_and_decoration():
    # Auto-detects 2D animation from user description even when title has no animation keywords
    assert (
        VisualDNAService.choose_style_pack(
            "How aeroplanes work ?",
            description="Create an animated video explaining the same",
        )
        == "animated_explainer_2d"
    )
    # 3D animated request selects stylized 3D cutaway pack
    assert (
        VisualDNAService.choose_style_pack(
            "How jet engines work",
            description="Create a 3D animated cutaway explainer",
        )
        == "animated_3d_pixar"
    )
    # Realistic requests still route to realistic packs
    assert (
        VisualDNAService.choose_style_pack(
            "How aeroplanes work ?",
            description="Create a realistic documentary video",
        )
        == "cinematic_documentary"
    )
    # Explicit override always wins in either direction
    assert (
        VisualDNAService.choose_style_pack(
            "How aeroplanes work ?",
            requested_pack="cinematic_documentary",
            description="Create an animated video",
        )
        == "cinematic_documentary"
    )

    anim_dna = VisualDNAService.decorate_prompt(
        "Airflow streamlines sweeping over an aircraft wing cutaway",
        style_pack_name="animated_explainer_2d",
    )
    assert "2d" in anim_dna["positive_prompt"].lower()
    assert "photorealistic" in anim_dna["negative_prompt"].lower()
    assert "cartoon" not in anim_dna["negative_prompt"].lower()

    real_dna = VisualDNAService.decorate_prompt(
        "Commercial jet climbing through sunset clouds",
        style_pack_name="cinematic_documentary",
    )
    assert "photorealistic" in real_dna["positive_prompt"].lower()
    assert "cartoon" in real_dna["negative_prompt"].lower()


@pytest.mark.asyncio
async def test_scene_agent_propagates_topic_description_and_strategy():
    agent = SceneAgent(model="qwen3.8:27b")
    mock_response = {
        "scenes": [
            {
                "scene_number": 1,
                "duration": 4.0,
                "narration": "Wings push air down.",
                "visual_description": "Animated wing cross-section",
                "visual_prompt": "Smooth slow dolly-in toward a 2D vector wing cutaway with glowing airflow streamlines",
                "onscreen_text": "How wings lift",
                "transition": "none",
                "sound_effect": "whoosh",
            }
        ]
    }
    with patch.object(agent, "run", new_callable=AsyncMock, return_value=mock_response) as mock_run:
        await agent.plan_scenes(
            script_data={"hook": "Wings push air down."},
            platform="Shorts",
            visual_style="animated_explainer_2d",
            topic="How aeroplanes work ?",
            description="Create an animated video explaining the same",
            strategy_data={
                "content_angle": "Visual aerodynamics breakdown",
                "format_guidelines": ["Use clean 2D cutaway diagrams"],
            },
        )
    _, usr_prompt = mock_run.call_args.args[:2]
    assert "How aeroplanes work ?" in usr_prompt
    assert "Create an animated video explaining the same" in usr_prompt
    assert "Visual aerodynamics breakdown" in usr_prompt
    assert "Use clean 2D cutaway diagrams" in usr_prompt
    assert "animated_explainer_2d" in usr_prompt


def test_wan_scene_cooldown_env_parsing(monkeypatch):
    monkeypatch.delenv("WAN_SCENE_COOLDOWN_SECONDS", raising=False)
    svc_default = WanVideoService()
    assert svc_default.scene_cooldown_seconds == 30.0

    monkeypatch.setenv("WAN_SCENE_COOLDOWN_SECONDS", "12")
    svc = WanVideoService()
    assert svc.scene_cooldown_seconds == 12.0

    monkeypatch.setenv("WAN_SCENE_COOLDOWN_SECONDS", "-5")
    svc_clamped = WanVideoService()
    assert svc_clamped.scene_cooldown_seconds == 0.0


def test_wan_prompt_sanitizer_strips_contradictory_style_terms():
    realistic_clean = sanitize_video_prompt(
        "Static hold, minimal 2D flat-design animated illustration, hilltop fort, no photorealism",
        aspect_ratio="9:16",
        is_animated=False,
    )
    assert "2d flat-design" not in realistic_clean.lower()
    assert "no photorealism" not in realistic_clean.lower()
    assert "static hold" not in realistic_clean.lower()

    animated_clean = sanitize_video_prompt(
        "Live-action film shot, 35mm film grain, aircraft wing cutaway, photorealistic",
        aspect_ratio="9:16",
        is_animated=True,
    )
    assert "photorealistic" not in animated_clean.lower()
    assert "live-action" not in animated_clean.lower()
    assert "35mm film" not in animated_clean.lower()

    exposure_clean = sanitize_video_prompt(
        "Runner ascending mountain ridge, deep crushed black surrounds all, void-black shadows, near-silhouette",
        aspect_ratio="9:16",
        is_animated=False,
    )
    assert "crushed black" not in exposure_clean.lower()
    assert "void-black" not in exposure_clean.lower()
    assert "near-silhouette" not in exposure_clean.lower()


@pytest.mark.asyncio
async def test_quote_reel_typography_music_and_mux_e2e(tmp_path):
    import subprocess
    from app.quality.evaluator import QualityAgent, run_ffprobe_inspection
    from app.services.kinetic_subtitle_service import KineticSubtitleService
    from app.services.video_service import VideoService, resolve_background_music, resolve_ffmpeg_exe

    assert (
        VisualDNAService.choose_style_pack("Warrior discipline", reel_format="quote_reel")
        == "cinematic_documentary"
    )
    assert (
        VisualDNAService.choose_style_pack("Stoic discipline", reel_format="quote_reel")
        == "dark_monochrome_epic"
    )

    ass_path = tmp_path / "quote.ass"
    KineticSubtitleService.generate_minimal_quote_ass(
        "If not you, then who?\nIf not now, then when?",
        duration=4.0,
        output_path=str(ass_path),
        brand_handle="EIGHTFOLDSAGE",
    )
    ass_text = ass_path.read_text(encoding="utf-8")
    assert "IF NOT YOU, THEN WHO?" in ass_text
    assert "IF NOT NOW, THEN WHEN?" in ass_text
    assert "E I G H T F O L D S A G E" in ass_text
    assert "Style: Quote" in ass_text and ",5,90,90,40,1" in ass_text

    author_ass_path = tmp_path / "quote_author.ass"
    KineticSubtitleService.generate_minimal_quote_ass(
        "Courage is grace\nunder pressure.\n— ERNEST HEMINGWAY",
        duration=4.0,
        output_path=str(author_ass_path),
    )
    author_ass = author_ass_path.read_text(encoding="utf-8")
    assert "COURAGE IS GRACE\\NUNDER PRESSURE." in author_ass
    assert "Style: QuoteAuthor,Georgia,22," in author_ass
    assert ",0,1,0,0,100,100," in author_ass
    assert r"{\rQuoteAuthor}— Ernest Hemingway" in author_ass

    bgm_wav = resolve_background_music(
        music_dir=str(tmp_path / "empty_music"),
        duration=3.0,
        generate_fallback_pulse=True,
    )
    assert bgm_wav and os.path.exists(bgm_wav)
    try:
        ffmpeg_bin = resolve_ffmpeg_exe()
        in_mp4 = tmp_path / "knight_clip.mp4"
        subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-f", "lavfi", "-i", "color=c=#18181b:s=480x832:d=2",
                "-vcodec", "libx264", "-pix_fmt", "yuv420p",
                str(in_mp4),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        svc = VideoService()
        svc.output_dir = str(tmp_path)
        out_mp4 = svc.mux_audio(
            str(in_mp4),
            audio_path=None,
            duration=3.5,
            text="If not you, then who?\nIf not now, then when?",
            target_size=(1080, 1920),
            caption_style="quote_minimal",
            brand_handle="EIGHTFOLDSAGE",
            background_music_path=bgm_wav,
        )
        assert os.path.exists(out_mp4)
        probe = await run_ffprobe_inspection(out_mp4)
        assert probe["valid"] is True
        assert probe["has_video"] is True
        assert probe["has_audio"] is True
        assert probe["width"] == 1080 and probe["height"] == 1920
        assert 3.1 <= probe["duration"] <= 3.9
    finally:
        if bgm_wav and os.path.exists(bgm_wav):
            os.remove(bgm_wav)


def test_wan_cpu_offload_auto_and_oom_recovery(monkeypatch, tmp_path):
    from pathlib import Path
    from types import SimpleNamespace

    monkeypatch.setenv("WAN_HIGH_RES", "true")
    monkeypatch.delenv("WAN_CPU_OFFLOAD", raising=False)
    assert WanVideoService().cpu_offload is True

    monkeypatch.setenv("WAN_HIGH_RES", "false")
    monkeypatch.setenv("WAN_CPU_OFFLOAD", "auto")
    assert WanVideoService().cpu_offload is False

    monkeypatch.setenv("WAN_HIGH_RES", "true")
    monkeypatch.setenv("WAN_CPU_OFFLOAD", "false")
    svc = WanVideoService()
    assert svc.cpu_offload is False

    call_modes = []
    unload_calls = []
    exported = []

    class FakePipe:
        def __call__(self, **kwargs):
            call_modes.append(svc.cpu_offload)
            if len(call_modes) == 1:
                raise RuntimeError("CUDA error: out of memory")
            return SimpleNamespace(frames=[["frame0", "frame1"]])

    import sys
    fake_diffusers_utils = SimpleNamespace(
        export_to_video=lambda frames, path, fps: (
            exported.append((len(frames), path, fps)),
            Path(path).write_bytes(b"RECOVERED_MP4"),
        )
    )
    monkeypatch.setitem(sys.modules, "diffusers", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "diffusers.utils", fake_diffusers_utils)
    monkeypatch.setattr(svc, "_get_or_load_pipeline", lambda: FakePipe())
    monkeypatch.setattr("app.services.wan_service.unload_wan_pipeline", lambda: unload_calls.append(True))

    out_path = tmp_path / "recovered.mp4"
    import contextlib
    fake_torch = SimpleNamespace(
        Generator=lambda device="cuda": SimpleNamespace(manual_seed=lambda s: MagicMock()),
        cuda=SimpleNamespace(empty_cache=lambda: None, is_available=lambda: False),
        inference_mode=contextlib.nullcontext,
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    result_path = svc._generate_sync(
        prompt="Armored warrior standing in storm",
        width=704,
        height=1280,
        num_frames=81,
        seed=42,
        negative_prompt="blurry",
        output_path=out_path,
    )

    assert result_path == out_path
    assert out_path.read_bytes() == b"RECOVERED_MP4"
    assert call_modes == [False, True]
    assert svc.cpu_offload is True
    assert len(unload_calls) == 1
    assert exported and exported[0][0] == 2


@pytest.mark.asyncio
async def test_visuals_regeneration_deletes_scene_video_and_advances_seed(tmp_path):
    from sqlalchemy import delete
    from sqlalchemy.future import select
    from app.api.v1.pipeline_regeneration import RegenerateBody, regenerate_content
    from app.db.init_db import init_db
    from app.db.models import AgentRun, PipelineJobDB, PipelineRun as DBPipelineRun, Scene as DBScene

    await init_db()
    async with AsyncSessionLocal() as db:
        content = DBContent(
            title="Visual Regen Fresh Seed Test",
            content_type="Shorts",
            platform="Shorts",
            status=WorkflowState.AWAITING_APPROVAL.value,
        )
        db.add(content)
        await db.commit()
        await db.refresh(content)
        content_id = content.id

        run_id = uuid.uuid4()
        run = DBPipelineRun(
            id=run_id,
            content_id=content_id,
            status="completed",
            current_stage=WorkflowState.AWAITING_APPROVAL.value,
            is_current=True,
        )
        db.add(run)
        await db.flush()

        sc1 = DBScene(
            content_id=content_id,
            pipeline_run_id=run_id,
            scene_number=1,
            duration=4.0,
            narration="Shot 1",
            visual_prompt="Armored warrior walking through fog",
            status="completed",
        )
        db.add(sc1)
        await db.flush()

        old_clip = tmp_path / "old_scene_1.mp4"
        old_clip.write_bytes(b"OLD_SCENE_CLIP" * 200)
        old_final = tmp_path / "old_final.mp4"
        old_final.write_bytes(b"OLD_FINAL" * 200)

        a_scene = DBAsset(
            content_id=content_id,
            scene_id=sc1.id,
            pipeline_run_id=run_id,
            asset_type="scene_video",
            path=str(old_clip),
            filename="old_scene_1.mp4",
            mime_type="video/mp4",
            provider="wan-diffusers",
            model="Wan-AI/Wan2.2-TI2V-5B-Diffusers",
            seed=3043,
            status="completed",
        )
        a_final = DBAsset(
            content_id=content_id,
            scene_id=None,
            pipeline_run_id=run_id,
            asset_type="video",
            path=str(old_final),
            filename="old_final.mp4",
            mime_type="video/mp4",
            provider="wan-diffusers",
            model="Wan-AI/Wan2.2-TI2V-5B-Diffusers",
            status="completed",
        )
        db.add_all([a_scene, a_final])
        await db.commit()

        try:
            res = await regenerate_content(
                content_id=content_id,
                body=RegenerateBody(mode="visuals", reason="Want a fresh visual variation"),
                db=db,
            )
            assert res["mode"] == "visuals"
            await db.refresh(content)
            assert (content.metadata_json or {}).get("seed_offset") == 1000
            assert not old_clip.exists()
            assert not old_final.exists()

            remaining = (
                await db.execute(select(DBAsset).filter(DBAsset.pipeline_run_id == run_id))
            ).scalars().all()
            assert remaining == []

            # Verify next Wan render picks up seed_offset=1000 instead of reusing old seed
            ctx = WorkflowContext(
                content_id=content_id,
                title=content.title,
                platform="Shorts",
                pipeline_run_id=run_id,
                seed_offset=1000,
                scene_assets={
                    1: {
                        "scene_id": sc1.id,
                        "duration": 4.0,
                        "narration": "Shot 1",
                        "visual_prompt": "Armored warrior walking through fog",
                        "image_path": None,
                        "audio_path": None,
                    }
                },
            )
            mock_wan = MagicMock()
            mock_wan.model_id = "Wan-AI/Wan2.2-TI2V-5B-Diffusers"
            mock_wan.scene_cooldown_seconds = 0
            mock_wan.generate = AsyncMock(return_value={"path": str(tmp_path / "new_sc1.mp4"), "width": 480, "height": 832})
            mock_wan.unload = MagicMock()
            (tmp_path / "new_sc1.mp4").write_bytes(b"NEW_SCENE" * 200)
            muxed = tmp_path / "muxed.mp4"
            muxed.write_bytes(b"MUXED" * 200)
            final_mp4 = tmp_path / "final.mp4"
            final_mp4.write_bytes(b"FINAL" * 200)

            pipeline = ContentPipeline(
                model_manager=ModelManager.for_profile("5090"),
                model_router=ModelRouter.for_profile("5090"),
            )
            with (
                patch("app.workflows.content_pipeline.WanVideoService", return_value=mock_wan),
                patch("app.services.video_service.VideoService.mux_audio", return_value=str(muxed)),
                patch("app.agents.video.VideoAgent.assemble_final", new_callable=AsyncMock, return_value=str(final_mp4)),
                patch.object(pipeline, "_generate_render_thumbnails", new_callable=AsyncMock),
            ):
                await pipeline._run_wan_render_step(ctx, db)

            mock_wan.generate.assert_awaited_once()
            used_seed = mock_wan.generate.call_args.kwargs["seed"]
            assert used_seed >= 1000
        finally:
            await db.execute(delete(AgentRun).where(AgentRun.content_id == content_id))
            await db.execute(delete(DBAsset).where(DBAsset.content_id == content_id))
            await db.execute(delete(DBScene).where(DBScene.content_id == content_id))
            await db.execute(delete(PipelineJobDB).where(PipelineJobDB.content_id == content_id))
            await db.execute(delete(DBPipelineRun).where(DBPipelineRun.content_id == content_id))
            await db.execute(delete(DBContent).where(DBContent.id == content_id))
            await db.commit()


@pytest.mark.asyncio
async def test_subject_first_prompt_focus_and_visual_literal_lock():
    from app.agents.script import ScriptAgent

    assert VisualDNAService.is_visual_scene_request("Space shuttle entering the moon's orbit") is True
    assert VisualDNAService.is_visual_scene_request("Shivaji Maharaj on a horse with his soldiers") is True
    assert VisualDNAService.is_visual_scene_request("How aeroplanes work ?") is False
    assert VisualDNAService.is_visual_scene_request("Oxford vs The Aztecs") is False

    base = "Armored medieval knights standing in heavy rain on a muddy battlefield, slow camera push-in"
    dna = VisualDNAService.decorate_prompt(base, style_pack_name="cinematic_documentary")
    assert dna["positive_prompt"].startswith("Armored medieval knights")

    bloated = (
        "Hard cut to Armored knights marching in rain through mud puddles, "
        + ", ".join([f"detail descriptor {i}" for i in range(45)])
    )
    sanitized = sanitize_video_prompt(bloated, aspect_ratio="9:16", is_animated=False)
    assert "hard cut to" not in sanitized.lower()
    assert sanitized.lower().startswith("armored knights marching")
    assert len(sanitized.split()) <= 78

    script_agent = ScriptAgent(model="qwen3.8:27b")
    with patch.object(
        script_agent,
        "run",
        new_callable=AsyncMock,
        return_value={
            "hook": "The space shuttle glides smoothly into lunar orbit.",
            "body": "Moonlight gleams across dark heat-shield tiles.",
            "cta": "",
            "estimated_duration": 10,
        },
    ) as mock_script:
        await script_agent.generate_script(
            research_data={"summary": "Orbital mechanics"},
            platform="Reels",
            topic="Space shuttle entering the moon's orbit",
            target_duration=10,
        )
    _, script_usr = mock_script.call_args.args[:2]
    assert "LITERAL VISUAL SUBJECT LOCK" in script_usr
    assert "AT MOST 12-18 words" in script_usr

    scene_agent = SceneAgent(model="qwen3.8:27b")
    with patch.object(
        scene_agent,
        "run",
        new_callable=AsyncMock,
        return_value={
            "scenes": [
                {
                    "scene_number": 1,
                    "duration": 5.0,
                    "narration": "The space shuttle glides smoothly into lunar orbit.",
                    "visual_description": "Space shuttle orbiting cratered Moon",
                    "visual_prompt": "Space shuttle orbiter gliding silently over cratered Moon horizon in starlit space, slow tracking shot",
                    "onscreen_text": "Lunar Orbit",
                },
                {
                    "scene_number": 2,
                    "duration": 5.0,
                    "narration": "Moonlight gleams across dark heat-shield tiles.",
                    "visual_description": "Close orbit pass over lunar craters",
                    "visual_prompt": "Space shuttle orbiter banks gently above moonlit lunar craters, soft sun rim light",
                    "onscreen_text": "Moonlight on steel",
                },
            ]
        },
    ) as mock_scene:
        plan = await scene_agent.plan_scenes(
            script_data={"hook": "The space shuttle glides smoothly into lunar orbit.", "body": "Moonlight gleams across dark heat-shield tiles.", "cta": ""},
            platform="Reels",
            visual_style="cinematic_documentary",
            topic="Space shuttle entering the moon's orbit",
            target_duration=10,
        )
    _, scene_usr = mock_scene.call_args.args[:2]
    assert "LITERAL VISUAL FIDELITY" in scene_usr
    assert len(plan.scenes) == 2


@pytest.mark.asyncio
async def test_continuous_bgm_across_concatenated_scenes(tmp_path):
    import subprocess
    from app.quality.evaluator import run_ffprobe_inspection
    from app.services.video_service import VideoService, resolve_background_music, resolve_ffmpeg_exe

    ffmpeg_bin = resolve_ffmpeg_exe()
    clip1 = tmp_path / "sc1.mp4"
    clip2 = tmp_path / "sc2.mp4"
    for clip in (clip1, clip2):
        subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-f", "lavfi", "-i", "color=c=#111827:s=480x832:d=2.5",
                "-vcodec", "libx264", "-pix_fmt", "yuv420p",
                str(clip),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    svc = VideoService()
    svc.output_dir = str(tmp_path)
    concat_mp4 = svc.concatenate_videos([str(clip1), str(clip2)])
    bgm_wav = resolve_background_music(
        music_dir=str(tmp_path / "empty_music"),
        duration=5.0,
        generate_fallback_pulse=True,
    )
    assert bgm_wav and os.path.exists(bgm_wav)
    try:
        out_silent = svc.mix_final_background_music(concat_mp4, bgm_wav, has_voice=False)
        probe = await run_ffprobe_inspection(out_silent)
        assert probe["valid"] is True
        assert probe["has_audio"] is True
        assert 4.7 <= probe["duration"] <= 5.3

        # Verify audio is continuous across the 2.5s scene boundary (t=2.0..3.0s not faded out to silence)
        seam_probe = subprocess.run(
            [
                ffmpeg_bin, "-ss", "2.1", "-t", "0.8", "-i", out_silent,
                "-af", "volumedetect", "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert "mean_volume:" in seam_probe.stderr
        assert "mean_volume: -91." not in seam_probe.stderr

        # Verify has_voice=True overlays music cleanly onto voiced clip too
        voiced_clip = tmp_path / "voiced_concat.mp4"
        subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-i", concat_mp4,
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
                "-map", "0:v", "-map", "1:a",
                "-vcodec", "copy", "-acodec", "aac", "-t", "5.0",
                str(voiced_clip),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        out_voiced = svc.mix_final_background_music(str(voiced_clip), bgm_wav, has_voice=True, music_volume=0.2)
        probe_v = await run_ffprobe_inspection(out_voiced)
        assert probe_v["valid"] is True and probe_v["has_audio"] is True
        assert 4.7 <= probe_v["duration"] <= 5.3
    finally:
        if bgm_wav and os.path.exists(bgm_wav):
            os.remove(bgm_wav)


@pytest.mark.asyncio
async def test_quote_reel_strips_social_cta_and_prop_narration_rules():
    from app.agents.script import ScriptAgent

    script_agent = ScriptAgent(model="qwen3.8:27b")
    with patch.object(
        script_agent,
        "run",
        new_callable=AsyncMock,
        return_value={
            "hook": "If not you, then who?",
            "body": "If not now, then when?",
            "cta": "Save this.",
            "estimated_duration": 6,
        },
    ) as mock_script:
        res = await script_agent.generate_script(
            research_data={"summary": "Discipline"},
            platform="Reels",
            topic="Motivational quote with background video of Warriors in rain",
            reel_format="quote_reel",
            target_duration=6,
        )
    _, usr_prompt = mock_script.call_args.args[:2]
    assert "ZERO VOICEOVER, ZERO CTA" in usr_prompt
    assert "never use words like 'blades'" in usr_prompt.lower()
    assert res.cta == ""

    scene_agent = SceneAgent(model="qwen3.8:27b")
    with patch.object(
        scene_agent,
        "run",
        new_callable=AsyncMock,
        return_value={
            "scenes": [
                {
                    "scene_number": 1,
                    "duration": 5.0,
                    "narration": "If not you, then who? If not now, then when?",
                    "visual_description": "Dark knight standing in rain",
                    "visual_prompt": "Monochrome armored knight holding a spear in heavy rain, slow breathing in mist",
                    "onscreen_text": "IF NOT YOU, THEN WHO?\nIF NOT NOW, THEN WHEN?\nSave this.",
                }
            ]
        },
    ):
        plan = await scene_agent.plan_scenes(
            script_data=res.model_dump(),
            platform="Reels",
            visual_style="dark_monochrome_epic",
            topic="Motivational quote",
            reel_format="quote_reel",
            target_duration=5,
        )
    assert "save this" not in (plan.scenes[0].onscreen_text or "").lower()
    assert "IF NOT NOW, THEN WHEN?" in (plan.scenes[0].onscreen_text or "")


@pytest.mark.asyncio
async def test_wan_render_step_pauses_30s_between_scenes(monkeypatch, tmp_path):
    from sqlalchemy import delete
    from app.db.models import AgentRun, PipelineJobDB, PipelineRun as DBPipelineRun, Scene as DBScene

    monkeypatch.delenv("TESTING", raising=False)
    content_id = uuid.uuid4()
    run_id = uuid.uuid4()
    sc1_id = uuid.uuid4()
    sc2_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        content = DBContent(
            id=content_id,
            title="Cooldown verification clip",
            platform="Reels",
            status="draft",
            metadata_json={"enable_voice": False, "enable_music": False, "enable_sfx": False, "enable_text": False},
        )
        run = DBPipelineRun(id=run_id, content_id=content_id, status="running", current_stage="RENDER")
        sc1 = DBScene(id=sc1_id, content_id=content_id, pipeline_run_id=run_id, scene_number=1, duration=4.0, narration="", visual_description="Opening shot", visual_prompt="Shot 1", status="completed")
        sc2 = DBScene(id=sc2_id, content_id=content_id, pipeline_run_id=run_id, scene_number=2, duration=4.0, narration="", visual_description="Closing shot", visual_prompt="Shot 2", status="completed")
        db.add_all([content, run, sc1, sc2])
        await db.commit()

        try:
            ctx = WorkflowContext(
                content_id=content_id,
                title=content.title,
                platform="Reels",
                pipeline_run_id=run_id,
                enable_voice=False,
                enable_music=False,
                enable_sfx=False,
                enable_text=False,
                scene_assets={
                    1: {"scene_id": sc1_id, "duration": 4.0, "narration": "", "visual_prompt": "Shot 1", "image_path": None, "audio_path": None},
                    2: {"scene_id": sc2_id, "duration": 4.0, "narration": "", "visual_prompt": "Shot 2", "image_path": None, "audio_path": None},
                },
            )
            clip1 = tmp_path / "sc1.mp4"
            clip2 = tmp_path / "sc2.mp4"
            muxed = tmp_path / "muxed.mp4"
            final_mp4 = tmp_path / "final.mp4"
            for p in (clip1, clip2, muxed, final_mp4):
                p.write_bytes(b"MP4" * 200)

            mock_wan = MagicMock()
            mock_wan.model_id = "Wan-AI/Wan2.2-TI2V-5B-Diffusers"
            mock_wan.scene_cooldown_seconds = 30.0
            mock_wan.generate = AsyncMock(side_effect=[
                {"path": str(clip1), "width": 480, "height": 832},
                {"path": str(clip2), "width": 480, "height": 832},
            ])
            mock_wan.unload = MagicMock()

            sleep_calls = []

            async def _fake_sleep(secs):
                sleep_calls.append(secs)

            pipeline = ContentPipeline(
                model_manager=ModelManager.for_profile("5090"),
                model_router=ModelRouter.for_profile("5090"),
            )
            with (
                patch("app.workflows.content_pipeline.WanVideoService", return_value=mock_wan),
                patch("app.core.config.settings.ENABLE_RENDERED_SCENE_REVIEW", False),
                patch("app.services.video_service.VideoService.mux_audio", return_value=str(muxed)),
                patch("app.agents.video.VideoAgent.assemble_final", new_callable=AsyncMock, return_value=str(final_mp4)),
                patch.object(pipeline, "_generate_render_thumbnails", new_callable=AsyncMock),
                patch("app.workflows.content_pipeline.asyncio.sleep", side_effect=_fake_sleep),
            ):
                await pipeline._run_wan_render_step(ctx, db)

            assert mock_wan.generate.await_count == 2
            assert sum(sleep_calls) == pytest.approx(30.0)
        finally:
            await db.execute(delete(AgentRun).where(AgentRun.content_id == content_id))
            await db.execute(delete(DBAsset).where(DBAsset.content_id == content_id))
            await db.execute(delete(DBScene).where(DBScene.content_id == content_id))
            await db.execute(delete(PipelineJobDB).where(PipelineJobDB.content_id == content_id))
            await db.execute(delete(DBPipelineRun).where(DBPipelineRun.content_id == content_id))
            await db.execute(delete(DBContent).where(DBContent.id == content_id))
            await db.commit()


@pytest.mark.asyncio
async def test_scene_plan_filters_stray_string_entries_and_retries_schema_errors():
    from app.models.ai_contracts import ScenePlan, validate_ai_response

    # Stray string note alongside valid scene dicts is cleanly filtered out
    parsed = validate_ai_response(
        {
            "scenes": [
                {"scene_number": 1, "duration": 4.5, "narration": "Hold steady", "visual_description": "Climber on ridge", "visual_prompt": "Climber gripping snowy ridge"},
                "scene_number_2_note_typo_ignore",
                {"scene_number": 2, "duration": 4.5, "narration": "Keep climbing", "visual_description": "Climber ascending", "visual_prompt": "Climber cresting sunlit summit"},
            ]
        },
        ScenePlan,
    )
    assert len(parsed.scenes) == 2

    # Completely invalid first payload triggers a clean SceneAgent retry with correction feedback
    agent = SceneAgent(model="qwen3.8:27b")
    responses = [
        {"scenes": ["scene_number_2_note_typo_ignore"]},
        {
            "story_arc": "Climber conquers storm.",
            "scenes": [
                {"scene_number": 1, "duration": 4.5, "narration": "Hold steady", "visual_description": "Storm climber", "visual_prompt": "Climber bracing against wind", "narrative_beat": "hook", "onscreen_text": "HOLD STEADY"},
                {"scene_number": 2, "duration": 4.5, "narration": "Keep climbing", "visual_description": "Summit push", "visual_prompt": "Climber reaching bright summit", "narrative_beat": "payoff", "onscreen_text": "KEEP CLIMBING"},
            ],
        },
    ]
    with patch.object(agent, "run", new_callable=AsyncMock, side_effect=responses) as mock_run:
        plan = await agent.plan_scenes(
            script_data={"hook": "Hold steady", "body": "Keep climbing", "cta": ""},
            platform="Reels",
            reel_format="quote_reel",
            target_duration=9,
        )
    assert mock_run.await_count == 2
    assert len(plan.scenes) == 2
