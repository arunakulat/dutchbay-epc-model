"""A durable, cross-process :class:`~app.jobs.store.JobStore` backed by Redis.

The in-memory store cannot share state across processes, so the arq worker and the
API need a shared backend to report status. ``RedisJobStore`` implements the same
``JobStore`` protocol, serialising each record as JSON under a namespaced key.

It takes an injected **synchronous** Redis client (duck-typed: ``get``/``set``), so
it carries no hard dependency on ``redis`` at import time and is unit-testable with
a tiny fake client. The actual ``redis`` package ships in the optional ``[jobs]``
extra. ``update`` is a read-modify-write; that is safe here because, during a job's
lifetime, only its single worker writes (the API only reads).
"""

from __future__ import annotations

import json
from typing import Any, Callable, Optional, Protocol

from app.jobs.config import JOB_TTL_SECONDS
from app.jobs.models import TERMINAL_STATES, JobRecord, utc_now_iso
from app.jobs.store import JobQuotaExceededError


class RedisLike(Protocol):
    """Structural (PEP 544) type documenting the sync client methods used (get/set).

    A ``Protocol`` — not a nominal base class — so any duck-typed client with matching
    ``get``/``set`` satisfies it *structurally*: the real ``redis.Redis`` (which does not
    subclass this), the test fake, and, when the optional ``[jobs]`` extra is absent,
    ``Any``. This is what keeps the mypy result identical whether or not ``redis`` is
    installed: with ``redis`` present (typical dev venv) the injected client is checked
    structurally and passes; without it, ``redis.Redis`` resolves to ``Any`` (ignored
    import). A plain class here required *nominal* subclassing, so an installed, typed
    ``redis.Redis`` spuriously failed [arg-type] locally while CI — which never installs
    ``[jobs]`` — saw ``Any`` and passed (issue #859 local/CI divergence).
    """

    def get(self, key: str) -> Any: ...  # pragma: no cover - typing shim
    def set(  # pragma: no cover - typing shim
        self, key: str, value: str, ex: Optional[int] = None
    ) -> Any: ...


class RedisJobStore:
    """JSON-serialising JobStore over a synchronous Redis client."""

    def __init__(
        self,
        client: RedisLike,
        *,
        namespace: str = "dutchbay:job",
        clock: Callable[[], str] = utc_now_iso,
        ttl_seconds: int = JOB_TTL_SECONDS,
    ) -> None:
        self._client = client
        self._namespace = namespace
        self._clock = clock
        #: Per-record expiry so Redis cannot grow without bound; 0 disables it.
        self._ttl_seconds = ttl_seconds

    def _key(self, job_id: str) -> str:
        return f"{self._namespace}:{job_id}"

    def _write(self, job_id: str, record: JobRecord) -> None:
        ttl = self._ttl_seconds if self._ttl_seconds > 0 else None
        self._client.set(self._key(job_id), record.model_dump_json(), ex=ttl)

    @staticmethod
    def _decode(raw: Any) -> Optional[str]:
        if raw is None:
            return None
        return raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)

    def _owner_active_key(self, owner: str) -> str:
        return f"{self._namespace}:owner_active:{owner}"

    def _read_owner_active_ids(self, owner: str) -> list[str]:
        raw = self._decode(self._client.get(self._owner_active_key(owner)))
        if raw is None:
            return []
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(parsed, list):
            return []
        return [str(item) for item in parsed if isinstance(item, str) and item]

    def _write_owner_active_ids(self, owner: str, job_ids: list[str]) -> None:
        ttl = self._ttl_seconds if self._ttl_seconds > 0 else None
        self._client.set(self._owner_active_key(owner), json.dumps(job_ids), ex=ttl)

    def _refresh_owner_active_ids(self, owner: str) -> list[str]:
        live: list[str] = []
        seen: set[str] = set()
        for jid in self._read_owner_active_ids(owner):
            if jid in seen:
                continue
            seen.add(jid)
            rec = self.get(jid)
            if rec is not None and rec.state not in TERMINAL_STATES:
                live.append(jid)
        return live

    def count_active_for_owner(self, owner: str) -> int:
        """Count non-terminal jobs tracked for ``owner``."""
        live = self._refresh_owner_active_ids(owner)
        self._write_owner_active_ids(owner, live)
        return len(live)

    def create_with_owner_quota(self, record: JobRecord, *, max_active: int) -> None:
        """Enforce ``max_active`` non-terminal jobs for ``record.owner`` before persisting."""
        live = self._refresh_owner_active_ids(record.owner)
        if len(live) >= max_active:
            self._write_owner_active_ids(record.owner, live)
            raise JobQuotaExceededError(record.owner, max_active)
        self._write(record.job_id, record)
        if record.state not in TERMINAL_STATES and record.job_id not in live:
            live.append(record.job_id)
        self._write_owner_active_ids(record.owner, live)

    def create(self, record: JobRecord) -> None:
        self._write(record.job_id, record)

    def get(self, job_id: str) -> Optional[JobRecord]:
        raw = self._decode(self._client.get(self._key(job_id)))
        return JobRecord.model_validate_json(raw) if raw is not None else None

    def update(self, job_id: str, **changes: Any) -> JobRecord:
        raw = self._decode(self._client.get(self._key(job_id)))
        if raw is None:
            raise KeyError(job_id)
        record = JobRecord.model_validate_json(raw)
        updated = record.model_copy(update={**changes, "updated_at": self._clock()})
        self._write(job_id, updated)
        if updated.state in TERMINAL_STATES:
            existing_ids = self._read_owner_active_ids(updated.owner)
            if job_id in existing_ids:
                self._write_owner_active_ids(
                    updated.owner, [jid for jid in existing_ids if jid != job_id]
                )
        return updated
