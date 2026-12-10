"""Tests for the opt-in durable job audit ledger (#788)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from app.api import jobs_router
from app.jobs import audit_ledger
from app.jobs.audit_ledger import (
    LEDGER_SCHEMA,
    AuditingJobStore,
    JobAuditLedger,
    ledger_entry,
    with_audit_ledger,
)
from app.jobs.models import JobProgress, JobRecord, JobState
from app.jobs.redis_store import RedisJobStore
from app.jobs.store import InMemoryJobStore

# #2041: deferred web-publication qualification; no default suite deselection.
pytestmark = pytest.mark.web_publication


class _FakeRedis:
    def __init__(self) -> None:
        self._data: Dict[str, bytes] = {}

    def get(self, key: str) -> Optional[bytes]:
        return self._data.get(key)

    def set(self, key: str, value: str, ex: Optional[int] = None) -> None:
        self._data[key] = value.encode("utf-8")


def _record(job_id: str = "j1", owner: str = "u1") -> JobRecord:
    return JobRecord(
        job_id=job_id,
        owner=owner,
        state=JobState.QUEUED,
        progress=JobProgress(step=0, total_steps=4, message="Queued"),
        created_at="t0",
        updated_at="t0",
    )


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


@pytest.fixture(params=["memory", "redis"])
def audited(request: pytest.FixtureRequest, tmp_path: Path) -> AuditingJobStore:
    inner = (
        InMemoryJobStore() if request.param == "memory" else RedisJobStore(_FakeRedis())
    )
    store = with_audit_ledger(inner, str(tmp_path / "audit" / "jobs.jsonl"))
    assert isinstance(store, AuditingJobStore)
    return store


def test_disabled_by_default_returns_store_unchanged() -> None:
    inner = InMemoryJobStore()
    assert with_audit_ledger(inner, "") is inner
    assert with_audit_ledger(inner, None) is inner


def test_default_config_is_off() -> None:
    from app.jobs import config

    # The suite never sets the variable, so the knob reads as disabled.
    assert config.JOBS_AUDIT_LOG_PATH == ""
    assert isinstance(jobs_router._build_default_store(), InMemoryJobStore)


def test_router_wraps_store_when_configured(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(jobs_router, "JOBS_AUDIT_LOG_PATH", str(tmp_path / "a.jsonl"))
    store = jobs_router._build_default_store()
    assert isinstance(store, AuditingJobStore)
    assert isinstance(store.inner, InMemoryJobStore)


def test_non_terminal_updates_write_nothing(audited: AuditingJobStore) -> None:
    audited.create(_record())
    audited.update("j1", state=JobState.RUNNING)
    assert not audited.ledger.path.exists()


def test_terminal_transition_appends_once(audited: AuditingJobStore) -> None:
    audited.create(_record())
    audited.update("j1", state=JobState.RUNNING)
    audited.update(
        "j1",
        state=JobState.SUCCEEDED,
        result={
            "run_manifest": {"config_sha256": "abc123"},
            "artifact_paths": {"xlsx": "out/b.xlsx", "pdf": "out/a.pdf"},
        },
    )
    # A later update on a finished job must not append again.
    audited.update("j1", error=None)
    rows = _lines(audited.ledger.path)
    assert len(rows) == 1
    row = rows[0]
    assert row["schema"] == LEDGER_SCHEMA
    assert row["job_id"] == "j1" and row["owner"] == "u1"
    assert row["state"] == "succeeded"
    assert row["created_at"] == "t0"
    assert row["run_manifest_sha256"] == "abc123"
    assert row["artifact_paths"] == ["out/a.pdf", "out/b.xlsx"]
    assert len(row["result_sha256"]) == 64
    # The result itself is never copied into the ledger.
    assert "result" not in row


def test_failed_job_records_error(audited: AuditingJobStore) -> None:
    audited.create(_record())
    audited.update("j1", state=JobState.FAILED, error="boom")
    (row,) = _lines(audited.ledger.path)
    assert row["state"] == "failed" and row["error"] == "boom"
    assert row["result_sha256"] is None


def test_entries_filter_by_owner(tmp_path: Path) -> None:
    store = with_audit_ledger(InMemoryJobStore(), str(tmp_path / "l.jsonl"))
    assert isinstance(store, AuditingJobStore)
    for jid, owner in (("a", "u1"), ("b", "u2"), ("c", "u1")):
        store.create(_record(jid, owner))
        store.update(jid, state=JobState.SUCCEEDED, result={})
    assert [e["job_id"] for e in store.ledger.entries()] == ["a", "b", "c"]
    assert [e["job_id"] for e in store.ledger.entries(owner="u1")] == ["a", "c"]


def test_entries_on_missing_file_is_empty(tmp_path: Path) -> None:
    assert list(JobAuditLedger(tmp_path / "none.jsonl").entries()) == []


def test_ledger_survives_store_loss(tmp_path: Path) -> None:
    path = tmp_path / "l.jsonl"
    store = with_audit_ledger(InMemoryJobStore(), str(path))
    store.create(_record())
    store.update("j1", state=JobState.SUCCEEDED, result={"ok": True})
    # A fresh store (as after a Redis TTL expiry or restart) no longer knows the job,
    # but the ledger still does.
    assert InMemoryJobStore().get("j1") is None
    assert [e["job_id"] for e in JobAuditLedger(path).entries()] == ["j1"]


def test_append_failure_is_swallowed(
    audited: AuditingJobStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def _boom(self: JobAuditLedger, record: JobRecord) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(JobAuditLedger, "append", _boom)
    audited.create(_record())
    updated = audited.update("j1", state=JobState.SUCCEEDED, result={})
    assert updated.state is JobState.SUCCEEDED
    assert audited.get("j1").state is JobState.SUCCEEDED  # type: ignore[union-attr]
    assert "job audit ledger append failed" in caplog.text


def test_manifest_without_own_digest_is_hashed() -> None:
    rec = _record().model_copy(
        update={"state": JobState.SUCCEEDED, "result": {"manifest": {"k": 1}}}
    )
    entry = ledger_entry(rec)
    assert len(entry["run_manifest_sha256"]) == 64
    assert "artifact_paths" not in entry


def test_artifact_list_form_is_sorted() -> None:
    rec = _record().model_copy(
        update={"state": JobState.SUCCEEDED, "result": {"artifact_paths": ["z", "a"]}}
    )
    assert ledger_entry(rec)["artifact_paths"] == ["a", "z"]


def test_module_exports() -> None:
    assert set(audit_ledger.__all__) == {
        "LEDGER_SCHEMA",
        "AuditingJobStore",
        "JobAuditLedger",
        "ledger_entry",
        "with_audit_ledger",
    }
