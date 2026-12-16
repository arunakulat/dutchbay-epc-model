"""Unit tests for #1076-B QSTS engineering-validation guard."""

from __future__ import annotations

import pytest

from analytics.grid.qsts_engineering_validation_guard import (
    QstsEngineeringValidationGuardError,
    QstsEngineeringValidationRequest,
    QstsTelemetrySummary,
    evaluate_qsts_engineering_validation,
)
from analytics.run_identity import HOLD_UNION

_SHA_64 = "a" * 64
_SHA_40 = "b" * 40


def _telemetry() -> QstsTelemetrySummary:
    return QstsTelemetrySummary(
        attempted_steps=8760,
        converged_steps=8760,
        non_converged_steps=0,
        gross_mwh=120000.0,
        delivered_mwh=115000.0,
        self_curtailed_mwh=3000.0,
        deemed_paid_mwh=2000.0,
        energy_balance_residual_mwh=0.0,
    )


def test_default_off_without_telemetry_surfaces_all_three_questions() -> None:
    req = QstsEngineeringValidationRequest(
        evidence_manifest_sha256=_SHA_64,
        code_sha=_SHA_40,
        model_classification="utility_observed_model",
    )
    receipt = evaluate_qsts_engineering_validation(req)
    assert receipt.enabled is False
    assert receipt.telemetry_verified is False
    assert receipt.engineering_validated is False
    assert receipt.bankable is False
    assert receipt.independent_r3_approved is False
    assert receipt.hold_union == HOLD_UNION
    assert [q.question_id for q in receipt.owner_questions] == [
        "Q-1076-01",
        "Q-1076-02",
        "Q-1076-03",
    ]
    assert len(receipt.receipt_sha256) == 64


def test_enabled_and_validated_with_telemetry_and_signoff_keeps_bankable_false() -> (
    None
):
    req = QstsEngineeringValidationRequest(
        evidence_manifest_sha256=_SHA_64,
        code_sha=_SHA_40,
        model_classification="engineer_prepared_site_model",
        enabled=True,
        engineer_reviewer_id="eng-rev-01",
        engineering_review_attested=True,
        owner_approved=True,
    )
    receipt = evaluate_qsts_engineering_validation(req, _telemetry())
    assert receipt.enabled is True
    assert receipt.telemetry_verified is True
    assert receipt.engineering_validated is True
    assert receipt.bankable is False
    assert receipt.independent_r3_approved is False
    assert receipt.owner_questions == ()


def test_rejects_finance_wiring_synthetic_class_non_convergence_and_bad_inputs() -> (
    None
):
    with pytest.raises(QstsEngineeringValidationGuardError, match="finance_wiring"):
        QstsEngineeringValidationRequest(
            evidence_manifest_sha256=_SHA_64,
            code_sha=_SHA_40,
            model_classification="utility_observed_model",
            finance_wiring_enabled=True,
        )

    with pytest.raises(
        QstsEngineeringValidationGuardError, match="model_classification"
    ):
        QstsEngineeringValidationRequest(
            evidence_manifest_sha256=_SHA_64,
            code_sha=_SHA_40,
            model_classification="synthetic",  # type: ignore[arg-type]
        )

    with pytest.raises(
        QstsEngineeringValidationGuardError, match="evidence_manifest_sha256"
    ):
        QstsEngineeringValidationRequest(
            evidence_manifest_sha256="bad",
            code_sha=_SHA_40,
            model_classification="utility_observed_model",
        )

    with pytest.raises(QstsEngineeringValidationGuardError, match="code_sha"):
        QstsEngineeringValidationRequest(
            evidence_manifest_sha256=_SHA_64,
            code_sha="bad",
            model_classification="utility_observed_model",
        )

    with pytest.raises(ValueError, match="HOLD"):
        QstsEngineeringValidationRequest(
            evidence_manifest_sha256=_SHA_64,
            code_sha=_SHA_40,
            model_classification="utility_observed_model",
            non_reliance_notice="F-5 lifted",
        )

    with pytest.raises(QstsEngineeringValidationGuardError, match="attempted_steps"):
        QstsTelemetrySummary(
            attempted_steps=0,
            converged_steps=0,
            non_converged_steps=0,
            gross_mwh=0.0,
            delivered_mwh=0.0,
            self_curtailed_mwh=0.0,
            deemed_paid_mwh=0.0,
            energy_balance_residual_mwh=0.0,
        )

    with pytest.raises(QstsEngineeringValidationGuardError, match="100% convergence"):
        QstsTelemetrySummary(
            attempted_steps=10,
            converged_steps=9,
            non_converged_steps=1,
            gross_mwh=10.0,
            delivered_mwh=10.0,
            self_curtailed_mwh=0.0,
            deemed_paid_mwh=0.0,
            energy_balance_residual_mwh=0.0,
        )

    with pytest.raises(QstsEngineeringValidationGuardError, match="gross_mwh"):
        QstsTelemetrySummary(
            attempted_steps=10,
            converged_steps=10,
            non_converged_steps=0,
            gross_mwh=-1.0,
            delivered_mwh=0.0,
            self_curtailed_mwh=0.0,
            deemed_paid_mwh=0.0,
            energy_balance_residual_mwh=0.0,
        )

    with pytest.raises(
        QstsEngineeringValidationGuardError, match="energy_balance_residual_mwh"
    ):
        QstsTelemetrySummary(
            attempted_steps=10,
            converged_steps=10,
            non_converged_steps=0,
            gross_mwh=10.0,
            delivered_mwh=10.0,
            self_curtailed_mwh=0.0,
            deemed_paid_mwh=0.0,
            energy_balance_residual_mwh=5.0,
        )

    with pytest.raises(
        QstsEngineeringValidationGuardError, match="QstsEngineeringValidationRequest"
    ):
        evaluate_qsts_engineering_validation("bad")  # type: ignore[arg-type]

    req = QstsEngineeringValidationRequest(
        evidence_manifest_sha256=_SHA_64,
        code_sha=_SHA_40,
        model_classification="utility_observed_model",
    )
    with pytest.raises(
        QstsEngineeringValidationGuardError, match="QstsTelemetrySummary"
    ):
        evaluate_qsts_engineering_validation(req, "bad")  # type: ignore[arg-type]
