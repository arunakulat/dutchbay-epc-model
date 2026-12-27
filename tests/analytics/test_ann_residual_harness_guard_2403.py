"""Tests for the residual ANN evidence-harness clean-room guard (#2403)."""

from __future__ import annotations

from pathlib import Path

import pytest

from analytics.ann_residual_harness_guard import (
    DEFAULT_NON_RELIANCE_NOTICE,
    GATE_ID,
    HARNESS_LOT_IDS,
    HarnessEvidenceReference,
    ResidualHarnessGateError,
    build_owner_harness_questions,
    collect_harness_evidence_references,
    evaluate_ann_residual_harness_guard,
    evaluate_residual_harness_gate,
    lot_evidence_key,
)
from analytics.feasibility_report_contract.assessment_scope import IntendedDecision
from analytics.run_identity import HOLD_UNION
from tests._audit_evidence import EvidenceRepository, use_evidence_repository

_SHA_A = "a" * 64
_SHA_B = "b" * 64


def _all_auth_refs(
    *, execution_kind: str = "live_execution"
) -> list[dict[str, object]]:
    return [
        {
            "lot_id": lot_id,
            "harness_name": f"harness_{lot_id.lower()}",
            "path": f"scripts/cleanroom/{lot_id.lower()}.py",
            "locator": "manifest:entry-1",
            "sha256": _SHA_A,
            "execution_kind": execution_kind,
            "authenticated": True,
        }
        for lot_id in HARNESS_LOT_IDS
    ]


def test_default_off_returns_none() -> None:
    assert evaluate_ann_residual_harness_guard(None) is None
    assert evaluate_ann_residual_harness_guard({}) is None
    assert (
        evaluate_ann_residual_harness_guard(
            {"ann_residual_harness_guard": {"enabled": False}}
        )
        is None
    )


@pytest.mark.parametrize(
    ("config", "match"),
    [
        ("bad", "mapping or None"),
        ({"ann_residual_harness_guard": "bad"}, "must be a mapping"),
        (
            {"ann_residual_harness_guard": {"enabled": True, "extra": 1}},
            "unsupported keys",
        ),
        ({"ann_residual_harness_guard": {"enabled": "yes"}}, "enabled must be a bool"),
        (
            {"ann_residual_harness_guard": {"enabled": True, "fail_closed": "no"}},
            "fail_closed must be a bool",
        ),
        (
            {
                "ann_residual_harness_guard": {
                    "enabled": True,
                    "non_reliance_notice": 123,
                }
            },
            "non_reliance_notice must be a string",
        ),
        (
            {"ann_residual_harness_guard": {"enabled": True, "owner_role": 123}},
            "owner_role must be a string",
        ),
    ],
)
def test_config_entry_point_refuses_malformed_blocks(
    config: object, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        evaluate_ann_residual_harness_guard(config)  # type: ignore[arg-type]


def test_collect_harness_evidence_references_valid_and_deduplicates() -> None:
    ref = HarnessEvidenceReference(
        lot_id="LOT-01",
        harness_name="ann_b_native_ledger",
        path="scripts/ann_b_native_ledger.py",
        locator="manifest:1",
        sha256=_SHA_A,
        execution_kind="retrospective_receipt",
    )
    refs = collect_harness_evidence_references(
        [
            ref,
            {
                "lot_id": "LOT-01",
                "harness_name": " ann_b_native_ledger ",
                "path": " scripts/ann_b_native_ledger.py ",
                "locator": " manifest:1 ",
                "sha256": _SHA_A,
                "execution_kind": "retrospective_receipt",
            },
        ]
    )
    assert refs == (ref,)


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ("bad", "not a string"),
        (["bad"], "must be a mapping or HarnessEvidenceReference"),
        (
            [
                {
                    "lot_id": "LOT-01",
                    "harness_name": "h",
                    "path": "a.py",
                    "locator": "l",
                    "sha256": _SHA_A,
                    "extra": 1,
                }
            ],
            "unsupported keys",
        ),
        (
            [
                {
                    "lot_id": 1,
                    "harness_name": "h",
                    "path": "a.py",
                    "locator": "l",
                    "sha256": _SHA_A,
                }
            ],
            "lot_id must be a string",
        ),
        (
            [
                {
                    "lot_id": "LOT-99",
                    "harness_name": "h",
                    "path": "a.py",
                    "locator": "l",
                    "sha256": _SHA_A,
                }
            ],
            "unknown lot_id",
        ),
        (
            [
                {
                    "lot_id": "LOT-01",
                    "harness_name": "  ",
                    "path": "a.py",
                    "locator": "l",
                    "sha256": _SHA_A,
                }
            ],
            "harness_name must be a non-empty string",
        ),
        (
            [
                {
                    "lot_id": "LOT-01",
                    "harness_name": "h",
                    "path": "a.py",
                    "locator": "l",
                    "sha256": "deadbeef",
                }
            ],
            "64-character lowercase hex",
        ),
        (
            [
                {
                    "lot_id": "LOT-01",
                    "harness_name": "h",
                    "path": "a.py",
                    "locator": "l",
                    "sha256": _SHA_A,
                    "execution_kind": "inferred",
                }
            ],
            "execution_kind must be one of",
        ),
        (
            [
                {
                    "lot_id": "LOT-01",
                    "harness_name": "h",
                    "path": "a.py",
                    "locator": "l",
                    "sha256": _SHA_A,
                    "authenticated": "yes",
                }
            ],
            "authenticated must be a bool",
        ),
    ],
)
def test_collect_harness_evidence_references_refuses_bad_inputs(
    raw: object, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        collect_harness_evidence_references(raw)  # type: ignore[arg-type]


def test_collect_harness_evidence_references_refuses_conflicting_sha256() -> None:
    with pytest.raises(ValueError, match="conflicting sha256"):
        collect_harness_evidence_references(
            [
                {
                    "lot_id": "LOT-01",
                    "harness_name": "h",
                    "path": "a.py",
                    "locator": "l",
                    "sha256": _SHA_A,
                },
                {
                    "lot_id": "LOT-01",
                    "harness_name": "h",
                    "path": "a.py",
                    "locator": "l",
                    "sha256": _SHA_B,
                },
            ]
        )


def test_dataclass_refuses_non_bool_authenticated() -> None:
    with pytest.raises(ValueError, match="authenticated must be a bool"):
        HarnessEvidenceReference(
            lot_id="LOT-01",
            harness_name="h",
            path="a.py",
            locator="l",
            sha256=_SHA_A,
            authenticated=1,  # type: ignore[arg-type]
        )


def test_owner_questions_match_intended_decision_contract() -> None:
    ref = HarnessEvidenceReference(
        lot_id="LOT-01",
        harness_name="ann_b_native_ledger",
        path="scripts/ann_b_native_ledger.py",
        locator="manifest:1",
        sha256=_SHA_A,
        execution_kind="retrospective_receipt",
    )
    questions = build_owner_harness_questions(
        missing_lots=("LOT-01", "LOT-02"),
        candidate_references=(ref,),
    )
    assert len(questions) == 2
    assert "retrospective_receipt" in questions[0].decision_question
    assert "no candidate reference submitted" in questions[1].decision_question
    for q in questions:
        model = IntendedDecision.model_validate(q.to_intended_decision_dict())
        assert model.decision_id == q.decision_id


def test_owner_questions_refuses_bad_role_or_lot() -> None:
    with pytest.raises(ValueError, match="owner_role"):
        build_owner_harness_questions(
            missing_lots=("LOT-01",),
            candidate_references=(),
            owner_role="  ",
        )
    with pytest.raises(ValueError, match="unknown lot_id"):
        build_owner_harness_questions(
            missing_lots=("LOT-99",),
            candidate_references=(),
        )


def _registered_auth_refs(
    repo: EvidenceRepository,
    *,
    lots: tuple[str, ...] = HARNESS_LOT_IDS,
    execution_kind: str = "live_execution",
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for lot_id in lots:
        h_name = f"harness_{lot_id.lower()}"
        locator = "manifest:entry-1"
        path, digest = repo.add_record(
            gate=GATE_ID,
            evidence_key=lot_evidence_key(lot_id),
            claims={
                "lot_id": lot_id,
                "harness_name": h_name,
                "locator": locator,
                "execution_kind": execution_kind,
            },
        )
        out.append(
            {
                "lot_id": lot_id,
                "harness_name": h_name,
                "path": path,
                "locator": locator,
                "sha256": digest,
                "execution_kind": execution_kind,
                "authenticated": True,
            }
        )
    return out


def test_fail_closed_blocks_and_advisory_mode_emits_qa(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(ResidualHarnessGateError, match="bankable=False"):
        evaluate_residual_harness_gate(fail_closed=True)

    repo = use_evidence_repository(monkeypatch, tmp_path)
    lot01_refs = _registered_auth_refs(
        repo, lots=("LOT-01",), execution_kind="retrospective_receipt"
    )
    decision = evaluate_ann_residual_harness_guard(
        {
            "ann_residual_harness_guard": {
                "enabled": True,
                "fail_closed": False,
                "required_lots": ["LOT-01", "LOT-02"],
                "candidate_references": lot01_refs,
                "authenticated_lots": ["LOT-01"],
            }
        }
    )
    assert decision is not None
    assert decision.status == "HELD_UNAUTHENTICATED"
    assert decision.bankable is False
    assert decision.execution_credit_granted is False
    assert decision.custody_deletion_authorized is False
    assert decision.authenticated_lots == ("LOT-01",)
    assert decision.missing_lots == ("LOT-02",)
    assert decision.hold_union == HOLD_UNION
    payload = decision.to_dict()
    assert payload["bankable"] is False
    assert payload["owner_questions"][0]["lot_id"] == "LOT-02"


def test_retrospective_receipt_grants_no_execution_credit_and_hold_stays_active(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Unregistered caller-asserted DTOs fail closed (#2679).
    with pytest.raises(ResidualHarnessGateError, match="bankable=False"):
        evaluate_ann_residual_harness_guard(
            {
                "ann_residual_harness_guard": {
                    "enabled": True,
                    "fail_closed": True,
                    "candidate_references": _all_auth_refs(
                        execution_kind="live_execution"
                    ),
                    "authenticated_lots": list(HARNESS_LOT_IDS),
                }
            }
        )

    repo_retro = use_evidence_repository(monkeypatch, tmp_path / "retro")
    retro = evaluate_ann_residual_harness_guard(
        {
            "ann_residual_harness_guard": {
                "enabled": True,
                "fail_closed": True,
                "candidate_references": _registered_auth_refs(
                    repo_retro, execution_kind="retrospective_receipt"
                ),
                "authenticated_lots": list(HARNESS_LOT_IDS),
            }
        }
    )
    assert retro is not None
    assert retro.status == "EVIDENCE_ADMITTED_HOLD_ACTIVE"
    assert retro.bankable is False
    assert retro.execution_credit_granted is False
    assert retro.custody_deletion_authorized is False
    assert retro.non_reliance_notice == DEFAULT_NON_RELIANCE_NOTICE

    repo_live = use_evidence_repository(monkeypatch, tmp_path / "live")
    live = evaluate_ann_residual_harness_guard(
        {
            "ann_residual_harness_guard": {
                "enabled": True,
                "fail_closed": True,
                "candidate_references": _registered_auth_refs(
                    repo_live, execution_kind="live_execution"
                ),
                "authenticated_lots": list(HARNESS_LOT_IDS),
            }
        }
    )
    assert live is not None
    assert live.bankable is False
    assert live.execution_credit_granted is True
    assert live.custody_deletion_authorized is False


@pytest.mark.parametrize(
    ("flag", "match"),
    [
        ("allow_retrospective_execution_credit", "retrospective execution credit"),
        ("allow_custody_deletion_authority", "custody deletion authority"),
    ],
)
def test_refuses_forbidden_execution_credit_or_deletion_authority(
    flag: str, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        evaluate_ann_residual_harness_guard(
            {
                "ann_residual_harness_guard": {
                    "enabled": True,
                    "fail_closed": False,
                    flag: True,
                }
            }
        )


def test_refuses_hold_withdrawal_and_invalid_gate_args() -> None:
    with pytest.raises(ValueError, match="contradicting the active HOLD union"):
        evaluate_residual_harness_gate(
            non_reliance_notice="F-5 #1110 v15.6.1 bankable=True lender-ready",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="lacks HOLD_UNION token"):
        evaluate_residual_harness_gate(
            non_reliance_notice="Non-reliance notice without hold tokens.",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="non-empty string"):
        evaluate_residual_harness_gate(
            non_reliance_notice="  ",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="not a string"):
        evaluate_residual_harness_gate(
            required_lots="LOT-01",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="must not be empty"):
        evaluate_residual_harness_gate(
            required_lots=[],
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="unknown lot_id"):
        evaluate_residual_harness_gate(
            required_lots=["LOT-99"],
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="not a string"):
        evaluate_residual_harness_gate(
            authenticated_lots="LOT-01",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="unknown authenticated lot"):
        evaluate_residual_harness_gate(
            authenticated_lots=["LOT-99"],
            fail_closed=False,
        )
