import uuid
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.agents.quality_assistant import (
    QualityAssistantAgent,
    QualityAssistantResponse,
    SceneEditAction,
    ScriptEditAction,
    TasteRuleAction,
)
from app.db.database import AsyncSessionLocal
from app.db.init_db import init_db
from app.db.models import (
    AgentRun,
    Asset as DBAsset,
    Content as DBContent,
    PipelineJobDB,
    PipelineRun as DBPipelineRun,
    Scene as DBScene,
    Script as DBScript,
)
from app.main import app
from app.services.editorial_memory import EditorialMemoryService
from app.workflows.workflow_state import WorkflowState


@pytest.mark.asyncio
async def test_quality_assistant_chat_diagnosis_and_scene_fix():
    await init_db()
    async with AsyncSessionLocal() as db:
        content = DBContent(
            title="Warriors in Heavy Armour",
            description="Cinematic dark warriors before battle",
            content_type="Entertainment",
            platform="Reels",
            target_duration=10,
            status=WorkflowState.AWAITING_APPROVAL.value,
            quality_score=82.5,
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

        script = DBScript(
            content_id=content_id,
            pipeline_run_id=run_id,
            hook="Steel does not ask permission.",
            body="Step into the storm forged.",
            cta="Follow.",
            estimated_duration=10,
            word_count=11,
            status="completed",
        )
        sc1 = DBScene(
            content_id=content_id,
            pipeline_run_id=run_id,
            scene_number=1,
            duration=5.0,
            narration="Steel does not ask permission.",
            visual_description="Warrior putting on helm",
            visual_prompt="Slow dolly-in on warrior strapping heavy steel pauldron in mist",
            onscreen_text="STEEL DOES NOT ASK",
            status="completed",
        )
        sc2 = DBScene(
            content_id=content_id,
            pipeline_run_id=run_id,
            scene_number=2,
            duration=5.0,
            narration="Step into the storm forged.",
            visual_description="Armored knights walking",
            visual_prompt="Wide silhouette walking into fog",
            onscreen_text="STEP INTO THE STORM",
            status="completed",
        )
        db.add_all([script, sc1, sc2])
        await db.commit()

        qna_reply = QualityAssistantResponse(
            reply="Scene 2 uses a wide silhouette ('Wide silhouette walking into fog') which loses armor detail.",
            diagnosis_summary="Scene 2 lacks close framing and rim lighting",
            regenerate_mode="none",
        )
        fix_reply = QualityAssistantResponse(
            reply="Updated Scene 2 with closer rim-lit tracking framing and queued Scene 2 re-render.",
            diagnosis_summary="Upgraded Scene 2 visual prompt + saved armor lighting rule",
            scene_updates=[
                SceneEditAction(
                    scene_number=2,
                    visual_prompt="Medium tracking shot of battle-worn knight marching through torchlit mist, rain bouncing off rim-lit plate armor",
                )
            ],
            taste_rules=[TasteRuleAction(category="visual", rule="Keep heavy armor rim-lit instead of silhouettes")],
            regenerate_mode="scene",
            regenerate_scene_number=2,
        )

        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                with patch.object(QualityAssistantAgent, "analyze_and_assist", new_callable=AsyncMock, return_value=qna_reply):
                    r1 = await client.post(
                        f"/api/v1/content/{content_id}/assistant/chat",
                        json={"message": "Why does Scene 2 look indistinct?", "auto_apply": True},
                    )
                assert r1.status_code == 200
                p1 = r1.json()
                assert "wide silhouette" in p1["reply"]
                assert p1["applied"] is False
                assert len(p1["history"]) == 2

                with patch.object(QualityAssistantAgent, "analyze_and_assist", new_callable=AsyncMock, return_value=fix_reply):
                    r2 = await client.post(
                        f"/api/v1/content/{content_id}/assistant/chat",
                        json={"message": "Fix Scene 2 with rim lighting and remember that rule", "auto_apply": True},
                    )
                assert r2.status_code == 200
                p2 = r2.json()
                assert p2["applied"] is True
                assert p2["regeneration"] is not None
                assert p2["regeneration"]["mode"] == "scene"
                assert p2["regeneration"]["scene_number"] == 2
                assert len(p2["history"]) == 4

                await db.refresh(sc1)
                await db.refresh(sc2)
                assert "rim-lit plate armor" in sc2.visual_prompt
                assert "heavy steel pauldron" in sc1.visual_prompt
                assert "Keep heavy armor rim-lit instead of silhouettes" in (
                    EditorialMemoryService.get_instance().get_editorial_guidelines()
                )

                h_res = await client.get(f"/api/v1/content/{content_id}/assistant/history")
                assert h_res.status_code == 200
                assert len(h_res.json()["history"]) == 4

                d_res = await client.delete(f"/api/v1/content/{content_id}/assistant/history")
                assert d_res.status_code == 200
                assert d_res.json()["cleared"] is True
        finally:
            await db.execute(delete(AgentRun).where(AgentRun.content_id == content_id))
            await db.execute(delete(DBAsset).where(DBAsset.content_id == content_id))
            await db.execute(delete(DBScene).where(DBScene.content_id == content_id))
            await db.execute(delete(DBScript).where(DBScript.content_id == content_id))
            await db.execute(delete(PipelineJobDB).where(PipelineJobDB.content_id == content_id))
            await db.execute(delete(DBPipelineRun).where(DBPipelineRun.content_id == content_id))
            await db.execute(delete(DBContent).where(DBContent.id == content_id))
            await db.commit()


@pytest.mark.asyncio
async def test_quality_assistant_defer_and_manual_apply():
    await init_db()
    async with AsyncSessionLocal() as db:
        content = DBContent(
            title="Jet Turbine Cutaway",
            content_type="Educational",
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

        script = DBScript(
            content_id=content_id,
            pipeline_run_id=run_id,
            hook="Old hook.",
            body="Air compresses inside turbine blades.",
            cta="Follow.",
            estimated_duration=10,
            word_count=8,
            status="completed",
        )
        sc1 = DBScene(
            content_id=content_id,
            pipeline_run_id=run_id,
            scene_number=1,
            duration=5.0,
            narration="Air compresses inside turbine blades.",
            visual_prompt="Static turbine diagram",
            status="completed",
        )
        db.add_all([script, sc1])
        await db.commit()

        proposal = QualityAssistantResponse(
            reply="Here is a tighter hook and animated scene motion.",
            diagnosis_summary="Hook needs stronger punch",
            script_update=ScriptEditAction(hook="Four blades spin air to 1,600 mph."),
            scene_updates=[SceneEditAction(scene_number=1, visual_prompt="Smooth 3D cutaway tracking shot of spinning compressor blades")],
            regenerate_mode="visuals",
        )

        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                with patch.object(QualityAssistantAgent, "analyze_and_assist", new_callable=AsyncMock, return_value=proposal):
                    chat_res = await client.post(
                        f"/api/v1/content/{content_id}/assistant/chat",
                        json={"message": "Suggest how to tighten the hook and visuals", "auto_apply": False},
                    )
                assert chat_res.status_code == 200
                data = chat_res.json()
                assert data["applied"] is False
                await db.refresh(script)
                assert script.hook == "Old hook."

                apply_res = await client.post(
                    f"/api/v1/content/{content_id}/assistant/apply",
                    json={"plan": data["plan"], "trigger_regeneration": True},
                )
                assert apply_res.status_code == 200
                applied = apply_res.json()
                assert applied["applied"] is True
                assert applied["regeneration"]["mode"] == "visuals"

                await db.refresh(script)
                await db.refresh(sc1)
                assert script.hook == "Four blades spin air to 1,600 mph."
                assert "spinning compressor blades" in sc1.visual_prompt
        finally:
            await db.execute(delete(AgentRun).where(AgentRun.content_id == content_id))
            await db.execute(delete(DBAsset).where(DBAsset.content_id == content_id))
            await db.execute(delete(DBScene).where(DBScene.content_id == content_id))
            await db.execute(delete(DBScript).where(DBScript.content_id == content_id))
            await db.execute(delete(PipelineJobDB).where(PipelineJobDB.content_id == content_id))
            await db.execute(delete(DBPipelineRun).where(DBPipelineRun.content_id == content_id))
            await db.execute(delete(DBContent).where(DBContent.id == content_id))
            await db.commit()
