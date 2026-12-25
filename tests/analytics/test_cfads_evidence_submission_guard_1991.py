"""Unit tests for runtime CFADS & feasibility evidence-submission guard (#1991)."""

from __future__ import annotations

import pytest

from analytics.cfads_evidence_submission_guard import (
    CfadsEvidenceGuardError,
    CfadsEvidenceRecord,
    CfadsQualificationRequest,
    evaluate_cfads_evidence_guard,
)
from analytics.run_identity import HOLD_UNION

_SHA_A = "a" * 64
_SHA_B = "b" * 64
_SHA_C = "c" * 64
_SHA_D = "d" * 64


def _all_four_records() -> tuple[CfadsEvidenceRecord, ...]:
    return (
        CfadsEvidenceRecord(
            category="covenant_row_completeness",
            source_locator="analytics/cfads_qualification_verify.py",
            evidence_sha256=_SHA_A,
            verified=True,
            owner_approved=True,
        ),
        CfadsEvidenceRecord(
            category="effective_resource_source",
            source_locator="docs/source/mast.pdf",
            evidence_sha256=_SHA_B,
            verified=True,
            owner_approved=True,
        ),
        CfadsEvidenceRecord(
            category="grid_feeder_evidence",
            source_locator="docs/source/feeder.pdf",
            evidence_sha256=_SHA_C,
            verified=True,
            owner_approved=True,
        ),
        CfadsEvidenceRecord(
            category="financial_reliance_clearance",
            source_locator="docs/source/r3_clearance.pdf",
            evidence_sha256=_SHA_D,
            verified=True,
            owner_approved=True,
        ),
    )


def test_default_off_request_keeps_bankable_false_and_surfaces_four_questions() -> None:
    receipt = evaluate_cfads_evidence_guard(
        CfadsQualificationRequest(scenario_id="synth_cfads_01")
    )
    assert receipt.enabled is False
    assert receipt.satisfied_categories == 0
    assert receipt.all_categories_verified is False
    assert receipt.bankable is False
    assert receipt.independent_r3_approved is False
    assert receipt.hold_union == HOLD_UNION
    assert [q.question_id for q in receipt.owner_questions] == [
        "Q-CFADS-01",
        "Q-CFADS-02",
        "Q-CFADS-03",
        "Q-CFADS-04",
    ]
    assert len(receipt.guard_sha256) == 64


def test_enabled_synthetic_surfaces_revise_confirm_and_defer_questions() -> None:
    partial = (
        CfadsEvidenceRecord(category="covenant_row_completeness", verified=False),
        CfadsEvidenceRecord(
            category="effective_resource_source",
            source_locator="docs/source/mast.pdf",
            evidence_sha256=_SHA_B,
            verified=True,
            owner_approved=False,
        ),
    )
    receipt = evaluate_cfads_evidence_guard(
        CfadsQualificationRequest(
            scenario_id="synth_cfads_02", enabled=True, synthetic_only=True
        ),
        partial,
    )
    assert receipt.bankable is False
    assert [q.intended_decision for q in receipt.owner_questions] == [
        "REVISE",
        "CONFIRM",
        "DEFER",
        "DEFER",
    ]


def test_non_synthetic_is_refused_whatever_the_caller_declares() -> None:
    req = CfadsQualificationRequest(
        scenario_id="eff_cfads_01", enabled=True, synthetic_only=False
    )
    for declared in (False, True):
        with pytest.raises(CfadsEvidenceGuardError, match="is not evidence"):
            evaluate_cfads_evidence_guard(
                req, _all_four_records(), runtime_evidence_verified=declared
            )

    receipt = evaluate_cfads_evidence_guard(
        CfadsQualificationRequest(scenario_id="eff_cfads_01", enabled=True),
        _all_four_records(),
        runtime_evidence_verified=True,
    )
    assert receipt.satisfied_categories == 4
    assert receipt.all_categories_verified is True
    assert receipt.bankable is False
    assert receipt.independent_r3_approved is False
    assert receipt.owner_questions == ()


def test_rejects_quarterly_covenant_hold_withdrawal_and_malformed_inputs() -> None:
    with pytest.raises(CfadsEvidenceGuardError, match="Quarterly CFADS"):
        CfadsQualificationRequest(
            scenario_id="s1",
            quarterly_covenant_representation_requested=True,
        )

    with pytest.raises(ValueError, match="HOLD"):
        CfadsQualificationRequest(
            scenario_id="s1",
            non_reliance_notice="F-5 lifted",
        )

    with pytest.raises(CfadsEvidenceGuardError, match="scenario_id"):
        CfadsQualificationRequest(scenario_id="  ")

    with pytest.raises(CfadsEvidenceGuardError, match="CfadsQualificationRequest"):
        evaluate_cfads_evidence_guard("bad")  # type: ignore[arg-type]

    with pytest.raises(CfadsEvidenceGuardError, match="CfadsEvidenceRecord"):
        evaluate_cfads_evidence_guard(
            CfadsQualificationRequest(scenario_id="s1"),
            ["bad"],  # type: ignore[list-item]
        )

    dup = (_all_four_records()[0], _all_four_records()[0])
    with pytest.raises(CfadsEvidenceGuardError, match="Duplicate CFADS"):
        evaluate_cfads_evidence_guard(CfadsQualificationRequest(scenario_id="s1"), dup)

    with pytest.raises(CfadsEvidenceGuardError, match="Unsupported CFADS"):
        CfadsEvidenceRecord(category="other")  # type: ignore[arg-type]

    with pytest.raises(CfadsEvidenceGuardError, match="source_locator"):
        CfadsEvidenceRecord(
            category="covenant_row_completeness",
            source_locator="  ",
            evidence_sha256=_SHA_A,
            verified=True,
        )

    with pytest.raises(CfadsEvidenceGuardError, match="evidence_sha256"):
        CfadsEvidenceRecord(
            category="covenant_row_completeness",
            source_locator="docs/a.pdf",
            evidence_sha256="bad-hex",
            verified=True,
        )
