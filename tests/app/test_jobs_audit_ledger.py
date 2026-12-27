"""Tests for the opt-in durable job audit ledger (#788)."""

from __future__ import annotations

import errno
import json
import os
import stat
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, Iterator, Optional

import numpy as np
import pytest
from fastapi import BackgroundTasks, HTTPException
from fastapi.testclient import TestClient

import app.api.config as api_config
import app.api.main as api_main
from app.api import jobs_router
from app.api.auth import create_access_token, hash_password
from app.api.config import (
    SERVING_SECURITY_LIMITS_PATH,
    SERVING_SECURITY_LIMITS_SCHEMA,
    load_serving_security_limits,
)
from app.jobs import audit_ledger
from app.jobs import config as jobs_config
from app.jobs.audit_ledger import (
    LEDGER_SCHEMA,
    AuditingJobStore,
    JobAuditLedger,
    ledger_entry,
    with_audit_ledger,
)
from app.jobs.models import (
    AnalysisJobRequest,
    JobProgress,
    JobRecord,
    JobState,
    WindJobRequest,
)
from app.jobs.redis_store import RedisJobStore
from app.jobs.store import InMemoryJobStore, JobQuotaExceededError
from app.models.inputs import WindFarmInputs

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
    # Default order is newest-first (#788 EP-12); chronological order stays opt-in.
    assert [e["job_id"] for e in store.ledger.entries()] == ["c", "b", "a"]
    assert [e["job_id"] for e in store.ledger.entries(owner="u1")] == ["c", "a"]
    assert [e["job_id"] for e in store.ledger.entries(owner="u1", limit=1)] == ["c"]
    assert [e["job_id"] for e in store.ledger.entries(job_id="b")] == ["b"]
    assert [e["job_id"] for e in store.ledger.entries(newest_first=False)] == [
        "a",
        "b",
        "c",
    ]
    assert [
        e["job_id"] for e in store.ledger.entries(owner="u1", newest_first=False)
    ] == ["a", "c"]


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


def _terminal_record(
    job_id: str, owner: str, *, manifest_sha: Optional[str] = None
) -> JobRecord:
    result: Dict[str, Any] = {"status": "success"}
    if manifest_sha is not None:
        result["run_manifest"] = {"config_sha256": manifest_sha}
    return JobRecord(
        job_id=job_id,
        owner=owner,
        state=JobState.SUCCEEDED,
        progress=JobProgress(step=4, total_steps=4, message="Done"),
        result=result,
        created_at="2026-12-27T00:00:00Z",
        updated_at="2026-12-27T00:01:00Z",
    )


def test_rotation_byte_conservation_and_cross_rotation_reads(tmp_path: Path) -> None:
    ledger_path = tmp_path / "jobs.jsonl"
    recs = [
        _terminal_record("j1", "alice", manifest_sha="m1"),
        _terminal_record("j2", "bob", manifest_sha="m2"),
        _terminal_record("j3", "alice", manifest_sha="m3"),
        _terminal_record("j4", "alice", manifest_sha="m4"),
    ]
    serialized_sizes = [
        len((json.dumps(ledger_entry(r), sort_keys=True) + "\n").encode("utf-8"))
        for r in recs
    ]
    # Fit two records per active segment so j3 triggers one rotation and j4 stays active.
    max_bytes = max(serialized_sizes) * 2
    ledger = JobAuditLedger(ledger_path, max_bytes=max_bytes)

    for rec in recs:
        ledger.append(rec)

    assert ledger.path.is_file()
    assert ledger.rotated_path.is_file()
    assert stat.S_IMODE(ledger.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(ledger.rotated_path.stat().st_mode) == 0o600
    assert ledger.path.stat().st_size <= max_bytes
    assert ledger.rotated_path.stat().st_size <= max_bytes
    assert ledger.rotated_path.stat().st_size + ledger.path.stat().st_size == sum(
        serialized_sizes
    )

    # Newest-first across active (.jsonl) + rotated (.jsonl.1), bounded by limit.
    assert [e["job_id"] for e in ledger.entries()] == ["j4", "j3", "j2", "j1"]
    assert [e["job_id"] for e in ledger.entries(limit=3)] == ["j4", "j3", "j2"]
    assert [e["job_id"] for e in ledger.entries(owner="alice")] == ["j4", "j3", "j1"]
    assert [e["job_id"] for e in ledger.entries(owner="alice", limit=2)] == [
        "j4",
        "j3",
    ]
    assert [e["job_id"] for e in ledger.entries(owner="bob")] == ["j2"]
    assert [e["job_id"] for e in ledger.entries(owner="alice", job_id="j1")] == ["j1"]
    assert [e["job_id"] for e in ledger.entries(owner="bob", job_id="j1")] == []

    # A second rotation keeps active <= max_bytes and replaces .jsonl.1 atomically.
    ledger.append(_terminal_record("j5", "alice", manifest_sha="m5"))
    assert ledger.path.stat().st_size <= max_bytes
    assert ledger.rotated_path.stat().st_size <= max_bytes
    assert [e["job_id"] for e in ledger.entries()] == ["j5", "j4", "j3"]


def test_audit_config_env_overrides_and_zero_disables_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limits = load_serving_security_limits()
    assert limits.max_audit_ledger_bytes == 10485760
    assert limits.default_audit_read_limit == 50
    assert limits.max_audit_read_limit == 200

    monkeypatch.setenv("DUTCHBAY_JOBS_AUDIT_MAX_BYTES", "512")
    assert jobs_config.get_jobs_audit_max_bytes() == 512
    assert JobAuditLedger(tmp_path / "env.jsonl").max_bytes == 512

    monkeypatch.setenv("DUTCHBAY_JOBS_AUDIT_MAX_BYTES", "0")
    disabled_ledger = JobAuditLedger(tmp_path / "disabled_rot.jsonl")
    assert disabled_ledger.max_bytes == 0
    for idx in range(5):
        disabled_ledger.append(_terminal_record(f"j{idx}", "alice"))
    assert disabled_ledger.path.is_file()
    assert not disabled_ledger.rotated_path.exists()
    assert len(list(disabled_ledger.entries())) == 5


@pytest.mark.parametrize("bad_max", [-1, True, False, np.bool_(True), 1.5, "100"])
def test_invalid_max_bytes_rejected(tmp_path: Path, bad_max: Any) -> None:
    with pytest.raises(ValueError):
        JobAuditLedger(tmp_path / "bad.jsonl", max_bytes=bad_max)


@pytest.mark.parametrize("bad_env", ["-1", "not-an-int", "1.5", "nan", "inf", "true"])
def test_invalid_env_max_bytes_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_env: str
) -> None:
    monkeypatch.setenv("DUTCHBAY_JOBS_AUDIT_MAX_BYTES", bad_env)
    with pytest.raises(ValueError, match="DUTCHBAY_JOBS_AUDIT_MAX_BYTES"):
        JobAuditLedger(tmp_path / "bad_env.jsonl")


@pytest.mark.parametrize("bad_limit", [0, -1, True, False, np.bool_(True), 1.5])
def test_entries_rejects_invalid_limit(tmp_path: Path, bad_limit: Any) -> None:
    ledger = JobAuditLedger(tmp_path / "l.jsonl")
    with pytest.raises(ValueError):
        ledger.entries(limit=bad_limit)


def test_symlink_refusal_on_active_and_rotated_ledger(tmp_path: Path) -> None:
    secret_target = tmp_path / "secret.txt"
    secret_target.write_text("DO_NOT_OVERWRITE\n", encoding="utf-8")

    # 1) Active .jsonl is a symlink -> refuse append and entries, leave target intact.
    active_link = tmp_path / "active.jsonl"
    os.symlink(secret_target, active_link)
    ledger_active = JobAuditLedger(active_link, max_bytes=512)
    with pytest.raises(OSError):
        ledger_active.append(_terminal_record("j1", "alice"))
    with pytest.raises(OSError):
        list(ledger_active.entries())
    assert secret_target.read_text(encoding="utf-8") == "DO_NOT_OVERWRITE\n"

    # 2) Rotated .jsonl.1 is a symlink -> refuse rotation and entries, leave target intact.
    active_real = tmp_path / "rot_test.jsonl"
    os.symlink(secret_target, tmp_path / "rot_test.jsonl.1")
    rec1 = _terminal_record("j1", "alice")
    rec1_size = len((json.dumps(ledger_entry(rec1), sort_keys=True) + "\n").encode())
    ledger_rot = JobAuditLedger(active_real, max_bytes=rec1_size)
    ledger_rot.append(rec1)
    with pytest.raises(OSError):
        ledger_rot.append(_terminal_record("j2", "alice"))
    with pytest.raises(OSError):
        list(ledger_rot.entries())
    assert secret_target.read_text(encoding="utf-8") == "DO_NOT_OVERWRITE\n"


def _setup_authed_audit_client(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, dict[str, str], dict[str, str]]]:
    secret = "ep12-audit-test-signing-secret-0123456789abcdef"
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_ISSUER", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_AUDIENCE", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", secret)
    monkeypatch.setenv(
        "DUTCHBAY_API_USERS",
        f"alice:{hash_password('pw-a')},bob:{hash_password('pw-b')}",
    )
    alice_headers = {
        "Authorization": f"Bearer {create_access_token('alice', secret=secret)}"
    }
    bob_headers = {
        "Authorization": f"Bearer {create_access_token('bob', secret=secret)}"
    }
    with TestClient(api_main.app) as client:
        yield client, alice_headers, bob_headers


def test_http_audit_endpoints_disabled_returns_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DUTCHBAY_JOBS_AUDIT_LOG", raising=False)
    monkeypatch.setattr(jobs_router, "JOBS_AUDIT_LOG_PATH", "")
    api_main.app.dependency_overrides[jobs_router.get_store] = (
        lambda: InMemoryJobStore()
    )
    try:
        for client, alice_headers, _bob_headers in _setup_authed_audit_client(
            monkeypatch
        ):
            r_list = client.get("/v1/jobs/audit", headers=alice_headers)
            assert r_list.status_code == 503
            r_item = client.get("/v1/jobs/audit/nonexistent", headers=alice_headers)
            assert r_item.status_code == 503
    finally:
        api_main.app.dependency_overrides.clear()


def test_http_two_tenant_post_ttl_audit_isolation_and_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger_path = tmp_path / "http_audit.jsonl"
    rec_a1 = _terminal_record("job-opaque-a1", "alice", manifest_sha="sha-alice-1")
    rec_a2 = _terminal_record("job-opaque-a2", "alice", manifest_sha="sha-alice-2")
    rec_b1 = _terminal_record("job-opaque-b1", "bob", manifest_sha="sha-bob-1")
    line_bytes = len(
        (json.dumps(ledger_entry(rec_a1), sort_keys=True) + "\n").encode("utf-8")
    )
    # Force rotation after 2 entries so job-opaque-a1 lives in .jsonl.1.
    monkeypatch.setenv("DUTCHBAY_JOBS_AUDIT_LOG", str(ledger_path))
    monkeypatch.setenv("DUTCHBAY_JOBS_AUDIT_MAX_BYTES", str(line_bytes * 2))

    # Empty live store simulates post-TTL expiry / process restart while ledger persists.
    empty_store = InMemoryJobStore()
    ledger = JobAuditLedger(ledger_path)
    ledger.append(rec_a1)
    ledger.append(rec_b1)
    ledger.append(rec_a2)
    assert ledger.rotated_path.is_file()

    api_main.app.dependency_overrides[jobs_router.get_store] = lambda: empty_store
    try:
        for client, alice_headers, bob_headers in _setup_authed_audit_client(
            monkeypatch
        ):
            # Unauthenticated requests fail closed with 401.
            assert client.get("/v1/jobs/audit").status_code == 401
            assert client.get("/v1/jobs/audit/job-opaque-a1").status_code == 401

            # Live store no longer has job-opaque-a1 (post-TTL 404), but audit retains it.
            assert (
                client.get("/v1/jobs/job-opaque-a1", headers=alice_headers).status_code
                == 404
            )

            # Alice reads her own rotated post-expiry job entry & manifest SHA-256.
            got_a1 = client.get("/v1/jobs/audit/job-opaque-a1", headers=alice_headers)
            assert got_a1.status_code == 200
            body_a1 = got_a1.json()
            assert body_a1["schema"] == LEDGER_SCHEMA
            assert body_a1["job_id"] == "job-opaque-a1"
            assert body_a1["owner"] == "alice"
            assert body_a1["run_manifest_sha256"] == "sha-alice-1"

            # Alice's list returns only alice's jobs, newest-first, bounded by limit.
            list_a = client.get("/v1/jobs/audit?limit=1", headers=alice_headers)
            assert list_a.status_code == 200
            payload_a = list_a.json()
            assert payload_a["count"] == 1
            assert payload_a["limit"] == 1
            assert [e["job_id"] for e in payload_a["entries"]] == ["job-opaque-a2"]

            list_a_all = client.get("/v1/jobs/audit", headers=alice_headers)
            assert list_a_all.status_code == 200
            assert [e["job_id"] for e in list_a_all.json()["entries"]] == [
                "job-opaque-a2",
                "job-opaque-a1",
            ]

            # Bob gets identical non-leaking 404 for Alice's job ID and unknown job ID.
            bob_foreign = client.get(
                "/v1/jobs/audit/job-opaque-a1", headers=bob_headers
            )
            bob_unknown = client.get(
                "/v1/jobs/audit/does-not-exist", headers=bob_headers
            )
            assert bob_foreign.status_code == 404
            assert bob_unknown.status_code == 404
            assert bob_foreign.json()["detail"].replace(
                "job-opaque-a1", "<id>"
            ) == bob_unknown.json()["detail"].replace("does-not-exist", "<id>")
            assert "alice" not in bob_foreign.text
            assert "sha-alice-1" not in bob_foreign.text

            # Bob sees only bob's job (0 leaked Alice items).
            list_b = client.get("/v1/jobs/audit", headers=bob_headers)
            assert list_b.status_code == 200
            assert [e["job_id"] for e in list_b.json()["entries"]] == ["job-opaque-b1"]

            # Invalid limit query params are rejected with 422.
            max_lim = load_serving_security_limits().max_audit_read_limit
            for bad_q in ("0", "-5", str(max_lim + 1), "abc"):
                assert (
                    client.get(
                        f"/v1/jobs/audit?limit={bad_q}", headers=alice_headers
                    ).status_code
                    == 422
                )
    finally:
        api_main.app.dependency_overrides.clear()


def test_jobs_config_audit_path_and_env_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DUTCHBAY_JOBS_AUDIT_LOG", raising=False)
    monkeypatch.setattr(jobs_config, "JOBS_AUDIT_LOG_PATH", "  /tmp/default.jsonl  ")
    assert jobs_config.get_jobs_audit_log_path() == "/tmp/default.jsonl"

    monkeypatch.setenv("DUTCHBAY_JOBS_AUDIT_LOG", "  /tmp/override.jsonl  ")
    assert jobs_config.get_jobs_audit_log_path() == "/tmp/override.jsonl"

    monkeypatch.setenv("DUTCHBAY_TEST_INT_ENV", "42")
    assert jobs_config._int_env("DUTCHBAY_TEST_INT_ENV", 7) == 42
    monkeypatch.setenv("DUTCHBAY_TEST_INT_ENV", "not-int")
    assert jobs_config._int_env("DUTCHBAY_TEST_INT_ENV", 7) == 7

    monkeypatch.setenv("DUTCHBAY_TEST_FLOAT_ENV", "1.25")
    assert jobs_config._float_env("DUTCHBAY_TEST_FLOAT_ENV", 0.5) == pytest.approx(1.25)
    monkeypatch.setenv("DUTCHBAY_TEST_FLOAT_ENV", "not-float")
    assert jobs_config._float_env("DUTCHBAY_TEST_FLOAT_ENV", 0.5) == pytest.approx(0.5)


def test_serving_security_limits_validation_and_env_fallbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import yaml

    # Missing file & malformed YAML fail closed with ValueError.
    with pytest.raises(ValueError, match="Cannot read serving security limits"):
        load_serving_security_limits(tmp_path / "missing.yaml")

    bad_syntax = tmp_path / "syntax.yaml"
    bad_syntax.write_text("schema_version: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid serving security limits YAML"):
        load_serving_security_limits(bad_syntax)

    # Non-mapping root, non-string keys, key mismatch, and wrong schema_version fail.
    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- not-a-mapping\n", encoding="utf-8")
    with pytest.raises(ValueError, match="must be a mapping"):
        load_serving_security_limits(list_yaml)

    non_str_yaml = tmp_path / "non_str.yaml"
    non_str_yaml.write_text("{1: value}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="keys must be strings"):
        load_serving_security_limits(non_str_yaml)

    mismatch_yaml = tmp_path / "mismatch.yaml"
    mismatch_yaml.write_text("schema_version: wrong\n", encoding="utf-8")
    with pytest.raises(ValueError, match="keys mismatch"):
        load_serving_security_limits(mismatch_yaml)

    base_data = yaml.safe_load(SERVING_SECURITY_LIMITS_PATH.read_text(encoding="utf-8"))
    assert base_data["schema_version"] == SERVING_SECURITY_LIMITS_SCHEMA

    bad_schema = json.loads(json.dumps(base_data))
    bad_schema["schema_version"] = "wrong_schema_v0"
    bad_schema_path = tmp_path / "bad_schema.yaml"
    bad_schema_path.write_text(yaml.safe_dump(bad_schema), encoding="utf-8")
    with pytest.raises(ValueError, match="schema_version must equal"):
        load_serving_security_limits(bad_schema_path)

    # Strict field-level validation for positive int, non-negative int, and positive float.
    bad_int = json.loads(json.dumps(base_data))
    bad_int["physical_bounds"]["max_num_turbines"] = 0
    bad_int_path = tmp_path / "bad_int.yaml"
    bad_int_path.write_text(yaml.safe_dump(bad_int), encoding="utf-8")
    with pytest.raises(ValueError, match="positive integer"):
        load_serving_security_limits(bad_int_path)

    bad_nonneg = json.loads(json.dumps(base_data))
    bad_nonneg["jobs_audit"]["max_audit_ledger_bytes"] = -1
    bad_nonneg_path = tmp_path / "bad_nonneg.yaml"
    bad_nonneg_path.write_text(yaml.safe_dump(bad_nonneg), encoding="utf-8")
    with pytest.raises(ValueError, match="non-negative integer"):
        load_serving_security_limits(bad_nonneg_path)

    bad_float_type = json.loads(json.dumps(base_data))
    bad_float_type["login_rate_limit"]["window_seconds"] = True
    bad_float_type_path = tmp_path / "bad_float_type.yaml"
    bad_float_type_path.write_text(yaml.safe_dump(bad_float_type), encoding="utf-8")
    with pytest.raises(ValueError, match="finite positive number"):
        load_serving_security_limits(bad_float_type_path)

    bad_float_val = json.loads(json.dumps(base_data))
    bad_float_val["login_rate_limit"]["window_seconds"] = 0.0
    bad_float_val_path = tmp_path / "bad_float_val.yaml"
    bad_float_val_path.write_text(yaml.safe_dump(bad_float_val), encoding="utf-8")
    with pytest.raises(ValueError, match="finite positive number"):
        load_serving_security_limits(bad_float_val_path)

    # Env override validation (positive int, positive float, default <= max audit limit).
    monkeypatch.setenv("DUTCHBAY_MAX_NUM_TURBINES", "12")
    monkeypatch.setenv("DUTCHBAY_MAX_HUB_HEIGHT_M", "180.5")
    overridden = load_serving_security_limits()
    assert overridden.max_num_turbines == 12
    assert overridden.max_hub_height_m == pytest.approx(180.5)

    for bad_turb in ("abc", "0"):
        monkeypatch.setenv("DUTCHBAY_MAX_NUM_TURBINES", bad_turb)
        with pytest.raises(ValueError, match="DUTCHBAY_MAX_NUM_TURBINES"):
            load_serving_security_limits()
    monkeypatch.delenv("DUTCHBAY_MAX_NUM_TURBINES")

    for bad_hub in ("abc", "0", "nan"):
        monkeypatch.setenv("DUTCHBAY_MAX_HUB_HEIGHT_M", bad_hub)
        with pytest.raises(ValueError, match="DUTCHBAY_MAX_HUB_HEIGHT_M"):
            load_serving_security_limits()
    monkeypatch.delenv("DUTCHBAY_MAX_HUB_HEIGHT_M")

    monkeypatch.setenv("DUTCHBAY_JOBS_AUDIT_DEFAULT_LIMIT", "250")
    with pytest.raises(ValueError, match="must be <= max_audit_read_limit"):
        load_serving_security_limits()
    monkeypatch.delenv("DUTCHBAY_JOBS_AUDIT_DEFAULT_LIMIT")

    # Module-level _float_env and _int_env fallback behavior.
    monkeypatch.setenv("DUTCHBAY_TEST_SYNC_TIMEOUT", "45.5")
    assert api_config._float_env("DUTCHBAY_TEST_SYNC_TIMEOUT", 120.0) == pytest.approx(
        45.5
    )
    monkeypatch.setenv("DUTCHBAY_TEST_SYNC_TIMEOUT", "bad")
    assert api_config._float_env("DUTCHBAY_TEST_SYNC_TIMEOUT", 120.0) == pytest.approx(
        120.0
    )

    monkeypatch.setenv("DUTCHBAY_TEST_SYNC_CONCURRENCY", "4")
    assert api_config._int_env("DUTCHBAY_TEST_SYNC_CONCURRENCY", 8) == 4
    monkeypatch.setenv("DUTCHBAY_TEST_SYNC_CONCURRENCY", "bad")
    assert api_config._int_env("DUTCHBAY_TEST_SYNC_CONCURRENCY", 8) == 8


def test_non_regular_file_refusal_and_same_inode_checks(tmp_path: Path) -> None:
    # 1) Directory at rotated_path (.jsonl.1) is refused during rotation.
    ledger_path = tmp_path / "dir_rot.jsonl"
    rec1 = _terminal_record("j1", "alice")
    rec1_size = len((json.dumps(ledger_entry(rec1), sort_keys=True) + "\n").encode())
    (tmp_path / "dir_rot.jsonl.1").mkdir()
    ledger = JobAuditLedger(ledger_path, max_bytes=rec1_size)
    ledger.append(rec1)
    with pytest.raises(OSError) as exc_dir:
        ledger.append(_terminal_record("j2", "alice"))
    assert exc_dir.value.errno == errno.EINVAL

    # 2) FIFO at active path is refused on both read and append without blocking.
    fifo_path = tmp_path / "pipe.jsonl"
    os.mkfifo(fifo_path)
    fifo_ledger = JobAuditLedger(fifo_path, max_bytes=512)
    with pytest.raises(OSError) as exc_ro:
        list(fifo_ledger.entries())
    assert exc_ro.value.errno == errno.EINVAL

    reader_fd = os.open(fifo_path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        with pytest.raises(OSError) as exc_app:
            fifo_ledger.append(rec1)
        assert exc_app.value.errno == errno.EINVAL
    finally:
        os.close(reader_fd)

    # 3) _same_inode returns False for absent paths and directories/symlinks.
    regular = tmp_path / "reg.jsonl"
    regular.write_text("ok\n", encoding="utf-8")
    link = tmp_path / "reg_link.jsonl"
    os.symlink(regular, link)
    reg_dir = tmp_path / "reg_dir"
    reg_dir.mkdir()
    fd = os.open(regular, os.O_RDONLY)
    try:
        assert audit_ledger._same_inode(fd, regular) is True
        assert audit_ledger._same_inode(fd, tmp_path / "missing.jsonl") is False
        assert audit_ledger._same_inode(fd, link) is False
        assert audit_ledger._same_inode(fd, reg_dir) is False
    finally:
        os.close(fd)


def test_write_all_partial_and_short_write_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "partial.jsonl"
    orig_write = os.write
    calls = 0

    def _chunked_write(fd: int, data: bytes | memoryview) -> int:
        nonlocal calls
        calls += 1
        return orig_write(fd, bytes(data)[:4])

    monkeypatch.setattr(os, "write", _chunked_write)
    ledger = JobAuditLedger(target, max_bytes=0)
    ledger.append(_terminal_record("j1", "alice"))
    assert calls > 1
    assert [e["job_id"] for e in ledger.entries()] == ["j1"]

    monkeypatch.setattr(os, "write", lambda _fd, _data: 0)
    with pytest.raises(OSError) as exc_short:
        ledger.append(_terminal_record("j2", "alice"))
    assert exc_short.value.errno == errno.EIO


def test_forward_read_without_trailing_newline_and_across_rotation(
    tmp_path: Path,
) -> None:
    # 1) Forward read handles a final line with no trailing newline.
    no_nl_path = tmp_path / "no_nl.jsonl"
    e1 = json.dumps(ledger_entry(_terminal_record("j1", "alice")), sort_keys=True)
    e2 = json.dumps(ledger_entry(_terminal_record("j2", "alice")), sort_keys=True)
    no_nl_path.write_bytes((e1 + "\n" + e2).encode("utf-8"))
    no_nl_ledger = JobAuditLedger(no_nl_path, max_bytes=0)
    assert [e["job_id"] for e in no_nl_ledger.entries(newest_first=False)] == [
        "j1",
        "j2",
    ]

    # 2) Forward read across rotated (.jsonl.1) and active (.jsonl) files.
    rot_path = tmp_path / "rot_fwd.jsonl"
    recs = [_terminal_record(f"j{i}", "alice") for i in range(1, 5)]
    max_bytes = (
        max(
            len((json.dumps(ledger_entry(r), sort_keys=True) + "\n").encode("utf-8"))
            for r in recs
        )
        * 2
    )
    rot_ledger = JobAuditLedger(rot_path, max_bytes=max_bytes)
    for r in recs:
        rot_ledger.append(r)
    assert rot_ledger.rotated_path.is_file()
    assert [e["job_id"] for e in rot_ledger.entries(newest_first=False)] == [
        "j1",
        "j2",
        "j3",
        "j4",
    ]
    assert [e["job_id"] for e in rot_ledger.entries(limit=3, newest_first=False)] == [
        "j1",
        "j2",
        "j3",
    ]


def test_entries_rejects_invalid_job_id_and_newest_first(tmp_path: Path) -> None:
    ledger = JobAuditLedger(tmp_path / "validate.jsonl")
    with pytest.raises(ValueError, match="job_id must be a string"):
        ledger.entries(job_id=123)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="newest_first must be a bool"):
        ledger.entries(newest_first="yes")  # type: ignore[arg-type]


def test_concurrent_inode_and_post_rotation_size_race_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "race.jsonl"
    rec1 = _terminal_record("j1", "alice")
    rec2 = _terminal_record("j2", "alice")
    rec3 = _terminal_record("j3", "alice")
    rec_size = len(
        (json.dumps(ledger_entry(rec1), sort_keys=True) + "\n").encode("utf-8")
    )
    ledger = JobAuditLedger(path, max_bytes=rec_size)
    ledger.append(rec1)

    orig_same_inode = audit_ledger._same_inode
    orig_fstat = os.fstat
    calls = 0

    def _racy_same_inode(fd: int, p: Path) -> bool:
        nonlocal calls
        calls += 1
        # Trip initial append inode check (call 1) and post-rotation inode check (call 3).
        if calls in (1, 3):
            return False
        return orig_same_inode(fd, p)

    monkeypatch.setattr(audit_ledger, "_same_inode", _racy_same_inode)
    ledger.append(rec2)
    assert [e["job_id"] for e in ledger.entries()] == ["j2", "j1"]

    # Now exercise post-rotation new_fd size-overflow retry (line 306) and read inode retry.
    monkeypatch.setattr(audit_ledger, "_same_inode", orig_same_inode)
    fstat_calls = 0

    def _racy_fstat(fd: int) -> os.stat_result:
        nonlocal fstat_calls
        fstat_calls += 1
        res = orig_fstat(fd)
        # On the second fstat in append (new_fd size check after rotation), pretend full once.
        if fstat_calls == 2:
            vals = list(res)
            vals[stat.ST_SIZE] = rec_size
            return os.stat_result(vals)
        return res

    monkeypatch.setattr(os, "fstat", _racy_fstat)
    ledger.append(rec3)
    monkeypatch.setattr(os, "fstat", orig_fstat)

    read_inode_calls = 0

    def _racy_read_same_inode(fd: int, p: Path) -> bool:
        nonlocal read_inode_calls
        read_inode_calls += 1
        if read_inode_calls == 1:
            return False
        return orig_same_inode(fd, p)

    monkeypatch.setattr(audit_ledger, "_same_inode", _racy_read_same_inode)
    assert [e["job_id"] for e in ledger.entries()] == ["j3", "j2"]


def test_auditing_store_minimal_inner_store_fallbacks(tmp_path: Path) -> None:
    class _MinimalStore:
        def __init__(self) -> None:
            self._rows: Dict[str, JobRecord] = {}

        def create(self, record: JobRecord) -> None:
            self._rows[record.job_id] = record

        def get(self, job_id: str) -> Optional[JobRecord]:
            return self._rows.get(job_id)

        def update(self, job_id: str, **changes: Any) -> JobRecord:
            cur = self._rows[job_id]
            nxt = cur.model_copy(update=changes)
            self._rows[job_id] = nxt
            return nxt

    ledger = JobAuditLedger(tmp_path / "minimal.jsonl")
    store = AuditingJobStore(_MinimalStore(), ledger)
    assert store.count_active_for_owner("u1") == 0
    store.create_with_owner_quota(_record("j1", "u1"), max_active=1)
    store.update("j1", state=JobState.SUCCEEDED, result={"ok": True})
    # Already terminal -> update must not append a second time.
    store.update("j1", error=None)
    assert [e["job_id"] for e in ledger.entries()] == ["j1"]

    class _CountingStore(_MinimalStore):
        def count_active_for_owner(self, owner: str) -> int:
            return sum(
                1
                for r in self._rows.values()
                if r.owner == owner
                and r.state not in (JobState.SUCCEEDED, JobState.FAILED)
            )

    counting_audited = AuditingJobStore(
        _CountingStore(), JobAuditLedger(tmp_path / "counting.jsonl")
    )
    counting_audited.create_with_owner_quota(_record("j1", "u1"), max_active=1)
    assert counting_audited.count_active_for_owner("u1") == 1
    with pytest.raises(JobQuotaExceededError):
        counting_audited.create_with_owner_quota(_record("j2", "u1"), max_active=1)

    mem_audited = AuditingJobStore(
        InMemoryJobStore(), JobAuditLedger(tmp_path / "mem.jsonl")
    )
    mem_audited.create_with_owner_quota(_record("m1", "u1"), max_active=1)
    with pytest.raises(JobQuotaExceededError):
        mem_audited.create_with_owner_quota(_record("m2", "u1"), max_active=1)


def test_http_audit_endpoints_use_auditing_store_and_handle_corrupt_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger_path = tmp_path / "http_errors.jsonl"
    ledger = JobAuditLedger(ledger_path)
    audited_store = AuditingJobStore(InMemoryJobStore(), ledger)
    rec = _record("job-live-1", "alice")
    audited_store.create(rec)
    audited_store.update("job-live-1", state=JobState.SUCCEEDED, result={"ok": 1})

    # 1) AuditingJobStore branch in _resolve_audit_ledger (line 406) works without env var.
    monkeypatch.delenv("DUTCHBAY_JOBS_AUDIT_LOG", raising=False)
    monkeypatch.setattr(jobs_router, "JOBS_AUDIT_LOG_PATH", "")
    api_main.app.dependency_overrides[jobs_router.get_store] = lambda: audited_store
    try:
        for client, alice_headers, _bob_headers in _setup_authed_audit_client(
            monkeypatch
        ):
            ok_list = client.get("/v1/jobs/audit", headers=alice_headers)
            assert ok_list.status_code == 200
            assert [e["job_id"] for e in ok_list.json()["entries"]] == ["job-live-1"]

            # Direct call guard for bool limit (line 436).
            with pytest.raises(HTTPException) as exc_bool:
                jobs_router.list_job_audit(
                    store=audited_store, subject="alice", limit=True
                )
            assert exc_bool.value.status_code == 422

            # Corrupt JSON line in ledger -> 503 on both list and item endpoints.
            ledger_path.write_text("{not-valid-json\n", encoding="utf-8")
            assert (
                client.get("/v1/jobs/audit", headers=alice_headers).status_code == 503
            )
            assert (
                client.get(
                    "/v1/jobs/audit/job-live-1", headers=alice_headers
                ).status_code
                == 503
            )

            # Schema-invalid JSON line matching owner & job_id -> 503 ValidationError.
            ledger_path.write_text(
                json.dumps({"job_id": "bad-schema-1", "owner": "alice"}) + "\n",
                encoding="utf-8",
            )
            assert (
                client.get("/v1/jobs/audit", headers=alice_headers).status_code == 503
            )
            assert (
                client.get(
                    "/v1/jobs/audit/bad-schema-1", headers=alice_headers
                ).status_code
                == 503
            )

        # 2) ValueError raised constructing JobAuditLedger in _resolve_audit_ledger -> 503.
        api_main.app.dependency_overrides[jobs_router.get_store] = (
            lambda: InMemoryJobStore()
        )
        monkeypatch.setenv("DUTCHBAY_JOBS_AUDIT_LOG", str(ledger_path))

        def _bad_ledger(_path: str) -> JobAuditLedger:
            raise ValueError("invalid ledger max_bytes")

        monkeypatch.setattr(jobs_router, "JobAuditLedger", _bad_ledger)
        for client, alice_headers, _bob_headers in _setup_authed_audit_client(
            monkeypatch
        ):
            assert (
                client.get("/v1/jobs/audit", headers=alice_headers).status_code == 503
            )
    finally:
        api_main.app.dependency_overrides.clear()


def test_build_default_store_and_arq_enqueue_redis_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs_router, "JOBS_BACKEND", "redis")
    monkeypatch.setenv("DUTCHBAY_JOBS_AUDIT_LOG", str(tmp_path / "redis_audit.jsonl"))
    store = jobs_router._build_default_store()
    assert isinstance(store, AuditingJobStore)
    assert isinstance(store.inner, RedisJobStore)

    enqueued: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
    should_fail = False

    class _FakePool:
        async def enqueue_job(self, task_name: str, *args: Any, **kwargs: Any) -> None:
            if should_fail:
                raise RuntimeError("redis unavailable")
            enqueued.append((task_name, args, kwargs))

        async def close(self) -> None:
            return None

    async def _fake_create_pool(_settings: Any) -> _FakePool:
        return _FakePool()

    fake_arq = ModuleType("arq")
    fake_arq.create_pool = _fake_create_pool  # type: ignore[attr-defined]
    fake_arq_conn = ModuleType("arq.connections")

    class _FakeRedisSettings:
        @classmethod
        def from_dsn(cls, dsn: str) -> str:
            return dsn

    fake_arq_conn.RedisSettings = _FakeRedisSettings  # type: ignore[attr-defined]
    monkeypatch.setitem(__import__("sys").modules, "arq", fake_arq)
    monkeypatch.setitem(__import__("sys").modules, "arq.connections", fake_arq_conn)

    class _NoUrlForRequest:
        async def is_disconnected(self) -> bool:
            return False

    wind_req = WindJobRequest(
        inputs=WindFarmInputs(
            scenario_variant="lendercase",
            site_name="Dutch Bay",
            capacity_mw=150.0,
            capacity_factor=0.339,
            project_life_years=20,
            ppa_price_lkr_per_kwh=26.0,
            ppa_term_years=20,
            capex_total_usd=195_000_000,
            opex_annual_usd=6_000_000,
            fx_start_lkr_per_usd=333.79,
        ),
        site_lat=8.33,
        site_lon=79.76,
        turbine_model="iea_reference_10mw",
        num_turbines=15,
        hub_height_m=119.0,
    )
    analysis_req = AnalysisJobRequest(
        analysis_type="mc",
        n_trials=200,
        wind=wind_req.model_copy(
            update={"resource_mode": "weibull", "weibull_a": 8.199, "weibull_k": 2.665}
        ),
    )

    mem_store = AuditingJobStore(
        InMemoryJobStore(), JobAuditLedger(tmp_path / "arq_audit.jsonl")
    )
    accepted_w = jobs_router.enqueue_job(
        wind_req,
        BackgroundTasks(),
        _NoUrlForRequest(),  # type: ignore[arg-type]
        store=mem_store,
        subject="alice",
    )
    accepted_a = jobs_router.enqueue_analysis_job(
        analysis_req,
        BackgroundTasks(),
        _NoUrlForRequest(),  # type: ignore[arg-type]
        store=mem_store,
        subject="alice",
    )
    assert [name for name, _args, _kw in enqueued] == [
        "run_wind_assessment_task",
        "run_analysis_task",
    ]
    assert accepted_w.status_url == f"/jobs/{accepted_w.job_id}"
    assert accepted_a.events_url == f"/jobs/{accepted_a.job_id}/events"

    should_fail = True
    with pytest.raises(RuntimeError, match="redis unavailable"):
        jobs_router.enqueue_job(
            wind_req,
            BackgroundTasks(),
            _NoUrlForRequest(),  # type: ignore[arg-type]
            store=mem_store,
            subject="alice",
        )
    # Failed enqueue rolled back the newest job to FAILED and recorded it in the ledger.
    failed_entries = [
        e for e in mem_store.ledger.entries(owner="alice") if e["state"] == "failed"
    ]
    assert len(failed_entries) == 1
    assert failed_entries[0]["error"] == "Job enqueue failed: RuntimeError"
