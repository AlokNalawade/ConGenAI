"""Regression tests for local story direction and duration-safe scene plans."""
from unittest.mock import AsyncMock
import pytest
from app.models.ai_contracts import Scene, ScenePlan
from app.services.story_director import StoryDirectorService


def _plan():
    return ScenePlan(story_arc="A spacecraft escapes a black hole.", scenes=[
        Scene(scene_number=1,duration=5,narration="The ship is trapped near the black hole.",visual_description="A ship near a black hole.",visual_prompt="Ship near black hole.",narrative_beat="hook"),
        Scene(scene_number=2,duration=5,narration="Its engine fails as gravity pulls it inward.",visual_description="The engine sputters.",visual_prompt="Engine sputters.",narrative_beat="escalation"),
        Scene(scene_number=3,duration=5,narration="A final burst sends it beyond the event horizon.",visual_description="The ship escapes.",visual_prompt="Ship escapes.",narrative_beat="payoff"),
    ])


def _response():
    return {"story_arc":"A damaged spacecraft fights the black hole and escapes with one final engine burst.","scenes":[
        {"scene_number":1,"narrative_beat":"hook","cause":"The ship has lost stable orbit.","action":"The spacecraft drifts toward the event horizon.","state_before":"White ship intact with two engines glowing.","state_after":"White ship closer to the horizon with right engine sputtering.","continuity_anchor":"Same compact white spacecraft, twin amber engines, damaged right engine.","camera_plan":"Wide shot, slow forward tracking.","visual_description":"White spacecraft drifts toward black hole.","visual_prompt":"A compact white spacecraft drifts toward the black hole, its right engine flickering."},
        {"scene_number":2,"narrative_beat":"escalation","cause":"The failing engine cannot counter gravity.","action":"The spacecraft rolls as its damaged engine cuts out.","state_before":"ignored because the previous scene state is authoritative","state_after":"White ship rolls toward the horizon with right engine dark.","continuity_anchor":"Same compact white spacecraft, twin amber engines, damaged right engine.","camera_plan":"Medium side angle, gentle arc pan.","visual_description":"The ship rolls as right engine goes dark.","visual_prompt":"The same white spacecraft rolls toward the horizon as its right engine goes dark."},
        {"scene_number":3,"narrative_beat":"payoff","cause":"The pilot redirects the remaining engine.","action":"The spacecraft fires its remaining engine and clears the horizon.","state_before":"ignored because previous state is authoritative","state_after":"White spacecraft escapes beyond the horizon with left engine glowing amber.","continuity_anchor":"Same compact white spacecraft, twin amber engines, damaged right engine.","camera_plan":"Wide rear three-quarter shot, rising track.","visual_description":"The spacecraft accelerates away from the black hole.","visual_prompt":"The white spacecraft fires its remaining amber engine and accelerates beyond the event horizon."}
    ]}


@pytest.mark.asyncio
async def test_director_preserves_narration_and_embeds_state_ledger():
    service=StoryDirectorService(model="qwen3.8:27b")
    service.llm.generate=AsyncMock(return_value=_response())
    plan=_plan()
    narration=[s.narration for s in plan.scenes]
    result=await service.direct(plan,{"hook":narration[0],"body":narration[1],"cta":narration[2]},"A spacecraft escaping a black hole")
    assert [s.narration for s in result.scenes]==narration
    assert "STORY " not in result.scenes[0].visual_prompt
    assert "BEFORE " not in result.scenes[1].visual_prompt
    assert "Same compact white spacecraft" in result.scenes[1].visual_prompt
    assert "White ship closer to the horizon" in result.scenes[1].visual_description
    assert len(result.scenes[1].visual_prompt.split()) <= 65


@pytest.mark.asyncio
async def test_director_rejects_repeated_actions_after_one_repair():
    service=StoryDirectorService(model="qwen3.8:27b")
    response=_response()
    response["scenes"][1]["action"]=response["scenes"][0]["action"]
    service.llm.generate=AsyncMock(return_value=response)
    with pytest.raises(RuntimeError,match="repeats an earlier scene action"):
        await service.direct(_plan(),{"hook":"The ship is trapped.","body":"The engine fails.","cta":"It escapes."},"A spacecraft escaping a black hole")
    assert service.llm.generate.await_count==2


def test_target_duration_normalization_rejects_scene_merging():
    from app.agents.scene import SceneAgent
    plan=_plan()
    plan.scenes.extend([
        Scene(scene_number=4,duration=2.5,narration="Extra beat",visual_description="Extra",visual_prompt="Extra"),
        Scene(scene_number=5,duration=2.5,narration="Extra beat two",visual_description="Extra two",visual_prompt="Extra two"),
        Scene(scene_number=6,duration=2.5,narration="Extra beat three",visual_description="Extra three",visual_prompt="Extra three"),
    ])
    with pytest.raises(ValueError,match="instead of merging scenes"):
        SceneAgent._normalize_target_duration(plan,15)


def test_target_duration_normalization_preserves_each_visual_prompt():
    from app.agents.scene import SceneAgent
    plan=SceneAgent._normalize_target_duration(_plan(),15)
    assert [s.duration for s in plan.scenes]==[5.0,5.0,5.0]
    assert "Ship near black hole" in plan.scenes[0].visual_prompt
    assert "Engine sputters" in plan.scenes[1].visual_prompt
    assert "Ship escapes" in plan.scenes[2].visual_prompt


def test_three_scene_story_gets_hook_escalation_payoff():
    plan=_plan()
    for scene in plan.scenes: scene.narrative_beat=None
    assert plan.validate_story_structure()
    assert [s.narrative_beat for s in plan.scenes]==["hook","escalation","payoff"]
