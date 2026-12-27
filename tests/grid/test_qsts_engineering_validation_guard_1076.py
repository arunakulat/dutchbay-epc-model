"""Unit tests for #1076-B QSTS engineering-validation guard."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from analytics.grid.qsts_engineering_validation_guard import (
    EVIDENCE_KEY,
    GATE_ID,
    QstsEngineeringValidationGuardError,
    QstsEngineeringValidationRequest,
    QstsTelemetrySummary,
    evaluate_qsts_engineering_validation,
)
from analytics.run_identity import HOLD_UNION
from tests._audit_evidence import use_evidence_repository

_SHA_64 = hashlib.sha256(b"qsts-manifest-1076").hexdigest()
_SHA_40 = hashlib.sha1(b"qsts-code-1076").hexdigest()  # nosec B324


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


def test_enabled_and_validated_with_telemetry_and_signoff_keeps_bankable_false(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tel = _telemetry()
    # Unbound caller DTO without registered #1076 record stays unverified (#2679).
    unreg_req = QstsEngineeringValidationRequest(
        evidence_manifest_sha256=_SHA_64,
        code_sha=_SHA_40,
        model_classification="engineer_prepared_site_model",
        enabled=True,
        engineer_reviewer_id="eng-rev-01",
        engineering_review_attested=True,
        owner_approved=True,
    )
    unreg_receipt = evaluate_qsts_engineering_validation(unreg_req, tel)
    assert unreg_receipt.telemetry_verified is False
    assert unreg_receipt.engineering_validated is False
    assert [q.question_id for q in unreg_receipt.owner_questions] == ["Q-1076-04"]

    repo = use_evidence_repository(monkeypatch, tmp_path)
    ev_path, ev_sha = repo.add_record(
        gate=GATE_ID,
        evidence_key=EVIDENCE_KEY,
        claims={
            "evidence_manifest_sha256": _SHA_64,
            "code_sha": _SHA_40,
            "model_classification": "engineer_prepared_site_model",
            "engineer_reviewer_id": "eng-rev-01",
            "locator": "study:#1076-B",
            "attempted_steps": tel.attempted_steps,
            "converged_steps": tel.converged_steps,
            "non_converged_steps": tel.non_converged_steps,
            "telemetry_sha256": tel.telemetry_sha256(),
        },
    )
    req = QstsEngineeringValidationRequest(
        evidence_manifest_sha256=_SHA_64,
        code_sha=_SHA_40,
        model_classification="engineer_prepared_site_model",
        enabled=True,
        engineer_reviewer_id="eng-rev-01",
        engineering_review_attested=True,
        owner_approved=True,
        evidence_record_path=ev_path,
        evidence_record_locator="study:#1076-B",
        evidence_record_sha256=ev_sha,
    )
    receipt = evaluate_qsts_engineering_validation(req, tel)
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
