"""
Batch pipeline generation endpoints.

Creates distinct strategic angles across batch items, persists strategic DNA
in content.metadata_json, and performs an atomic single-transaction commit
of the batch, ideas, contents, and queued pipeline jobs before dispatching.
"""
import uuid
from typing import Any, Optional, List, Dict
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.db.models import (
    Content as DBContent,
    ContentIdea as DBContentIdea,
    ContentBatch as DBContentBatch,
    PipelineJobDB,
    PipelineRun as DBPipelineRun,
)
from app.workflows.workflow_state import WorkflowState
from app.agents.batch_strategy import BatchStrategyAgent
from app.workflows.task_queue import enqueue_pipeline_job

router = APIRouter()


class BatchPipelineRequest(BaseModel):
    topic: str = Field(..., description="Topic or prompt for content batch generation")
    description: Optional[str] = Field(default=None, description="Optional creative brief for batch items")
    count: int = Field(default=3, ge=1, le=50, description="Number of content items to generate")
    cooldown_seconds: int = Field(default=180, ge=0, le=3600, description="Delay between consecutive videos")
    platforms: List[str] = Field(default=["youtube_shorts"], description="Target platforms")
    content_type: Optional[str] = Field(default="Educational")
    target_duration: Optional[int] = Field(default=None)
    metadata_json: Optional[Dict[str, Any]] = None
    model_overrides: Optional[Dict[str, str]] = None


@router.post("/pipeline/batch", status_code=status.HTTP_202_ACCEPTED)
@router.post("/batch", status_code=status.HTTP_202_ACCEPTED)
async def trigger_batch_pipeline(
    req: BatchPipelineRequest,
    db: AsyncSession = Depends(get_db),
):
    """
    Generate multiple distinct content variations for a topic.
    Persists strategic DNA to content.metadata_json and guarantees atomicity
    by committing all records in a single database transaction before dispatching.
    """
    batch_id = f"batch_{uuid.uuid4().hex[:8]}"
    platform = req.platforms[0] if req.platforms else "youtube_shorts"

    # Formulate strategic angles first (before transaction)
    batch_agent = BatchStrategyAgent()
    batch_plan = await batch_agent.generate_batch_plan(
        topic=req.topic,
        count=req.count,
        platform=platform,
    )

    # Single transaction for Batch + Ideas + Contents + PipelineJobDB records
    db_batch = DBContentBatch(
        id=batch_id,
        topic=req.topic,
        requested_count=req.count,
        cooldown_seconds=req.cooldown_seconds,
        status="running",
    )
    db.add(db_batch)

    base_meta = dict(req.metadata_json or {})
    job_records = []
    for variation in batch_plan.variations:
        idea = DBContentIdea(
            title=variation.title,
            description=req.description,
            topic=req.topic,
            target_audience=variation.target_audience,
            platform=platform,
            content_type=req.content_type or "Educational",
            status="approved",
        )
        db.add(idea)
        await db.flush()  # get idea.id

        strategy_dna = {
            **base_meta,
            "angle": variation.angle,
            "target_audience": variation.target_audience,
            "hook_strategy": variation.hook_strategy,
            "differentiator": variation.differentiator,
            "avoid_overlap_with": variation.avoid_overlap_with,
            "cooldown_seconds": req.cooldown_seconds,
        }

        content = DBContent(
            idea_id=idea.id,
            batch_id=batch_id,
            title=variation.title,
            description=req.description,
            content_type=req.content_type or "Educational",
            platform=platform,
            target_duration=req.target_duration,
            status=WorkflowState.IDEA.value,
            metadata_json=strategy_dna,
        )
        db.add(content)
        await db.flush()  # get content.id

        run_id = uuid.uuid4()
        run_db = DBPipelineRun(
            id=run_id,
            content_id=content.id,
            status="queued",
            current_stage="INIT",
            is_current=True,
        )
        db.add(run_db)
        await db.flush()

        job_id = f"job_{uuid.uuid4().hex[:8]}"
        job_db = PipelineJobDB(
            id=job_id,
            content_id=content.id,
            status="queued",
            progress_percent=0,
            model_overrides=req.model_overrides or {},
            resume=False,
            pipeline_run_id=run_id,
        )
        db.add(job_db)
        job_records.append((job_id, content.id, run_id, variation))

    # Single atomic commit for everything
    await db.commit()

    # Dispatch to Redis task queue
    queued_jobs = []
    for job_id, content_id, run_id, variation in job_records:
        await enqueue_pipeline_job(
            job_id=job_id,
            content_id=str(content_id),
            pipeline_run_id=str(run_id),
            model_overrides=req.model_overrides or {},
            resume=False,
        )
        queued_jobs.append({
            "job_id": job_id,
            "content_id": str(content_id),
            "title": variation.title,
            "angle": variation.angle,
            "differentiator": variation.differentiator,
        })

    return {
        "batch_id": batch_id,
        "topic": req.topic,
        "count": len(queued_jobs),
        "status": "202_accepted",
        "queued_jobs": queued_jobs,
    }
