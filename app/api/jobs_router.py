"""HTTP surface for the asynchronous live-ERA5 job path.

Mounted under the versioned ``/v1`` prefix by ``app.api.main`` (#841), so the live
paths are ``POST /v1/jobs`` etc. (the router itself only owns the ``/jobs`` segment):

* ``POST /jobs``              — enqueue a wind-assessment job (returns 202 + a
                                ``JobAccepted`` handle whose ``status_url``/``events_url``
                                are ``url_for``-derived, so they carry the ``/v1`` mount
                                prefix automatically).
* ``POST /jobs/analysis``     — enqueue a bounded MC / tornado / Morris analysis job
                                over the freshly-assessed screening case (#993 PR-B).
* ``GET  /jobs/audit``        — owner-isolated newest-first terminal audit ledger entries
                                (503 when ``DUTCHBAY_JOBS_AUDIT_LOG`` is disabled; #788).
* ``GET  /jobs/audit/{id}``   — owner-isolated single terminal audit ledger entry (404 if
                                unknown or owned by another subject; #788).
* ``GET  /jobs/{id}``         — poll the job record (404 if unknown).
* ``GET  /jobs/{id}/events``  — SSE stream of progress until terminal/timeout.

``GET /jobs/{id}`` and its SSE stream are job-type-agnostic and serve both job types.
The store is resolved through the :func:`get_store` dependency — the single
injection seam. Tests override it via ``app.dependency_overrides``; the durable
cross-process path replaces the default with a ``RedisJobStore``. The enqueue
handlers only orchestrate: each creates a queued record and dispatches its runner —
``POST /jobs`` drives :func:`~app.jobs.runner.run_wind_job` and ``POST /jobs/analysis``
drives :func:`~app.jobs.analysis_runner.run_analysis_job` — each via FastAPI
``BackgroundTasks`` on the default ``memory`` backend, or the arq queue on the ``redis``
backend (#663/#837; analysis parity in PR-B-redis).
"""

from __future__ import annotations

import logging
import os
import uuid
from typing import Annotated, Callable, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from analytics.yield_consistency import (
    YieldConsistencyError,
    verify_yield_consistency_certificate,
)
from app.api.auth import get_current_subject
from app.api.config import ServingSecurityLimits, load_serving_security_limits
from app.api.localization import (
    AccountingStandardLabel,
    ContractProjectionResponse,
    LocalizationSpec,
    MarketTariffRegime,
    ReportingCurrency,
    YieldCertificateResponse,
    load_default_localization_spec,
)
from app.api.scenario_access import scenario_account
from app.jobs.analysis_runner import ANALYSIS_TOTAL_STEPS, run_analysis_job
from app.jobs.audit_ledger import AuditingJobStore, JobAuditLedger, with_audit_ledger
from app.jobs.config import (
    JOBS_AUDIT_LOG_PATH,
    JOBS_BACKEND,
    JOBS_QUEUE,
    JOBS_REDIS_URL,
)
from app.jobs.models import (
    AnalysisJobRequest,
    JobRecord,
    JobState,
    WindJobRequest,
    utc_now_iso,
)
from app.jobs.runner import new_queued_record, run_wind_job
from app.jobs.sse import job_event_stream
from app.jobs.store import InMemoryJobStore, JobQuotaExceededError, JobStore
from app.reports.feasibility_contract_projection_emit import (
    FeasibilityContractProjectionError,
    verify_feasibility_contract_projection,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/jobs", tags=["jobs"])


def _require_jobs_extra() -> None:
    """CASPER: fail loud at call-time when ``JOBS_BACKEND='redis'`` needs the optional
    ``[jobs]`` extra (arq, redis) but it is not installed — never at import time."""
    try:
        import arq  # noqa: F401
        import redis  # noqa: F401
    except ImportError as exc:  # pragma: no cover - exercised only without [jobs]
        raise RuntimeError(
            "DUTCHBAY_JOBS_BACKEND='redis' requires the optional [jobs] extra "
            "(arq, redis) and a live Redis. Install with: pip install -e '.[jobs]'."
        ) from exc


def _build_default_store() -> JobStore:
    """Resolve the process store from ``JOBS_BACKEND`` (#663 cutover).

    ``"memory"`` (default) → :class:`InMemoryJobStore` (byte-identical to pre-#663).
    ``"redis"`` → a shared :class:`~app.jobs.redis_store.RedisJobStore` so the API
    reads the status the arq worker writes. The redis client is lazy (redis-py does
    not connect until a command is issued), so building it here does not require a
    live Redis at import. Either store is wrapped in the opt-in audit ledger
    (#788) when ``DUTCHBAY_JOBS_AUDIT_LOG`` is set.
    """
    audit_path = (
        os.environ["DUTCHBAY_JOBS_AUDIT_LOG"].strip()
        if "DUTCHBAY_JOBS_AUDIT_LOG" in os.environ
        else JOBS_AUDIT_LOG_PATH.strip()
    )
    if JOBS_BACKEND == "redis":
        _require_jobs_extra()
        import redis as sync_redis  # local import — optional [jobs] extra

        from app.jobs.redis_store import RedisJobStore

        return with_audit_ledger(
            RedisJobStore(sync_redis.Redis.from_url(JOBS_REDIS_URL)),
            audit_path,
        )
    return with_audit_ledger(InMemoryJobStore(), audit_path)


#: Process store, built once on first use from ``JOBS_BACKEND``. ``get_store`` is the
#: injection seam: tests override it via ``app.dependency_overrides[get_store]``;
#: endpoints never reference the store directly.
_default_store: Optional[JobStore] = None


def get_store() -> JobStore:
    """FastAPI dependency yielding the active job store (override to swap)."""
    global _default_store
    if _default_store is None:
        _default_store = _build_default_store()
    return _default_store


async def _enqueue_to_arq(job_id: str, request: WindJobRequest) -> None:
    """Produce a job onto the arq queue the worker consumes (``redis`` backend).

    Only serializable arguments cross the queue: ``job_id`` + the request payload.
    The worker attaches its own shared ``RedisJobStore`` (``app.jobs.worker._on_startup``),
    so the store is NOT passed here. The task name + queue match the worker
    (``run_wind_assessment_task`` on :data:`JOBS_QUEUE`).
    """
    _require_jobs_extra()
    from arq import create_pool  # local import — optional [jobs] extra
    from arq.connections import RedisSettings

    pool = await create_pool(RedisSettings.from_dsn(JOBS_REDIS_URL))
    try:
        await pool.enqueue_job(
            "run_wind_assessment_task",
            job_id,
            request.model_dump(mode="json"),
            _queue_name=JOBS_QUEUE,
        )
    finally:
        await pool.close()


async def _enqueue_analysis_to_arq(job_id: str, request: AnalysisJobRequest) -> None:
    """Produce an analysis job onto the arq queue the worker consumes (``redis`` backend).

    Mirrors :func:`_enqueue_to_arq`: only serializable arguments cross the queue
    (``job_id`` + the request payload); the worker attaches its own shared
    ``RedisJobStore``. The task name + queue match the worker
    (``run_analysis_task`` on :data:`JOBS_QUEUE`).
    """
    _require_jobs_extra()
    from arq import create_pool  # local import — optional [jobs] extra
    from arq.connections import RedisSettings

    pool = await create_pool(RedisSettings.from_dsn(JOBS_REDIS_URL))
    try:
        await pool.enqueue_job(
            "run_analysis_task",
            job_id,
            request.model_dump(mode="json"),
            _queue_name=JOBS_QUEUE,
        )
    finally:
        await pool.close()


class JobAccepted(BaseModel):
    """The handle returned when a job is queued."""

    job_id: str
    state: JobState
    status_url: str
    events_url: str


class JobAuditEntry(BaseModel):
    """One terminal job audit record from ``dutchbay.job-audit.v1``."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    ledger_schema: str = Field(alias="schema")
    job_id: str
    owner: str
    state: JobState
    created_at: str
    finished_at: str
    error: Optional[str] = None
    result_sha256: Optional[str] = None
    run_manifest_sha256: Optional[str] = None
    artifact_paths: Optional[List[str]] = None


class JobAuditListResponse(BaseModel):
    """Owner-scoped newest-first slice of terminal job audit entries."""

    model_config = ConfigDict(extra="forbid")

    entries: List[JobAuditEntry]
    count: int
    limit: int


def _new_job_id() -> str:
    return uuid.uuid4().hex


def _job_urls(http_request: Request, job_id: str) -> tuple[str, str]:
    """Build the status + events URLs for ``job_id`` from the mounted routes (#841).

    Uses ``Request.url_for`` against the NAMED routes so the paths carry whatever
    prefix this router is mounted under (``/v1``) rather than a hardcoded ``/jobs/...``
    that would go stale under versioning. Falls back to relative paths derived from the
    router's own prefix if URL resolution is unavailable (e.g. the router is exercised
    outside a real ASGI request in a unit test)."""
    try:
        status_url = str(http_request.url_for("get_job", job_id=job_id))
        events_url = str(http_request.url_for("job_events", job_id=job_id))
    except Exception:  # pragma: no cover - only outside a real request scope
        base = router.prefix
        status_url = f"{base}/{job_id}"
        events_url = f"{base}/{job_id}/events"
    return status_url, events_url


def _create_queued_record_with_quota(
    store: JobStore, record: JobRecord, limits: ServingSecurityLimits
) -> None:
    """Enforce per-subject active-job quota atomically before scheduling work."""
    max_active = limits.max_active_jobs_per_subject
    try:
        atomic_creator = getattr(store, "create_with_owner_quota", None)
        if callable(atomic_creator):
            atomic_creator(record, max_active=max_active)
            return
        counter = getattr(store, "count_active_for_owner", None)
        if callable(counter) and int(counter(record.owner)) >= max_active:
            raise JobQuotaExceededError(record.owner, max_active)
        store.create(record)
    except JobQuotaExceededError as exc:
        raise HTTPException(
            status_code=429,
            detail=(
                f"Active job quota ({max_active}) exceeded for authenticated subject; "
                "wait for in-flight jobs to complete before submitting more."
            ),
            headers={"Retry-After": str(limits.quota_retry_after_seconds)},
        ) from exc


def _dispatch_job_with_rollback(
    store: JobStore, job_id: str, dispatch: Callable[[], None]
) -> None:
    """Dispatch a queued job and roll back to FAILED if scheduling raises."""
    try:
        dispatch()
    except BaseException as exc:
        try:
            store.update(
                job_id,
                state=JobState.FAILED,
                error=f"Job enqueue failed: {type(exc).__name__}",
            )
        except Exception:  # pragma: no cover - defensive rollback logging
            logger.exception(
                "Failed to roll back queued job %s after enqueue failure", job_id
            )
        raise


@router.post("", status_code=202, response_model=JobAccepted)
def enqueue_job(
    request: WindJobRequest,
    background: BackgroundTasks,
    http_request: Request,
    store: Annotated[JobStore, Depends(get_store)],
    subject: Annotated[str, Depends(scenario_account)],
) -> JobAccepted:
    """Queue an async live-ERA5 finance job and schedule it to run.

    The job is bound to the authenticated ``subject`` so only its owner can later
    read it (per-client isolation). The queued record is created the same way on
    both backends; only the SCHEDULING differs (#663): the default ``memory`` backend
    runs ``run_wind_job`` in-process via ``BackgroundTasks`` (unchanged, byte-identical),
    while ``redis`` produces the job onto the arq queue for the durable, cross-process
    worker. Both drive the same ``run_wind_job`` orchestration. The route stays sync
    (FastAPI runs it in a threadpool with no running loop, so the arq enqueue — which is
    async — runs via ``asyncio.run`` on the redis branch only).
    """
    limits = load_serving_security_limits()
    job_id = _new_job_id()
    _create_queued_record_with_quota(
        store,
        JobRecord(**new_queued_record(job_id, now=utc_now_iso(), owner=subject)),
        limits,
    )
    if JOBS_BACKEND == "redis":
        import asyncio

        _dispatch_job_with_rollback(
            store, job_id, lambda: asyncio.run(_enqueue_to_arq(job_id, request))
        )
    else:
        _dispatch_job_with_rollback(
            store,
            job_id,
            lambda: background.add_task(run_wind_job, job_id, request, store),
        )
    status_url, events_url = _job_urls(http_request, job_id)
    return JobAccepted(
        job_id=job_id,
        state=JobState.QUEUED,
        status_url=status_url,
        events_url=events_url,
    )


@router.post("/analysis", status_code=202, response_model=JobAccepted)
def enqueue_analysis_job(
    request: AnalysisJobRequest,
    background: BackgroundTasks,
    http_request: Request,
    store: Annotated[JobStore, Depends(get_store)],
    subject: Annotated[str, Depends(scenario_account)],
) -> JobAccepted:
    """Queue an async Monte Carlo or tornado analysis job and schedule it to run.

    Mirrors :func:`enqueue_job` exactly (per-owner isolation via ``subject``; queued
    record then dispatch) and REUSES the shared ``GET /jobs/{id}`` status +
    ``/jobs/{id}/events`` SSE routes — a ``JobRecord`` is job-type-agnostic. The
    analysis engines are CPU-bound and must not block the request, so the job runs off
    the request path: via ``BackgroundTasks`` on the default ``memory`` backend, or by
    producing onto the arq queue for the durable, cross-process worker on the ``redis``
    backend (#663/#837 parity — PR-B-redis). Both drive the same ``run_analysis_job``.
    """
    limits = load_serving_security_limits()
    job_id = _new_job_id()
    _create_queued_record_with_quota(
        store,
        JobRecord(
            **new_queued_record(
                job_id,
                now=utc_now_iso(),
                owner=subject,
                total_steps=ANALYSIS_TOTAL_STEPS,
            )
        ),
        limits,
    )
    if JOBS_BACKEND == "redis":
        import asyncio

        _dispatch_job_with_rollback(
            store,
            job_id,
            lambda: asyncio.run(_enqueue_analysis_to_arq(job_id, request)),
        )
    else:
        _dispatch_job_with_rollback(
            store,
            job_id,
            lambda: background.add_task(run_analysis_job, job_id, request, store),
        )
    status_url, events_url = _job_urls(http_request, job_id)
    return JobAccepted(
        job_id=job_id,
        state=JobState.QUEUED,
        status_url=status_url,
        events_url=events_url,
    )


def _owned_record_or_404(store: JobStore, job_id: str, subject: str) -> JobRecord:
    """Return the job iff it exists and ``subject`` owns it, else raise 404.

    A non-owner (and an unknown id) get the **same** 404 — the response never
    discloses that another client's job exists (non-leaking isolation).
    """
    record = store.get(job_id)
    if record is None or record.owner != subject:
        raise HTTPException(status_code=404, detail=f"unknown job: {job_id}")
    return record


def _resolve_audit_ledger(store: JobStore) -> JobAuditLedger:
    if isinstance(store, AuditingJobStore):
        return store.ledger
    if "DUTCHBAY_JOBS_AUDIT_LOG" in os.environ:
        raw_path = os.environ["DUTCHBAY_JOBS_AUDIT_LOG"].strip()
    else:
        raw_path = JOBS_AUDIT_LOG_PATH.strip()
    if not raw_path:
        raise HTTPException(
            status_code=503,
            detail="job audit ledger is disabled (DUTCHBAY_JOBS_AUDIT_LOG is not configured)",
        )
    try:
        return JobAuditLedger(raw_path)
    except ValueError as exc:
        logger.exception("Invalid job audit ledger configuration")
        raise HTTPException(
            status_code=503,
            detail="job audit ledger is unavailable",
        ) from exc


@router.get("/audit", response_model=JobAuditListResponse, response_model_by_alias=True)
def list_job_audit(
    store: Annotated[JobStore, Depends(get_store)],
    subject: Annotated[str, Depends(get_current_subject)],
    limit: Annotated[Optional[int], Query(ge=1)] = None,
) -> JobAuditListResponse:
    """Return newest-first terminal audit entries owned by ``subject``."""
    limits = load_serving_security_limits()
    if limit is not None:
        if isinstance(limit, bool) or limit < 1:
            raise HTTPException(
                status_code=422,
                detail=f"limit must be a positive integer, got {limit!r}",
            )
        if limit > limits.max_audit_read_limit:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"limit ({limit}) exceeds configured maximum "
                    f"({limits.max_audit_read_limit})"
                ),
            )
        effective_limit = limit
    else:
        effective_limit = limits.default_audit_read_limit

    ledger = _resolve_audit_ledger(store)
    try:
        raw_entries = list(ledger.entries(owner=subject, limit=effective_limit))
        parsed = [JobAuditEntry.model_validate(item) for item in raw_entries]
    except (OSError, ValueError, ValidationError) as exc:
        logger.exception("Failed to read job audit ledger")
        raise HTTPException(
            status_code=503,
            detail="job audit ledger is unavailable",
        ) from exc
    return JobAuditListResponse(
        entries=parsed,
        count=len(parsed),
        limit=effective_limit,
    )


@router.get(
    "/audit/{job_id}", response_model=JobAuditEntry, response_model_by_alias=True
)
def get_job_audit(
    job_id: str,
    store: Annotated[JobStore, Depends(get_store)],
    subject: Annotated[str, Depends(get_current_subject)],
) -> JobAuditEntry:
    """Return one terminal audit entry owned by ``subject`` (non-leaking 404 otherwise)."""
    ledger = _resolve_audit_ledger(store)
    try:
        matches = list(ledger.entries(owner=subject, job_id=job_id, limit=1))
    except (OSError, ValueError) as exc:
        logger.exception("Failed to read job audit ledger for %s", job_id)
        raise HTTPException(
            status_code=503,
            detail="job audit ledger is unavailable",
        ) from exc
    if not matches:
        raise HTTPException(status_code=404, detail=f"unknown audit job: {job_id}")
    try:
        return JobAuditEntry.model_validate(matches[0])
    except ValidationError as exc:
        logger.exception("Invalid audit ledger entry schema for %s", job_id)
        raise HTTPException(
            status_code=503,
            detail="job audit ledger is unavailable",
        ) from exc


@router.get("/{job_id}", response_model=JobRecord)
def get_job(
    job_id: str,
    store: Annotated[JobStore, Depends(get_store)],
    subject: Annotated[str, Depends(get_current_subject)],
) -> JobRecord:
    """Return the current state of a job the caller owns (404 otherwise)."""
    return _owned_record_or_404(store, job_id, subject)


@router.get("/{job_id}/events")
def job_events(
    job_id: str,
    request: Request,
    store: Annotated[JobStore, Depends(get_store)],
    subject: Annotated[str, Depends(get_current_subject)],
) -> StreamingResponse:
    """Stream a job's progress as SSE until terminal, timeout, or disconnect.

    Ownership is checked up front: a non-owner or unknown id gets a 404 before any
    stream opens (non-leaking isolation), rather than an SSE error frame.
    """
    _owned_record_or_404(store, job_id, subject)
    return StreamingResponse(
        job_event_stream(store, job_id, is_disconnected=request.is_disconnected),
        media_type="text/event-stream",
    )


def _completed_result_or_409(record: JobRecord) -> dict[str, object]:
    if record.state is not JobState.SUCCEEDED:
        raise HTTPException(
            status_code=409,
            detail=f"job {record.job_id} is not completed (state={record.state.value})",
        )
    if not isinstance(record.result, dict):
        raise HTTPException(
            status_code=409,
            detail=f"job {record.job_id} has no stored result payload",
        )
    return record.result


@router.get("/{job_id}/contract-projection", response_model=ContractProjectionResponse)
def get_job_contract_projection(
    job_id: str,
    store: Annotated[JobStore, Depends(get_store)],
    subject: Annotated[str, Depends(get_current_subject)],
    fiscal_year_start_month: Annotated[Optional[int], Query(ge=1, le=12)] = None,
    reporting_currency: Optional[ReportingCurrency] = None,
    accounting_standard_label: Optional[AccountingStandardLabel] = None,
    market_tariff_regime: Optional[MarketTariffRegime] = None,
) -> ContractProjectionResponse:
    """Return a job's stored feasibility contract projection (read-only, zero recompute)."""
    record = _owned_record_or_404(store, job_id, subject)
    result = _completed_result_or_409(record)
    raw_proj = result.get("contract_projection")
    if raw_proj is None:
        raw_proj = result.get("feasibility_contract_projection")
    if raw_proj is None:
        raise HTTPException(
            status_code=409,
            detail=f"job {job_id} has no contract projection artifact",
        )
    try:
        projection = verify_feasibility_contract_projection(raw_proj)  # type: ignore[arg-type]
    except FeasibilityContractProjectionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    defaults = load_default_localization_spec()
    overrides = {
        k: v
        for k, v in (
            ("fiscal_year_start_month", fiscal_year_start_month),
            ("reporting_currency", reporting_currency),
            ("accounting_standard_label", accounting_standard_label),
            ("market_tariff_regime", market_tariff_regime),
        )
        if v is not None
    }
    try:
        localization = LocalizationSpec.model_validate(
            {**defaults.model_dump(), **overrides, "unit_conversion_applied": False}
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ContractProjectionResponse(
        job_id=job_id,
        projection=projection,
        localization=localization,
    )


@router.get("/{job_id}/yield-certificate", response_model=YieldCertificateResponse)
def get_job_yield_certificate(
    job_id: str,
    store: Annotated[JobStore, Depends(get_store)],
    subject: Annotated[str, Depends(get_current_subject)],
) -> YieldCertificateResponse:
    """Return a job's stored yield-consistency certificate (read-only, zero recompute)."""
    record = _owned_record_or_404(store, job_id, subject)
    result = _completed_result_or_409(record)
    raw_cert = result.get("yield_consistency")
    if raw_cert is None:
        raw_cert = result.get("yield_certificate")
    if raw_cert is None:
        raise HTTPException(
            status_code=409,
            detail=f"job {job_id} has no yield-consistency certificate artifact",
        )
    try:
        certificate = verify_yield_consistency_certificate(raw_cert)  # type: ignore[arg-type]
    except YieldConsistencyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return YieldCertificateResponse(
        job_id=job_id,
        certificate=certificate,
    )
