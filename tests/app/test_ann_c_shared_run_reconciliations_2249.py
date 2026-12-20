"""Tests for opt-in ANN-C reconciliation producer wiring in ann_c_shared_run (#2249)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from analytics.contracts.ann_c_cost import (
    SCHEMA_VERSION,
    AnnCCostRegister,
    CostStatus,
    CoverageKey,
    EvidenceKind,
    EvidenceRef,
    Ledger,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_escalation_preview import EscalationSpec
from analytics.contracts.ann_c_import_risk_reconciliation import ImportRiskPlan
from analytics.contracts.ann_c_producer_reconciliation import ProducerPlan
from analytics.contracts.ann_c_risk_preview import RiskSpec
from analytics.run_identity import HOLD_UNION
from app.reports.ann_c_shared_run import (
    RECEIPT,
    RECONCILIATIONS_RECEIPT,
    RECONCILIATIONS_SCHEMA,
    HubHeightBindingRequest,
    ImportRiskReconciliationRequest,
    ProducerReconciliationRequest,
    SharedReconciliationRequest,
    emit_shared_ann_c_run,
    execute_shared_reconciliations,
)
from finance.ann_c_accounting_risk import SyntheticAccountingStress
from scripts.ann_c_run_identity_consumer import verify_shared_ann_c_run
from tests.analytics.test_ann_c_joint_mc_2249 import case as joint_case
from tests.contracts import test_ann_c_bess_allocation_2226 as bess_fix
from tests.contracts import test_ann_c_hub_height_binding_2226 as hh_fix
from tests.contracts import test_ann_c_import_preview_2226 as imp_fix
from tests.contracts import test_ann_c_risk_preview_2226 as risk_fix


def _hub_height_req() -> HubHeightBindingRequest:
    plan, candidates = hh_fix.fixture()  # type: ignore[no-untyped-call]
    return HubHeightBindingRequest(plan=plan, candidates=candidates)


def _import_risk_req() -> ImportRiskReconciliationRequest:
    lines = imp_fix.fixture() + (  # type: ignore[no-untyped-call]
        replace(risk_fix.BASE, event_id="risk-event"),
        replace(risk_fix.FIXED, event_id="risk-event"),
    )
    reg = AnnCCostRegister(
        SCHEMA_VERSION,
        tuple(
            CoverageKey(x.physical_asset_id, x.event_year, k)
            for x in lines
            for k in x.coverage_ids
        ),
        lines,
    )
    sources = {imp_fix.SHA: imp_fix.RAW, risk_fix.SHA: risk_fix.RAW}
    approvals = {
        x.line_id: SyntheticApproval(
            "fixture", line_sha256(x), x.evidence.source_sha256
        )
        for x in lines
    }
    digest = validate_ann_c_register(
        reg, source_bytes=sources, approvals=approvals
    ).manifest_sha256
    plan = ImportRiskPlan(
        digest,
        "asset",
        imp_fix.SCOPE,
        ("event",),
        imp_fix.IDS,
        "asset",
        2029,
        risk_fix.DAY,
        "basis",
        ("base",),
        RiskSpec("fixed", fixed_line_id="risk"),
        (),
    )
    return ImportRiskReconciliationRequest(
        register=reg,
        source_bytes=sources,
        approvals=approvals,
        plan=plan,
        bindings=(imp_fix.BINDING,),
    )


def _producer_req() -> ProducerReconciliationRequest:
    lines = (
        bess_fix._line("initial", 6, Ledger.PHYSICAL_CAPEX, "100.00"),
        bess_fix._line("augmentation", 7, Ledger.LIFECYCLE_CAPEX, "20.03", year=2034),
        bess_fix._line("opex", 9, Ledger.PHYSICAL_OPEX, "200", currency="LKR"),
        replace(
            bess_fix._line("held", 6, Ledger.PHYSICAL_CAPEX, "10", asset="other"),
            status=CostStatus.HELD,
            amount_native=None,
            native_wbs=None,
            evidence=EvidenceRef(EvidenceKind.MISSING, None, None, None),
            owner_allocations=(),
        ),
    )
    reg = bess_fix._register(*lines)
    approvals = bess_fix._approvals(*lines)
    sources = {bess_fix.SHA: bess_fix.RAW}
    digest = validate_ann_c_register(
        reg, source_bytes=sources, approvals=approvals
    ).manifest_sha256
    plan = ProducerPlan(
        digest,
        bess_fix.ASSET,
        bess_fix.OWNERS,
        ("initial", "augmentation", "opex"),
        ("initial",),
        ("held",),
        EscalationSpec(
            "USD", bess_fix.VINTAGE, "fixture-price", "fixture", 10.0, "synthetic"
        ),
    )
    return ProducerReconciliationRequest(
        register=reg,
        source_bytes=sources,
        approvals=approvals,
        plan=plan,
    )


def _canonical_sha(obj: dict[str, Any]) -> str:
    raw = (json.dumps(obj, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    return hashlib.sha256(raw).hexdigest()


def test_execute_shared_reconciliations_individual_and_combined() -> None:
    hh = _hub_height_req()
    ir = _import_risk_req()
    pr = _producer_req()

    only_hh = execute_shared_reconciliations(
        SharedReconciliationRequest(hub_height_binding=hh)
    )
    assert only_hh["executed"] == ["hub_height_binding"]
    assert only_hh["finance_eligible"] is False
    assert tuple(only_hh["hold_union"]) == HOLD_UNION
    assert only_hh["results"]["hub_height_binding"]["feasible_candidate_ids"] == [
        "alternative",
        "baseline",
    ]

    only_ir = execute_shared_reconciliations(
        SharedReconciliationRequest(import_risk_reconciliation=ir)
    )
    assert only_ir["executed"] == ["import_risk_reconciliation"]
    assert only_ir["results"]["import_risk_reconciliation"]["risk_base_usd"] == "4001/4"

    only_pr = execute_shared_reconciliations(
        SharedReconciliationRequest(producer_reconciliation=pr)
    )
    assert only_pr["executed"] == ["producer_reconciliation"]
    assert only_pr["results"]["producer_reconciliation"]["held_ids"] == ["held"]

    combined_a = execute_shared_reconciliations(
        SharedReconciliationRequest(
            hub_height_binding=hh,
            import_risk_reconciliation=ir,
            producer_reconciliation=pr,
        )
    )
    combined_b = execute_shared_reconciliations(
        SharedReconciliationRequest(
            hub_height_binding=hh,
            import_risk_reconciliation=ir,
            producer_reconciliation=pr,
        )
    )
    assert combined_a == combined_b
    assert combined_a["schema"] == RECONCILIATIONS_SCHEMA
    assert combined_a["executed"] == [
        "hub_height_binding",
        "import_risk_reconciliation",
        "producer_reconciliation",
    ]
    assert combined_a["finance_eligible"] is False
    for key in combined_a["executed"]:
        assert combined_a["digests"][key] == _canonical_sha(combined_a["results"][key])
    assert (
        combined_a["digests"]["hub_height_binding"]
        == only_hh["digests"]["hub_height_binding"]
    )
    assert (
        combined_a["digests"]["import_risk_reconciliation"]
        == only_ir["digests"]["import_risk_reconciliation"]
    )
    assert (
        combined_a["digests"]["producer_reconciliation"]
        == only_pr["digests"]["producer_reconciliation"]
    )


def test_emit_shared_ann_c_run_default_off_and_opt_in_reconciliations(
    tmp_path: Path,
) -> None:
    cfg, plan = joint_case()  # type: ignore[no-untyped-call]
    plan = replace(plan, accounting_stress=SyntheticAccountingStress())

    default_out = tmp_path / "default_run"
    default_res = emit_shared_ann_c_run(cfg, plan, default_out, n_trials=2, seed=2249)
    assert not (default_out / RECONCILIATIONS_RECEIPT).exists()
    assert "reconciliations" not in default_res
    default_receipt_bytes = (default_out / RECEIPT).read_bytes()
    assert "reconciliations" not in json.loads(default_receipt_bytes)
    verified = verify_shared_ann_c_run(
        default_out, trusted_receipt_sha256=default_res["receipt_sha256"]
    )
    assert verified["same_financial_run"] is True
    assert verified["finance_eligible"] is False

    req = SharedReconciliationRequest(
        hub_height_binding=_hub_height_req(),
        import_risk_reconciliation=_import_risk_req(),
        producer_reconciliation=_producer_req(),
    )
    opt_out = tmp_path / "opt_in_run"
    opt_res = emit_shared_ann_c_run(
        cfg, plan, opt_out, n_trials=2, seed=2249, reconciliations=req
    )
    rec_file = opt_out / RECONCILIATIONS_RECEIPT
    assert rec_file.is_file()
    rec_raw = rec_file.read_bytes()
    rec_sha = hashlib.sha256(rec_raw).hexdigest()
    rec_json = json.loads(rec_raw)
    assert rec_json["finance_eligible"] is False
    assert rec_json["synthetic_only"] is True
    assert tuple(rec_json["hold_union"]) == HOLD_UNION
    assert opt_res["reconciliations"]["file"] == RECONCILIATIONS_RECEIPT
    assert opt_res["reconciliations"]["reconciliations_sha256"] == rec_sha
    assert opt_res["reconciliations"]["finance_eligible"] is False
    assert opt_res["reconciliations"]["executed"] == [
        "hub_height_binding",
        "import_risk_reconciliation",
        "producer_reconciliation",
    ]
    assert opt_res["finance_eligible"] is False


def test_reconciliation_hostile_controls(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="SharedReconciliationRequest"):
        execute_shared_reconciliations("bad")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="at least one reconciliation"):
        execute_shared_reconciliations(SharedReconciliationRequest())
    with pytest.raises(ValueError, match="HubHeightBindingRequest"):
        execute_shared_reconciliations(
            SharedReconciliationRequest(hub_height_binding="bad")  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="ImportRiskReconciliationRequest"):
        execute_shared_reconciliations(
            SharedReconciliationRequest(import_risk_reconciliation="bad")  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="ProducerReconciliationRequest"):
        execute_shared_reconciliations(
            SharedReconciliationRequest(producer_reconciliation="bad")  # type: ignore[arg-type]
        )

    cfg, plan = joint_case()  # type: ignore[no-untyped-call]
    plan = replace(plan, accounting_stress=SyntheticAccountingStress())
    bad_out = tmp_path / "should_not_exist"
    with pytest.raises(ValueError, match="at least one reconciliation"):
        emit_shared_ann_c_run(
            cfg,
            plan,
            bad_out,
            n_trials=2,
            seed=2249,
            reconciliations=SharedReconciliationRequest(),
        )
    assert not bad_out.exists()
