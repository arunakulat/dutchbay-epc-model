"""Durable, append-only audit record of finished jobs (#788 Phase 1, note 1).

Job records live in the job store: in process memory, or in Redis with a 24-hour
expiry (``JOB_TTL_SECONDS``). After that a client can no longer see that a run
happened or what it produced. This module keeps a small, durable trace outside the
store: one JSON line per job that reaches a terminal state, holding the job id,
owner, state, timestamps, error, a digest of the result, and the result's
run-manifest and artifact references. It never stores the result itself.

The ledger is **opt-in**. ``DUTCHBAY_JOBS_AUDIT_LOG`` names the JSONL file; unset or
empty leaves both job paths byte-identical to before. :class:`AuditingJobStore`
wraps any :class:`~app.jobs.store.JobStore`, so the in-memory and Redis backends
share one implementation.

Appends take an exclusive ``flock`` (POSIX) and are flushed and fsynced, so the API
process and an arq worker can write the same file. A write failure is logged and
swallowed: the audit trail must never fail a job that otherwise succeeded.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, cast

from app.jobs.models import TERMINAL_STATES, JobRecord
from app.jobs.store import JobQuotaExceededError, JobStore

logger = logging.getLogger(__name__)

#: Schema tag on every ledger line, so a later reader can tell formats apart.
LEDGER_SCHEMA = "dutchbay.job-audit.v1"

try:  # POSIX only; on other platforms appends are still single writes.
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - non-POSIX
    _fcntl = None  # type: ignore[assignment]


def _canonical_sha256(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _references(result: Mapping[str, Any]) -> Dict[str, Any]:
    """Pick the run-manifest and artifact references out of a job result.

    A wind finance job's result is a ``CaseResult`` dump (``run_manifest``); an
    analysis job's is an ``AnalysisResult`` envelope that may carry ``artifact_paths``
    or a ``manifest``. Only references are kept: the manifest's own digest when it
    has one, else a digest of the manifest, plus the artifact path list.
    """
    refs: Dict[str, Any] = {}
    manifest = result.get("run_manifest")
    if manifest is None:
        manifest = result.get("manifest")
    if isinstance(manifest, Mapping) and manifest:
        own = manifest.get("config_sha256") or manifest.get("manifest_sha256")
        refs["run_manifest_sha256"] = (
            str(own) if own else _canonical_sha256(dict(manifest))
        )
    artifacts = result.get("artifact_paths")
    if isinstance(artifacts, Mapping):
        refs["artifact_paths"] = sorted(str(v) for v in artifacts.values())
    elif isinstance(artifacts, (list, tuple)):
        refs["artifact_paths"] = sorted(str(v) for v in artifacts)
    return refs


def ledger_entry(record: JobRecord) -> Dict[str, Any]:
    """Build the audit line for one terminal job record."""
    entry: Dict[str, Any] = {
        "schema": LEDGER_SCHEMA,
        "job_id": record.job_id,
        "owner": record.owner,
        "state": record.state.value,
        "created_at": record.created_at,
        "finished_at": record.updated_at,
        "error": record.error,
        "result_sha256": (
            _canonical_sha256(record.result) if record.result is not None else None
        ),
    }
    if isinstance(record.result, Mapping):
        entry.update(_references(record.result))
    return entry


class JobAuditLedger:
    """Append-only JSONL file of finished jobs."""

    def __init__(self, path: os.PathLike[str] | str) -> None:
        self.path = Path(path)

    def append(self, record: JobRecord) -> None:
        line = json.dumps(ledger_entry(record), sort_keys=True) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            if _fcntl is not None:
                _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX)
            try:
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
            finally:
                if _fcntl is not None:
                    _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)

    def entries(self, owner: Optional[str] = None) -> Iterator[Dict[str, Any]]:
        """Yield ledger entries in write order, optionally for one owner only."""
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as handle:
            for raw in handle:
                raw = raw.strip()
                if not raw:
                    continue
                entry = json.loads(raw)
                if owner is None or entry.get("owner") == owner:
                    yield entry


class AuditingJobStore:
    """A :class:`JobStore` that records each terminal transition in a ledger.

    Delegates every call to ``inner``. When ``update`` moves a job from a
    non-terminal state into a terminal one, the finished record is appended to the
    ledger once. A ledger failure is logged, never raised.
    """

    def __init__(self, inner: JobStore, ledger: JobAuditLedger) -> None:
        self._inner = inner
        self._ledger = ledger
        self._lock = threading.RLock()

    @property
    def inner(self) -> JobStore:
        return self._inner

    @property
    def ledger(self) -> JobAuditLedger:
        return self._ledger

    def create(self, record: JobRecord) -> None:
        self._inner.create(record)

    def count_active_for_owner(self, owner: str) -> int:
        counter = getattr(self._inner, "count_active_for_owner", None)
        if callable(counter):
            return int(counter(owner))
        return 0

    def create_with_owner_quota(self, record: JobRecord, *, max_active: int) -> None:
        atomic_creator = getattr(self._inner, "create_with_owner_quota", None)
        if callable(atomic_creator):
            atomic_creator(record, max_active=max_active)
            return
        if self.count_active_for_owner(record.owner) >= max_active:
            raise JobQuotaExceededError(record.owner, max_active)
        self._inner.create(record)

    def get(self, job_id: str) -> Optional[JobRecord]:
        return self._inner.get(job_id)

    def update(self, job_id: str, **changes: Any) -> JobRecord:
        with self._lock:
            atomic_updater = getattr(self._inner, "update_and_report_transition", None)
            if callable(atomic_updater):
                was_terminal, updated = cast(
                    tuple[bool, JobRecord], atomic_updater(job_id, **changes)
                )
            else:
                before = self._inner.get(job_id)
                updated = self._inner.update(job_id, **changes)
                was_terminal = before is not None and before.state in TERMINAL_STATES
            if updated.state in TERMINAL_STATES and not was_terminal:
                try:
                    self._ledger.append(updated)
                except OSError:
                    logger.exception(
                        "job audit ledger append failed for %s (job result unaffected)",
                        job_id,
                    )
            return updated


def with_audit_ledger(store: JobStore, path: Optional[str]) -> JobStore:
    """Wrap ``store`` in an :class:`AuditingJobStore` when ``path`` is set.

    ``None`` or an empty string returns ``store`` unchanged (the default).
    """
    if not path:
        return store
    return AuditingJobStore(store, JobAuditLedger(path))


__all__: List[str] = [
    "LEDGER_SCHEMA",
    "AuditingJobStore",
    "JobAuditLedger",
    "ledger_entry",
    "with_audit_ledger",
]
