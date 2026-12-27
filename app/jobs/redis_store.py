"""A durable, cross-process :class:`~app.jobs.store.JobStore` backed by Redis.

The in-memory store cannot share state across processes, so the arq worker and the
API need a shared backend to report status. ``RedisJobStore`` implements the same
``JobStore`` protocol, serialising each record as JSON under a namespaced key.

It takes an injected **synchronous** Redis client (duck-typed: ``get``/``set``, plus
optional ``pipeline``), so it carries no hard dependency on ``redis`` at import time
and is unit-testable with a tiny fake client. The actual ``redis`` package ships in
the optional ``[jobs]`` extra.

Cross-process atomicity:
- When the injected client exposes ``pipeline()`` (e.g., ``redis.Redis``), both
  ``create_with_owner_quota`` and ``update`` run inside bounded ``WATCH``/``MULTI``/
  ``EXEC`` retry loops so concurrent API and worker writers cannot exceed
  ``max_active`` or drop terminal removals from ``owner_active:{owner}``. Exhausting
  the retry budget fails closed with ``RuntimeError``.
- ``count_active_for_owner`` is strictly read-only (never writes to Redis).
- When an injected minimal test stub implements only ``get``/``set`` (no ``pipeline``),
  writes serialize under a per-store ``threading.RLock`` (in-process only; cross-process
  atomicity requires a ``pipeline()``-capable client).
"""

from __future__ import annotations

import json
import threading
from typing import Any, Callable, Optional, Protocol

from app.jobs.config import JOB_TTL_SECONDS
from app.jobs.models import TERMINAL_STATES, JobRecord, utc_now_iso
from app.jobs.store import JobQuotaExceededError

_MAX_WATCH_RETRIES = 16  # arch01: bounded Redis WATCH/MULTI/EXEC retry limit


def _is_watch_error(exc: BaseException) -> bool:
    """Detect ``redis.exceptions.WatchError`` without importing ``redis`` eagerly."""
    try:
        from redis.exceptions import WatchError as RedisWatchError
    except ImportError:
        return type(exc).__name__ == "WatchError"
    return isinstance(exc, RedisWatchError) or type(exc).__name__ == "WatchError"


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
        max_watch_retries: int = _MAX_WATCH_RETRIES,
    ) -> None:
        if type(max_watch_retries) is not int or max_watch_retries <= 0:
            raise ValueError(
                f"max_watch_retries must be a positive int; got {max_watch_retries!r}"
            )
        self._client = client
        self._namespace = namespace
        self._clock = clock
        #: Per-record expiry so Redis cannot grow without bound; 0 disables it.
        self._ttl_seconds = ttl_seconds
        self._max_watch_retries = max_watch_retries
        self._lock = threading.RLock()

    def _ttl(self) -> Optional[int]:
        return self._ttl_seconds if self._ttl_seconds > 0 else None

    def _key(self, job_id: str) -> str:
        return f"{self._namespace}:{job_id}"

    def _write(self, job_id: str, record: JobRecord) -> None:
        self._client.set(self._key(job_id), record.model_dump_json(), ex=self._ttl())

    @staticmethod
    def _decode(raw: Any) -> Optional[str]:
        if raw is None:
            return None
        return raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)

    def _owner_active_key(self, owner: str) -> str:
        return f"{self._namespace}:owner_active:{owner}"

    def _read_owner_active_ids_with(
        self, getter: Callable[[str], Any], owner: str
    ) -> list[str]:
        raw = self._decode(getter(self._owner_active_key(owner)))
        if raw is None:
            return []
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(parsed, list):
            return []
        return [str(item) for item in parsed if isinstance(item, str) and item]

    def _read_owner_active_ids(self, owner: str) -> list[str]:
        return self._read_owner_active_ids_with(self._client.get, owner)

    def _write_owner_active_ids(self, owner: str, job_ids: list[str]) -> None:
        self._client.set(
            self._owner_active_key(owner), json.dumps(job_ids), ex=self._ttl()
        )

    def _refresh_owner_active_ids_with(
        self, getter: Callable[[str], Any], owner: str
    ) -> list[str]:
        live: list[str] = []
        seen: set[str] = set()
        for jid in self._read_owner_active_ids_with(getter, owner):
            if jid in seen:
                continue
            seen.add(jid)
            raw = self._decode(getter(self._key(jid)))
            if raw is None:
                continue
            rec = JobRecord.model_validate_json(raw)
            if rec.state not in TERMINAL_STATES:
                live.append(jid)
        return live

    def _refresh_owner_active_ids(self, owner: str) -> list[str]:
        return self._refresh_owner_active_ids_with(self._client.get, owner)

    def count_active_for_owner(self, owner: str) -> int:
        """Count non-terminal jobs tracked for ``owner`` (strictly read-only)."""
        return len(self._refresh_owner_active_ids(owner))

    def _pipeline_factory(self) -> Optional[Callable[[], Any]]:
        factory = getattr(self._client, "pipeline", None)
        return factory if callable(factory) else None

    @staticmethod
    def _reset_pipeline(pipe: Any) -> None:
        reset = getattr(pipe, "reset", None)
        if callable(reset):
            reset()

    def create_with_owner_quota(self, record: JobRecord, *, max_active: int) -> None:
        """Enforce ``max_active`` non-terminal jobs for ``record.owner`` before persisting."""
        pipeline_factory = self._pipeline_factory()
        owner_key = self._owner_active_key(record.owner)
        job_key = self._key(record.job_id)
        ttl = self._ttl()
        if pipeline_factory is None:
            with self._lock:
                live = self._refresh_owner_active_ids(record.owner)
                if len(live) >= max_active:
                    raise JobQuotaExceededError(record.owner, max_active)
                self._write(record.job_id, record)
                if record.state not in TERMINAL_STATES and record.job_id not in live:
                    live.append(record.job_id)
                self._write_owner_active_ids(record.owner, live)
            return

        for _ in range(self._max_watch_retries):
            pipe = pipeline_factory()
            try:
                pipe.watch(owner_key)
                live = self._refresh_owner_active_ids_with(pipe.get, record.owner)
                if len(live) >= max_active:
                    raise JobQuotaExceededError(record.owner, max_active)
                if record.state not in TERMINAL_STATES and record.job_id not in live:
                    live.append(record.job_id)
                pipe.multi()
                pipe.set(job_key, record.model_dump_json(), ex=ttl)
                pipe.set(owner_key, json.dumps(live), ex=ttl)
                pipe.execute()
                return
            except Exception as exc:
                if _is_watch_error(exc):
                    continue
                raise
            finally:
                self._reset_pipeline(pipe)
        raise RuntimeError(
            f"Redis create_with_owner_quota exceeded {self._max_watch_retries} "
            f"WATCH retries for owner {record.owner!r}"
        )

    def create(self, record: JobRecord) -> None:
        self._write(record.job_id, record)

    def get(self, job_id: str) -> Optional[JobRecord]:
        raw = self._decode(self._client.get(self._key(job_id)))
        return JobRecord.model_validate_json(raw) if raw is not None else None

    def update_and_report_transition(
        self, job_id: str, **changes: Any
    ) -> tuple[bool, JobRecord]:
        """Atomically update a job and report whether it was already terminal."""
        pipeline_factory = self._pipeline_factory()
        job_key = self._key(job_id)
        ttl = self._ttl()
        if pipeline_factory is None:
            with self._lock:
                raw = self._decode(self._client.get(job_key))
                if raw is None:
                    raise KeyError(job_id)
                record = JobRecord.model_validate_json(raw)
                was_terminal = record.state in TERMINAL_STATES
                updated = record.model_copy(
                    update={**changes, "updated_at": self._clock()}
                )
                self._write(job_id, updated)
                if updated.state in TERMINAL_STATES:
                    existing_ids = self._read_owner_active_ids(updated.owner)
                    if job_id in existing_ids:
                        self._write_owner_active_ids(
                            updated.owner,
                            [jid for jid in existing_ids if jid != job_id],
                        )
                return was_terminal, updated

        for _ in range(self._max_watch_retries):
            pipe = pipeline_factory()
            try:
                pipe.watch(job_key)
                raw = self._decode(pipe.get(job_key))
                if raw is None:
                    raise KeyError(job_id)
                record = JobRecord.model_validate_json(raw)
                was_terminal = record.state in TERMINAL_STATES
                updated = record.model_copy(
                    update={**changes, "updated_at": self._clock()}
                )
                if updated.state in TERMINAL_STATES:
                    owner_key = self._owner_active_key(updated.owner)
                    pipe.watch(owner_key)
                    existing_ids = self._read_owner_active_ids_with(
                        pipe.get, updated.owner
                    )
                    pipe.multi()
                    pipe.set(job_key, updated.model_dump_json(), ex=ttl)
                    if job_id in existing_ids:
                        pipe.set(
                            owner_key,
                            json.dumps([jid for jid in existing_ids if jid != job_id]),
                            ex=ttl,
                        )
                    pipe.execute()
                else:
                    pipe.multi()
                    pipe.set(job_key, updated.model_dump_json(), ex=ttl)
                    pipe.execute()
                return was_terminal, updated
            except Exception as exc:
                if _is_watch_error(exc):
                    continue
                raise
            finally:
                self._reset_pipeline(pipe)
        raise RuntimeError(
            f"Redis update exceeded {self._max_watch_retries} WATCH retries "
            f"for job {job_id!r}"
        )

    def update(self, job_id: str, **changes: Any) -> JobRecord:
        return self.update_and_report_transition(job_id, **changes)[1]
