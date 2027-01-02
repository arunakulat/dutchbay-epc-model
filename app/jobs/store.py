"""Job-record stores: an in-process default and a pluggable seam for Redis.

``JobStore`` is the abstraction the runner, the API, and the SSE stream depend
on. ``InMemoryJobStore`` is the default — sufficient for the single-process
``BackgroundTasks`` path and fully testable. A durable, cross-process
``RedisJobStore`` (optional ``[jobs]`` extra) implements the same protocol for the
arq worker; the seam means neither the runner nor the API changes when swapping
backends (Dolphin: one orchestration, swappable persistence).
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any, Callable, Optional, Protocol

from app.jobs.config import MAX_RETAINED_JOBS
from app.jobs.models import TERMINAL_STATES, JobRecord, utc_now_iso


class JobQuotaExceededError(RuntimeError):
    """Raised when an authenticated subject exceeds their active-job concurrency quota."""

    def __init__(self, owner: str, max_active: int) -> None:
        super().__init__(
            f"Active job quota ({max_active}) exceeded for subject {owner!r}"
        )
        self.owner = owner
        self.max_active = max_active


class JobStoreCapacityError(RuntimeError):
    """Raised when ``InMemoryJobStore`` is full of active non-terminal jobs (never evicts live work)."""

    def __init__(self, max_retained: int) -> None:
        super().__init__(
            f"In-memory job store capacity ({max_retained}) exhausted by active non-terminal jobs"
        )
        self.max_retained = max_retained


class JobStore(Protocol):
    """Persistence seam for job records (thread-safe; returns detached copies)."""

    def create(self, record: JobRecord) -> None:
        """Insert a new job record."""
        ...

    def get(self, job_id: str) -> Optional[JobRecord]:
        """Return a copy of the record, or ``None`` if unknown."""
        ...

    def update(self, job_id: str, **changes: Any) -> JobRecord:
        """Apply field changes (stamping ``updated_at``); return the new record.

        Raises ``KeyError`` if the job is unknown.
        """
        ...


class InMemoryJobStore:
    """A thread-safe, in-process :class:`JobStore` with bounded retention.

    Reads and writes are guarded by a lock and return deep copies, so a caller
    can never mutate stored state by reference. The dict is **bounded**
    (``max_retained``) so a long-running server cannot leak memory as jobs
    accumulate: on insert at capacity it evicts the oldest *terminal* job
    (preserving in-flight ``QUEUED``/``RUNNING`` work) and fails closed with
    :class:`JobStoreCapacityError` if every slot holds a live non-terminal job.
    The clock and cap are injectable for deterministic tests (CASPER).
    """

    def __init__(
        self,
        *,
        clock: Callable[[], str] = utc_now_iso,
        max_retained: int = MAX_RETAINED_JOBS,
    ) -> None:
        self._jobs: "OrderedDict[str, JobRecord]" = OrderedDict()
        self._lock = threading.RLock()
        self._clock = clock
        self._max_retained = max(1, max_retained)

    def _count_active_unlocked(self, owner: str) -> int:
        return sum(
            1
            for rec in self._jobs.values()
            if rec.owner == owner and rec.state not in TERMINAL_STATES
        )

    def count_active_for_owner(self, owner: str) -> int:
        """Count non-terminal (``QUEUED`` or ``RUNNING``) jobs owned by ``owner``."""
        with self._lock:
            return self._count_active_unlocked(owner)

    def create_with_owner_quota(self, record: JobRecord, *, max_active: int) -> None:
        """Atomically enforce ``max_active`` non-terminal jobs for ``record.owner`` and insert."""
        with self._lock:
            if self._count_active_unlocked(record.owner) >= max_active:
                raise JobQuotaExceededError(record.owner, max_active)
            self.create(record)

    def _evict_if_full(self) -> None:
        """Evict oldest terminal records until below capacity; refuse to evict live jobs."""
        while len(self._jobs) >= self._max_retained:
            victim = next(
                (
                    jid
                    for jid, rec in self._jobs.items()
                    if rec.state in TERMINAL_STATES
                ),
                None,
            )
            if victim is None:
                raise JobStoreCapacityError(self._max_retained)
            del self._jobs[victim]

    def create(self, record: JobRecord) -> None:
        with self._lock:
            self._evict_if_full()
            self._jobs[record.job_id] = record.model_copy(deep=True)

    def get(self, job_id: str) -> Optional[JobRecord]:
        with self._lock:
            record = self._jobs.get(job_id)
            return record.model_copy(deep=True) if record is not None else None

    def update_and_report_transition(
        self, job_id: str, **changes: Any
    ) -> tuple[bool, JobRecord]:
        """Atomically update a job and report whether it was already terminal."""
        with self._lock:
            record = self._jobs.get(job_id)
            if record is None:
                raise KeyError(job_id)
            was_terminal = record.state in TERMINAL_STATES
            updated = record.model_copy(update={**changes, "updated_at": self._clock()})
            self._jobs[job_id] = updated
            return was_terminal, updated.model_copy(deep=True)

    def update(self, job_id: str, **changes: Any) -> JobRecord:
        return self.update_and_report_transition(job_id, **changes)[1]
