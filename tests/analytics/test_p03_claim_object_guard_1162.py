"""Tests for the P03 42-claim & 74-retained-object guard (#1162)."""

from __future__ import annotations

import pytest

from analytics.feasibility_report_contract.assessment_scope import IntendedDecision
from analytics.p03_claim_object_guard import (
    DEFAULT_NON_RELIANCE_NOTICE,
    EXPECTED_CLAIM_COUNT,
    EXPECTED_RETAINED_OBJECT_COUNT,
    PRESERVED_PSR_STATUSES,
    P03ClaimObjectGateError,
    P03ClaimReference,
    build_p03_owner_questions,
    collect_p03_claim_references,
    evaluate_p03_claim_object_gate,
    evaluate_p03_claim_object_guard,
)
from analytics.run_identity import HOLD_UNION

_SHA_A = "a" * 64


def _sample_claims(
    count: int = 2, *, authenticated: bool = True
) -> list[dict[str, object]]:
    return [
        {
            "claim_id": f"CLM-{i:03d}",
            "object_id": f"OBJ-{i:03d}",
            "path": f"private/p03/obj_{i:03d}.pdf",
            "locator": f"page:{i}",
            "sha256": _SHA_A,
            "semantic_supported": True,
            "rights_reviewed": True,
            "authenticated": authenticated,
        }
        for i in range(1, count + 1)
    ]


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
        expected_claim_count=EXPECTED_CLAIM_COUNT,
        retained_object_count=0,
        expected_retained_object_count=EXPECTED_RETAINED_OBJECT_COUNT,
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

    # Hash-only (semantic_supported=False or rights_reviewed=False) does NOT count!
    decision = evaluate_p03_claim_object_guard(
        {
            "p03_claim_object_guard": {
                "enabled": True,
                "fail_closed": False,
                "claim_references": [
                    {
                        "claim_id": "CLM-001",
                        "object_id": "OBJ-001",
                        "path": "private/p03/obj_001.pdf",
                        "locator": "page:1",
                        "sha256": _SHA_A,
                        "semantic_supported": False,
                        "rights_reviewed": False,
                        "authenticated": True,
                    }
                ],
                "retained_object_count": 10,
            }
        }
    )
    assert decision is not None
    assert decision.status == "HELD_UNAUTHENTICATED"
    assert decision.bankable is False
    assert decision.verified_claim_count == 0
    assert decision.expected_claim_count == EXPECTED_CLAIM_COUNT
    assert decision.expected_retained_object_count == EXPECTED_RETAINED_OBJECT_COUNT
    assert decision.hold_union == HOLD_UNION
    payload = decision.to_dict()
    assert payload["bankable"] is False
    assert len(payload["owner_questions"]) == 3


def test_admitted_p03_population_still_enforces_bankable_false_and_hold_union() -> None:
    decision = evaluate_p03_claim_object_guard(
        {
            "p03_claim_object_guard": {
                "enabled": True,
                "fail_closed": True,
                "expected_claim_count": 2,
                "expected_retained_object_count": 3,
                "claim_references": _sample_claims(2, authenticated=True),
                "retained_object_count": 3,
                "reviewer_id": "indep-reviewer-01",
                "sandbox_run_id": "gh-run-12345",
            }
        }
    )
    assert decision is not None
    assert decision.status == "EVIDENCE_ADMITTED_HOLD_ACTIVE"
    assert decision.bankable is False
    assert decision.verified_claim_count == 2
    assert decision.owner_questions == ()
    assert decision.non_reliance_notice == DEFAULT_NON_RELIANCE_NOTICE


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


def test_refuses_hold_withdrawal_and_invalid_counts() -> None:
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
    with pytest.raises(ValueError, match="non-negative integer"):
        evaluate_p03_claim_object_gate(retained_object_count=-1, fail_closed=False)
    with pytest.raises(ValueError, match="must be positive"):
        evaluate_p03_claim_object_gate(expected_claim_count=0, fail_closed=False)
