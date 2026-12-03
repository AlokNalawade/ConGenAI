from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from typing import List
import uuid

from app.db.database import get_db
from app.db.models import ContentIdea as DBContentIdea
from app.models.schemas import ContentIdea, ContentIdeaCreate, ContentIdeaUpdate
from app.services.llm_service import LLMService
from app.core.config import settings
from app.core.security import require_admin_api_key

router = APIRouter()


@router.get("/available-models", response_model=List[str])
async def get_available_models():
    service = LLMService()
    return await service.get_available_models()


@router.post("/", response_model=ContentIdea)
async def create_idea(idea: ContentIdeaCreate, db: AsyncSession = Depends(get_db)):
    db_idea = DBContentIdea(**idea.model_dump())
    db.add(db_idea)
    await db.commit()
    await db.refresh(db_idea)
    return db_idea


@router.get("/", response_model=List[ContentIdea])
async def read_ideas(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(DBContentIdea).offset(skip).limit(limit))
    return result.scalars().all()


@router.get("/{idea_id}", response_model=ContentIdea)
async def read_idea(idea_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(DBContentIdea).filter(DBContentIdea.id == idea_id))
    idea = result.scalars().first()
    if idea is None:
        raise HTTPException(status_code=404, detail="Idea not found")
    return idea


@router.put("/{idea_id}", response_model=ContentIdea)
async def update_idea(idea_id: uuid.UUID, idea: ContentIdeaUpdate, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(DBContentIdea).filter(DBContentIdea.id == idea_id))
    db_idea = result.scalars().first()
    if db_idea is None:
        raise HTTPException(status_code=404, detail="Idea not found")

    for key, value in idea.model_dump(exclude_unset=True).items():
        setattr(db_idea, key, value)

    await db.commit()
    await db.refresh(db_idea)
    return db_idea


from sqlalchemy import delete, update
from app.api.v1.content import delete_contents_cascade, purge_generated_media_files
from app.db.models import (
    AnalyticsSnapshot as DBAnalyticsSnapshot,
    Content as DBContent,
    ContentDNA as DBContentDNA,
    Asset as DBAsset,
    Evidence as DBEvidence,
    Experiment as DBExperiment,
    Publication as DBPublication,
    Scene as DBScene,
    Script as DBScript,
    Source as DBSource,
    Strategy as DBStrategy,
    Research as DBResearch,
    AgentRun as DBAgentRun,
    PipelineJobDB,
    PipelineRun as DBPipelineRun,
)


@router.delete("/reset/", dependencies=[Depends(require_admin_api_key)])
async def reset_all_data(db: AsyncSession = Depends(get_db)):
    """Clear all application data and generated media. Admin-only."""
    all_content_ids = list((await db.execute(select(DBContent.id))).scalars().all())
    await delete_contents_cascade(db, all_content_ids)

    await db.execute(update(DBAsset).values(parent_asset_id=None))
    await db.execute(update(DBPipelineRun).values(parent_run_id=None))
    for model_cls in (
        DBAnalyticsSnapshot,
        DBPublication,
        DBContentDNA,
        DBExperiment,
        DBEvidence,
        DBSource,
        DBAsset,
        DBScene,
        DBScript,
        DBStrategy,
        DBResearch,
        DBAgentRun,
        PipelineJobDB,
        DBPipelineRun,
        DBContent,
        DBContentIdea,
    ):
        await db.execute(delete(model_cls))
    await db.commit()

    purge_generated_media_files()

    # The task queue must use a dedicated Redis DB in production. Do not flush
    # a shared Redis instance from an application reset operation.
    if settings.ENV.lower() != "production":
        try:
            from app.workflows.task_queue import get_redis_pool
            redis_pool = await get_redis_pool()
            if redis_pool:
                await redis_pool.flushdb()
        except Exception:
            pass

    return {"ok": True, "message": "All application data and media assets cleared successfully."}


@router.delete("/{idea_id}")
async def delete_idea(idea_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(DBContentIdea).filter(DBContentIdea.id == idea_id))
    db_idea = result.scalars().first()
    if db_idea is None:
        raise HTTPException(status_code=404, detail="Idea not found")
    await db.delete(db_idea)
    await db.commit()
    return {"ok": True}
