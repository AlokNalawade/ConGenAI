"""
Cross-process pipeline cancellation coordination.

Works both in-process (unit tests / inline execution via _LOCAL_CANCELLED &
_RUNNING_CONTENT_TASKS) and across processes (FastAPI API -> Redis pub/sub &
flag + PostgreSQL -> arq worker + Wan 2.2 diffusion step callbacks).
"""
import asyncio
import logging
import os
import threading
import uuid
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

logger = logging.getLogger(__name__)

CANCEL_CHANNEL = "congen:cancel"
_CANCEL_KEY_PREFIX = "congen:cancel:"
_CANCEL_TTL_SECONDS = 3600

_CANCEL_LOCK = threading.Lock()
_LOCAL_CANCELLED: Set[str] = set()
_RUNNING_CONTENT_TASKS: Dict[str, Set[asyncio.Task]] = {}


class PipelineCancelledError(asyncio.CancelledError):
    """Raised when the user stops or kills a running pipeline."""


def _cancel_key(content_id: str) -> str:
    return f"{_CANCEL_KEY_PREFIX}{content_id}"


def register_running_task(content_id: str, task: Optional[asyncio.Task] = None) -> None:
    """Register the current asyncio Task handling a content pipeline job."""
    cid = str(content_id)
    target = task or asyncio.current_task()
    if target is None:
        return
    with _CANCEL_LOCK:
        _RUNNING_CONTENT_TASKS.setdefault(cid, set()).add(target)


def unregister_running_task(content_id: str, task: Optional[asyncio.Task] = None) -> None:
    """Unregister a finished asyncio Task."""
    cid = str(content_id)
    target = task or asyncio.current_task()
    with _CANCEL_LOCK:
        bucket = _RUNNING_CONTENT_TASKS.get(cid)
        if not bucket:
            return
        if target is not None:
            bucket.discard(target)
        if not bucket:
            _RUNNING_CONTENT_TASKS.pop(cid, None)


def mark_local_cancelled(content_id: str) -> int:
    """Mark content_id cancelled locally and cancel any registered asyncio Tasks."""
    cid = str(content_id)
    cancelled_tasks = 0
    with _CANCEL_LOCK:
        _LOCAL_CANCELLED.add(cid)
        tasks = list(_RUNNING_CONTENT_TASKS.get(cid, ()))
    for t in tasks:
        if not t.done():
            t.cancel()
            cancelled_tasks += 1
    return cancelled_tasks


def clear_local_cancellation(content_id: str) -> None:
    cid = str(content_id)
    with _CANCEL_LOCK:
        _LOCAL_CANCELLED.discard(cid)


def is_cancelled_sync(content_id: Optional[str]) -> bool:
    """Fast synchronous check safe to invoke from worker threads (e.g. Wan step callbacks)."""
    if not content_id:
        return False
    cid = str(content_id)
    with _CANCEL_LOCK:
        if cid in _LOCAL_CANCELLED:
            return True
    if os.getenv("TESTING", "").lower() in ("true", "1", "yes"):
        return False
    try:
        import redis
        from app.core.config import settings

        client = redis.Redis(
            host=settings.REDIS_HOST,
            port=settings.REDIS_PORT,
            db=settings.REDIS_DB,
            socket_connect_timeout=0.15,
            socket_timeout=0.15,
        )
        try:
            return bool(client.exists(_cancel_key(cid)))
        finally:
            client.close()
    except Exception:
        return False


async def clear_cancellation(content_id: str) -> None:
    """Clear cancellation markers before starting or resuming a pipeline run."""
    cid = str(content_id)
    clear_local_cancellation(cid)
    if os.getenv("TESTING", "").lower() in ("true", "1", "yes"):
        return
    try:
        from app.workflows.task_queue import get_redis_pool, is_redis_available

        if await is_redis_available():
            pool = await get_redis_pool()
            await pool.delete(_cancel_key(cid))
    except Exception:
        pass


async def is_cancelled_async(
    content_id: str,
    db: Optional[AsyncSession] = None,
    pipeline_run_id: Optional[uuid.UUID] = None,
) -> bool:
    """Check in-memory, Redis, and DB cancellation status."""
    cid = str(content_id)
    with _CANCEL_LOCK:
        if cid in _LOCAL_CANCELLED:
            return True

    if os.getenv("TESTING", "").lower() not in ("true", "1", "yes"):
        try:
            from app.workflows.task_queue import get_redis_pool, is_redis_available

            if await is_redis_available():
                pool = await get_redis_pool()
                if await pool.exists(_cancel_key(cid)):
                    return True
        except Exception:
            pass

    if db is not None and pipeline_run_id is not None:
        try:
            from app.db.models import PipelineRun as DBPipelineRun

            res = await db.execute(
                select(DBPipelineRun.status).filter(DBPipelineRun.id == pipeline_run_id)
            )
            run_status = res.scalars().first()
            if run_status == "cancelled":
                return True
        except Exception:
            pass

    return False


async def ensure_not_cancelled(
    content_id: str,
    db: Optional[AsyncSession] = None,
    pipeline_run_id: Optional[uuid.UUID] = None,
) -> None:
    """Raise PipelineCancelledError if cancellation has been requested."""
    if await is_cancelled_async(content_id, db=db, pipeline_run_id=pipeline_run_id):
        raise PipelineCancelledError("Pipeline stopped by user.")


async def request_pipeline_cancellation(
    content_id: uuid.UUID | str,
    db: Optional[AsyncSession] = None,
    reason: str = "Stopped by user",
) -> Dict[str, Any]:
    """
    Request immediate cancellation of any queued or active pipeline work for content_id.

    Updates PipelineJobDB, PipelineRun, and Content status to 'cancelled', sets a Redis
    cancellation key + pub/sub notification for the worker, and cancels local tasks.
    """
    from app.core.logging import log_manager
    from app.db.database import AsyncSessionLocal
    from app.db.models import Content as DBContent, PipelineJobDB, PipelineRun as DBPipelineRun

    cid = str(content_id)
    content_uuid = uuid.UUID(cid)

    mark_local_cancelled(cid)

    cancelled_job_ids: List[str] = []
    cancelled_run_ids: List[str] = []

    async def _persist(session: AsyncSession) -> None:
        nonlocal cancelled_job_ids, cancelled_run_ids
        job_res = await session.execute(
            update(PipelineJobDB)
            .where(
                PipelineJobDB.content_id == content_uuid,
                PipelineJobDB.status.in_(["queued", "dispatching", "running", "resuming"]),
            )
            .values(
                status="cancelled",
                error=reason,
                completed_at=func.now(),
                last_heartbeat=func.now(),
            )
            .returning(PipelineJobDB.id)
        )
        cancelled_job_ids = [str(row[0]) for row in job_res.all()]

        run_res = await session.execute(
            update(DBPipelineRun)
            .where(
                DBPipelineRun.content_id == content_uuid,
                DBPipelineRun.status.in_(["queued", "running"]),
            )
            .values(
                status="cancelled",
                error=reason,
                is_current=False,
                completed_at=func.now(),
            )
            .returning(DBPipelineRun.id)
        )
        cancelled_run_ids = [str(row[0]) for row in run_res.all()]

        await session.execute(
            update(DBContent)
            .where(
                DBContent.id == content_uuid,
                DBContent.status.notin_(["awaiting_approval", "approved", "published", "completed"]),
            )
            .values(status="cancelled")
        )
        await session.commit()

    if db is not None:
        await _persist(db)
    else:
        async with AsyncSessionLocal() as own_db:
            await _persist(own_db)

    # Notify Redis worker & flag key across processes
    if os.getenv("TESTING", "").lower() not in ("true", "1", "yes"):
        try:
            from app.workflows.task_queue import get_redis_pool, is_redis_available

            if await is_redis_available():
                pool = await get_redis_pool()
                await pool.set(_cancel_key(cid), reason, ex=_CANCEL_TTL_SECONDS)
                await pool.publish(CANCEL_CHANNEL, cid)
        except Exception as exc:
            logger.debug(f"Redis cancel signal skipped for {cid}: {exc}")

    try:
        await log_manager.broadcast(
            f"🛑 Kill requested for content {cid} ({reason}). Halting pipeline...",
            agent="System",
        )
    except Exception:
        pass

    return {
        "content_id": cid,
        "status": "cancelled",
        "reason": reason,
        "cancelled_jobs": cancelled_job_ids,
        "cancelled_runs": cancelled_run_ids,
    }
