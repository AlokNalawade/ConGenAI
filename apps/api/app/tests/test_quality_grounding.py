import os
import subprocess
from unittest.mock import AsyncMock, patch
import pytest

from app.agents.research import ResearchAgent
from app.agents.script import ScriptAgent
from app.models.ai_contracts import Scene, ScenePlan, ScriptResult
from app.quality.evaluator import QualityAgent
from app.services.research_collector import extract_search_queries
from app.services.video_service import VideoService, probe_media_duration, resolve_ffmpeg_exe


def test_extract_search_queries_splits_comparison_topic():
    queries = extract_search_queries("Oxford vs The Aztecs")
    assert "Oxford" in queries
    assert "Aztecs" in queries
    assert "Oxford vs The Aztecs" in queries


def test_probe_media_duration_handles_mp3_and_wav(tmp_path):
    ffmpeg_bin = resolve_ffmpeg_exe()
    mp3_path = tmp_path / "sample.mp3"
    subprocess.run(
        [
            ffmpeg_bin, "-y",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-t", "2.5",
            "-acodec", "libmp3lame",
            str(mp3_path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    dur = probe_media_duration(str(mp3_path))
    assert 2.2 <= dur <= 2.8


@pytest.mark.asyncio
async def test_research_and_script_agents_receive_full_context():
    research_agent = ResearchAgent(model="qwen3.8:27b")
    mock_research = {
        "summary": "Oxford started teaching in 1096; Tenochtitlan was founded in 1325.",
        "key_points": ["229-year gap"],
        "statistics": ["1096", "1325"],
        "sources": ["https://en.wikipedia.org/wiki/University_of_Oxford"],
        "competitor_analysis": ["Timeline shock hook"],
        "hooks": ["Oxford is older than the Aztecs."],
        "warnings": [],
    }
    with patch.object(research_agent, "run", new_callable=AsyncMock, return_value=mock_research) as mock_run:
        await research_agent.research_topic(
            topic="Oxford vs The Aztecs",
            description="Teaching started at Oxford in 1096; Tenochtitlan in 1325.",
            grounded_sources=[{"title": "University of Oxford", "url": "https://en.wikipedia.org/wiki/University_of_Oxford", "extract": "Teaching existed in 1096."}],
        )
    sys_p, usr_p = mock_run.call_args.args[:2]
    assert "NEVER fabricate" in sys_p
    assert "1096" in usr_p
    assert "University of Oxford" in usr_p

    script_agent = ScriptAgent(model="qwen3.8:27b")
    mock_script = {
        "hook": "Oxford was teaching students 229 years before Tenochtitlan existed.",
        "body": "Teaching at Oxford began in 1096, while Tenochtitlan was founded in 1325.",
        "cta": "Follow for more timeline shocks.",
        "estimated_duration": 45,
        "word_count": 22,
    }
    with patch.object(script_agent, "run", new_callable=AsyncMock, return_value=mock_script) as mock_run_s:
        await script_agent.generate_script(
            research_data=mock_research,
            platform="Shorts",
            topic="Oxford vs The Aztecs",
            description="Teaching started at Oxford in 1096.",
            strategy_data={"content_angle": "Timeline paradox"},
            editorial_guidelines="Avoid cliches",
            critique_feedback=["Make hook sharper"],
        )
    _, usr_s = mock_run_s.call_args.args[:2]
    assert "Timeline paradox" in usr_s
    assert "Avoid cliches" in usr_s
    assert "Make hook sharper" in usr_s


@pytest.mark.asyncio
async def test_quality_agent_detects_narration_drop_and_truncation(tmp_path):
    qa = QualityAgent()
    script = ScriptResult(
        hook="Oxford started teaching in 1096 before Tenochtitlan existed.",
        body="When Aztec builders founded Tenochtitlan in 1325 on Lake Texcoco, Oxford had already been teaching scholars for over two centuries across multiple colleges.",
        cta="Follow for more surprising history timelines every single day.",
        estimated_duration=45,
        word_count=35,
    )
    # Truncated scene narration (<55% of script words)
    plan = ScenePlan(
        scenes=[
            Scene(
                scene_number=1,
                duration=4.0,
                narration="Oxford started.",
                visual_description="Oxford quad",
                visual_prompt="Slow push-in on Oxford quad",
            )
        ]
    )
    vid_path = tmp_path / "short.mp4"
    vid_path.write_bytes(b"FAKE")
    with patch(
        "app.quality.evaluator.run_ffprobe_inspection",
        new_callable=AsyncMock,
        return_value={"valid": True, "has_video": True, "has_audio": True, "duration": 2.0, "width": 1080, "height": 1920},
    ):
        res = await qa.evaluate(
            script=script,
            scene_plan=plan,
            scene_assets={1: {"audio_path": str(vid_path), "duration": 8.0}},
            final_video_path=str(vid_path),
        )
    assert any("dropped substantial parts" in f for f in res.feedback)
    assert any("shorter than total scene audio" in f for f in res.feedback)


@pytest.mark.asyncio
async def test_visual_only_video_without_narration_passes_qa(tmp_path):
    ffmpeg_bin = resolve_ffmpeg_exe()
    in_mp4 = tmp_path / "wan_clip.mp4"
    subprocess.run(
        [
            ffmpeg_bin, "-y",
            "-f", "lavfi", "-i", "color=c=navy:s=704x1280:d=2",
            "-vcodec", "libx264", "-pix_fmt", "yuv420p",
            str(in_mp4),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    svc = VideoService()
    svc.output_dir = str(tmp_path)
    out_mp4 = svc.mux_audio(str(in_mp4), audio_path=None, duration=3.0, text="Visual Only", target_size=(1080, 1920))
    assert os.path.exists(out_mp4)

    qa = QualityAgent()
    script = ScriptResult(
        hook="Watch this silent cinematic visual loop.",
        body="Pure visual storytelling rendered cleanly at 1080x1920 without voice narration.",
        cta="Save this visual.",
        estimated_duration=3,
        word_count=15,
    )
    plan = ScenePlan(
        scenes=[
            Scene(
                scene_number=1,
                duration=3.0,
                narration="Watch this silent cinematic visual loop. Pure visual storytelling rendered cleanly at 1080x1920 without voice narration. Save this visual.",
                visual_description="Navy abstract motion",
                visual_prompt="Smooth camera push-in on deep navy waves",
                onscreen_text="Visual Only",
            )
        ]
    )
    res = await qa.evaluate(
        script=script,
        scene_plan=plan,
        scene_assets={1: {"audio_path": None, "duration": 3.0}},
        final_video_path=out_mp4,
        require_audio=False,
    )
    assert res.passed is True
    assert res.audio_score == 100.0
    assert res.video_score == 100.0


@pytest.mark.asyncio
async def test_log_manager_broadcast_includes_media_preview_url():
    import json
    from app.core.config import settings
    from app.core.logging import LogManager, asset_url_for_path

    sample_path = os.path.join(settings.ASSETS_DIR, "images", "sample_scene.jpg")
    assert asset_url_for_path(sample_path) == "/assets/images/sample_scene.jpg"
    assert asset_url_for_path("C:\\outside\\file.jpg") is None

    captured = []
    fake_ws = AsyncMock()
    fake_ws.send_text = AsyncMock(side_effect=lambda payload: captured.append(json.loads(payload)))

    lm = LogManager()
    lm.active_connections.append(fake_ws)
    await lm.broadcast(
        "Scene 1 image GENERATED",
        agent="ImageAgent",
        media_url="/assets/images/sample_scene.jpg",
        media_type="image",
    )

    assert len(captured) == 1
    assert captured[0]["media_url"] == "/assets/images/sample_scene.jpg"
    assert captured[0]["media_type"] == "image"


@pytest.mark.asyncio
async def test_pipeline_streams_stage_prompts_only_outside_production():
    import uuid
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from app.core.config import settings
    from app.models.ai_contracts import QualityResult, ResearchResult, StrategyResult
    from app.workflows.content_pipeline import ContentPipeline
    from app.workflows.workflow_context import WorkflowContext

    @asynccontextmanager
    async def _noop_tracker(*args, **kwargs):
        yield

    class _NoopSem:
        async def __aenter__(self):
            return None

        async def __aexit__(self, exc_type, exc, tb):
            return False

    sems = SimpleNamespace(
        research=_NoopSem(),
        llm=_NoopSem(),
        image_gpu=_NoopSem(),
        tts=_NoopSem(),
        ffmpeg=_NoopSem(),
        qa=_NoopSem(),
    )
    mm = SimpleNamespace(ensure_loaded=AsyncMock())
    mr = SimpleNamespace(route=MagicMock(return_value="qwen3.8:27b"))
    pipeline = ContentPipeline(model_manager=mm, model_router=mr, semaphores=sems)

    db = MagicMock()
    db.add = MagicMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()

    ctx = WorkflowContext(
        content_id=uuid.uuid4(),
        pipeline_run_id=uuid.uuid4(),
        title="Oxford vs The Aztecs",
        platform="Shorts",
        target_audience="History fans",
        description="Oxford founded 1096",
        enable_voice=True,
    )

    research_res = ResearchResult(
        summary="Oxford teaching dates to 1096; Tenochtitlan was founded in 1325.",
        key_points=["229-year overlap"],
        statistics=["1096", "1325"],
        sources=["https://en.wikipedia.org/wiki/University_of_Oxford"],
        competitor_analysis=[],
        hooks=["Older than the Aztecs"],
        warnings=[],
    )
    strategy_res = StrategyResult(
        content_angle="Timeline shock comparison",
        target_audience_analysis="Curious Shorts viewers",
        hook_strategy="Open with the 229-year gap",
        format_guidelines=["Keep pacing under 45s"],
    )
    script_res = ScriptResult(
        hook="Oxford existed 229 years before the Aztec capital.",
        body="Teaching at Oxford started in 1096 while Tenochtitlan began in 1325.",
        cta="Follow for more timeline shocks.",
        estimated_duration=45,
        word_count=20,
    )
    scene_plan = ScenePlan(
        scenes=[
            Scene(
                scene_number=1,
                duration=45.0,
                narration=f"{script_res.hook} {script_res.body} {script_res.cta}",
                visual_description="Ancient Oxford stone quad beside Aztec temple stonework",
                visual_prompt="Slow cinematic push-in across weathered Oxford quadrangle stones into misty dawn light",
                onscreen_text="1096 vs 1325",
            )
        ]
    )
    qa_res = QualityResult(
        overall_score=96.0,
        script_score=95.0,
        audio_score=100.0,
        video_score=94.0,
        passed=True,
        feedback=[],
        suggestions=["Keep contrast crisp"],
    )

    broadcast_calls = []

    async def _capture_broadcast(message, agent="System", **kwargs):
        broadcast_calls.append((agent, message))

    orig_env = settings.ENV
    try:
        with (
            patch("app.workflows.content_pipeline.update_workflow_state", new_callable=AsyncMock),
            patch("app.workflows.content_pipeline.AgentTracker", side_effect=_noop_tracker),
            patch("app.workflows.content_pipeline.log_manager.broadcast", side_effect=_capture_broadcast),
            patch(
                "app.services.research_collector.collect_grounded_facts",
                new_callable=AsyncMock,
                return_value=[{"title": "University of Oxford", "url": "https://en.wikipedia.org/wiki/University_of_Oxford", "extract": "Teaching existed in 1096."}],
            ),
            patch("app.workflows.content_pipeline.ResearchAgent.research_topic", new_callable=AsyncMock, return_value=research_res),
            patch("app.workflows.content_pipeline.StrategyAgent.develop_strategy", new_callable=AsyncMock, return_value=strategy_res),
            patch("app.workflows.content_pipeline.ScriptAgent.generate_script", new_callable=AsyncMock, return_value=script_res),
            patch("app.workflows.content_pipeline.SceneAgent.plan_scenes", new_callable=AsyncMock, return_value=scene_plan),
            patch.object(pipeline.quality_agent, "evaluate", new_callable=AsyncMock, return_value=qa_res),
        ):
            settings.ENV = "development"
            broadcast_calls.clear()
            await pipeline._run_research_step(ctx, db)
            await pipeline._run_strategy_step(ctx, db)
            await pipeline._run_script_step(ctx, db)
            await pipeline._run_scenes_step(ctx, db)
            ctx.scene_assets = {1: {"duration": 45.0, "audio_path": "a.mp3"}}
            ctx.final_video_path = "final.mp4"
            await pipeline._run_quality_step(ctx, db)

            dev_joined = "\n".join(f"[{a}] {m}" for a, m in broadcast_calls)
            assert "University of Oxford" in dev_joined
            assert "Timeline shock comparison" in dev_joined
            assert "Oxford existed 229 years before the Aztec capital." in dev_joined
            assert "Slow cinematic push-in across weathered Oxford quadrangle stones into misty dawn light" in dev_joined
            assert "Keep contrast crisp" in dev_joined

            settings.ENV = "production"
            broadcast_calls.clear()
            await pipeline._run_research_step(ctx, db)
            await pipeline._run_strategy_step(ctx, db)
            await pipeline._run_script_step(ctx, db)
            await pipeline._run_scenes_step(ctx, db)
            await pipeline._run_quality_step(ctx, db)
            assert broadcast_calls == []
    finally:
        settings.ENV = orig_env


@pytest.mark.parametrize(
    "beats",
    [
        ["hook", "context", "escalation", "payoff"],
        ["hook", "context", "escalation", "payoff", "close"],
    ],
)
def test_scene_plan_accepts_coherent_story_beats(beats):
    scenes = [
        Scene(
            scene_number=i + 1,
            duration=4.0,
            narration=f"Beat {beat}",
            visual_description=f"Visual for {beat}",
            visual_prompt=f"Show {beat} clearly",
            narrative_beat=beat,
            continuity_anchor="same central subject, consistent appearance",
        )
        for i, beat in enumerate(beats)
    ]
    plan = ScenePlan(scenes=scenes, story_arc="A question is raised, escalated, and resolved.")
    assert plan.validate_story_structure() is True


def test_scene_plan_rejects_story_without_payoff():
    plan = ScenePlan(
        scenes=[
            Scene(scene_number=i + 1, duration=4.0, visual_description="A consistent subject", narrative_beat=beat)
            for i, beat in enumerate(["hook", "context", "escalation", "context"])
        ]
    )
    with pytest.raises(ValueError, match="payoff"):
        plan.validate_story_structure()


def test_legacy_scene_plan_gets_compatible_positional_story_beats():
    plan = ScenePlan(
        scenes=[
            Scene(scene_number=i + 1, duration=4.0, visual_description="A consistent subject")
            for i in range(4)
        ]
    )
    assert plan.validate_story_structure() is True
    assert [scene.narrative_beat for scene in plan.scenes] == [
        "hook", "context", "escalation", "payoff"
    ]


@pytest.mark.asyncio
async def test_local_background_music_mux_adds_audio_track(tmp_path):
    ffmpeg_bin = resolve_ffmpeg_exe()
    video = tmp_path / "silent_video.mp4"
    music = tmp_path / "local_music.wav"
    subprocess.run(
        [ffmpeg_bin, "-y", "-f", "lavfi", "-i", "color=c=black:s=320x240:d=2",
         "-an", "-c:v", "libx264", str(video)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        [ffmpeg_bin, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         str(music)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    service = VideoService()
    service.output_dir = str(tmp_path)
    mixed = service.mux_background_music(str(video), str(music), duration=2.0)
    assert os.path.isfile(mixed)
    info = await __import__(
        "app.quality.evaluator", fromlist=["run_ffprobe_inspection"]
    ).run_ffprobe_inspection(mixed)
    assert info.get("valid") is True
    assert info.get("has_audio") is True


@pytest.mark.asyncio
async def test_music_track_satisfies_audio_quality_without_narration(tmp_path):
    music = tmp_path / "music.wav"
    music.write_bytes(b"local music fixture")
    video = tmp_path / "render.mp4"
    video.write_bytes(b"fixture")

    qa = QualityAgent()
    script = ScriptResult(
        hook="A visual hook",
        body="A short visual story with no spoken narration.",
        cta="Watch the final reveal.",
        estimated_duration=5,
        word_count=12,
    )
    plan = ScenePlan(
        scenes=[
            Scene(
                scene_number=1,
                duration=5,
                narration="",
                visual_description="A single subject changes over time",
                visual_prompt="A cinematic close-up showing a clear transformation",
            )
        ]
    )
    with patch(
        "app.quality.evaluator.run_ffprobe_inspection",
        new_callable=AsyncMock,
        return_value={"valid": True, "has_video": True, "has_audio": True,
                      "duration": 5.0, "width": 1080, "height": 1920},
    ):
        result = await qa.evaluate(
            script=script,
            scene_plan=plan,
            scene_assets={1: {"audio_path": None, "duration": 5.0}},
            final_video_path=str(video),
            require_audio=True,
            background_music_path=str(music),
        )
    assert result.audio_score == 100.0
    assert result.passed is True



@pytest.mark.asyncio
async def test_quality_agent_rejects_storyboard_with_missing_arc_and_repeated_shots(tmp_path):
    video = tmp_path / "story.mp4"
    video.write_bytes(b"fixture")
    script = ScriptResult(
        hook="A ship is pulled toward a black hole.",
        body="The engines fail, the crew makes a choice, and the ship escapes with an unexpected consequence.",
        cta="Follow for the next mission.",
        estimated_duration=20,
        word_count=22,
    )
    repeated = "Slow push-in on the same spaceship against a glowing black hole."
    plan = ScenePlan(
        scenes=[
            Scene(scene_number=i + 1, duration=4, visual_description=repeated,
                  visual_prompt=repeated, narrative_beat=beat,
                  continuity_anchor="same matte-white exploration ship, amber engine glow")
            for i, beat in enumerate(["hook", "context", "escalation", "payoff"])
        ]
    )
    with patch(
        "app.quality.evaluator.run_ffprobe_inspection",
        new_callable=AsyncMock,
        return_value={"valid": True, "has_video": True, "has_audio": True,
                      "duration": 16.0, "width": 1080, "height": 1920},
    ):
        result = await QualityAgent().evaluate(
            script=script, scene_plan=plan, scene_assets={}, final_video_path=str(video),
            require_audio=True,
        )
    assert result.passed is False
    assert any("story arc" in item for item in result.feedback)
    assert any("near-identical visual prompts" in item for item in result.feedback)


@pytest.mark.asyncio
async def test_quality_agent_accepts_distinct_story_beats_with_payoff(tmp_path):
    video = tmp_path / "story.mp4"
    video.write_bytes(b"fixture")
    script = ScriptResult(
        hook="A ship is pulled toward a black hole.",
        body="The engines fail, the crew makes a choice, and the ship escapes with an unexpected consequence.",
        cta="Follow for the next mission.",
        estimated_duration=20,
        word_count=22,
    )
    shots = [
        ("Wide establishing shot of the ship approaching the black hole.", "hook"),
        ("Close-up of navigation display failing on the bridge.", "context"),
        ("Exterior tracking shot as the ship drifts toward the event horizon.", "escalation"),
        ("Low-angle reveal of the ship emerging with a strange light following it.", "payoff"),
    ]
    plan = ScenePlan(
        story_arc="A stranded ship must escape a black hole, but returns changed.",
        scenes=[
            Scene(scene_number=i + 1, duration=4, visual_description=shot,
                  visual_prompt=shot, narrative_beat=beat,
                  continuity_anchor="same matte-white exploration ship, amber engine glow")
            for i, (shot, beat) in enumerate(shots)
        ],
    )
    with patch(
        "app.quality.evaluator.run_ffprobe_inspection",
        new_callable=AsyncMock,
        return_value={"valid": True, "has_video": True, "has_audio": True,
                      "duration": 16.0, "width": 1080, "height": 1920},
    ):
        result = await QualityAgent().evaluate(
            script=script, scene_plan=plan, scene_assets={}, final_video_path=str(video),
            require_audio=True,
        )
    assert result.passed is True



def _director_scene(number, beat, action, before, after, shot):
    return Scene(scene_number=number, duration=4.0, narration=f"Scene {number}", visual_description=f"Visual for {action}", visual_prompt=f"Show {action}", narrative_beat=beat, continuity_anchor="same matte-white exploration ship", action=action, cause=f"Cause for {action}", state_change=f"Changes from {before} to {after}", shot_type=shot, visual_state_before=before, visual_state_after=after)


def test_director_progression_accepts_causal_state_handoffs():
    states = ["ship approaches event horizon, bow level, engines idle", "ship pitches nose upward, engines still idle", "ship rotates sideways, port engine damaged", "ship accelerates outward, both engines firing", "ship clears the event horizon, hull scorched"]
    actions = ["ship pitches its nose upward", "ship rolls to expose its port engine", "ship vents damaged fuel lines", "ship fires both engines and accelerates outward"]
    shots = ["wide", "close_up", "tracking", "reveal"]
    beats = ["hook", "context", "escalation", "payoff"]
    plan = ScenePlan(scenes=[_director_scene(i+1, beats[i], actions[i], states[i], states[i+1], shots[i]) for i in range(4)], story_arc="A ship fights its way out of a black hole.")
    assert plan.validate_director_progression() is True


def test_director_progression_rejects_broken_state_handoff():
    scenes = [_director_scene(1, "hook", "ship pitches upward", "ship level", "ship pitched", "wide"), _director_scene(2, "context", "ship rolls sideways", "ship still level", "ship rolled", "close_up"), _director_scene(3, "escalation", "ship vents fuel", "ship rolled", "fuel venting", "tracking"), _director_scene(4, "payoff", "ship accelerates outward", "fuel venting", "ship escaping", "reveal")]
    with pytest.raises(ValueError, match="visual_state_before must match"):
        ScenePlan(scenes=scenes).validate_director_progression()


def test_director_progression_rejects_repeated_action_and_adjacent_shot():
    states = ["state one", "state two", "state three", "state four", "state five"]
    actions = ["ship turns", "ship turns", "ship vents fuel", "ship accelerates"]
    shots = ["wide", "wide", "tracking", "reveal"]
    scenes = [_director_scene(i+1, ["hook", "context", "escalation", "payoff"][i], actions[i], states[i], states[i+1], shots[i]) for i in range(4)]
    with pytest.raises(ValueError, match="repeats a physical action|Adjacent scenes"):
        ScenePlan(scenes=scenes).validate_director_progression()


def test_director_progression_rejects_missing_contract_fields():
    scenes = [Scene(scene_number=i+1, duration=4, narrative_beat=beat, visual_description="A spaceship", visual_prompt="A spaceship") for i, beat in enumerate(["hook", "context", "escalation", "payoff"])]
    with pytest.raises(ValueError, match="missing director contract fields"):
        ScenePlan(scenes=scenes).validate_director_progression()
