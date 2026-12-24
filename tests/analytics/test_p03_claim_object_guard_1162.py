"""Tests for the P03 42-claim & 74-retained-object guard (#1162)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from analytics import p03_claim_object_guard as guard
from analytics.feasibility_report_contract.assessment_scope import IntendedDecision
from analytics.p03_claim_object_guard import (
    DEFAULT_NON_RELIANCE_NOTICE,
    EVIDENCE_KEY,
    GATE_ID,
    PRESERVED_PSR_STATUSES,
    P03ClaimObjectGateError,
    P03ClaimReference,
    build_p03_owner_questions,
    collect_p03_claim_references,
    evaluate_p03_claim_object_gate,
    evaluate_p03_claim_object_guard,
    load_p03_population,
    p03_result_claims,
)
from analytics.run_identity import HOLD_UNION
from tests._audit_evidence import EvidenceRepository, use_evidence_repository

_SHA_A = "a" * 64


def _plan() -> dict[str, Any]:
    """Read the review plan directly, not through the guard."""
    plan: dict[str, Any] = json.loads(guard.REVIEW_PLAN_PATH.read_text("utf-8"))
    return plan


def _plan_objects() -> dict[str, str]:
    return {o["relative_path"]: o["sha256"] for o in _plan()["manifest_objects"]}


def _plan_claims() -> list[dict[str, object]]:
    """Declare every claim in the plan fully reviewed, each against one linked object."""
    plan = _plan()
    linked: dict[str, tuple[str, str]] = {}
    for obj in plan["manifest_objects"]:
        for claim in obj["referenced_by_record_ids"]:
            linked[claim] = (obj["relative_path"], obj["sha256"])
    claims: list[dict[str, object]] = []
    for row in plan["review_rows"]:
        claim = row["record_id"]
        object_id, digest = linked.get(
            claim, (claim, row["source_register_record_sha256"])
        )
        claims.append(
            {
                "claim_id": claim,
                "object_id": object_id,
                "path": object_id,
                "locator": "reviewed section",
                "sha256": digest,
                "psr_status": PRESERVED_PSR_STATUSES.get(claim, "ordinary"),
                "semantic_supported": True,
                "rights_reviewed": True,
                "authenticated": True,
            }
        )
    return claims


def _block(**overrides: object) -> dict[str, dict[str, object]]:
    block: dict[str, object] = {
        "enabled": True,
        "fail_closed": False,
        "claim_references": _plan_claims(),
        "retained_objects": _plan_objects(),
        "reviewer_id": "indep-reviewer-01",
        "sandbox_run_id": "gh-run-12345",
    }
    block.update(overrides)
    return {"p03_claim_object_guard": block}


def _register_result(
    repository: EvidenceRepository, claims: list[dict[str, object]]
) -> dict[str, object]:
    path, digest = repository.add_record(
        gate=GATE_ID,
        evidence_key=EVIDENCE_KEY,
        claims=p03_result_claims(
            claim_references=collect_p03_claim_references(claims),
            retained_objects=_plan_objects(),
            reviewer_id="indep-reviewer-01",
            sandbox_run_id="gh-run-12345",
            result_locator="result",
            plan_sha256=hashlib.sha256(guard.REVIEW_PLAN_PATH.read_bytes()).hexdigest(),
        ),
    )
    return {"result_path": path, "result_locator": "result", "result_sha256": digest}


def test_default_off_returns_none() -> None:
    assert evaluate_p03_claim_object_guard(None) is None
    assert evaluate_p03_claim_object_guard({}) is None
    assert (
        evaluate_p03_claim_object_guard({"p03_claim_object_guard": {"enabled": False}})
        is None
    )


@pytest.mark.parametrize(
    ("config", "match"),
    [
        ("bad", "mapping or None"),
        ({"p03_claim_object_guard": "bad"}, "must be a mapping"),
        ({"p03_claim_object_guard": {"enabled": True, "extra": 1}}, "unsupported keys"),
        ({"p03_claim_object_guard": {"enabled": "yes"}}, "enabled must be a bool"),
        (
            {"p03_claim_object_guard": {"enabled": True, "fail_closed": "no"}},
            "fail_closed must be a bool",
        ),
        (
            {"p03_claim_object_guard": {"enabled": True, "non_reliance_notice": 123}},
            "non_reliance_notice must be a string",
        ),
        (
            {"p03_claim_object_guard": {"enabled": True, "owner_role": 123}},
            "owner_role must be a string",
        ),
    ],
)
def test_config_entry_point_refuses_malformed_blocks(
    config: object, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        evaluate_p03_claim_object_guard(config)  # type: ignore[arg-type]


def test_collect_p03_claim_references_and_preserved_psr_statuses() -> None:
    ref = P03ClaimReference(
        claim_id="PSR-0009",
        object_id="OBJ-009",
        path="private/p03/psr_0009.pdf",
        locator="sec:2",
        sha256=_SHA_A,
        psr_status=PRESERVED_PSR_STATUSES["PSR-0009"],
    )
    assert collect_p03_claim_references([ref]) == (ref,)

    for psr_id, expected in PRESERVED_PSR_STATUSES.items():
        with pytest.raises(ValueError, match="psr_status must remain"):
            P03ClaimReference(
                claim_id=psr_id,
                object_id="OBJ-X",
                path="private/p03/x.pdf",
                locator="sec:1",
                sha256=_SHA_A,
                psr_status="transaction_evidence_admitted",
            )
        ok = P03ClaimReference(
            claim_id=psr_id,
            object_id="OBJ-X",
            path="private/p03/x.pdf",
            locator="sec:1",
            sha256=_SHA_A,
            psr_status=expected,
        )
        assert ok.psr_status == expected


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ("bad", "not a string"),
        (["bad"], "must be a mapping or P03ClaimReference"),
        (
            [
                {
                    "claim_id": "CLM-001",
                    "object_id": "OBJ-001",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                    "extra": 1,
                }
            ],
            "unsupported keys",
        ),
        (
            [
                {
                    "claim_id": 1,
                    "object_id": "OBJ-001",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                }
            ],
            "claim_id must be a string",
        ),
        (
            [
                {
                    "claim_id": "  ",
                    "object_id": "OBJ-001",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                }
            ],
            "claim_id must be a non-empty string",
        ),
        (
            [
                {
                    "claim_id": "CLM-001",
                    "object_id": "OBJ-001",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": "deadbeef",
                }
            ],
            "64-character lowercase hex",
        ),
        (
            [
                {
                    "claim_id": "CLM-001",
                    "object_id": "OBJ-001",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                    "semantic_supported": "yes",
                }
            ],
            "semantic_supported must be a bool",
        ),
    ],
)
def test_collect_p03_claim_references_refuses_bad_inputs(
    raw: object, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        collect_p03_claim_references(raw)  # type: ignore[arg-type]


def test_collect_p03_claim_references_refuses_duplicate_claim_id() -> None:
    with pytest.raises(ValueError, match="duplicate claim_id"):
        collect_p03_claim_references(
            [
                {
                    "claim_id": "CLM-001",
                    "object_id": "OBJ-001",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                },
                {
                    "claim_id": "CLM-001",
                    "object_id": "OBJ-002",
                    "path": "b.pdf",
                    "locator": "p2",
                    "sha256": _SHA_A,
                },
            ]
        )


def test_dataclass_refuses_non_bool_flag() -> None:
    with pytest.raises(ValueError, match="rights_reviewed must be a bool"):
        P03ClaimReference(
            claim_id="CLM-001",
            object_id="OBJ-001",
            path="a.pdf",
            locator="p1",
            sha256=_SHA_A,
            rights_reviewed=1,  # type: ignore[arg-type]
        )


def test_owner_questions_match_intended_decision_contract() -> None:
    questions = build_p03_owner_questions(
        verified_claim_count=0,
        expected_claim_count=42,
        retained_object_count=0,
        expected_retained_object_count=74,
        reviewer_id=None,
        sandbox_run_id=None,
    )
    assert len(questions) == 3
    for q in questions:
        model = IntendedDecision.model_validate(q.to_intended_decision_dict())
        assert model.decision_id == q.decision_id

    with pytest.raises(ValueError, match="owner_role"):
        build_p03_owner_questions(
            verified_claim_count=0,
            expected_claim_count=42,
            retained_object_count=0,
            expected_retained_object_count=74,
            reviewer_id=None,
            sandbox_run_id=None,
            owner_role="  ",
        )


def test_fail_closed_blocks_and_advisory_mode_emits_qa() -> None:
    with pytest.raises(P03ClaimObjectGateError, match="bankable=False"):
        evaluate_p03_claim_object_gate(fail_closed=True)

    decision = evaluate_p03_claim_object_guard(_block())
    assert decision is not None
    assert decision.status == "HELD_UNAUTHENTICATED"
    assert decision.bankable is False
    assert decision.verified_claim_count == 0
    assert decision.retained_object_count == 0
    assert decision.expected_claim_count == 42
    assert decision.expected_retained_object_count == 74
    assert decision.hold_union == HOLD_UNION
    payload = decision.to_dict()
    assert payload["bankable"] is False
    assert len(payload["owner_questions"]) == 3
    assert payload["receipt_sha256"] == decision.receipt_sha256


def test_registered_result_admits_the_population_and_keeps_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _register_result(
        use_evidence_repository(monkeypatch, tmp_path), _plan_claims()
    )
    decision = evaluate_p03_claim_object_guard(_block(fail_closed=True, **result))
    assert decision is not None
    assert decision.status == "EVIDENCE_ADMITTED_HOLD_ACTIVE"
    assert decision.bankable is False
    assert decision.verified_claim_count == 42
    assert decision.retained_object_count == 74
    assert decision.owner_questions == ()
    assert decision.result_refusal is None
    assert decision.non_reliance_notice == DEFAULT_NON_RELIANCE_NOTICE

    # The result covers the exact submission it was written for, and no other.
    hash_only = _plan_claims()
    hash_only[0]["semantic_supported"] = False
    for change in (
        {"claim_references": hash_only},
        {"claim_references": _plan_claims()[1:]},
        {"retained_objects": dict(list(_plan_objects().items())[1:])},
        {"reviewer_id": "someone-else"},
        {"sandbox_run_id": "another-run"},
        {"result_locator": "elsewhere"},
    ):
        held = evaluate_p03_claim_object_guard(_block(**{**result, **change}))
        assert held is not None
        assert held.status == "HELD_UNAUTHENTICATED"
        assert held.verified_claim_count == 0
        assert held.receipt_sha256 != decision.receipt_sha256
        assert str(held.result_refusal).startswith("evidence_record_contradicts_claim")


def test_relabelled_or_hand_built_decisions_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Each case is tried beside one genuine registered result."""
    repository = use_evidence_repository(monkeypatch, tmp_path)
    claims = _plan_claims()
    result = _register_result(repository, claims)
    genuine = evaluate_p03_claim_object_guard(_block(**result))
    held = evaluate_p03_claim_object_guard(_block())
    assert genuine is not None and held is not None
    evidence = genuine.bound_evidence
    counted: dict[str, Any] = {"verified_claim_count": 42, "retained_object_count": 74}
    admitted = {**counted, "status": genuine.status, "owner_questions": ()}
    for base, change in (
        (held, {"status": genuine.status}),
        (held, counted),
        (held, admitted),
        (genuine, {"reviewer_id": "someone-else"}),
        (genuine, {"sandbox_run_id": "another-run"}),
        (genuine, {"claim_references": genuine.claim_references[1:]}),
        (genuine, {"retained_object_count": 73, "status": held.status}),
        (genuine, {"verified_claim_count": 41, "status": held.status}),
        (genuine, {"owner_questions": held.owner_questions}),
        (genuine, {"bound_evidence": evidence * 2}),
        (genuine, {"bankable": True}),
        (genuine, {"hold_union": ()}),
        (genuine, {"non_reliance_notice": "No reliance."}),
        (genuine, {"enabled": False}),
        (genuine, {"expected_claim_count": 1, "verified_claim_count": 1}),
        (genuine, {"result_refusal": "refused"}),
        (held, {"bankable": True}),
        (held, {"hold_union": ()}),
        (held, {"owner_questions": ()}),
        (held, {"owner_questions": held.owner_questions[1:]}),
        (held, {"expected_claim_count": 0, "expected_retained_object_count": 0}),
        (held, {"result_refusal": None}),
    ):
        with pytest.raises(P03ClaimObjectGateError, match="decision"):
            replace(base, **change)

    (repository.root / evidence[0].path).unlink()
    with pytest.raises(P03ClaimObjectGateError, match="evidence_record_missing"):
        replace(genuine)


def test_hash_only_review_does_not_verify_a_claim(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repository = use_evidence_repository(monkeypatch, tmp_path)
    claims = _plan_claims()
    claims[0]["semantic_supported"] = False
    claims[1]["rights_reviewed"] = False
    result = _register_result(repository, claims)
    decision = evaluate_p03_claim_object_guard(
        _block(claim_references=claims, **result)
    )
    assert decision is not None
    assert decision.result_refusal is None
    assert decision.verified_claim_count == 40
    assert decision.status == "HELD_UNAUTHENTICATED"


def test_declared_population_without_a_result_is_held() -> None:
    """The #2679 reproduction with real IDs, against the real repository and register."""
    root = Path(__file__).resolve().parents[2]
    for change, reason in (
        ({}, "evidence_digest_is_placeholder"),
        (
            {
                "result_path": "evidence/none.json",
                "result_sha256": hashlib.sha256(b"not the result").hexdigest(),
            },
            "evidence_record_missing",
        ),
        (
            {
                "result_path": "AGENTS.md",
                "result_sha256": hashlib.sha256(
                    (root / "AGENTS.md").read_bytes()
                ).hexdigest(),
            },
            "evidence_record_not_registered",
        ),
    ):
        with pytest.raises(P03ClaimObjectGateError, match="claims=0/42, objects=0/74"):
            evaluate_p03_claim_object_guard(_block(fail_closed=True, **change))
        decision = evaluate_p03_claim_object_guard(_block(**change))
        assert decision is not None
        assert decision.status == "HELD_UNAUTHENTICATED"
        assert str(decision.result_refusal).startswith(reason)


def test_caller_cannot_invent_claims_objects_or_totals() -> None:
    """The #2679 reproduction: invented IDs, a typed object count and lower totals."""
    invented = _plan_claims()
    for idx, claim in enumerate(invented):
        claim["claim_id"] = f"CLM-{idx:03d}"
    with pytest.raises(ValueError, match="not in the committed P03 review plan"):
        evaluate_p03_claim_object_guard(_block(claim_references=invented))

    swapped = _plan_claims()
    swapped[0]["object_id"] = "converted/invented.md"
    with pytest.raises(ValueError, match="are not"):
        evaluate_p03_claim_object_guard(_block(claim_references=swapped))
    wrong_bytes = _plan_claims()
    wrong_bytes[0]["sha256"] = _SHA_A
    with pytest.raises(ValueError, match="are not"):
        evaluate_p03_claim_object_guard(_block(claim_references=wrong_bytes))

    name = next(iter(_plan_objects()))
    for objects in ({"converted/invented.md": _SHA_A}, {name: _SHA_A}):
        with pytest.raises(ValueError, match="is not an object and digest"):
            evaluate_p03_claim_object_guard(_block(retained_objects=objects))
    with pytest.raises(ValueError, match="must be a mapping"):
        evaluate_p03_claim_object_guard(_block(retained_objects=74))

    for key in (
        "expected_claim_count",
        "expected_retained_object_count",
        "retained_object_count",
    ):
        with pytest.raises(ValueError, match="unsupported keys"):
            evaluate_p03_claim_object_guard(_block(**{key: 1}))


def test_population_is_the_committed_plan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    population = load_p03_population()
    plan = _plan()
    assert set(population.claim_objects) == {
        row["record_id"] for row in plan["review_rows"]
    }
    assert population.retained_objects == _plan_objects()
    assert len(population.claim_objects) == plan["coverage"]["claim_records"] == 42
    assert (
        len(population.retained_objects) == plan["coverage"]["manifest_objects"] == 74
    )
    assert set(PRESERVED_PSR_STATUSES) <= set(population.claim_objects)
    assert population.plan_sha256 in (
        guard.REVIEW_PLAN_PATH.parents[1] / "PUBLICATION_MANIFEST.sha256"
    ).read_text(encoding="utf-8")

    copy = tmp_path / "plan.json"
    monkeypatch.setattr(guard, "REVIEW_PLAN_PATH", copy)
    for rows, objects in (
        (None, None),
        ([], plan["manifest_objects"]),
        (plan["review_rows"], []),
        (plan["review_rows"] + plan["review_rows"][:1], plan["manifest_objects"]),
        (plan["review_rows"][1:], plan["manifest_objects"]),
    ):
        if rows is not None:
            copy.write_text(
                json.dumps({"review_rows": rows, "manifest_objects": objects}),
                encoding="utf-8",
            )
        with pytest.raises(P03ClaimObjectGateError, match="review plan"):
            evaluate_p03_claim_object_gate(fail_closed=False)


@pytest.mark.parametrize(
    ("flag", "match"),
    [
        ("allow_supplier_escalation", "supplier-assertion"),
        ("allow_public_confidential_disclosure", "public disclosure"),
    ],
)
def test_refuses_supplier_escalation_or_confidential_disclosure(
    flag: str, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        evaluate_p03_claim_object_guard(
            {
                "p03_claim_object_guard": {
                    "enabled": True,
                    "fail_closed": False,
                    flag: True,
                }
            }
        )


def test_refuses_hold_withdrawal_and_invalid_result_fields() -> None:
    with pytest.raises(ValueError, match="contradicting the active HOLD union"):
        evaluate_p03_claim_object_gate(
            non_reliance_notice="F-5 #1110 v15.6.1 bankable=True lender-ready",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="lacks HOLD_UNION token"):
        evaluate_p03_claim_object_gate(
            non_reliance_notice="Non-reliance notice without hold tokens.",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="non-empty string"):
        evaluate_p03_claim_object_gate(
            non_reliance_notice="  ",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="result_path must be a string"):
        evaluate_p03_claim_object_guard(_block(result_path=1))
