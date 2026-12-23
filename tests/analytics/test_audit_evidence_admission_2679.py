"""Tests for the shared audit evidence admission check (#2679)."""

from __future__ import annotations

import hashlib
import inspect
from pathlib import Path
from typing import Any

import pytest

from analytics import audit_evidence_admission as admission
from tests._audit_evidence import EvidenceRepository, use_evidence_repository

_GATE = "#1159"
_KEY = "independent_manifest_attestation"
_CLAIMS: dict[str, str | int] = {"run_id": "run-1", "declared_artifact_count": 3}


@pytest.fixture
def repository(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> EvidenceRepository:
    return use_evidence_repository(monkeypatch, tmp_path)


def _check(path: str, sha256: str, **overrides: Any) -> admission.EvidenceDecision:
    kwargs: dict[str, Any] = {
        "gate": _GATE,
        "evidence_key": _KEY,
        "path": path,
        "sha256": sha256,
        "claims": _CLAIMS,
    }
    kwargs.update(overrides)
    return admission.check_evidence_record(**kwargs)


def test_registered_record_with_matching_bytes_and_claims_is_admitted(
    repository: EvidenceRepository,
) -> None:
    path, digest = repository.add_record(gate=_GATE, evidence_key=_KEY, claims=_CLAIMS)
    assert _check(path, digest).admitted
    assert admission.is_admitted_digest(gate=_GATE, sha256=digest)
    assert not admission.is_admitted_digest(gate="#1158", sha256=digest)


def test_committed_register_is_empty_and_no_caller_can_supply_another() -> None:
    assert admission.load_admissions() == ()
    parameters = set(inspect.signature(admission.check_evidence_record).parameters)
    assert parameters == {"gate", "evidence_key", "path", "sha256", "claims"}


@pytest.mark.parametrize(
    "digest", ["0" * 64, "1" * 64, "f" * 64, hashlib.sha256(b"").hexdigest(), "bad"]
)
def test_placeholder_digest_is_refused(
    repository: EvidenceRepository, digest: str
) -> None:
    assert _check("a.json", digest).refusal == "evidence_digest_is_placeholder"


@pytest.mark.parametrize(
    "path", ["", ".", "/etc/hostname", "../a.json", "a/../b.json", "a\\b", "a//b"]
)
def test_path_outside_the_repository_is_refused(
    repository: EvidenceRepository, path: str
) -> None:
    digest = hashlib.sha256(b"x").hexdigest()
    assert _check(path, digest).refusal == "evidence_path_not_in_repository"


def test_missing_altered_unregistered_and_linked_records_are_refused(
    repository: EvidenceRepository,
) -> None:
    path, digest = repository.add_record(
        gate=_GATE, evidence_key=_KEY, claims=_CLAIMS, register=False
    )
    assert _check(path, digest).refusal == "evidence_record_not_registered"

    path, digest = repository.add_record(gate=_GATE, evidence_key=_KEY, claims=_CLAIMS)
    (repository.root / "link.json").symlink_to(repository.root / path)
    assert _check("link.json", digest).refusal == "evidence_record_missing"
    assert _check(path, digest, gate="#1158").refusal == (
        "evidence_record_not_registered"
    )
    assert _check(path, digest, evidence_key="other").refusal == (
        "evidence_record_not_registered"
    )

    (repository.root / path).write_bytes(b"{}")
    assert _check(path, digest).refusal == "evidence_digest_mismatch"
    assert not admission.is_admitted_digest(gate=_GATE, sha256=digest)
    (repository.root / path).unlink()
    assert _check(path, digest).refusal == "evidence_record_missing"
    assert not admission.is_admitted_digest(gate=_GATE, sha256=digest)


@pytest.mark.parametrize(
    ("override", "field"),
    [
        ({"run_id": "run-2"}, "run_id"),
        ({"declared_artifact_count": "3"}, "declared_artifact_count"),
        ({"release_status": "RELEASED"}, "release_status"),
        ({"gate": "#1158"}, "gate"),
        ({"schema_id": "other"}, "schema_id"),
    ],
)
def test_record_that_contradicts_the_claim_is_refused(
    repository: EvidenceRepository, override: dict[str, Any], field: str
) -> None:
    claims = {**_CLAIMS, **override}
    record_gate = claims.pop("gate", _GATE)
    path, digest = repository.add_record(
        gate=str(record_gate), evidence_key=_KEY, claims=claims
    )
    repository.entries[-1]["gate"] = _GATE
    repository.write_register()
    decision = _check(path, digest)
    assert decision.refusal == "evidence_record_contradicts_claim"
    assert decision.detail == f"{path}:{field}"


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"a":1,"a":2}', b"\xff\xfe"])
def test_registered_but_malformed_record_is_refused(
    repository: EvidenceRepository, body: bytes
) -> None:
    path, _ = repository.add_record(gate=_GATE, evidence_key=_KEY, claims=_CLAIMS)
    (repository.root / path).write_bytes(body)
    digest = hashlib.sha256(body).hexdigest()
    repository.entries[-1]["sha256"] = digest
    repository.write_register()
    assert _check(path, digest).refusal == "evidence_record_malformed"


@pytest.mark.parametrize(
    "change",
    [
        {"sha256": "0" * 64},
        {"path": "../outside.json"},
        {"gate": "1159"},
        {"decision_record": "approved by email"},
        {"note": "unknown field"},
    ],
)
def test_malformed_register_fails_loudly(
    repository: EvidenceRepository, change: dict[str, str]
) -> None:
    repository.add_record(gate=_GATE, evidence_key=_KEY, claims=_CLAIMS)
    repository.entries[-1].update(change)
    repository.write_register()
    with pytest.raises(admission.AuditEvidenceRegisterError, match="malformed"):
        admission.load_admissions()


def test_missing_or_duplicated_register_fails_loudly(
    repository: EvidenceRepository,
) -> None:
    repository.add_record(gate=_GATE, evidence_key=_KEY, claims=_CLAIMS)
    repository.entries.append(dict(repository.entries[0]))
    repository.write_register()
    with pytest.raises(admission.AuditEvidenceRegisterError, match="twice"):
        admission.load_admissions()
    (repository.root / admission._REGISTER_RELATIVE_PATH).unlink()
    with pytest.raises(admission.AuditEvidenceRegisterError, match="missing"):
        admission.load_admissions()
