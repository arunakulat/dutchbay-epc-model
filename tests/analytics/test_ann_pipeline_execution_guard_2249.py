"""Unit tests for opt-in ANN pipeline execution and receipt guard (#2249)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from analytics.ann_pipeline_execution_guard import (
    GATE_ID,
    AnnPipelineExecutionGuardError,
    AnnPipelineExecutionRequest,
    AnnProducerExecutionRecord,
    evaluate_ann_pipeline_execution,
    package_evidence_key,
)
from analytics.run_identity import HOLD_UNION
from tests._audit_evidence import use_evidence_repository

_SHA_A = hashlib.sha256(b"ann-engine-v1").hexdigest()
_SHA_B = hashlib.sha256(b"ann-config-v1").hexdigest()
_SHA_C = hashlib.sha256(b"ann-a01-register-v1").hexdigest()


def _request(
    *, enabled: bool = True, synthetic_only: bool = True
) -> AnnPipelineExecutionRequest:
    return AnnPipelineExecutionRequest(
        scenario_id="dutchbay_ann_synth_01",
        engine_sha256=_SHA_A,
        resolved_config_sha256=_SHA_B,
        a01_register_sha256=_SHA_C,
        enabled=enabled,
        synthetic_only=synthetic_only,
    )


def _executed_record(
    package_id: str = "ANN-C-A01", *, approved: bool = True
) -> AnnProducerExecutionRecord:
    return AnnProducerExecutionRecord(
        package_id=package_id,
        status="EXECUTED",
        source_path="analytics/contracts/ann_c_cost.py",
        source_sha256=_SHA_A,
        output_sha256=_SHA_B,
        owner_approved=approved,
    )


def test_disabled_path_preserves_baseline_and_hold_union() -> None:
    receipt = evaluate_ann_pipeline_execution(_request(enabled=False))
    assert receipt.enabled is False
    assert receipt.baseline_preserved is True
    assert receipt.effective_admitted is False
    assert receipt.bankable is False
    assert receipt.independent_r3_approved is False
    assert receipt.hold_union == HOLD_UNION
    assert receipt.owner_questions == ()
    assert len(receipt.receipt_sha256) == 64


def test_enabled_synthetic_surfaces_questions_for_held_not_run_and_unapproved() -> None:
    records = (
        _executed_record("ANN-C-A01", approved=True),
        _executed_record("ANN-C-A02", approved=False),
        AnnProducerExecutionRecord(
            package_id="ANN-C-A03", status="HELD", reason="Awaiting feeder"
        ),
        AnnProducerExecutionRecord(
            package_id="ANN-C-A04", status="NOT_RUN", reason="Omitted profile"
        ),
    )
    receipt = evaluate_ann_pipeline_execution(_request(enabled=True), records)
    assert receipt.enabled is True
    assert receipt.baseline_preserved is False
    assert receipt.executed_count == 2
    assert receipt.total_packages == 4
    assert receipt.effective_admitted is False
    assert receipt.bankable is False
    assert [q.intended_decision for q in receipt.owner_questions] == [
        "CONFIRM",
        "DEFER",
        "REVISE",
    ]


def test_effective_admission_requires_verified_runtime_evidence_and_approval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    req = _request(enabled=True, synthetic_only=False)
    with pytest.raises(
        AnnPipelineExecutionGuardError, match="Effective ANN admission refused"
    ):
        evaluate_ann_pipeline_execution(
            req,
            (_executed_record("ANN-C-A01", approved=True),),
            runtime_evidence_verified=False,
        )

    # Unregistered caller-asserted record is refused even with runtime_evidence_verified=True (#2679).
    with pytest.raises(
        AnnPipelineExecutionGuardError, match="Effective ANN admission refused"
    ):
        evaluate_ann_pipeline_execution(
            req,
            (_executed_record("ANN-C-A01", approved=True),),
            runtime_evidence_verified=True,
        )

    repo = use_evidence_repository(monkeypatch, tmp_path)
    rec_path, rec_sha = repo.add_record(
        gate=GATE_ID,
        evidence_key=package_evidence_key("ANN-C-A01"),
        claims={
            "package_id": "ANN-C-A01",
            "scenario_id": req.scenario_id,
            "engine_sha256": req.engine_sha256,
            "resolved_config_sha256": req.resolved_config_sha256,
            "a01_register_sha256": req.a01_register_sha256,
            "output_sha256": _SHA_B,
        },
    )
    bound_rec = AnnProducerExecutionRecord(
        package_id="ANN-C-A01",
        status="EXECUTED",
        source_path=rec_path,
        source_sha256=rec_sha,
        output_sha256=_SHA_B,
        owner_approved=True,
    )
    receipt = evaluate_ann_pipeline_execution(
        req,
        (bound_rec,),
        runtime_evidence_verified=True,
    )
    assert receipt.effective_admitted is True
    assert receipt.bankable is False
    assert receipt.independent_r3_approved is False


def test_rejects_failed_duplicate_malformed_and_hold_withdrawal() -> None:
    with pytest.raises(AnnPipelineExecutionGuardError, match="failed"):
        evaluate_ann_pipeline_execution(
            _request(enabled=True),
            (
                AnnProducerExecutionRecord(
                    package_id="ANN-C-A05", status="FAILED", reason="Bad input"
                ),
            ),
        )

    with pytest.raises(AnnPipelineExecutionGuardError, match="at least one"):
        evaluate_ann_pipeline_execution(_request(enabled=True), ())

    with pytest.raises(AnnPipelineExecutionGuardError, match="Duplicate package_id"):
        evaluate_ann_pipeline_execution(
            _request(enabled=True),
            (_executed_record("ANN-C-A01"), _executed_record("ANN-C-A01")),
        )

    with pytest.raises(
        AnnPipelineExecutionGuardError, match="AnnPipelineExecutionRequest"
    ):
        evaluate_ann_pipeline_execution("bad")  # type: ignore[arg-type]

    with pytest.raises(
        AnnPipelineExecutionGuardError, match="AnnProducerExecutionRecord"
    ):
        evaluate_ann_pipeline_execution(
            _request(enabled=True), ["bad"]  # type: ignore[list-item]
        )

    with pytest.raises(ValueError, match="HOLD"):
        AnnPipelineExecutionRequest(
            scenario_id="s1",
            engine_sha256=_SHA_A,
            resolved_config_sha256=_SHA_B,
            a01_register_sha256=_SHA_C,
            non_reliance_notice="F-5 lifted",
        )

    with pytest.raises(AnnPipelineExecutionGuardError, match="scenario_id"):
        AnnPipelineExecutionRequest(
            scenario_id="  ",
            engine_sha256=_SHA_A,
            resolved_config_sha256=_SHA_B,
            a01_register_sha256=_SHA_C,
        )

    with pytest.raises(AnnPipelineExecutionGuardError, match="engine_sha256"):
        AnnPipelineExecutionRequest(
            scenario_id="s1",
            engine_sha256="bad",
            resolved_config_sha256=_SHA_B,
            a01_register_sha256=_SHA_C,
        )

    with pytest.raises(AnnPipelineExecutionGuardError, match="package_id"):
        AnnProducerExecutionRecord(package_id=" ", status="HELD")

    with pytest.raises(
        AnnPipelineExecutionGuardError, match="Unsupported producer status"
    ):
        AnnProducerExecutionRecord(
            package_id="ANN-1", status="UNKNOWN"  # type: ignore[arg-type]
        )

    with pytest.raises(AnnPipelineExecutionGuardError, match="source_path"):
        AnnProducerExecutionRecord(package_id="ANN-1", status="EXECUTED")
