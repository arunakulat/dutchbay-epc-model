"""Optional arq + Redis worker for the async ERA5 job path (production scale).

The default path (``app.api.jobs_router`` + ``BackgroundTasks`` + in-memory store)
is complete and fully tested — adequate for a few known clients on one process.
For durability across restarts and horizontal scaling, this module runs the SAME
orchestration (``run_wind_job`` — Dolphin) under an arq worker, using a shared
``RedisJobStore`` so the API process can report status the worker produced.

It requires the optional ``[jobs]`` extra (``arq``, ``redis``) and a live Redis, so
it is loaded only by the ``arq`` CLI (and, when ``[jobs]`` is installed, by the gated
import-smoke ``tests/app/test_jobs_worker.py``) — never by the running app — and is
excluded from coverage (like the ERA5 ingestion path). Run with:

    pip install -e '.[jobs]'
    arq app.jobs.worker.WorkerSettings

This module is intentionally thin: the blocking job (``run_wind_job``) is offloaded
to a thread so it never stalls the arq event loop, and all job state lives in
Redis via :class:`~app.jobs.redis_store.RedisJobStore`.

WIRED to the HTTP API (opt-in, Redis-gated) via the #663/#837 cutover. When
``DUTCHBAY_JOBS_BACKEND=redis``, ``POST /jobs``
(:func:`app.api.jobs_router.enqueue_job`) enqueues onto this arq queue through
``app.api.jobs_router._enqueue_to_arq``, and ``get_store`` returns a shared
:class:`RedisJobStore` so the API reports the status this worker writes. The default
``memory`` backend keeps the in-process ``BackgroundTasks`` path (byte-identical to
pre-#663). The redis path is opt-in and requires a live Redis, so it is not
CI-verified; ``RedisJobStore`` is unit-tested against a fake client.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, TypeVar

import redis as sync_redis
from arq.connections import RedisSettings

from app.jobs.analysis_runner import run_analysis_job
from app.jobs.audit_ledger import with_audit_ledger
from app.jobs.config import JOBS_AUDIT_LOG_PATH, JOBS_QUEUE, JOBS_REDIS_URL
from app.jobs.models import AnalysisJobRequest, JobState, WindJobRequest
from app.jobs.redis_store import RedisJobStore
from app.jobs.runner import run_wind_job
from app.jobs.store import JobStore

logger = logging.getLogger(__name__)
_RequestT = TypeVar("_RequestT", WindJobRequest, AnalysisJobRequest)

#: Named queue + Redis URL are single-sourced in app.jobs.config (CCCDIR — the API
#: enqueue path and this worker MUST agree on the queue + DSN).
REDIS_URL = JOBS_REDIS_URL


def _validate_worker_payload(
    model_cls: type[_RequestT],
    payload: Dict[str, Any],
    job_id: str,
    store: JobStore,
) -> _RequestT:
    """Validate an arq payload and mark the job FAILED if validation errors occur."""
    try:
        return model_cls.model_validate(payload)
    except Exception as exc:
        logger.exception("Worker payload validation failed for job %s", job_id)
        try:
            store.update(
                job_id,
                state=JobState.FAILED,
                error=f"Worker validation failed: {type(exc).__name__}",
            )
        except Exception:  # pragma: no cover - defensive failure transition
            logger.exception("Failed to transition invalid job %s to FAILED", job_id)
        raise


async def run_wind_assessment_task(
    ctx: Dict[str, Any], job_id: str, payload: Dict[str, Any]
) -> str:
    """arq task: reconstruct the request and run the (blocking) job in a thread."""
    store: JobStore = ctx["job_store"]
    request = _validate_worker_payload(WindJobRequest, payload, job_id, store)
    await asyncio.to_thread(run_wind_job, job_id, request, store)
    return job_id


async def run_analysis_task(
    ctx: Dict[str, Any], job_id: str, payload: Dict[str, Any]
) -> str:
    """arq task: reconstruct the analysis request and run the (blocking) job in a thread.

    The analysis counterpart of :func:`run_wind_assessment_task` (#993 PR-B-redis).
    Runs the SAME ``run_analysis_job`` orchestration the in-process backend uses, so the
    redis path is behaviour-identical — only the scheduling differs.
    """
    store: JobStore = ctx["job_store"]
    request = _validate_worker_payload(AnalysisJobRequest, payload, job_id, store)
    await asyncio.to_thread(run_analysis_job, job_id, request, store)
    return job_id


async def _on_startup(ctx: Dict[str, Any]) -> None:
    """Attach a shared RedisJobStore (sync client) to the worker context.

    Wrapped in the opt-in audit ledger (#788) when ``DUTCHBAY_JOBS_AUDIT_LOG`` is set.
    """
    ctx["job_store"] = with_audit_ledger(
        RedisJobStore(sync_redis.Redis.from_url(REDIS_URL)), JOBS_AUDIT_LOG_PATH
    )


class WorkerSettings:
    """arq worker settings (discovered by ``arq app.jobs.worker.WorkerSettings``)."""

    functions = [run_wind_assessment_task, run_analysis_task]
    on_startup = _on_startup
    queue_name = JOBS_QUEUE
    redis_settings = RedisSettings.from_dsn(REDIS_URL)
