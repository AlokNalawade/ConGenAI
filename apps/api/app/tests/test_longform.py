import os
import subprocess
import wave
import numpy as np
import pytest
from httpx import AsyncClient, ASGITransport

from app.main import app
from app.core.config import settings
from app.services.longform_director import (
    CharacterProfile,
    DialogueLine,
    LongformScreenplay,
    LongformStoryDirector,
    ScreenplayScene,
)
from app.services.longform_planner import LongformConfig, RuntimePlanner, SceneTimingInput, ShotTimingInput
from app.services.longform_qa import LongformQAService
from app.services.longform_shot_planner import LongformShotPlanner
from app.services.longform_visuals import LongformVisualGenerator
from app.services.video_service import resolve_ffmpeg_exe


def _sample_screenplay() -> LongformScreenplay:
    beats = [
        ("beginning", "The ancient harbor of Ugarit awakens at dawn.", "Merchant ships unload copper ingots along the stone quay.", []),
        ("character_introduction", "Captain Kael inspects the bronze ledger.", "Kael checks the manifest while dockworkers haul crates.", [DialogueLine(speaker="Kael", line="Half the tin shipment is missing from Cyprus.")]),
        ("central_problem", "A messenger brings news of burning coastal towns.", "Smoke rises on the northern horizon as guards gather.", [DialogueLine(speaker="Messenger", line="Raiders have blockaded the northern straits.")]),
        ("development", "Kael petitions the palace council for escort galleys.", "Inside the torchlit hall, elders debate over clay tablets.", [DialogueLine(speaker="Kael", line="Without escorts, our bronze foundries go cold within a week.")]),
        ("complication", "A storm scatters the rescue fleet at dusk.", "Tall waves slam against the cedar hulls as thunder rolls.", []),
        ("climax", "Kael navigates the reefs under lightning to break the blockade.", "The flagship rams through the narrow channel toward the harbor beacon.", [DialogueLine(speaker="Kael", line="Hold the oars steady until we clear the reef!")]),
        ("resolution", "Dawn breaks over a saved city, though an era ends.", "Survivors rebuild the seawall as new trade routes form.", []),
    ]
    scenes = []
    for idx, (beat, desc, narr, dial) in enumerate(beats, start=1):
        scenes.append(
            ScreenplayScene(
                scene_number=idx,
                title=f"Chapter {idx}: {beat.replace('_', ' ').title()}",
                story_beat=beat,
                location="Ugarit Harbor" if idx != 4 else "Palace Council Hall",
                time_of_day="dawn" if idx in {1, 7} else "dusk",
                scene_description=desc,
                narration=narr,
                dialogue=dial,
                estimated_duration_s=60.0 if idx != 4 else 58.0,
                causal_link="Driven by the unfolding crisis." if idx > 1 else "",
            )
        )
    return LongformScreenplay(
        title="Fall of the Bronze Age",
        logline="A bronze-age sea captain races to save his city's last tin fleet before civilization collapses.",
        beginning="Harbor trade thrives at dawn.",
        character_introduction="Captain Kael oversees the docks.",
        central_problem="Raiders cut off the tin supply.",
        development="The council hesitates to send ships.",
        complication="A violent storm scatters the fleet.",
        climax="Kael breaks the blockade through the reefs.",
        resolution="The harbor survives into a changed world.",
        characters=[
            CharacterProfile(character_id="kael", name="Kael", role="protagonist", appearance="weathered bronze-age captain in leather cuirass", motivation="protect Ugarit's trade fleet", voice_profile="am_michael"),
            CharacterProfile(character_id="messenger", name="Messenger", role="supporting", appearance="young courier in dusty tunic", motivation="warn the harbor", voice_profile="af_bella"),
        ],
        scenes=scenes,
    )


def _write_wav(path: str, duration: float = 1.0) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    sr = 44100
    t = np.linspace(0.0, duration, int(sr * duration), endpoint=False, dtype=np.float32)
    pcm = (np.sin(2.0 * np.pi * 330.0 * t) * 8000.0).astype("<i2")
    stereo = np.column_stack((pcm, pcm)).tobytes()
    with wave.open(path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo)
    return path


def _write_mp4(path: str, duration: float = 1.5) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    ffmpeg_cmd = resolve_ffmpeg_exe()
    subprocess.run(
        [ffmpeg_cmd, "-y", "-f", "lavfi", "-i", f"color=c=navy:s=640x360:d={duration}:r=24", "-c:v", "libx264", "-pix_fmt", "yuv420p", path],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
    )
    return path


def test_phase1_config_bounds_and_runtime_planner():
    with pytest.raises(ValueError):
        LongformConfig(topic="Too short for longform", video_format="longform", target_runtime_value=60, runtime_unit="seconds")

    cfg = LongformConfig(
        title="Bronze Age",
        topic="Collapse of the Bronze Age",
        video_format="longform",
        target_runtime_value=7,
        runtime_unit="minutes",
        tolerance_seconds=10,
    )
    assert cfg.target_runtime_seconds == 420.0
    assert cfg.target_dimensions == (1920, 1080)

    plan = RuntimePlanner.calculate_plan(
        cfg,
        [
            SceneTimingInput(
                scene_number=1,
                narration="One two three four five.",
                dialogue_lines=["Hold the line."],
                shots=[ShotTimingInput(shot_id="S01_SH01", duration_s=420.0)],
            )
        ],
    )
    assert plan.within_tolerance is True


def test_phase2_director_rejects_dialogue_repetition_and_filler():
    sp = _sample_screenplay()
    assert LongformStoryDirector.validate_screenplay(sp).valid is True

    bad_sp = sp.model_copy(deep=True)
    bad_sp.scenes[1].narration = "Half the tin shipment is missing from Cyprus."
    res = LongformStoryDirector.validate_screenplay(bad_sp)
    assert res.valid is False
    assert any("repeats dialogue" in e for e in res.errors)

    filler_sp = sp.model_copy(deep=True)
    filler_sp.scenes[0].narration = "In conclusion, like and subscribe."
    res2 = LongformStoryDirector.validate_screenplay(filler_sp)
    assert res2.valid is False
    assert any("filler" in e for e in res2.errors)


def test_phase3_shot_planner_unique_ids_and_refs():
    cfg = LongformConfig(topic="Bronze Age", video_format="longform", target_runtime_value=420, runtime_unit="seconds")
    sp = _sample_screenplay()
    shot_plan = LongformShotPlanner.build_shot_plan("lf_test", cfg, sp)
    ids = [s.shot_id for s in shot_plan.shots]
    assert len(ids) == len(set(ids))
    assert all(s.environment_ref_id for s in shot_plan.shots)
    assert all(s.character_ref_ids for s in shot_plan.shots)


@pytest.mark.asyncio
async def test_phases_4_to_7_end_to_end_resumable_and_qa_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(type(settings), "ASSETS_DIR", property(lambda self: str(tmp_path)))
    sp = _sample_screenplay()
    # Use a 20s shorts config for fast real FFmpeg test while exercising full Phases 1-7 pipeline
    for sc in sp.scenes:
        sc.estimated_duration_s = 2.5

    async def fake_generate_screenplay(self, config):
        return sp

    async def fake_tts(self, text, voice=None, emotion="auto", pause_before_ms=0, pause_after_ms=0):
        out = str(tmp_path / "audio" / f"{abs(hash(text)) % 100000}.wav")
        return _write_wav(out, duration=0.8)

    async def fake_gen_image(self, prompt, width=1080, height=1920, seed=42, comfyui_path=None):
        p = str(tmp_path / "images" / f"ref_{seed}.png")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"PNGDATA")
        return {"path": p}

    async def fake_gen_kontext(self, prompt, reference_image_path, width=1080, height=1920, seed=42, comfyui_path=None):
        return await fake_gen_image(self, prompt, width, height, seed, comfyui_path)

    async def fake_supports_video(self, path=None):
        return True

    async def fake_gen_video(self, prompt, width=1080, height=1920, duration=2.5, seed=42, image_path=None, reference_images=None, comfyui_path=None, **kwargs):
        p = str(tmp_path / "videos" / f"shot_{seed}.mp4")
        return {"path": _write_mp4(p, duration=2.5)}

    monkeypatch.setattr(LongformStoryDirector, "generate_screenplay", fake_generate_screenplay)
    monkeypatch.setattr("app.services.tts_service.TTSService.generate_voice", fake_tts)
    monkeypatch.setattr("app.services.comfyui_service.ComfyUIService.generate_image", fake_gen_image)
    monkeypatch.setattr("app.services.comfyui_service.ComfyUIService.generate_kontext_keyframe", fake_gen_kontext)
    monkeypatch.setattr("app.services.comfyui_service.ComfyUIService.supports_video_generation", fake_supports_video)
    monkeypatch.setattr("app.services.comfyui_service.ComfyUIService.generate_video", fake_gen_video)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        plan_res = await client.post(
            "/api/v1/longform/plan",
            json={
                "title": "Bronze Age Mini",
                "topic": "Fall of the Bronze Age",
                "video_format": "shorts",
                "target_runtime_value": 18,
                "runtime_unit": "seconds",
                "tolerance_seconds": 5,
                "aspect_ratio": "16:9",
                "resolution": "720p",
                "fps": 24,
            },
        )
        assert plan_res.status_code == 200, plan_res.text
        project_id = plan_res.json()["project_id"]

        prod_res = await client.post(f"/api/v1/longform/{project_id}/produce")
        assert prod_res.status_code == 200, prod_res.text
        data = prod_res.json()
        assert data["export_package"]["video_path"]
        assert os.path.isfile(data["export_package"]["video_path"])
        assert len(data["export_package"]["chapters"]) == 7
        assert data["qa_report"]["passed"] is True

        # Retry single shot
        first_shot_id = data["shot_plan"]["shots"][0]["shot_id"]
        retry_res = await client.post(
            f"/api/v1/longform/{project_id}/shots/{first_shot_id}/retry",
            json={"prompt_override": "Updated camera push-in"},
        )
        assert retry_res.status_code == 200
        assert retry_res.json()["attempts"] >= 2
