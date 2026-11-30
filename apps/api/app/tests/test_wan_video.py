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
                "narration": "Hook line",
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
                "narration": "Hook line",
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
