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

import errno
import hashlib
import io
import json
import logging
import os
import stat
import threading
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, cast

from app.api.config import load_serving_security_limits
from app.jobs.models import TERMINAL_STATES, JobRecord
from app.jobs.store import JobQuotaExceededError, JobStore

logger = logging.getLogger(__name__)

#: Schema tag on every ledger line, so a later reader can tell formats apart.
LEDGER_SCHEMA = "dutchbay.job-audit.v1"

try:  # POSIX only; on other platforms appends are still single writes.
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - non-POSIX
    _fcntl = None  # type: ignore[assignment]


def _is_bool_like(value: object) -> bool:
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _validate_non_negative_int(value: object, *, name: str) -> int:
    if _is_bool_like(value) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer, got {value!r}")
    return int(value)


def _validate_positive_int(value: object, *, name: str) -> int:
    if _is_bool_like(value) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer, got {value!r}")
    return int(value)


def _reject_symlink_path(path: Path) -> None:
    if path.is_symlink():
        raise OSError(errno.ELOOP, "Refusing symlink audit ledger path", str(path))


def _assert_regular_or_absent(path: Path) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode):
        raise OSError(errno.ELOOP, "Refusing symlink audit ledger path", str(path))
    if not stat.S_ISREG(st.st_mode):
        raise OSError(
            errno.EINVAL, "Audit ledger path is not a regular file", str(path)
        )


def _open_append_no_follow(path: Path) -> int:
    _reject_symlink_path(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(
                errno.EINVAL, "Audit ledger path is not a regular file", str(path)
            )
        os.fchmod(fd, 0o600)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _open_readonly_no_follow(path: Path) -> Optional[int]:
    _reject_symlink_path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(
                errno.EINVAL, "Audit ledger path is not a regular file", str(path)
            )
        return fd
    except BaseException:
        os.close(fd)
        raise


def _flock_ex(fd: int) -> None:
    if _fcntl is not None:
        _fcntl.flock(fd, _fcntl.LOCK_EX)


def _flock_sh(fd: int) -> None:
    if _fcntl is not None:
        _fcntl.flock(fd, _fcntl.LOCK_SH)


def _flock_un(fd: int) -> None:
    if _fcntl is not None:
        _fcntl.flock(fd, _fcntl.LOCK_UN)


def _same_inode(fd: int, path: Path) -> bool:
    fst = os.fstat(fd)
    try:
        lst = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
        return False
    return (fst.st_dev, fst.st_ino) == (lst.st_dev, lst.st_ino)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    while written < len(view):
        count = os.write(fd, view[written:])
        if count <= 0:
            raise OSError(errno.EIO, "Short write to audit ledger")
        written += count


def _read_lines_reverse_fd(fd: int) -> Iterator[str]:
    chunk_size = io.DEFAULT_BUFFER_SIZE
    pos = os.fstat(fd).st_size
    carry = b""
    while pos > 0:
        read_size = min(chunk_size, pos)
        pos -= read_size
        os.lseek(fd, pos, os.SEEK_SET)
        buf = os.read(fd, read_size)
        combined = buf + carry
        parts = combined.split(b"\n")
        carry = parts[0]
        for raw_bytes in reversed(parts[1:]):
            text = raw_bytes.decode("utf-8").strip()
            if text:
                yield text
    if carry:
        text = carry.decode("utf-8").strip()
        if text:
            yield text


def _read_lines_forward_fd(fd: int) -> Iterator[str]:
    chunk_size = io.DEFAULT_BUFFER_SIZE
    os.lseek(fd, 0, os.SEEK_SET)
    carry = b""
    while True:
        buf = os.read(fd, chunk_size)
        if not buf:
            break
        combined = carry + buf
        parts = combined.split(b"\n")
        carry = parts[-1]
        for raw_bytes in parts[:-1]:
            text = raw_bytes.decode("utf-8").strip()
            if text:
                yield text
    if carry:
        text = carry.decode("utf-8").strip()
        if text:
            yield text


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
    """Append-only JSONL file of finished jobs with bounded atomic rotation."""

    def __init__(
        self,
        path: os.PathLike[str] | str,
        *,
        max_bytes: Optional[int] = None,
    ) -> None:
        self.path = Path(path)
        if max_bytes is None:
            resolved = load_serving_security_limits().max_audit_ledger_bytes
        else:
            resolved = _validate_non_negative_int(max_bytes, name="max_bytes")
        self._max_bytes: Optional[int] = resolved if resolved > 0 else None

    @property
    def max_bytes(self) -> int:
        """Maximum active ledger size in bytes before rotation (0 = disabled)."""
        return self._max_bytes or 0

    @property
    def rotated_path(self) -> Path:
        """Path of the single rotated backup segment (``<path>.1``)."""
        return Path(f"{self.path}.1")

    def append(self, record: JobRecord) -> None:
        line_bytes = (json.dumps(ledger_entry(record), sort_keys=True) + "\n").encode(
            "utf-8"
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            fd = _open_append_no_follow(self.path)
            try:
                _flock_ex(fd)
                try:
                    if not _same_inode(fd, self.path):
                        continue
                    current_size = os.fstat(fd).st_size
                    if (
                        self._max_bytes is not None
                        and current_size > 0
                        and current_size + len(line_bytes) > self._max_bytes
                    ):
                        _assert_regular_or_absent(self.rotated_path)
                        os.replace(self.path, self.rotated_path)
                        new_fd = _open_append_no_follow(self.path)
                        try:
                            _flock_ex(new_fd)
                            try:
                                if not _same_inode(new_fd, self.path):
                                    continue
                                new_size = os.fstat(new_fd).st_size
                                if (
                                    new_size > 0
                                    and new_size + len(line_bytes) > self._max_bytes
                                ):
                                    continue
                                _write_all(new_fd, line_bytes)
                                os.fsync(new_fd)
                                return
                            finally:
                                _flock_un(new_fd)
                        finally:
                            os.close(new_fd)
                    _write_all(fd, line_bytes)
                    os.fsync(fd)
                    return
                finally:
                    _flock_un(fd)
            finally:
                os.close(fd)

    def _collect_entries(
        self,
        *,
        owner: Optional[str],
        limit: Optional[int],
        job_id: Optional[str],
        newest_first: bool,
    ) -> List[Dict[str, Any]]:
        matched: List[Dict[str, Any]] = []

        def _scan_fd(fd: int) -> None:
            line_iter = (
                _read_lines_reverse_fd(fd)
                if newest_first
                else _read_lines_forward_fd(fd)
            )
            for raw in line_iter:
                entry = json.loads(raw)
                if owner is not None and entry.get("owner") != owner:
                    continue
                if job_id is not None and entry.get("job_id") != job_id:
                    continue
                matched.append(entry)
                if limit is not None and len(matched) >= limit:
                    return

        active_fd: Optional[int] = None
        while True:
            active_fd = _open_readonly_no_follow(self.path)
            if active_fd is None:
                break
            _flock_sh(active_fd)
            if _same_inode(active_fd, self.path):
                break
            _flock_un(active_fd)
            os.close(active_fd)

        try:
            if newest_first:
                if active_fd is not None:
                    _scan_fd(active_fd)
                if limit is None or len(matched) < limit:
                    rot_fd = _open_readonly_no_follow(self.rotated_path)
                    if rot_fd is not None:
                        try:
                            _scan_fd(rot_fd)
                        finally:
                            os.close(rot_fd)
            else:
                rot_fd = _open_readonly_no_follow(self.rotated_path)
                if rot_fd is not None:
                    try:
                        _scan_fd(rot_fd)
                    finally:
                        os.close(rot_fd)
                if active_fd is not None and (limit is None or len(matched) < limit):
                    _scan_fd(active_fd)
        finally:
            if active_fd is not None:
                try:
                    _flock_un(active_fd)
                finally:
                    os.close(active_fd)
        return matched

    def entries(
        self,
        owner: Optional[str] = None,
        *,
        limit: Optional[int] = None,
        job_id: Optional[str] = None,
        newest_first: bool = True,
    ) -> Iterator[Dict[str, Any]]:
        """Yield ledger entries across rotated and active files.

        Defaults to newest-first across active ``.jsonl`` and rotated ``.jsonl.1``.
        Optionally filters by ``owner`` and/or ``job_id`` and bounds by ``limit``.
        """
        validated_limit: Optional[int] = None
        if limit is not None:
            validated_limit = _validate_positive_int(limit, name="limit")
        if job_id is not None and not isinstance(job_id, str):
            raise ValueError(f"job_id must be a string, got {job_id!r}")
        if not isinstance(newest_first, bool):
            raise ValueError(f"newest_first must be a bool, got {newest_first!r}")
        return iter(
            self._collect_entries(
                owner=owner,
                limit=validated_limit,
                job_id=job_id,
                newest_first=newest_first,
            )
        )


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


def with_audit_ledger(
    store: JobStore, path: Optional[str], *, max_bytes: Optional[int] = None
) -> JobStore:
    """Wrap ``store`` in an :class:`AuditingJobStore` when ``path`` is set.

    ``None`` or an empty string returns ``store`` unchanged (the default).
    """
    if not path:
        return store
    return AuditingJobStore(store, JobAuditLedger(path, max_bytes=max_bytes))


__all__: List[str] = [
    "LEDGER_SCHEMA",
    "AuditingJobStore",
    "JobAuditLedger",
    "ledger_entry",
    "with_audit_ledger",
]
