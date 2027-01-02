import inspect
import os
import subprocess
import wave
import numpy as np
import pytest
from httpx import AsyncClient, ASGITransport

from app.main import app
from app.core.config import settings
from app.services.comfyui_service import ComfyUIService
from app.services.longform_director import (
    CharacterProfile,
    DialogueLine,
    LongformScreenplay,
    LongformStoryDirector,
    ScreenplayScene,
)
from app.services.longform_planner import LongformConfig, RuntimePlanner, SceneTimingInput, ShotTimingInput
from app.services.longform_shot_planner import LongformShotPlan, LongformShotPlanner
from app.services.video_service import probe_media_duration, resolve_ffmpeg_exe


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


def test_phase1_config_bounds_and_7min_runtime_planner():
    with pytest.raises(ValueError):
        LongformConfig(topic="Too short for longform", video_format="longform", target_runtime_value=60, runtime_unit="seconds")

    cfg = LongformConfig(
        title="Bronze Age 7-Min",
        topic="Collapse of the Bronze Age",
        video_format="longform",
        target_runtime_value=7,
        runtime_unit="minutes",
        tolerance_seconds=10,
    )
    assert cfg.target_runtime_seconds == 420.0
    assert cfg.target_dimensions == (1920, 1080)

    sp = _sample_screenplay()
    shot_plan = LongformShotPlanner.build_shot_plan("lf_420", cfg, sp)
    shots_by_sc = {}
    for sh in shot_plan.shots:
        shots_by_sc.setdefault(sh.scene_number, []).append(ShotTimingInput(shot_id=sh.shot_id, duration_s=sh.target_duration_s))
    plan = RuntimePlanner.calculate_plan(
        cfg,
        [
            SceneTimingInput(
                scene_number=sc.scene_number,
                narration=sc.narration,
                dialogue_lines=[d.line for d in sc.dialogue],
                shots=shots_by_sc.get(sc.scene_number, []),
            )
            for sc in sp.scenes
        ],
    )
    assert plan.within_tolerance is True


def test_phase2_director_rejects_out_of_order_beats_repetition_and_filler():
    sp = _sample_screenplay()
    assert LongformStoryDirector.validate_screenplay(sp).valid is True

    # Out-of-order beats (swap climax and development)
    oob_sp = sp.model_copy(deep=True)
    oob_sp.scenes[3].story_beat, oob_sp.scenes[5].story_beat = "climax", "development"
    oob_res = LongformStoryDirector.validate_screenplay(oob_sp)
    assert oob_res.valid is False
    assert any("canonical order" in e for e in oob_res.errors)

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


def test_phase3_shot_planner_distinct_actions_and_character_mapping():
    cfg = LongformConfig(topic="Bronze Age", video_format="longform", target_runtime_value=420, runtime_unit="seconds")
    sp = _sample_screenplay()
    shot_plan = LongformShotPlanner.build_shot_plan("lf_test", cfg, sp)
    ids = [s.shot_id for s in shot_plan.shots]
    assert len(ids) == len(set(ids))
    # Shots inside scene 1 must NOT repeat identical character_action or visual_prompt
    s1_shots = [s for s in shot_plan.shots if s.scene_number == 1]
    assert len(s1_shots) > 2
    assert len({s.character_action for s in s1_shots}) == len(s1_shots)
    assert len({s.visual_prompt for s in s1_shots}) == len(s1_shots)
    # Scene 1 mentions no character -> character_ref_ids should be empty (no blind fallback to char_refs[0])
    assert s1_shots[0].character_ref_ids == []
    # Scene 2 has Kael -> mapped to char_kael
    s2_shots = [s for s in shot_plan.shots if s.scene_number == 2]
    assert s2_shots[0].character_ref_ids == ["char_kael"]


@pytest.mark.asyncio
async def test_phases_4_to_7_end_to_end_real_signatures_reconciliation_and_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(type(settings), "ASSETS_DIR", property(lambda self: str(tmp_path)))
    sp = _sample_screenplay()
    # 7 scenes * 6.2s = 43.4s (+ transitions -> ~46s)
    for sc in sp.scenes:
        sc.estimated_duration_s = 6.2

    async def fake_generate_screenplay(self, config):
        return sp

    async def fake_tts(self, text, voice=None, emotion="auto", pause_before_ms=0, pause_after_ms=0):
        out = str(tmp_path / "audio" / f"{abs(hash(text)) % 100000}.wav")
        dur = max(0.8, round(len(text.split()) / 2.45, 2))
        return _write_wav(out, duration=dur)

    async def fake_gen_image(self, prompt, width=1080, height=1920, seed=42, comfyui_path=None):
        p = str(tmp_path / "images" / f"ref_{seed}.png")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"PNGDATA")
        return {"path": p}

    # Enforce exact parameter signature of ComfyUIService.generate_kontext_keyframe
    real_kontext_sig = inspect.signature(ComfyUIService.generate_kontext_keyframe)

    async def fake_gen_kontext(self, prompt, reference_images, width=544, height=960, seed=42, comfyui_path=None, cancel_check=None, free_after=False):
        assert isinstance(reference_images, list) and len(reference_images) >= 1
        return await fake_gen_image(self, prompt, width, height, seed, comfyui_path)

    assert list(inspect.signature(fake_gen_kontext).parameters.keys()) == list(real_kontext_sig.parameters.keys())

    music_prompts_seen = []

    async def fake_gen_music(self, prompt, duration=12.0, seed=42, comfyui_path=None, cancel_check=None, free_after=True):
        music_prompts_seen.append(prompt)
        p = str(tmp_path / "audio" / f"music_{seed}.wav")
        return {"path": _write_wav(p, duration=min(4.0, duration))}

    async def fake_supports_video(self, path=None):
        return True

    video_calls = []

    async def fake_gen_video(self, prompt, width=1080, height=1920, duration=2.5, seed=42, image_path=None, reference_images=None, comfyui_path=None, **kwargs):
        video_calls.append(seed)
        p = str(tmp_path / "videos" / f"shot_{seed}_{len(video_calls)}.mp4")
        return {"path": _write_mp4(p, duration=max(2.0, float(duration)))}

    async def fake_llm_storyboard(self, system_prompt, user_prompt, model=None, json_mode=False, temperature=None):
        import json as _json
        return _json.dumps({
            "shots": [
                {
                    "camera_direction": "24mm wide establishing shot",
                    "character_action": "Kael surveys Ugarit harbor docks at dawn as copper arrives",
                    "character_state": "alert, scanning the pier",
                    "visual_prompt": "24mm wide establishing shot of Ugarit harbor docks at dawn",
                    "sfx_prompt": "harbor waves and gull cries",
                    "sfx_trigger_offset_s": 0.2,
                },
                {
                    "camera_direction": "50mm medium tracking shot",
                    "character_action": "Kael inspects the bronze ledger by the stone quay",
                    "character_state": "focused, frowning at missing entries",
                    "visual_prompt": "50mm medium shot of Ugarit harbor quay ledger inspection",
                    "sfx_prompt": "parchment rustle and footsteps",
                    "sfx_trigger_offset_s": 0.3,
                },
            ]
        })

    monkeypatch.setattr(LongformStoryDirector, "generate_screenplay", fake_generate_screenplay)
    monkeypatch.setattr("app.services.llm_service.LLMService.generate", fake_llm_storyboard)
    monkeypatch.setattr("app.services.tts_service.TTSService.generate_voice", fake_tts)
    monkeypatch.setattr("app.services.comfyui_service.ComfyUIService.generate_image", fake_gen_image)
    monkeypatch.setattr("app.services.comfyui_service.ComfyUIService.generate_kontext_keyframe", fake_gen_kontext)
    monkeypatch.setattr("app.services.comfyui_service.ComfyUIService.generate_music", fake_gen_music)
    monkeypatch.setattr("app.services.comfyui_service.ComfyUIService.supports_video_generation", fake_supports_video)
    monkeypatch.setattr("app.services.comfyui_service.ComfyUIService.generate_video", fake_gen_video)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Reject unsuitable runtime when target is 55s vs 17.5s planned
        bad_plan = await client.post(
            "/api/v1/longform/plan",
            json={
                "title": "Mismatch",
                "topic": "Fall of the Bronze Age",
                "video_format": "shorts",
                "target_runtime_value": 16,
                "runtime_unit": "seconds",
                "tolerance_seconds": 3,
            },
        )
        assert bad_plan.status_code == 400

        plan_res = await client.post(
            "/api/v1/longform/plan",
            json={
                "title": "Bronze Age Mini",
                "topic": "Fall of the Bronze Age",
                "video_format": "shorts",
                "target_runtime_value": 52,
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
        assert len(music_prompts_seen) == 7
        assert len(data["audio_plan"]["cue_sheet"]) > 0
        final_vid = data["export_package"]["video_path"]
        assert os.path.isfile(final_vid)
        # Reconciled duration must match timeline (~52s), NOT 14 * 1.4s = 19.6s!
        assert probe_media_duration(final_vid) >= 47.0
        assert len(data["export_package"]["chapters"]) == 7
        assert data["qa_report"]["passed"] is True, data["qa_report"]["findings"]
        assert len(data["qa_report"]["sampled_frame_paths"]) == len(data["shot_plan"]["shots"])

        # Resume test: calling /produce again skips all 7 already-approved shots (0 new video calls)
        before_calls = len(video_calls)
        resume_res = await client.post(f"/api/v1/longform/{project_id}/produce")
        assert resume_res.status_code == 200
        assert len(video_calls) == before_calls

        # Retry single shot -> invalidates stale export_package & qa_report
        first_shot_id = data["shot_plan"]["shots"][0]["shot_id"]
        retry_res = await client.post(
            f"/api/v1/longform/{project_id}/shots/{first_shot_id}/retry",
            json={"prompt_override": "Updated camera push-in"},
        )
        assert retry_res.status_code == 200
        assert retry_res.json()["attempts"] >= 2

        state_after_retry = (await client.get(f"/api/v1/longform/{project_id}")).json()
        assert state_after_retry["export_package"] is None
        assert state_after_retry["qa_report"] is None
        assert state_after_retry["status"] == "rendering"


@pytest.mark.asyncio
async def test_strict_storyboard_validation_and_three_state_qa(tmp_path, monkeypatch):
    from app.services.longform_qa import LongformQAService
    from app.services.longform_renderer import LongformTimeline, TimelineEntry, YouTubeExportPackage
    from app.services.longform_audio import LongformAudioPlan
    from app.services.longform_shot_planner import _LLMShotItem

    sp = _sample_screenplay()
    cfg = LongformConfig(topic="Bronze Age", video_format="longform", target_runtime_value=420, runtime_unit="seconds")

    # Reject wrong count and repetitive action in storyboard
    bad_shots = [
        _LLMShotItem(camera_direction="24mm wide", character_action="Kael walks on the harbor dock", character_state="alert", visual_prompt="harbor dock wide"),
        _LLMShotItem(camera_direction="85mm close", character_action="Kael walks on the harbor dock", character_state="alert", visual_prompt="harbor dock close"),
    ]
    errs = LongformShotPlanner.validate_scene_storyboard(sp.scenes[0], bad_shots, expected_count=12)
    assert any("Expected 12" in e for e in errs)
    errs2 = LongformShotPlanner.validate_scene_storyboard(sp.scenes[0], bad_shots, expected_count=2)
    assert any("repeat the same action" in e for e in errs2)

    # Strict mode raises when LLM fails
    async def broken_llm(*args, **kwargs):
        raise RuntimeError("LLM offline")

    monkeypatch.setattr("app.services.llm_service.LLMService.generate", broken_llm)
    with pytest.raises(ValueError, match="Weak or invalid storyboard"):
        await LongformShotPlanner.build_shot_plan_with_llm("lf_strict", cfg, sp, strict=True, max_attempts=1)

    # 3-state QA: when require_visual_qa=True and vision review fails -> qa_status == "incomplete"
    monkeypatch.setattr(type(settings), "ASSETS_DIR", property(lambda self: str(tmp_path)))
    shot_plan = LongformShotPlanner.build_shot_plan("lf_qa", cfg, sp)
    one_vid = _write_mp4(str(tmp_path / "v.mp4"), duration=1.0)
    # Give each shot its own file so duplicate_shot_clip doesn't trigger
    entries = []
    t = 0.0
    for idx, sh in enumerate(shot_plan.shots):
        sh_p = str(tmp_path / f"sh_{idx}.mp4")
        if idx == 0:
            sh.video_path = one_vid
        else:
            import shutil
            shutil.copy2(one_vid, sh_p)
            sh.video_path = sh_p
        entries.append(TimelineEntry(shot_id=sh.shot_id, scene_number=sh.scene_number, start_s=t, end_s=t + 5.0, duration_s=5.0, video_path=sh.video_path))
        t += 5.0

    # Patch RenderedSceneReviewService.review_clip to return invalid schema on 2nd shot -> incomplete QA
    call_n = {"i": 0}

    async def partial_invalid_review(*args, **kwargs):
        call_n["i"] += 1
        if call_n["i"] == 1:
            return {"passed": True, "summary": "ok"}
        return {}  # invalid/empty schema

    monkeypatch.setattr("app.services.rendered_scene_review.RenderedSceneReviewService.review_clip", partial_invalid_review)
    audit_calls = []

    async def fake_audit_final(*args, **kwargs):
        audit_calls.append(kwargs)
        return {
            "passed": True,
            "score": 88,
            "continuity_score": 85,
            "summary": "Story coherent",
            "story_gaps": [],
            "criteria": {
                "character_visual_continuity": True,
                "scene_progression_advances_story": True,
                "dialogue_visual_match": True,
                "climax_resolves_setup": True,
                "narration_visual_alignment": True,
            },
        }

    monkeypatch.setattr("app.services.rendered_scene_review.RenderedSceneReviewService.audit_final_video", fake_audit_final)
    final_mp4 = _write_mp4(str(tmp_path / "final_420.mp4"), duration=1.0)
    monkeypatch.setattr("app.services.longform_qa.probe_media_duration", lambda p: 420.0)
    report = await LongformQAService.evaluate_async(
        cfg, sp, shot_plan, LongformAudioPlan(),
        LongformTimeline(entries=entries, total_duration_s=420.0),
        YouTubeExportPackage(video_path=final_mp4, title="T", description="D", total_duration_s=420.0),
        require_visual_qa=True,
    )
    assert len(audit_calls) == 1
    assert report.qa_status == "incomplete"
    assert report.passed is False
    assert report.approval_required is True
    assert report.export_approved is False

    # Test approve-export blocks incomplete AND failed QA without explicit audit reason
    from app.services.longform_visuals import LongformVisualGenerator
    LongformVisualGenerator.save_checkpoint(
        "lf_inc_guard",
        {"project_id": "lf_inc_guard", "status": "awaiting_approval", "qa_report": report.model_dump()},
    )
    failed_report = report.model_copy(deep=True)
    failed_report.qa_status = "failed"
    LongformVisualGenerator.save_checkpoint(
        "lf_fail_guard",
        {"project_id": "lf_fail_guard", "status": "awaiting_approval", "qa_report": failed_report.model_dump()},
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        no_override = await client.post("/api/v1/longform/lf_inc_guard/approve-export", json={})
        assert no_override.status_code == 400
        with_override = await client.post(
            "/api/v1/longform/lf_inc_guard/approve-export",
            json={"override_incomplete": True, "reason": "Manually verified all 84 shots in preview"},
        )
        assert with_override.status_code == 200
        assert with_override.json()["qa_report"]["override_audit"]["type"] == "incomplete_qa_override"

        fail_no_reason = await client.post("/api/v1/longform/lf_fail_guard/approve-export", json={"reason": "ok"})
        assert fail_no_reason.status_code == 400
        fail_with_reason = await client.post(
            "/api/v1/longform/lf_fail_guard/approve-export",
            json={"reason": "Minor lighting shift accepted by editor"},
        )
        assert fail_with_reason.status_code == 200
        assert fail_with_reason.json()["qa_report"]["override_audit"]["type"] == "failed_qa_override"

    # Failed story audit (even if marked severity="warning") must fail QA (qa_status == "failed")
    async def failed_audit_final(*args, **kwargs):
        return {
            "passed": False,
            "severity": "warning",
            "score": 42,
            "continuity_score": 45,
            "summary": "Narrative is disconnected",
            "story_gaps": ["Missing climax payoff"],
            "criteria": {
                "character_visual_continuity": True,
                "scene_progression_advances_story": False,
                "dialogue_visual_match": True,
                "climax_resolves_setup": False,
                "narration_visual_alignment": True,
            },
        }

    # FinalVideoAuditResponse must reject missing required 5-criterion fields
    from app.services.rendered_scene_review import FinalVideoAuditResponse
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        FinalVideoAuditResponse.model_validate({
            "score": 90,
            "continuity_score": 90,
            "passed": True,
            "summary": "Missing criteria fields",
            "story_gaps": [],
        })

    # Incomplete story audit schema (missing score/continuity_score/story_gaps) -> qa_status == "incomplete"
    async def incomplete_audit_final(*args, **kwargs):
        return {"passed": True, "summary": "looks fine"}

    monkeypatch.setattr("app.services.rendered_scene_review.RenderedSceneReviewService.review_clip", lambda *a, **k: None)
    # Use async lambda for review_clip passing
    async def ok_review(*args, **kwargs):
        return {"passed": True, "summary": "ok"}

    monkeypatch.setattr("app.services.rendered_scene_review.RenderedSceneReviewService.review_clip", ok_review)
    monkeypatch.setattr("app.services.rendered_scene_review.RenderedSceneReviewService.audit_final_video", failed_audit_final)
    failed_story_rep = await LongformQAService.evaluate_async(
        cfg, sp, shot_plan, LongformAudioPlan(),
        LongformTimeline(entries=entries, total_duration_s=420.0),
        YouTubeExportPackage(video_path=final_mp4, title="T", description="D", total_duration_s=420.0),
        require_visual_qa=True,
    )
    assert failed_story_rep.qa_status == "failed"
    assert failed_story_rep.passed is False
    assert any(f.check_name == "final_story_audit" and f.severity == "critical" for f in failed_story_rep.findings)

    monkeypatch.setattr("app.services.rendered_scene_review.RenderedSceneReviewService.audit_final_video", incomplete_audit_final)
    incomplete_story_rep = await LongformQAService.evaluate_async(
        cfg, sp, shot_plan, LongformAudioPlan(),
        LongformTimeline(entries=entries, total_duration_s=420.0),
        YouTubeExportPackage(video_path=final_mp4, title="T", description="D", total_duration_s=420.0),
        require_visual_qa=True,
    )
    assert incomplete_story_rep.qa_status == "incomplete"
    assert incomplete_story_rep.passed is False

    # Stronger shot-splitting test: narration partitioning, audio segment + cue-sheet sync, continuity, and xfade timeline
    from app.services.longform_audio import AudioCueItem, AudioTrackSegment, LongformAudioProducer
    from app.services.longform_renderer import LongformRenderer

    orig_narr = "Merchant ships unload copper ingots along the stone quay at dawn."
    shot_plan.shots[0].narration_segment = orig_narr
    shot_plan.shots[0].dialogue_indices = [0, 1]
    shot_plan.shots[0].actual_duration_s = 11.0
    old_id = shot_plan.shots[0].shot_id
    src_wav = _write_wav(str(tmp_path / "narr_src.wav"), duration=11.0)
    d1_wav = _write_wav(str(tmp_path / "d1.wav"), duration=2.0)
    d2_wav = _write_wav(str(tmp_path / "d2.wav"), duration=2.0)
    audio_p = LongformAudioPlan(
        narration_segments=[
            AudioTrackSegment(segment_id="narr_old", track_type="narration", scene_number=1, shot_id=old_id, text=orig_narr, audio_path=src_wav, start_time_s=0.0, actual_duration_s=5.0)
        ],
        dialogue_segments=[
            AudioTrackSegment(segment_id="dial_1", track_type="dialogue", scene_number=1, shot_id=old_id, speaker="Kael", text="Check the manifest.", audio_path=d1_wav, start_time_s=1.0, actual_duration_s=2.0),
            AudioTrackSegment(segment_id="dial_2", track_type="dialogue", scene_number=1, shot_id=old_id, speaker="Messenger", text="Ships are burning!", audio_path=d2_wav, start_time_s=7.0, actual_duration_s=2.0),
        ],
        cue_sheet=[
            AudioCueItem(cue_id="c1", track_type="narration", scene_number=1, shot_id=old_id, text=orig_narr, start_s=0.0, end_s=5.0),
            AudioCueItem(cue_id="dial_1", track_type="dialogue", scene_number=1, shot_id=old_id, speaker="Kael", text="Check the manifest.", start_s=1.0, end_s=3.0),
            AudioCueItem(cue_id="dial_2", track_type="dialogue", scene_number=1, shot_id=old_id, speaker="Messenger", text="Ships are burning!", start_s=7.0, end_s=9.0),
        ],
    )
    before_count = len(shot_plan.shots)
    LongformAudioProducer._split_oversized_shots(shot_plan, audio_p, max_clip_s=6.0)
    assert len(shot_plan.shots) == before_count + 1
    assert all((s.actual_duration_s or s.target_duration_s) <= 6.0 for s in shot_plan.shots)
    # Sub-shots must partition narration AND sync both narration & dialogue segments + cues
    sub0, sub1 = shot_plan.shots[0], shot_plan.shots[1]
    assert sub0.narration_segment != sub1.narration_segment
    assert f"{sub0.narration_segment} {sub1.narration_segment}".strip() == orig_narr
    assert sub0.camera_direction != sub1.camera_direction
    assert sub1.character_state
    # 1) Boundary-crossing narration (0.0 -> 7.0s across 5.5s boundary) splits at actual sub-shot start 5.5s
    narr_7s = _write_wav(str(tmp_path / "narr_7s.wav"), duration=7.0)
    audio_p_narr = LongformAudioPlan(
        narration_segments=[
            AudioTrackSegment(segment_id="narr_old", track_type="narration", scene_number=1, shot_id="S01_SH01", text=orig_narr, audio_path=narr_7s, start_time_s=0.0, actual_duration_s=7.0)
        ],
        cue_sheet=[AudioCueItem(cue_id="narr_old", track_type="narration", scene_number=1, shot_id="S01_SH01", text=orig_narr, start_s=0.0, end_s=7.0)],
    )
    sp_narr = shot_plan.model_copy(deep=True)
    sp_narr.shots = [sub0.model_copy(update={"shot_id": "S01_SH01", "narration_segment": orig_narr, "actual_duration_s": 11.0})] + sp_narr.shots[2:]
    LongformAudioProducer._split_oversized_shots(sp_narr, audio_p_narr, max_clip_s=6.0)
    assert audio_p_narr.narration_segments[0].start_time_s == pytest.approx(0.0, abs=0.05)
    assert audio_p_narr.narration_segments[1].start_time_s == pytest.approx(5.5, abs=0.05)

    # 2) Boundary-crossing dialogue (4.5 -> 6.5s across 5.5s boundary) slices across sub0 and sub1
    d_cross_wav = _write_wav(str(tmp_path / "d_cross.wav"), duration=2.0)
    audio_p_cross = LongformAudioPlan(
        narration_segments=[
            AudioTrackSegment(segment_id="narr_old", track_type="narration", scene_number=1, shot_id="S01_SH01", text=orig_narr, audio_path=src_wav, start_time_s=0.0, actual_duration_s=4.0)
        ],
        dialogue_segments=[
            AudioTrackSegment(segment_id="dial_1", track_type="dialogue", scene_number=1, shot_id="S01_SH01", speaker="Kael", text="Check the manifest.", audio_path=d1_wav, start_time_s=1.0, actual_duration_s=2.0),
            AudioTrackSegment(segment_id="dial_cross", track_type="dialogue", scene_number=1, shot_id="S01_SH01", speaker="Messenger", text="Hold the gate right now!", audio_path=d_cross_wav, start_time_s=4.5, actual_duration_s=2.0),
        ],
        cue_sheet=[
            AudioCueItem(cue_id="narr_old", track_type="narration", scene_number=1, shot_id="S01_SH01", text=orig_narr, start_s=0.0, end_s=4.0),
            AudioCueItem(cue_id="dial_1", track_type="dialogue", scene_number=1, shot_id="S01_SH01", speaker="Kael", text="Check the manifest.", start_s=1.0, end_s=3.0),
            AudioCueItem(cue_id="dial_cross", track_type="dialogue", scene_number=1, shot_id="S01_SH01", speaker="Messenger", text="Hold the gate right now!", start_s=4.5, end_s=6.5),
        ],
    )
    shot_plan_cross = shot_plan.model_copy(deep=True)
    shot_plan_cross.shots = [sub0.model_copy(update={"shot_id": "S01_SH01", "narration_segment": orig_narr, "actual_duration_s": 11.0})] + shot_plan_cross.shots[2:]
    LongformAudioProducer._split_oversized_shots(shot_plan_cross, audio_p_cross, max_clip_s=6.0)
    c_sub0, c_sub1 = shot_plan_cross.shots[0], shot_plan_cross.shots[1]
    assert len(audio_p_cross.dialogue_segments) == 3  # dial_1 on sub0, dial_cross split into sub0 & sub1!
    assert audio_p_cross.dialogue_segments[1].shot_id == c_sub0.shot_id
    assert audio_p_cross.dialogue_segments[2].shot_id == c_sub1.shot_id
    assert audio_p_cross.dialogue_segments[2].start_time_s == pytest.approx(5.5, abs=0.05)

    # Missing audio file must fail explicitly instead of silently reusing original
    bad_plan = LongformShotPlan(project_id="bad_slice", shots=[sub0.model_copy(update={"actual_duration_s": 10.0, "shot_id": "S01_SH01"})])
    bad_audio = LongformAudioPlan(
        narration_segments=[
            AudioTrackSegment(segment_id="narr_bad", track_type="narration", scene_number=1, shot_id="S01_SH01", text="One two three", audio_path=str(tmp_path / "missing.wav"), start_time_s=0.0, actual_duration_s=10.0)
        ]
    )
    with pytest.raises(RuntimeError, match="Cannot slice missing audio file"):
        LongformAudioProducer._split_oversized_shots(bad_plan, bad_audio, max_clip_s=6.0)

    # Verify xfade + setpts duration reconciliation on a 2-scene mini timeline (1.7s -> 2.0s, <= 1.45x)
    sp_xf = _sample_screenplay()
    sp_xf.scenes = sp_xf.scenes[:3]
    sp_xf.scenes[0].transition_to_next = "fade"
    for sc in sp_xf.scenes:
        sc.estimated_duration_s = 2.0
    mini_plan = LongformShotPlanner.build_shot_plan("lf_xf", cfg, sp_xf)
    for idx, sh in enumerate(mini_plan.shots):
        sh.actual_duration_s = 2.0
        sh.video_path = _write_mp4(str(tmp_path / f"xf_{idx}.mp4"), duration=2.1)
    monkeypatch.setattr("app.services.longform_renderer.probe_media_duration", probe_media_duration)
    tl, pkg = LongformRenderer.render_final_package(
        LongformConfig(topic="Xfade", video_format="shorts", target_runtime_value=15, runtime_unit="seconds", aspect_ratio="16:9", resolution="720p"),
        sp_xf, mini_plan, LongformAudioPlan(),
    )
    assert os.path.isfile(pkg.video_path)
    assert abs(probe_media_duration(pkg.video_path) - tl.total_duration_s) <= 0.4

    # Excessive stretch (>1.45x) raises ShotTooShortError AND _run_longform_production auto-recovers
    from app.services.longform_renderer import ShotTooShortError
    mini_plan.shots[0].video_path = _write_mp4(str(tmp_path / "xf_too_short.mp4"), duration=0.9)
    with pytest.raises(ShotTooShortError):
        LongformRenderer.render_final_package(
            LongformConfig(topic="Xfade", video_format="shorts", target_runtime_value=15, runtime_unit="seconds", aspect_ratio="16:9", resolution="720p"),
            sp_xf, mini_plan, LongformAudioPlan(),
        )

    # Test per-shot independent recovery + audio resync when TWO shots are short
    from app.api.v1.longform import _run_longform_production
    rec_id = "lf_auto_rec"
    for sh in mini_plan.shots:
        sh.approved = True
        sh.keyframe_path = None
    mini_plan.shots[0].video_path = _write_mp4(str(tmp_path / "rec_short0.mp4"), duration=0.9)
    mini_plan.shots[1].video_path = _write_mp4(str(tmp_path / "rec_short1.mp4"), duration=0.9)
    mini_plan.shots[2].video_path = _write_mp4(str(tmp_path / "rec_ok2.mp4"), duration=2.1)
    rec_audio_plan = LongformAudioPlan(
        narration_segments=[
            AudioTrackSegment(
                segment_id="narr_s3", track_type="narration", scene_number=3,
                shot_id=mini_plan.shots[2].shot_id, text="Final scene.",
                audio_path=d1_wav, start_time_s=4.5, actual_duration_s=1.5,
            )
        ],
        cue_sheet=[
            AudioCueItem(
                cue_id="narr_s3", track_type="narration", scene_number=3,
                shot_id=mini_plan.shots[2].shot_id, text="Final scene.",
                start_s=4.5, end_s=6.0,
            )
        ],
    )
    LongformVisualGenerator.save_checkpoint(
        rec_id,
        {
            "project_id": rec_id,
            "status": "planned",
            "config": LongformConfig(title="Rec", topic="Xfade", video_format="shorts", target_runtime_value=15, runtime_unit="seconds", aspect_ratio="16:9", resolution="720p").model_dump(),
            "screenplay": sp_xf.model_dump(),
            "shot_plan": mini_plan.model_dump(),
            "audio_plan": rec_audio_plan.model_dump(),
        },
    )

    async def fake_rec_retry(self, cfg_r, sp_r, shot_id_r, prompt_override=None):
        sh_t = next(s for s in sp_r.shots if s.shot_id == shot_id_r)
        sh_t.video_path = _write_mp4(str(tmp_path / f"rec_still_short_{shot_id_r}.mp4"), duration=0.9)
        sh_t.approved = True
        return sh_t

    async def fake_rec_all(self, cfg_r, sp_r, on_checkpoint=None):
        return sp_r

    monkeypatch.setattr(LongformVisualGenerator, "generate_all_shots", fake_rec_all)
    monkeypatch.setattr(LongformVisualGenerator, "retry_single_shot", fake_rec_retry)
    rec_state = await _run_longform_production(rec_id)
    assert os.path.isfile(rec_state["export_package"]["video_path"])
    assert any("revising slot duration" in ev.get("detail", "") and "resyncing audio" in ev.get("detail", "") for ev in rec_state.get("job_history", []))
    # Downstream scene 3 narration start_time_s must have shifted earlier from 4.5s after shots 0 & 1 shrank!
    assert rec_state["audio_plan"]["narration_segments"][0]["start_time_s"] < 4.5

    # Verify rendered mixed audio is physically trimmed by FFmpeg atrim when a shot shrinks
    long_5s_wav = _write_wav(str(tmp_path / "long_5s.wav"), duration=5.0)
    trim_plan = LongformShotPlan(
        project_id="lf_trim_check",
        shots=[mini_plan.shots[0].model_copy(update={"shot_id": "S01_SH01", "actual_duration_s": 5.0})],
    )
    trim_audio = LongformAudioPlan(
        narration_segments=[
            AudioTrackSegment(
                segment_id="narr_trim", track_type="narration", scene_number=1,
                shot_id="S01_SH01", text="Long speech.", audio_path=long_5s_wav,
                start_time_s=0.0, actual_duration_s=5.0,
            )
        ],
        total_audio_duration_s=5.0,
    )
    LongformAudioProducer.resync_audio_after_shot_resize(
        trim_plan, trim_audio, "S01_SH01", new_duration_s=1.2, output_dir=str(tmp_path / "trim_out")
    )
    assert trim_audio.mixed_audio_path and os.path.isfile(trim_audio.mixed_audio_path)
    assert probe_media_duration(trim_audio.mixed_audio_path) <= 1.35


@pytest.mark.asyncio
async def test_seven_minute_420s_audio_loop_and_timeline_plan(tmp_path, monkeypatch):
    from app.services.longform_audio import LongformAudioProducer

    monkeypatch.setattr(type(settings), "ASSETS_DIR", property(lambda self: str(tmp_path)))
    cfg = LongformConfig(
        title="Bronze Age 7-Min",
        topic="Fall of the Bronze Age",
        video_format="longform",
        target_runtime_value=7,
        runtime_unit="minutes",
        tolerance_seconds=10,
    )
    sp = _sample_screenplay()
    shot_plan = LongformShotPlanner.build_shot_plan("lf_420_prod", cfg, sp)
    assert len(shot_plan.shots) == 84  # 7*12 shots (~418s)

    async def fake_tts(self, text, voice=None, emotion="auto", pause_before_ms=0, pause_after_ms=0):
        out = str(tmp_path / "audio" / f"{abs(hash(text)) % 100000}.wav")
        return _write_wav(out, duration=max(0.8, round(len(text.split()) / 2.45, 2)))

    async def fake_gen_music(self, prompt, duration=12.0, seed=42, comfyui_path=None, cancel_check=None, free_after=True):
        # Simulate ComfyUI 30s cap; mix_tracks must loop it to cover the 60s scenes
        p = str(tmp_path / "audio" / f"mus_{seed}.wav")
        return {"path": _write_wav(p, duration=2.0)}

    monkeypatch.setattr("app.services.tts_service.TTSService.generate_voice", fake_tts)
    monkeypatch.setattr("app.services.comfyui_service.ComfyUIService.generate_music", fake_gen_music)

    audio_plan = await LongformAudioProducer().produce_audio(sp, shot_plan)
    assert audio_plan.mixed_audio_path and os.path.isfile(audio_plan.mixed_audio_path)
    mix_dur = probe_media_duration(audio_plan.mixed_audio_path)
    # Full 7-minute mix (~418s) within 420s ± 10s
    assert 410.0 <= mix_dur <= 430.0


def test_director_coerces_omitted_screenplay_keys():
    from app.services.longform_director import REQUIRED_NARRATIVE_BEATS, LongformScreenplay

    cfg = LongformConfig(
        title="The Little Star",
        topic="Cloudy and Pip help a fallen little star return to the sky",
        video_format="shorts",
        target_runtime_value=45,
        runtime_unit="seconds",
    )
    distinct_descs = [
        "Sunlight fades across the silver pine ridge as distant thunder rumbles.",
        "Cloudy floats over the mossy canyon while Pip hops onto a branch.",
        "A tiny cracked lantern star lies dimming inside a shallow creek bed.",
        "They weave a basket from willow reeds to lift the fragile ember.",
        "Sudden crosswinds scatter dry leaves and tip their woven sling.",
        "Pip dives beneath the gust while Cloudy cushions the falling spark.",
        "Warm moonlight lifts the healed star back into the quiet constellation.",
    ]
    raw_qwen_like = {
        "title": "The Little Star",
        "characters": [
            {"name": "Cloudy", "appearance": "fluffy little cloud", "voice_profile": "af_bella"},
            {"name": "Pip", "appearance": "small golden bird", "voice_profile": "am_michael"},
        ],
        "scenes": [
            {
                "scene_number": i + 1,
                "story_beat": beat,
                "location": f"Spot {i + 1}",
                "scene_description": distinct_descs[i],
                "narration": f"Chapter {i + 1}: {distinct_descs[i]}",
                "dialogue": [],
                "estimated_duration_s": 6.5,
            }
            for i, beat in enumerate(REQUIRED_NARRATIVE_BEATS)
        ],
    }
    coerced = LongformStoryDirector._coerce_screenplay_dict(raw_qwen_like, cfg)
    sp = LongformScreenplay.model_validate(coerced)
    assert sp.logline
    assert sp.beginning and sp.resolution
    assert sp.characters[0].character_id == "cloudy"
    assert sp.characters[1].character_id == "pip"
    assert all(sc.title for sc in sp.scenes)
    assert LongformStoryDirector.validate_screenplay(sp).valid is True


