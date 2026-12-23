"""Tests for ComfyUI integration, Channel/Idea comfyui_path hierarchy, and Wan TI2V keyframe conditioning."""

import json
import sys
import types
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.db.database import AsyncSessionLocal
from app.db.init_db import init_db
from app.db.models import Channel as DBChannel, Content as DBContent, ContentIdea as DBContentIdea
from app.main import app
from app.services.comfyui_service import (
    ComfyUIService,
    _build_default_image_workflow,
    _build_minimax_h3_video_workflow,
    _patch_custom_workflow,
    inspect_comfyui_path,
    resolve_comfyui_target,
    snap_minimax_h3_frames,
    workflow_has_video_output,
)
from app.services.image_service import ImageService
from app.services.wan_service import WanVideoService


def test_resolve_comfyui_target_variants(tmp_path):
    url_target = resolve_comfyui_target("http://127.0.0.1:8188/")
    assert url_target.mode == "url"
    assert url_target.base_url == "http://127.0.0.1:8188"
    assert url_target.exists is True

    # Portable-style ComfyUI install folder
    portable = tmp_path / "ComfyUI_portable"
    (portable / "ComfyUI").mkdir(parents=True)
    (portable / "ComfyUI" / "main.py").write_text("# comfy", encoding="utf-8")
    (portable / "python_embeded").mkdir()
    (portable / "python_embeded" / "python.exe").write_text("", encoding="utf-8")

    dir_target = resolve_comfyui_target(str(portable))
    assert dir_target.mode == "install_dir"
    assert dir_target.exists is True
    assert dir_target.main_py.endswith("main.py")
    assert dir_target.python_exe.endswith("python.exe")

    # API workflow JSON
    wf_file = tmp_path / "flux_video.json"
    wf_file.write_text(json.dumps({"1": {"class_type": "SaveVideo", "inputs": {}}}), encoding="utf-8")
    wf_target = resolve_comfyui_target(str(wf_file))
    assert wf_target.mode == "workflow"
    assert wf_target.exists is True
    assert workflow_has_video_output(str(wf_file)) is True

    missing_target = resolve_comfyui_target(str(tmp_path / "does_not_exist"))
    assert missing_target.exists is False


def test_build_and_patch_comfy_workflows():
    # Prefers Z-Image-Turbo (Lumina2 CLIP + ModelSamplingAuraFlow) while skipping video-only UNETs
    zimg_caps = {
        "checkpoints": [],
        "unets": ["minimax_h3_fl2va_pruned_int8_convrot.safetensors", "z_image_turbo_bf16.safetensors"],
        "clips": ["qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", "qwen_3_4b.safetensors"],
        "single_clips": ["qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", "qwen_3_4b.safetensors"],
        "vaes": ["ae.safetensors", "minimax_h3_video_vae_int8_convrot.safetensors"],
    }
    zwf, zmodel = _build_default_image_workflow(zimg_caps, "Two BJJ athletes in white gis", "blurry", 1080, 1920, 42)
    assert zmodel == "z_image_turbo_bf16.safetensors"
    assert zwf["1"]["class_type"] == "UNETLoader"
    assert zwf["2"]["class_type"] == "ModelSamplingAuraFlow"
    assert zwf["3"]["inputs"]["clip_name"] == "qwen_3_4b.safetensors"
    assert zwf["3"]["inputs"]["type"] == "lumina2"
    assert zwf["7"]["inputs"]["steps"] == 8
    assert zwf["7"]["inputs"]["sampler_name"] == "res_multistep"

    # Prefers Flux UNET when DualCLIPLoader + VAELoader exist
    flux_caps = {
        "checkpoints": ["sd_xl_base_1.0.safetensors"],
        "unets": ["flux1-dev.safetensors"],
        "clips": ["t5xxl_fp8_e4m3fn.safetensors", "clip_l.safetensors"],
        "vaes": ["ae.safetensors"],
    }
    wf, model_name = _build_default_image_workflow(flux_caps, "A stoic blacksmith", "blurry", 1080, 1920, 123)
    assert model_name == "flux1-dev.safetensors"
    assert wf["1"]["class_type"] == "UNETLoader"
    assert wf["5"]["inputs"] == {"width": 768, "height": 1344, "batch_size": 1}

    # Custom workflow patching updates prompt, negative prompt, seed, and dimensions
    custom_wf = {
        "1": {"class_type": "CLIPTextEncode", "_meta": {"title": "Positive"}, "inputs": {"text": "old"}},
        "2": {"class_type": "CLIPTextEncode", "_meta": {"title": "Negative"}, "inputs": {"text": "old neg"}},
        "3": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512, "batch_size": 1}},
        "4": {"class_type": "KSampler", "inputs": {"seed": 1, "positive": ["1", 0], "negative": ["2", 0]}},
    }
    patched = _patch_custom_workflow(custom_wf, "Neon samurai", "ugly", 1080, 1920, 777)
    assert patched["1"]["inputs"]["text"] == "Neon samurai"
    assert patched["2"]["inputs"]["text"] == "ugly"
    assert patched["3"]["inputs"]["width"] == 768
    assert patched["4"]["inputs"]["seed"] == 777

    with pytest.raises(ValueError, match=r"Export \(API\)"):
        _patch_custom_workflow({"nodes": [{"id": 1}]}, "p", "", 1080, 1920, 1)


@pytest.mark.asyncio
async def test_comfyui_service_generate_image_end_to_end(tmp_path, monkeypatch):
    from app.core.config import Settings
    monkeypatch.setattr(Settings, "ASSETS_DIR", property(lambda self: str(tmp_path)))

    buf_img = tmp_path / "src.png"
    Image.new("RGB", (64, 64), color=(180, 120, 60)).save(buf_img, format="PNG")
    png_bytes = buf_img.read_bytes()

    calls = []

    class FakeResponse:
        def __init__(self, status_code=200, json_data=None, content=b""):
            self.status_code = status_code
            self._json = json_data
            self.content = content
            self.text = json.dumps(json_data) if json_data is not None else ""

        def json(self):
            return self._json

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            calls.append(("GET", url))
            if url.endswith("/system_stats"):
                return FakeResponse(200, {"system": {"os": "nt"}})
            if "/object_info/CheckpointLoaderSimple" in url:
                return FakeResponse(200, {"CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [["juggernautXL.safetensors"]]}}}})
            if "/object_info/" in url:
                return FakeResponse(200, {})
            if "/history/prompt-123" in url:
                return FakeResponse(200, {
                    "prompt-123": {
                        "status": {"status_str": "success"},
                        "outputs": {"7": {"images": [{"filename": "out_001.png", "subfolder": "", "type": "output"}]}},
                    }
                })
            if "/view?" in url:
                return FakeResponse(200, content=png_bytes)
            return FakeResponse(404, {})

        async def post(self, url, json=None, **kwargs):
            calls.append(("POST", url, json))
            if url.endswith("/prompt"):
                return FakeResponse(200, {"prompt_id": "prompt-123"})
            if url.endswith("/free"):
                return FakeResponse(200, {})
            return FakeResponse(404, {})

    with patch("app.services.comfyui_service.httpx.AsyncClient", FakeAsyncClient):
        svc = ImageService()
        out_path = await svc.generate_image(
            prompt="Ancient library bathed in golden dust beams",
            width=1080,
            height=1920,
            comfyui_path="http://127.0.0.1:8188",
            negative_prompt="blurry",
            seed=99,
        )

    assert svc.last_provider == "comfyui"
    assert svc.last_model == "juggernautXL.safetensors"
    with Image.open(out_path) as im:
        assert im.size == (1080, 1920)


@pytest.mark.asyncio
async def test_image_service_fails_closed_for_missing_explicit_comfyui_path(tmp_path):
    svc = ImageService()
    with pytest.raises(RuntimeError, match="ComfyUI image generation failed"):
        await svc.generate_image(
            prompt="Test",
            comfyui_path=str(tmp_path / "missing_comfy_dir"),
        )


@pytest.mark.asyncio
async def test_wan_service_uses_i2v_pipeline_when_keyframe_provided(tmp_path, monkeypatch):
    keyframe = tmp_path / "comfy_keyframe.jpg"
    Image.new("RGB", (1080, 1920), color=(200, 150, 100)).save(keyframe, format="JPEG")

    captured_call = {}

    class FakePipe:
        def __call__(self, **kwargs):
            captured_call.update(kwargs)
            return types.SimpleNamespace(frames=[["frame0"]])

    import contextlib
    fake_torch = types.SimpleNamespace(
        cuda=types.SimpleNamespace(
            is_available=lambda: True,
            empty_cache=lambda: None,
            ipc_collect=lambda: None,
            mem_get_info=lambda: (24 * 1024**3, 32 * 1024**3),
        ),
        Generator=lambda device="cuda": types.SimpleNamespace(manual_seed=lambda s: f"gen_{s}"),
        inference_mode=contextlib.nullcontext,
        bfloat16="bf16",
    )
    fake_diffusers = types.SimpleNamespace(
        WanPipeline=MagicMock(),
        WanImageToVideoPipeline=MagicMock(),
    )
    fake_diffusers.utils = types.SimpleNamespace(
        export_to_video=lambda frames, path, fps=16: open(path, "wb").write(b"FAKE_I2V_MP4")
    )

    service = WanVideoService()
    service.output_dir = tmp_path

    with patch.dict(sys.modules, {"torch": fake_torch, "diffusers": fake_diffusers, "diffusers.utils": fake_diffusers.utils}), \
         patch.object(service, "_get_or_load_pipeline", return_value=FakePipe()) as mock_load:
        res = await service.generate(
            prompt="Camera slowly orbiting blacksmith",
            duration=3.0,
            aspect_ratio="9:16",
            seed=77,
            image_path=str(keyframe),
        )

    mock_load.assert_called_once_with(image_to_video=True)
    assert "image" in captured_call
    assert captured_call["image"].size == (res["width"], res["height"])
    assert (tmp_path / res["path"]).exists() or res["path"].endswith(".mp4")


@pytest.mark.asyncio
async def test_channel_and_idea_comfyui_path_hierarchy_and_check(tmp_path):
    await init_db()

    wf_json = tmp_path / "idea_workflow.json"
    wf_json.write_text(json.dumps({"1": {"class_type": "SaveImage", "inputs": {}}}), encoding="utf-8")

    created_channel_ids = []
    created_idea_ids = []
    created_content_ids = []

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Create channel with comfyui_path
        r_ch = await client.post("/api/v1/channels/", json={
            "name": f"Comfy Channel {uuid.uuid4().hex[:6]}",
            "niche": "Motivation",
            "comfyui_path": "http://127.0.0.1:8188",
        })
        assert r_ch.status_code == 201
        ch = r_ch.json()
        created_channel_ids.append(ch["id"])
        assert ch["comfyui_path"] == "http://127.0.0.1:8188"

        # 2. Content from Channel inherits channel comfyui_path
        r_c1 = await client.post("/api/v1/content/", json={
            "channel_id": ch["id"],
            "title": "Channel Comfy Inheritance",
        })
        assert r_c1.status_code == 200
        c1 = r_c1.json()
        created_content_ids.append(c1["id"])
        assert c1["metadata_json"]["comfyui_path"] == "http://127.0.0.1:8188"

        # 3. Idea with its own comfyui_path overrides Channel comfyui_path
        r_idea = await client.post("/api/v1/ideas/", json={
            "title": "Idea Comfy Override",
            "platform": "Shorts",
            "content_type": "Educational",
            "comfyui_path": str(wf_json),
        })
        assert r_idea.status_code == 200
        idea = r_idea.json()
        created_idea_ids.append(idea["id"])
        assert idea["comfyui_path"] == str(wf_json)

        r_c2 = await client.post("/api/v1/content/", json={
            "channel_id": ch["id"],
            "idea_id": idea["id"],
            "title": "Idea Overrides Channel Comfy",
        })
        assert r_c2.status_code == 200
        c2 = r_c2.json()
        created_content_ids.append(c2["id"])
        assert c2["metadata_json"]["comfyui_path"] == str(wf_json)

        # 4. Path inspection endpoint
        r_chk = await client.post("/api/v1/channels/comfyui/check", json={"comfyui_path": str(wf_json)})
        assert r_chk.status_code == 200
        chk = r_chk.json()
        assert chk["mode"] == "workflow"
        assert chk["path_exists"] is True

    # Cleanup test rows
    async with AsyncSessionLocal() as db:
        for cid in created_content_ids:
            row = await db.get(DBContent, uuid.UUID(cid))
            if row:
                await db.delete(row)
        for iid in created_idea_ids:
            row = await db.get(DBContentIdea, uuid.UUID(iid))
            if row:
                await db.delete(row)
        for chid in created_channel_ids:
            row = await db.get(DBChannel, uuid.UUID(chid))
            if row:
                await db.delete(row)
        await db.commit()


def test_build_minimax_h3_workflow_and_frame_snapping():
    assert snap_minimax_h3_frames(3.0) == 73
    assert snap_minimax_h3_frames(5.0) == 124
    assert (snap_minimax_h3_frames(4.0) - 5) % 17 == 0

    caps = {
        "unets": ["minimax_h3_fl2va_pruned_int8_convrot.safetensors", "z_image_turbo_bf16.safetensors"],
        "single_clips": ["qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", "qwen_3_4b.safetensors"],
        "vaes": ["ae.safetensors", "minimax_h3_video_vae_int8_convrot.safetensors", "minimax_h3_audio_vae_fp32.safetensors"],
        "loras": ["minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"],
    }
    wf, model_name = _build_minimax_h3_video_workflow(
        caps=caps,
        prompt="Two BJJ athletes executing controlled hip escape",
        width=1080,
        height=1920,
        duration=5.0,
        seed=55,
        uploaded_image_name="bjj_keyframe.png",
    )
    assert model_name == "minimax_h3_fl2va_pruned_int8_convrot.safetensors"
    assert wf["2"]["class_type"] == "LoraLoaderModelOnly"
    assert wf["9"]["inputs"]["steps"] == 8
    assert wf["6"]["inputs"]["image"] == "bjj_keyframe.png"
    assert wf["7"]["inputs"]["width"] == 768
    assert wf["7"]["inputs"]["height"] == 1344
    assert wf["7"]["inputs"]["length"] == 124
    assert wf["16"]["class_type"] == "SaveVideo"


@pytest.mark.asyncio
async def test_comfyui_generate_video_minimax_h3_end_to_end(tmp_path, monkeypatch):
    from app.core.config import Settings
    monkeypatch.setattr(Settings, "ASSETS_DIR", property(lambda self: str(tmp_path)))

    keyframe = tmp_path / "keyframe.jpg"
    Image.new("RGB", (64, 64), color=(150, 100, 60)).save(keyframe, format="JPEG")
    fake_mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 200

    class FakeResp:
        def __init__(self, status_code=200, json_data=None, content=b""):
            self.status_code = status_code
            self._json = json_data
            self.content = content
            self.text = json.dumps(json_data) if json_data is not None else ""

        def json(self):
            return self._json

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            if url.endswith("/system_stats"):
                return FakeResp(200, {"system": {"os": "win32"}})
            if "/object_info/UNETLoader" in url:
                return FakeResp(200, {"UNETLoader": {"input": {"required": {"unet_name": [["minimax_h3_fl2va_pruned_int8_convrot.safetensors"]]}}}})
            if "/object_info/CLIPLoader" in url:
                return FakeResp(200, {"CLIPLoader": {"input": {"required": {"clip_name": [["qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"]]}}}})
            if "/object_info/VAELoader" in url:
                return FakeResp(200, {"VAELoader": {"input": {"required": {"vae_name": [["minimax_h3_video_vae_int8_convrot.safetensors", "minimax_h3_audio_vae_fp32.safetensors"]]}}}})
            if "/object_info/LoraLoaderModelOnly" in url:
                return FakeResp(200, {"LoraLoaderModelOnly": {"input": {"required": {"lora_name": [["minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"]]}}}})
            if "/object_info/MiniMaxH3ImageToVideo" in url:
                return FakeResp(200, {"MiniMaxH3ImageToVideo": {"input": {"required": {}}}})
            if "/object_info/SaveVideo" in url:
                return FakeResp(200, {"SaveVideo": {"input": {"required": {}}}})
            if "/object_info/" in url:
                return FakeResp(200, {})
            if "/history/h3-prompt-1" in url:
                return FakeResp(200, {
                    "h3-prompt-1": {
                        "status": {"status_str": "success"},
                        "outputs": {"16": {"images": [{"filename": "congenai_h3_00001.mp4", "subfolder": "", "type": "output"}]}},
                    }
                })
            if "/view?" in url:
                return FakeResp(200, content=fake_mp4)
            return FakeResp(404, {})

        async def post(self, url, json=None, files=None, data=None, **kwargs):
            if url.endswith("/upload/image"):
                return FakeResp(200, {"name": "uploaded_kf.jpg"})
            if url.endswith("/prompt"):
                assert json["prompt"]["7"]["class_type"] == "MiniMaxH3ImageToVideo"
                assert json["prompt"]["6"]["inputs"]["image"] == "uploaded_kf.jpg"
                return FakeResp(200, {"prompt_id": "h3-prompt-1"})
            if url.endswith("/free"):
                return FakeResp(200, {})
            return FakeResp(404, {})

    with patch("app.services.comfyui_service.httpx.AsyncClient", FakeClient):
        svc = ComfyUIService()
        assert await svc.supports_video_generation("http://127.0.0.1:8188") is True
        res = await svc.generate_video(
            prompt="BJJ hip escape",
            width=1080,
            height=1920,
            duration=5.0,
            seed=99,
            image_path=str(keyframe),
            comfyui_path="http://127.0.0.1:8188",
        )

    assert res["provider"] == "comfyui"
    assert res["model"] == "minimax_h3_fl2va_pruned_int8_convrot.safetensors"
    assert res["path"].endswith(".mp4")


@pytest.mark.asyncio
async def test_comfyui_music_score_prompt_and_generation(tmp_path, monkeypatch):
    import os
    from app.core.config import Settings, settings
    from app.services.comfyui_service import ComfyUIService

    monkeypatch.setattr(Settings, "ASSETS_DIR", property(lambda self: str(tmp_path)))

    medieval_prompt = ComfyUIService.build_music_prompt("Knights in heavy armor castle battle", "auto", 10.0)
    assert "medieval" in medieval_prompt.lower()
    assert "no vocals" in medieval_prompt.lower()

    stoic_prompt = ComfyUIService.build_music_prompt("Stoic discipline mindset", "auto", 10.0)
    assert "cello" in stoic_prompt.lower() or "cinematic" in stoic_prompt.lower()

    fake_mp3 = b"ID3" + b"\x00" * 2048

    class FakeResp:
        def __init__(self, status_code, payload=None, content=b""):
            self.status_code = status_code
            self._payload = payload or {}
            self.content = content

        def json(self):
            return self._payload

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url, **kwargs):
            if url.endswith("/system_stats"):
                return FakeResp(200, {"system": {}})
            if url.endswith("/object_info/UNETLoader"):
                return FakeResp(200, {"UNETLoader": {"input": {"required": {"unet_name": [["minimax_h3_fl2va_pruned_int8_convrot.safetensors"]]}}}})
            if url.endswith("/object_info/CheckpointLoaderSimple"):
                return FakeResp(200, {"CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [[]]}}}})
            if url.endswith("/object_info/CLIPLoader"):
                return FakeResp(200, {"CLIPLoader": {"input": {"required": {"clip_name": [["qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"]]}}}})
            if url.endswith("/object_info/VAELoader"):
                return FakeResp(200, {"VAELoader": {"input": {"required": {"vae_name": [["minimax_h3_video_vae_int8_convrot.safetensors", "minimax_h3_audio_vae_fp32.safetensors"]]}}}})
            if url.endswith("/object_info/LoraLoaderModelOnly"):
                return FakeResp(200, {"LoraLoaderModelOnly": {"input": {"required": {"lora_name": [[]]}}}})
            if url.endswith("/object_info/MiniMaxH3ImageToVideo"):
                return FakeResp(200, {"MiniMaxH3ImageToVideo": {"input": {"required": {}}}})
            if url.endswith("/object_info/SaveVideo"):
                return FakeResp(200, {"SaveVideo": {"input": {"required": {}}}})
            if "/history/h3-music-1" in url:
                return FakeResp(200, {"h3-music-1": {"status": {"status_str": "success"}, "outputs": {"9": {"audio": [{"filename": "congenai_score_0001.mp3", "subfolder": "", "type": "output"}]}}}})
            if "/view?" in url:
                return FakeResp(200, content=fake_mp3)
            return FakeResp(404, {})

        async def post(self, url, json=None, **kwargs):
            if url.endswith("/prompt"):
                assert json["prompt"]["8"]["class_type"] == "VAEDecodeAudio"
                assert json["prompt"]["9"]["class_type"] == "SaveAudioMP3"
                return FakeResp(200, {"prompt_id": "h3-music-1"})
            if url.endswith("/free"):
                return FakeResp(200, {})
            return FakeResp(404, {})

    with patch("app.services.comfyui_service.httpx.AsyncClient", FakeClient):
        res = await ComfyUIService().generate_music(
            prompt=medieval_prompt,
            duration=8.0,
            seed=42,
            comfyui_path="http://127.0.0.1:8188",
        )

    assert res["provider"] == "comfyui"
    assert res["path"].endswith(".mp3")
    assert os.path.isfile(res["path"])


@pytest.mark.asyncio
async def test_minimax_h3_reference_sheets_and_optional_routing(tmp_path, monkeypatch):
    import os
    from PIL import Image
    from app.core.config import Settings
    from app.services.comfyui_service import ComfyUIService
    from app.workflows.content_pipeline import _select_scene_reference_images

    monkeypatch.setattr(Settings, "ASSETS_DIR", property(lambda self: str(tmp_path)))

    # 1. Optional: empty reference_sheets returns [] without affecting normal runs
    assert _select_scene_reference_images({}, "Knight charging") == []

    hero_img = tmp_path / "hero.png"
    villain_img = tmp_path / "villain.png"
    env_img = tmp_path / "env.png"
    for p in (hero_img, villain_img, env_img):
        Image.new("RGB", (64, 64), (100, 120, 140)).save(p)

    sheets = {
        "hero": {"image_path": str(hero_img), "description": "Hanuman with golden gada"},
        "villain": {"image_path": str(villain_img), "description": "Ravana in dark bronze armor"},
        "environment": {"image_path": str(env_img), "description": "Golden Lanka fortress"},
    }
    assert _select_scene_reference_images(sheets, "Hanuman leaps across the ocean") == [str(hero_img), str(env_img)]
    assert _select_scene_reference_images(sheets, "Hanuman clashes with Ravana at the gate") == [str(hero_img), str(villain_img), str(env_img)]

    fake_mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 512

    class FakeResp:
        def __init__(self, status_code, payload=None, content=b""):
            self.status_code = status_code
            self._payload = payload or {}
            self.content = content

        def json(self):
            return self._payload

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.upload_idx = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url, **kwargs):
            if url.endswith("/system_stats"):
                return FakeResp(200, {"system": {}})
            if url.endswith("/object_info/UNETLoader"):
                return FakeResp(200, {"UNETLoader": {"input": {"required": {"unet_name": [["minimax_h3_ref2va_pruned_int8_convrot.safetensors"]]}}}})
            if url.endswith("/object_info/CheckpointLoaderSimple"):
                return FakeResp(200, {"CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [[]]}}}})
            if url.endswith("/object_info/CLIPLoader"):
                return FakeResp(200, {"CLIPLoader": {"input": {"required": {"clip_name": [["qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"]]}}}})
            if url.endswith("/object_info/VAELoader"):
                return FakeResp(200, {"VAELoader": {"input": {"required": {"vae_name": [["minimax_h3_video_vae_int8_convrot.safetensors", "minimax_h3_audio_vae_fp32.safetensors"]]}}}})
            if url.endswith("/object_info/LoraLoaderModelOnly"):
                return FakeResp(200, {"LoraLoaderModelOnly": {"input": {"required": {"lora_name": [[]]}}}})
            if url.endswith("/object_info/MiniMaxH3ImageToVideo"):
                return FakeResp(200, {"MiniMaxH3ImageToVideo": {"input": {"required": {}}}})
            if url.endswith("/object_info/MiniMaxH3ReferenceToVideo"):
                return FakeResp(200, {"MiniMaxH3ReferenceToVideo": {"input": {"required": {}}}})
            if url.endswith("/object_info/SaveVideo"):
                return FakeResp(200, {"SaveVideo": {"input": {"required": {}}}})
            if "/history/h3-ref-1" in url:
                return FakeResp(200, {"h3-ref-1": {"status": {"status_str": "success"}, "outputs": {"16": {"images": [{"filename": "congenai_h3_ref_0001.mp4", "subfolder": "", "type": "output"}]}}}})
            if "/view?" in url:
                return FakeResp(200, content=fake_mp4)
            return FakeResp(404, {})

        async def post(self, url, json=None, files=None, data=None, **kwargs):
            if url.endswith("/upload/image"):
                self.upload_idx += 1
                return FakeResp(200, {"name": f"ref_{self.upload_idx}.png"})
            if url.endswith("/prompt"):
                node7 = json["prompt"]["7"]
                assert node7["class_type"] == "MiniMaxH3ReferenceToVideo"
                assert "ref_images.ref_image_0" in node7["inputs"]
                assert "ref_images.ref_image_1" in node7["inputs"]
                assert "ref_images.ref_image_2" in node7["inputs"]
                return FakeResp(200, {"prompt_id": "h3-ref-1"})
            if url.endswith("/free"):
                return FakeResp(200, {})
            return FakeResp(404, {})

    with patch("app.services.comfyui_service.httpx.AsyncClient", FakeClient):
        res = await ComfyUIService().generate_video(
            prompt="Hanuman clashes with Ravana in Golden Lanka",
            reference_images=[str(hero_img), str(villain_img), str(env_img)],
            comfyui_path="http://127.0.0.1:8188",
        )

    assert res["provider"] == "comfyui"
    assert res["model"] == "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
    assert os.path.isfile(res["path"])

    # 2. Verify reference sheet upload API endpoint
    import base64
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        b64_png = base64.b64encode(hero_img.read_bytes()).decode("ascii")
        up_res = await client.post(
            "/api/v1/channels/reference-sheet/upload",
            json={"role": "hero", "filename": "hanuman.png", "data_base64": b64_png},
        )
        assert up_res.status_code == 200
        up_json = up_res.json()
        assert up_json["role"] == "hero"
        assert os.path.isfile(up_json["image_path"])

        hw_res = await client.get("/api/v1/system/hardware")
        assert hw_res.status_code == 200
        hw_json = hw_res.json()
        assert "comfyui" in hw_json and "kokoro_tts" in hw_json


def test_flux_kontext_and_wan_infinitetalk_workflow_builders():
    from app.services.comfyui_service import _build_flux_kontext_workflow, _build_wan_infinitetalk_workflow

    caps = {
        "unets": ["flux1-dev-kontext_fp8_scaled.safetensors", "wan2.1_i2v_480p_14B_fp8_e4m3fn.safetensors"],
        "clips": ["clip_l.safetensors", "t5xxl_fp8_e4m3fn_scaled.safetensors"],
        "single_clips": ["umt5_xxl_fp8_e4m3fn_scaled.safetensors"],
        "vaes": ["ae.safetensors", "wan_2.1_vae.safetensors"],
        "model_patches": ["wan2.1_infiniteTalk_single_fp16.safetensors"],
        "clip_visions": ["clip_vision_h.safetensors"],
        "audio_encoders": ["wav2vec2-chinese-base_fp16.safetensors"],
    }

    fk_wf, fk_model = _build_flux_kontext_workflow(
        caps=caps,
        prompt="Medium close-up of character in neon rain",
        width=544,
        height=960,
        seed=101,
        uploaded_ref_names=["hero.png", "rooftop.png"],
    )
    assert fk_model == "flux1-dev-kontext_fp8_scaled.safetensors"
    assert fk_wf["8"]["class_type"] == "ImageStitch"
    assert fk_wf["9"]["class_type"] == "FluxKontextImageScale"
    assert fk_wf["11"]["class_type"] == "ReferenceLatent"

    it_wf, it_model = _build_wan_infinitetalk_workflow(
        caps=caps,
        prompt="Character speaks intensely",
        negative_prompt="",
        width=544,
        height=960,
        duration=5.0,
        seed=202,
        uploaded_image_name="keyframe.jpg",
        uploaded_audio_name="voice.mp3",
    )
    assert it_model == "wan2.1_i2v_480p_14B_fp8_e4m3fn.safetensors"
    assert it_wf["3"]["class_type"] == "ModelPatchLoader"
    assert it_wf["13"]["class_type"] == "AudioEncoderEncode"
    assert it_wf["14"]["class_type"] == "WanInfiniteTalkToVideo"
    assert (it_wf["14"]["inputs"]["length"] - 1) % 4 == 0


@pytest.mark.asyncio
async def test_comfyui_security_ssrf_install_dir_and_upload_validation(tmp_path, monkeypatch):
    import base64
    from httpx import ASGITransport, AsyncClient
    from app.core.config import settings
    from app.main import app
    from app.services.comfyui_service import is_approved_comfyui_install_dir, resolve_comfyui_target

    monkeypatch.setattr(settings, "ALLOW_EXTERNAL_GENERATION", False)
    with pytest.raises(PermissionError):
        resolve_comfyui_target("https://evil.example.com:8188")
    with pytest.raises(PermissionError):
        resolve_comfyui_target("http://169.254.169.254/latest/meta-data")

    assert resolve_comfyui_target("http://127.0.0.1:8188").base_url == "http://127.0.0.1:8188"
    assert is_approved_comfyui_install_dir(str(tmp_path)) is False

    bad_b64 = base64.b64encode(b"NOT_AN_IMAGE_PAYLOAD_" * 10).decode("ascii")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        bad_res = await client.post(
            "/api/v1/channels/reference-sheet/upload",
            json={"role": "hero", "filename": "spoofed.png", "data_base64": bad_b64},
        )
        assert bad_res.status_code == 400
