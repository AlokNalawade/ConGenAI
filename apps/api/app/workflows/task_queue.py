"""
Redis-backed task queue using arq for durable pipeline job execution.

Architecture:
  FastAPI API → enqueue_pipeline_job() → Redis → arq Worker → ContentPipeline
  
Run the worker as a separate process:
  PYTHONPATH=apps/api python -m app.workflows.task_queue
"""
import asyncio
import logging
import math
import time
import uuid
from datetime import datetime, timedelta
from typing import Optional, Dict

from arq import create_pool
from arq.connections import RedisSettings, ArqRedis
from sqlalchemy import update, func
from sqlalchemy.future import select

from app.core.config import settings
from app.core.compute_config import compute_config, ResourceSemaphores
from app.core.logging import log_manager
from app.db.database import AsyncSessionLocal
from app.db.models import PipelineJobDB, PipelineRun as DBPipelineRun, Content as DBContent, ContentBatch as DBContentBatch
from app.workflows.content_pipeline import ContentPipeline
from app.workflows.workflow_state import WorkflowState
from app.workflows.cancellation import (
    CANCEL_CHANNEL,
    PipelineCancelledError,
    ensure_not_cancelled,
    mark_local_cancelled,
    register_running_task,
    unregister_running_task,
)

logger = logging.getLogger(__name__)

# --- Worker-level shared resource semaphores ---
_worker_semaphores: Optional[ResourceSemaphores] = None
_cancel_listener_task: Optional[asyncio.Task] = None
_gpu_batch_lock: Optional[asyncio.Lock] = None
_last_batch_video_finished_at: Optional[float] = None


def _get_gpu_batch_lock() -> asyncio.Lock:
    global _gpu_batch_lock
    if _gpu_batch_lock is None:
        _gpu_batch_lock = asyncio.Lock()
    return _gpu_batch_lock


async def _lookup_batch_cooldown_seconds(content_id: str) -> int:
    """Return configured inter-video GPU cooldown (seconds) for batch jobs, or 0."""
    try:
        content_uuid = uuid.UUID(str(content_id))
        async with AsyncSessionLocal() as db:
            c_res = await db.execute(
                select(DBContent.batch_id, DBContent.metadata_json).filter(DBContent.id == content_uuid)
            )
            row = c_res.first()
            if not row:
                return 0
            batch_id, meta = row
            if batch_id:
                b_res = await db.execute(
                    select(DBContentBatch.cooldown_seconds).filter(DBContentBatch.id == batch_id)
                )
                b_cooldown = b_res.scalar_one_or_none()
                if b_cooldown is not None:
                    return max(0, int(b_cooldown))
            if isinstance(meta, dict) and meta.get("cooldown_seconds") is not None:
                return max(0, int(meta["cooldown_seconds"]))
    except Exception:
        pass
    return 0


async def _wait_for_inter_video_cooldown(
    job_id: str,
    content_id: str,
    cooldown_seconds: int,
) -> None:
    """Wait between scheduled batch videos so GPU hardware cools cleanly overnight."""
    if cooldown_seconds <= 0 or _last_batch_video_finished_at is None:
        return
    remaining = float(cooldown_seconds) - (time.monotonic() - _last_batch_video_finished_at)
    if remaining <= 0.5:
        return

    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass

    wait_total = int(math.ceil(remaining))
    await log_manager.broadcast(
        f"❄️ [Worker] Overnight GPU cooldown active: pausing {wait_total}s before rendering next video...",
        agent="Worker",
    )
    deadline = time.monotonic() + remaining
    last_stage_push = 0.0
    while True:
        await ensure_not_cancelled(content_id)
        now = time.monotonic()
        rem = deadline - now
        if rem <= 0:
            break
        if now - last_stage_push >= 5.0:
            last_stage_push = now
            try:
                async with AsyncSessionLocal() as db:
                    await db.execute(
                        update(PipelineJobDB)
                        .where(PipelineJobDB.id == job_id)
                        .values(
                            current_stage=f"COOLDOWN · GPU resting ({int(math.ceil(rem))}s)",
                            progress_percent=1,
                        )
                    )
                    await db.commit()
            except Exception:
                pass
        await asyncio.sleep(min(2.0, rem))


def get_worker_semaphores() -> ResourceSemaphores:
    """Return process-level singleton resource semaphores for this worker."""
    global _worker_semaphores
    if _worker_semaphores is None:
        _worker_semaphores = compute_config.create_semaphores()
    return _worker_semaphores

# --- Redis connection ---

_redis_pool: Optional[ArqRedis] = None


async def is_redis_available() -> bool:
    """Check if Redis server is actively listening on port in < 5ms."""
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(settings.REDIS_HOST, settings.REDIS_PORT),
            timeout=0.2
        )
        writer.close()
        await writer.wait_closed()
        return True
    except Exception:
        return False


async def get_redis_pool() -> ArqRedis:
    """Get or create the arq Redis connection pool."""
    global _redis_pool
    if _redis_pool is None:
        _redis_pool = await asyncio.wait_for(
            create_pool(
                RedisSettings(
                    host=settings.REDIS_HOST,
                    port=settings.REDIS_PORT,
                    database=settings.REDIS_DB,
                    conn_retries=0,
                )
            ),
            timeout=1.0
        )
    return _redis_pool


async def close_redis_pool():
    """Close the Redis connection pool."""
    global _redis_pool
    if _redis_pool is not None:
        await _redis_pool.close()
        _redis_pool = None


async def get_queued_redis_job_ids(pool: Optional[ArqRedis] = None) -> set[str]:
    """Return pipeline job IDs currently present in Redis's pending arq queue."""
    if not await is_redis_available():
        return set()
    active_pool = pool or await get_redis_pool()
    queued_defs = await active_pool.queued_jobs()
    return {
        jd.kwargs.get("job_id")
        for jd in (queued_defs or [])
        if isinstance(getattr(jd, "kwargs", None), dict) and jd.kwargs.get("job_id")
    }


# --- Enqueue ---

async def enqueue_pipeline_job(
    job_id: str,
    content_id: str,
    pipeline_run_id: str,
    model_overrides: Optional[Dict[str, str]] = None,
    resume: bool = True,
) -> str:
    """
    Enqueue a pipeline job into the Redis queue.

    If Redis is unavailable, the job remains in QUEUED state in the database.
    It will be picked up automatically by recover_queued_jobs() once Redis
    becomes available again.

    IMPORTANT: Pipeline work NEVER executes inside the FastAPI process.
    Only the arq worker (a separate process) calls execute_pipeline_job().

    Returns the job ID.
    """
    if await is_redis_available():
        try:
            pool = await get_redis_pool()
            arq_job = await pool.enqueue_job(
                "execute_pipeline_job",
                job_id=job_id,
                content_id=content_id,
                pipeline_run_id=pipeline_run_id,
                model_overrides=model_overrides or {},
                resume=resume,
            )
            logger.info(f"Enqueued pipeline job {job_id} to Redis (arq_id={arq_job.job_id})")
            return arq_job.job_id
        except Exception as e:
            logger.warning(f"Redis enqueue failed ({e}). Job {job_id} remains QUEUED in DB — will be retried when Redis becomes available.")
            return job_id

    logger.warning(
        f"Redis unavailable — job {job_id} left in QUEUED state in database. "
        "Start the arq worker once Redis is ready; recover_queued_jobs() will pick it up automatically."
    )
    return job_id


# --- Worker function ---

async def execute_pipeline_job(
    ctx: dict,
    *,
    job_id: str,
    content_id: str,
    pipeline_run_id: str,
    model_overrides: Dict[str, str],
    resume: bool,
):
    """
    arq worker function. Runs ContentPipeline for the given job.
    This runs in the worker process, NOT in the API process.
    """
    logger.info(f"Worker executing pipeline job {job_id} (content={content_id}, resume={resume})")

    # Guard: check if content exists before proceeding
    async with AsyncSessionLocal() as db:
        content_res = await db.execute(
            select(DBContent).filter(DBContent.id == uuid.UUID(content_id))
        )
        if not content_res.scalars().first():
            logger.warning(
                f"[Worker] Skipping job {job_id}: Content {content_id} not found in DB (item deleted or DB reset)."
            )
            await db.execute(
                update(PipelineJobDB)
                .where(PipelineJobDB.id == job_id)
                .values(
                    status="cancelled",
                    error=f"Content {content_id} not found in database.",
                    completed_at=func.now(),
                    last_heartbeat=func.now(),
                )
            )
            await db.commit()
            return

    # Guard: check if cancellation was already requested before claim
    await ensure_not_cancelled(content_id)

    # Mark job as running + set started_at (atomic claim prevents duplicate execution)
    async with AsyncSessionLocal() as db:
        claim_res = await db.execute(
            update(PipelineJobDB)
            .where(
                PipelineJobDB.id == job_id,
                PipelineJobDB.status.in_(["queued", "dispatching", "resuming"]),
            )
            .values(
                status="running",
                started_at=func.now(),
                last_heartbeat=func.now(),
            )
        )
        await db.commit()
        if claim_res.rowcount == 0:
            logger.warning(
                f"[Worker] Skipping job {job_id}: already running or claimed by another worker. Averting duplicate execution."
            )
            return

    register_running_task(content_id)

    # Start heartbeat loop
    heartbeat_task = asyncio.create_task(
        _heartbeat_loop(job_id, compute_config.worker_heartbeat_seconds)
    )

    cooldown_seconds = await _lookup_batch_cooldown_seconds(content_id)

    async def _run_pipeline_attempt() -> object:
        global _last_batch_video_finished_at
        started_pipeline = False
        try:
            if cooldown_seconds > 0:
                await _wait_for_inter_video_cooldown(job_id, content_id, cooldown_seconds)
            started_pipeline = True
            async with AsyncSessionLocal() as db:
                pipeline = ContentPipeline(semaphores=get_worker_semaphores())
                return await pipeline.run(
                    content_id=uuid.UUID(content_id),
                    db=db,
                    model_overrides=model_overrides,
                    resume=resume,
                    pipeline_run_id=uuid.UUID(pipeline_run_id),
                    raise_on_failure=True,
                )
        finally:
            if cooldown_seconds > 0 and started_pipeline:
                _last_batch_video_finished_at = time.monotonic()

    try:
        # Never allow parallel pipeline runs; strictly serialize all jobs one-by-one.
        async with _get_gpu_batch_lock():
            context = await _run_pipeline_attempt()

        if context.current_state == WorkflowState.FAILED or (context.errors and any("PIPELINE" in str(e) for e in context.errors)):
            err_msg = "; ".join(context.errors) if context.errors else "Pipeline run marked as failed"
            raise RuntimeError(f"Pipeline job execution failed: {err_msg}")

        # Mark job completed
        async with AsyncSessionLocal() as db:
            await db.execute(
                update(PipelineJobDB)
                .where(PipelineJobDB.id == job_id)
                .values(
                    status="completed",
                    current_stage=context.current_state.value,
                    progress_percent=100,
                    completed_at=func.now(),
                    last_heartbeat=func.now(),
                )
            )
            await db.commit()

        await log_manager.broadcast(
            f"✅ [Worker] Pipeline job {job_id} completed for content {content_id}",
            agent="Worker",
        )

    except (PipelineCancelledError, asyncio.CancelledError) as cancel_exc:
        cancel_msg = str(cancel_exc).strip() or "Stopped by user"
        logger.info(f"Worker job {job_id} stopped/cancelled: {cancel_msg}")

        try:
            from app.services.wan_service import unload_wan_pipeline
            unload_wan_pipeline()
        except Exception:
            pass

        try:
            async with AsyncSessionLocal() as db:
                await db.execute(
                    update(PipelineJobDB)
                    .where(PipelineJobDB.id == job_id)
                    .values(
                        status="cancelled",
                        error=cancel_msg[:2000],
                        completed_at=func.now(),
                        last_heartbeat=func.now(),
                    )
                )
                await db.commit()
        except Exception as db_err:
            logger.warning(f"Failed to persist cancelled status for job {job_id}: {db_err}")

        try:
            await log_manager.broadcast(
                f"🛑 [Worker] Pipeline job {job_id} stopped ({cancel_msg})",
                agent="Worker",
            )
        except Exception:
            pass
        raise

    except Exception as e:
        err_text = str(e).strip() or f"{type(e).__name__}: pipeline job failed"
        logger.error(f"Worker job {job_id} failed: {err_text}", exc_info=True)

        try:
            async with AsyncSessionLocal() as db:
                await db.execute(
                    update(PipelineJobDB)
                    .where(PipelineJobDB.id == job_id)
                    .values(
                        status="failed",
                        error=err_text[:2000],
                        completed_at=func.now(),
                        last_heartbeat=func.now(),
                    )
                )
                await db.commit()
        except Exception as db_err:
            logger.warning(f"Failed to persist failure status for job {job_id}: {db_err}")

        try:
            await log_manager.broadcast(
                f"❌ [Worker] Pipeline job {job_id} failed: {err_text}",
                agent="Worker",
            )
        except Exception:
            pass
        raise

    finally:
        unregister_running_task(content_id)
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass


# --- Heartbeat ---

async def _heartbeat_loop(job_id: str, interval: int = 30):
    """Updates last_heartbeat every N seconds so stale-job recovery knows we're alive."""
    while True:
        await asyncio.sleep(interval)
        try:
            async with AsyncSessionLocal() as db:
                await db.execute(
                    update(PipelineJobDB)
                    .where(PipelineJobDB.id == job_id)
                    .values(last_heartbeat=func.now())
                )
                await db.commit()
        except Exception as e:
            logger.warning(f"Heartbeat update failed for job {job_id}: {e}")


# --- Stale Job Recovery ---

async def recover_stale_jobs():
    """
    Find jobs marked 'running' whose heartbeat is stale and re-enqueue them.
    Handles the case where a worker died mid-job (process crash, OOM, SIGKILL).
    Called on worker startup.
    """
    cutoff = datetime.utcnow() - timedelta(seconds=compute_config.stale_job_timeout_seconds)

    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(PipelineJobDB).filter(
                PipelineJobDB.status == "running",
                PipelineJobDB.last_heartbeat < cutoff,
            )
        )
        stale_jobs = result.scalars().all()

        if not stale_jobs:
            logger.info("No stale jobs found on startup.")
        else:
            logger.warning(f"Found {len(stale_jobs)} stale jobs — re-enqueueing...")
            active_mid_states = {
                WorkflowState.RESEARCH.value,
                WorkflowState.STRATEGY.value,
                WorkflowState.SCRIPT.value,
                WorkflowState.SCENES.value,
                WorkflowState.ASSETS.value,
                WorkflowState.VOICE.value,
                WorkflowState.RENDER.value,
                WorkflowState.QUALITY_CHECK.value,
            }
            for job in stale_jobs:
                job.status = "queued"
                job.error = f"Re-queued: heartbeat stale since {job.last_heartbeat}"
                if job.content_id:
                    c_res = await db.execute(select(DBContent).filter(DBContent.id == job.content_id))
                    c_row = c_res.scalars().first()
                    if c_row and c_row.status in active_mid_states:
                        c_row.status = WorkflowState.FAILED.value
            await db.commit()

    # Re-enqueue after committing status change
    for job in stale_jobs:
        try:
            await enqueue_pipeline_job(
                job_id=job.id,
                content_id=str(job.content_id),
                pipeline_run_id=str(job.pipeline_run_id) if job.pipeline_run_id else str(uuid.uuid4()),
                model_overrides=job.model_overrides or {},
                resume=bool(job.resume),
            )
            logger.info(f"Re-enqueued stale job {job.id}")
        except Exception as e:
            logger.error(f"Failed to re-enqueue stale job {job.id}: {e}")


async def recover_queued_jobs():
    """
    Find jobs in QUEUED state that were never dispatched to Redis (e.g. Redis was
    down when the API accepted the request), plus orphaned DISPATCHING jobs
    whose worker process crashed before picking them up, and enqueue them to Redis.

    This prevents duplicate dispatches if multiple workers or recovery loops run simultaneously.
    """
    claimed_specs: list[tuple[str, str, str, dict, bool]] = []
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            update(PipelineJobDB)
            .where(PipelineJobDB.status == "queued")
            .values(status="dispatching")
            .returning(PipelineJobDB)
        )
        for job in result.scalars().all():
            claimed_specs.append((
                job.id,
                str(job.content_id),
                str(job.pipeline_run_id) if job.pipeline_run_id else str(uuid.uuid4()),
                dict(job.model_overrides or {}),
                bool(job.resume),
            ))
        await db.commit()

    orphaned_specs: list[tuple[str, str, str, dict, bool]] = []
    try:
        if await is_redis_available():
            try:
                redis_job_ids = await get_queued_redis_job_ids()
            except Exception as exc:
                logger.warning(f"Failed inspecting Redis queue during startup recovery; assuming empty queue: {exc}")
                redis_job_ids = set()

            claimed_ids = {spec[0] for spec in claimed_specs}
            async with AsyncSessionLocal() as db:
                disp_res = await db.execute(
                    select(PipelineJobDB)
                    .filter(
                        PipelineJobDB.status == "dispatching",
                        PipelineJobDB.started_at.is_(None),
                    )
                    .order_by(PipelineJobDB.created_at.asc())
                )
                for dj in disp_res.scalars().all():
                    if dj.id not in claimed_ids and dj.id not in redis_job_ids:
                        orphaned_specs.append((
                            dj.id,
                            str(dj.content_id),
                            str(dj.pipeline_run_id) if dj.pipeline_run_id else str(uuid.uuid4()),
                            dict(dj.model_overrides or {}),
                            bool(dj.resume),
                        ))
    except Exception as exc:
        logger.warning(f"Orphaned dispatching check failed: {exc}")

    to_dispatch = claimed_specs + orphaned_specs
    if not to_dispatch:
        logger.info("No QUEUED or orphaned DISPATCHING jobs found on startup.")
        return

    msg = (
        f"Dispatching {len(claimed_specs)} QUEUED + {len(orphaned_specs)} "
        f"orphaned DISPATCHING jobs to Redis..."
    )
    logger.info(msg)
    try:
        await log_manager.broadcast(f"♻️ [Worker] {msg}", agent="Worker")
    except Exception:
        pass

    for job_id, content_id, pipeline_run_id, model_overrides, resume in to_dispatch:
        try:
            await enqueue_pipeline_job(
                job_id=job_id,
                content_id=content_id,
                pipeline_run_id=pipeline_run_id,
                model_overrides=model_overrides,
                resume=resume,
            )
            logger.info(f"Dispatched claimed job {job_id} to Redis")
        except Exception as e:
            logger.error(f"Failed to dispatch claimed job {job_id}: {e}")
            # Revert to queued so next recovery cycle can pick it up
            async with AsyncSessionLocal() as db:
                await db.execute(
                    update(PipelineJobDB)
                    .where(PipelineJobDB.id == job_id, PipelineJobDB.status == "dispatching")
                    .values(status="queued")
                )
                await db.commit()


async def _cancel_pubsub_listener() -> None:
    """Subscribe to Redis cancellation channel to immediately cancel local worker tasks."""
    import redis.asyncio as aioredis

    while True:
        client = None
        pubsub = None
        try:
            client = aioredis.Redis(
                host=settings.REDIS_HOST,
                port=settings.REDIS_PORT,
                db=settings.REDIS_DB,
                decode_responses=True,
            )
            pubsub = client.pubsub()
            await pubsub.subscribe(CANCEL_CHANNEL)
            async for message in pubsub.listen():
                if not isinstance(message, dict) or message.get("type") != "message":
                    continue
                cid = str(message.get("data") or "").strip()
                if cid:
                    cancelled = mark_local_cancelled(cid)
                    logger.info(f"Received cancel signal for content {cid} (cancelled_tasks={cancelled})")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug(f"Cancel listener reconnecting: {exc}")
            await asyncio.sleep(1.0)
        finally:
            if pubsub is not None:
                try:
                    await pubsub.close()
                except Exception:
                    pass
            if client is not None:
                try:
                    await client.close()
                except Exception:
                    pass


# --- Startup hook ---

async def on_worker_startup(ctx: dict):
    """Called once when the arq worker process starts."""
    global _cancel_listener_task
    logger.info("arq worker starting — running startup recovery...")
    from app.db.init_db import init_db
    await init_db()
    await recover_stale_jobs()   # handles crashed mid-run jobs
    await recover_queued_jobs()  # handles jobs queued while Redis was down
    _cancel_listener_task = asyncio.create_task(_cancel_pubsub_listener())
    logger.info("arq worker ready.")


async def on_worker_shutdown(ctx: dict):
    """Called when the arq worker process stops."""
    global _cancel_listener_task
    logger.info("arq worker shutting down...")
    if _cancel_listener_task is not None:
        _cancel_listener_task.cancel()
        try:
            await _cancel_listener_task
        except asyncio.CancelledError:
            pass
        _cancel_listener_task = None
    await close_redis_pool()


# --- arq WorkerSettings (entrypoint for `python -m app.workflows.task_queue`) ---

async def execute_longform_job(ctx: dict, project_id: str) -> dict:
    """Durable ARQ worker task for long-form video production."""
    from app.api.v1.longform import _run_longform_production
    logger.info("ARQ worker starting long-form production for %s", project_id)
    return await _run_longform_production(project_id)


async def enqueue_longform_job(project_id: str) -> Optional[str]:
    """Enqueue a long-form production job into Redis/ARQ. Returns job ID or None if Redis is unavailable."""
    try:
        pool = await get_redis_pool()
        job = await pool.enqueue_job(
            "execute_longform_job",
            project_id,
            _job_id=f"lf_{project_id}",
        )
        return str(job.job_id) if job else f"lf_{project_id}"
    except Exception as exc:
        logger.warning("Redis/ARQ unavailable for long-form job %s (%s); caller may fall back.", project_id, exc)
        return None


class WorkerSettings:
    """arq worker configuration. Run with: arq app.workflows.task_queue.WorkerSettings"""
    functions = [execute_pipeline_job, execute_longform_job]
    on_startup = on_worker_startup
    on_shutdown = on_worker_shutdown
    max_jobs = 1  # Strictly single-pipeline execution; never run pipelines in parallel
    job_timeout = 7200  # 2 hours max per pipeline job (multi-scene Wan 2.2)
    max_tries = 1       # Do not retry unrecoverable pipeline jobs infinitely
    redis_settings = RedisSettings(
        host=settings.REDIS_HOST,
        port=settings.REDIS_PORT,
        database=settings.REDIS_DB,
    )


if __name__ == "__main__":
    # Allow running as: PYTHONPATH=apps/api python -m app.workflows.task_queue
    from arq.cli import cli
    import sys

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    sys.argv = ["arq", "app.workflows.task_queue.WorkerSettings"]
    cli()
