"""Tests for the shared audit evidence admission check (#2679)."""

from __future__ import annotations

import hashlib
import inspect
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from analytics import audit_evidence_admission as admission
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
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
    decision = _check(path, digest)
    assert decision.refusal is None
    assert decision.reason == ""
    assert decision.evidence is not None
    register = (repository.root / admission._REGISTER_RELATIVE_PATH).read_bytes()
    assert decision.evidence.to_dict() == {
        "gate": _GATE,
        "evidence_key": _KEY,
        "path": path,
        "sha256": digest,
        "claims": _CLAIMS,
        "register_sha256": hashlib.sha256(register).hexdigest(),
    }


def test_a_caller_must_name_the_facts_it_relies_on(
    repository: EvidenceRepository,
) -> None:
    path, digest = repository.add_record(gate=_GATE, evidence_key=_KEY, claims=_CLAIMS)
    with pytest.raises(ValueError, match="every fact"):
        _check(path, digest, claims={})


@pytest.mark.parametrize("blank", ["", " ", "\n\t"])
def test_a_blank_fact_is_refused_even_when_the_record_repeats_it(
    repository: EvidenceRepository, blank: str
) -> None:
    claims = {**_CLAIMS, "run_id": blank}
    path, digest = repository.add_record(gate=_GATE, evidence_key=_KEY, claims=claims)
    assert _check(path, digest, claims=claims).reason == (
        f"evidence_claim_is_blank:{path}:run_id"
    )
    # A result that carries such evidence cannot be relied on either.
    carried = admission.BoundEvidence(
        gate=_GATE,
        evidence_key=_KEY,
        path=path,
        sha256=digest,
        claims=tuple(sorted(claims.items())),
        register_sha256="0" * 64,
    )
    assert (
        admission.refuse_unbound(
            (carried,), gate=_GATE, evidence_keys=(_KEY,), facts={"run_id": blank}
        )
        == f"evidence_claim_is_blank:{path}:run_id"
    )


def test_zero_is_a_fact(repository: EvidenceRepository) -> None:
    claims = {**_CLAIMS, "open_items": 0}
    path, digest = repository.add_record(gate=_GATE, evidence_key=_KEY, claims=claims)
    assert _check(path, digest, claims=claims).refusal is None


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
    "path",
    ["", ".", "/etc/hostname", "../a.json", "a/../b.json", "a\\b", "a//b", "a\0b"],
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
    (repository.root / path).unlink()
    assert _check(path, digest).refusal == "evidence_record_missing"
    assert _check("bad-\ud800.json", digest).refusal == "evidence_record_missing"


def test_refuse_unbound_repeats_the_full_check(
    repository: EvidenceRepository,
) -> None:
    path, digest = repository.add_record(gate=_GATE, evidence_key=_KEY, claims=_CLAIMS)
    evidence = _check(path, digest).evidence
    assert evidence is not None

    def refusal(item: admission.BoundEvidence, **overrides: Any) -> str | None:
        kwargs: dict[str, Any] = {
            "gate": _GATE,
            "evidence_keys": (_KEY,),
            "facts": {"run_id": "run-1"},
        }
        kwargs.update(overrides)
        return admission.refuse_unbound((item,), **kwargs)

    assert refusal(evidence) is None
    assert refusal(evidence, facts={}) is None
    assert refusal(evidence, facts={"run_id": "run-2"}) == (
        "evidence_for_other_facts:run_id"
    )
    assert refusal(evidence, facts={"absent": 1}) == "evidence_for_other_facts:absent"
    assert refusal(evidence, gate="#1158") == f"evidence_for_another_gate:{_GATE}"
    assert refusal(evidence, evidence_keys=(_KEY, "other")) == (
        "evidence_keys_incomplete"
    )
    assert (
        admission.refuse_unbound(
            (evidence, evidence), gate=_GATE, evidence_keys=(_KEY,), facts={}
        )
        == "evidence_repeated"
    )
    a_copy = replace(evidence, path="evidence/copy.json")
    assert (
        admission.refuse_unbound(
            (evidence, a_copy), gate=_GATE, evidence_keys=(_KEY,), facts={}
        )
        == "evidence_repeated"
    )
    relabelled = replace(evidence, claims=(("run_id", "run-2"),))
    assert refusal(relabelled, facts={"run_id": "run-2"}) == (
        f"evidence_record_contradicts_claim:{path}:run_id"
    )
    assert (
        admission.refuse_unbound((), gate=_GATE, evidence_keys=(_KEY,), facts={})
        == "evidence_keys_incomplete"
    )
    (repository.root / path).unlink()
    assert refusal(evidence) == f"evidence_record_missing:{path}"


@pytest.mark.parametrize(
    ("override", "field"),
    [
        ({"run_id": "run-2"}, "run_id"),
        ({"declared_artifact_count": "3"}, "declared_artifact_count"),
        ({"release_status": "RELEASED"}, "release_status"),
        ({"gate": "#1158"}, "gate"),
        ({"schema_id": "other"}, "schema_id"),
        ({"outcome": "FAILED"}, "outcome"),
        ({"outcome": True}, "outcome"),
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


def test_true_is_not_accepted_for_one(repository: EvidenceRepository) -> None:
    path, digest = repository.add_record(
        gate=_GATE, evidence_key=_KEY, claims={"declared_artifact_count": True}
    )
    decision = _check(path, digest, claims={"declared_artifact_count": 1})
    assert decision.refusal == "evidence_record_contradicts_claim"


def test_record_that_reports_more_than_the_guard_reads_is_refused(
    repository: EvidenceRepository,
) -> None:
    """A right-looking record with a failure in a field of its own must not qualify."""
    for change, refusal in (
        ({"verdict": "REJECT: 12 of 52 do not match"}, "evidence_record_unknown_field"),
        ({"attestation_result": "FAILED"}, "evidence_record_unknown_field"),
        ({"limitations": " "}, "evidence_record_without_limitations"),
        ({"limitations": None}, "evidence_record_without_limitations"),
    ):
        path, digest = repository.add_record(
            gate=_GATE,
            evidence_key=_KEY,
            claims=_CLAIMS,
            path=f"evidence/{len(repository.entries)}.json",
            **change,
        )
        assert _check(path, digest).refusal == refusal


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
        {"decision_record": "https://github.com/someone/else/issues/1#issuecomment-1"},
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


def test_register_with_a_repeated_key_fails_loudly(
    repository: EvidenceRepository,
) -> None:
    repository.add_record(gate=_GATE, evidence_key=_KEY, claims=_CLAIMS)
    register = repository.root / admission._REGISTER_RELATIVE_PATH
    register.write_text(
        "admissions: []\n" + register.read_text(encoding="utf-8"), encoding="utf-8"
    )
    with pytest.raises(admission.AuditEvidenceRegisterError, match="duplicate key"):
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


@pytest.mark.parametrize(
    ("changes", "refusal"),
    [
        ({}, None),
        ({"notice": None}, None),
        ({"bankable": True}, "result_claims_bankable"),
        ({"bankable": None}, "result_claims_bankable"),
        ({"bankable": 0}, "result_claims_bankable"),
        ({"holds": ()}, "result_changes_hold_list"),
        ({"holds": HOLD_UNION[1:]}, "result_changes_hold_list"),
        ({"holds": None}, "result_changes_hold_list"),
        ({"notice": ""}, "result_notice_omits_hold"),
        ({"notice": HOLD_UNION[0]}, "result_notice_omits_hold"),
        (
            {"notice": f"{F5_NON_RELIANCE_NOTICE} HOLD lifted."},
            "result_notice_withdraws_hold",
        ),
    ],
)
def test_a_result_that_drops_a_hold_is_refused(
    changes: dict[str, Any], refusal: str | None
) -> None:
    stated: dict[str, Any] = {
        "bankable": False,
        "holds": HOLD_UNION,
        "notice": F5_NON_RELIANCE_NOTICE,
    }
    assert admission.refuse_lifted_hold(**{**stated, **changes}) == refusal


def test_evidence_that_names_another_register_is_refused(
    repository: EvidenceRepository,
) -> None:
    path, digest = repository.add_record(gate=_GATE, evidence_key=_KEY, claims=_CLAIMS)
    evidence = _check(path, digest).evidence
    assert evidence is not None

    def refusal(item: admission.BoundEvidence) -> str | None:
        return admission.refuse_unbound(
            (item,), gate=_GATE, evidence_keys=(_KEY,), facts={"run_id": "run-1"}
        )

    assert refusal(evidence) is None
    altered = replace(evidence, register_sha256=digest)
    assert refusal(altered) == f"evidence_from_another_register:{path}"
    repository.add_record(gate=_GATE, evidence_key="another_item", claims=_CLAIMS)
    assert refusal(evidence) == f"evidence_from_another_register:{path}"


@pytest.mark.parametrize(
    "name",
    ["schema_id", "gate", "evidence_key", "outcome", "release_status", "limitations"],
)
def test_a_reserved_field_cannot_be_claimed_as_a_fact(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    repository = use_evidence_repository(monkeypatch, tmp_path)
    path, digest = repository.add_record(
        gate="#1158", evidence_key="review", claims={"run_id": "R1"}
    )
    reference = {
        "gate": "#1158",
        "evidence_key": "review",
        "path": path,
        "sha256": digest,
    }
    with pytest.raises(ValueError, match=f"reserved field: {name}"):
        admission.check_evidence_record(**reference, claims={"run_id": "R1", name: "x"})
    genuine = admission.check_evidence_record(**reference, claims={"run_id": "R1"})
    assert genuine.evidence is not None
    relabelled = replace(genuine.evidence, claims=((name, "x"), ("run_id", "R1")))
    assert (
        admission.refuse_unbound(
            (relabelled,),
            gate="#1158",
            evidence_keys=("review",),
            facts={"run_id": "R1"},
        )
        == f"evidence_claims_reserved_field:{name}"
    )
