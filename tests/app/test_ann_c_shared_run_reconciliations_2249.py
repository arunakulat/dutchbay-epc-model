"""Tests for opt-in ANN-C reconciliation producer wiring in ann_c_shared_run (#2249)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import replace
from decimal import Decimal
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
from analytics.contracts.ann_c_coverage import CoverageAssignment, CoveragePlan
from analytics.contracts.ann_c_escalation_preview import EscalationSpec
from analytics.contracts.ann_c_import_risk_reconciliation import ImportRiskPlan
from analytics.contracts.ann_c_producer_reconciliation import (
    BESS_PRODUCER_CONSUMER,
    ProducerPlan,
)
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


def _import_risk_req(
    *, risk_spec: RiskSpec | None = None
) -> ImportRiskReconciliationRequest:
    if risk_spec is not None and risk_spec.method == "qra":
        lines = imp_fix.fixture() + (replace(risk_fix.BASE, event_id="risk-event"),)  # type: ignore[no-untyped-call]
        held_ids: tuple[str, ...] = ()
    else:
        lines = imp_fix.fixture() + (  # type: ignore[no-untyped-call]
            replace(risk_fix.BASE, event_id="risk-event"),
            replace(risk_fix.FIXED, event_id="risk-event"),
        )
        held_ids = ()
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
    spec = RiskSpec("fixed", fixed_line_id="risk") if risk_spec is None else risk_spec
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
        spec,
        held_ids,
    )
    return ImportRiskReconciliationRequest(
        register=reg,
        source_bytes=sources,
        approvals=approvals,
        plan=plan,
        bindings=(imp_fix.BINDING,),
    )


def _producer_req(
    *,
    escalation_pct: float = 10.0,
    owner_share_a: str | None = None,
    with_coverage: bool = False,
) -> ProducerReconciliationRequest:
    initial = bess_fix._line("initial", 6, Ledger.PHYSICAL_CAPEX, "100.00")
    if owner_share_a is not None:
        a = Decimal(owner_share_a)
        b = Decimal(1) - a
        owners = (
            (bess_fix.OWNERS[0], a),
            (bess_fix.OWNERS[1], b),
        )
        assert initial.native_wbs is not None
        initial = replace(
            initial,
            owner_allocations=owners,
            native_wbs=replace(initial.native_wbs, owner_allocations=owners),
        )
    lines = (
        initial,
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
            "USD",
            bess_fix.VINTAGE,
            "fixture-price",
            "fixture",
            escalation_pct,
            "synthetic",
        ),
    )
    cov = (
        CoveragePlan(
            digest,
            tuple(
                CoverageAssignment(
                    x.line_id,
                    line_sha256(x),
                    None if x.status is CostStatus.HELD else BESS_PRODUCER_CONSUMER,
                    "synthetic held" if x.status is CostStatus.HELD else None,
                )
                for x in lines
            ),
        )
        if with_coverage
        else None
    )
    return ProducerReconciliationRequest(
        register=reg,
        source_bytes=sources,
        approvals=approvals,
        plan=plan,
        coverage=cov,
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

    # C1-D-02 responsiveness: EscalationSpec, owner shares, CoveragePlan, and QRA.
    pr_esc = execute_shared_reconciliations(
        SharedReconciliationRequest(
            producer_reconciliation=_producer_req(escalation_pct=15.0)
        )
    )
    assert (
        pr_esc["digests"]["producer_reconciliation"]
        != only_pr["digests"]["producer_reconciliation"]
    )
    pr_owner = execute_shared_reconciliations(
        SharedReconciliationRequest(
            producer_reconciliation=_producer_req(owner_share_a="0.5")
        )
    )
    assert (
        pr_owner["digests"]["producer_reconciliation"]
        != only_pr["digests"]["producer_reconciliation"]
    )
    pr_cov = execute_shared_reconciliations(
        SharedReconciliationRequest(
            producer_reconciliation=_producer_req(with_coverage=True)
        )
    )
    assert pr_cov["results"]["producer_reconciliation"]["coverage_attached"] is True
    assert (
        pr_cov["results"]["producer_reconciliation"]["coverage"]["finance_eligible"]
        is False
    )
    assert (
        pr_cov["digests"]["producer_reconciliation"]
        != only_pr["digests"]["producer_reconciliation"]
    )

    qra_10 = execute_shared_reconciliations(
        SharedReconciliationRequest(
            import_risk_reconciliation=_import_risk_req(
                risk_spec=RiskSpec(
                    "qra",
                    uncertainty_pct=10.0,
                    confidence=0.80,
                    estimate_class="4",
                )
            )
        )
    )
    qra_15 = execute_shared_reconciliations(
        SharedReconciliationRequest(
            import_risk_reconciliation=_import_risk_req(
                risk_spec=RiskSpec(
                    "qra",
                    uncertainty_pct=15.0,
                    confidence=0.80,
                    estimate_class="4",
                )
            )
        )
    )
    qra_res = qra_10["results"]["import_risk_reconciliation"]
    assert qra_res["risk_method"] == "qra"
    assert qra_res["estimate_class"] == "4"
    assert qra_res["uncertainty_pct"] == 10.0
    assert qra_res["confidence_level"] == 0.80
    assert qra_res["z_score"] is not None
    assert qra_res["invoice_tax_bridges"][0]["gross_cash_lkr"] == "29089/20"
    assert (
        qra_10["digests"]["import_risk_reconciliation"]
        != qra_15["digests"]["import_risk_reconciliation"]
    )
    assert (
        qra_10["digests"]["import_risk_reconciliation"]
        != only_ir["digests"]["import_risk_reconciliation"]
    )
    assert only_hh["results"]["hub_height_binding"]["wbs_deltas"]["alternative"]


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

    # C1-D-01 / A2630-01: positive consumer verification round-trip.
    verified_opt = verify_shared_ann_c_run(
        opt_out, trusted_receipt_sha256=opt_res["receipt_sha256"]
    )
    assert verified_opt["same_financial_run"] is True
    assert verified_opt["finance_eligible"] is False
    assert verified_opt["reconciliations"]["reconciliations_sha256"] == rec_sha
    assert verified_opt["reconciliations"]["executed"] == [
        "hub_height_binding",
        "import_risk_reconciliation",
        "producer_reconciliation",
    ]

    def _clone_and_repin(
        name: str,
        mutate_shared: Any = None,
        mutate_rec: Any = None,
    ) -> tuple[Path, str]:
        dst = tmp_path / name
        shutil.copytree(opt_out, dst)
        shared_doc = json.loads((dst / RECEIPT).read_text(encoding="utf-8"))
        rec_doc = json.loads(
            (dst / RECONCILIATIONS_RECEIPT).read_text(encoding="utf-8")
        )
        if mutate_rec is not None:
            mutate_rec(rec_doc)
        new_rec_raw = (
            json.dumps(rec_doc, sort_keys=True, indent=2, allow_nan=False) + "\n"
        ).encode()
        (dst / RECONCILIATIONS_RECEIPT).write_bytes(new_rec_raw)
        shared_doc["reconciliations"]["reconciliations_sha256"] = hashlib.sha256(
            new_rec_raw
        ).hexdigest()
        if mutate_shared is not None:
            mutate_shared(shared_doc)
        new_shared_raw = (
            json.dumps(shared_doc, sort_keys=True, indent=2, allow_nan=False) + "\n"
        ).encode()
        (dst / RECEIPT).write_bytes(new_shared_raw)
        return dst, hashlib.sha256(new_shared_raw).hexdigest()

    # Rogue reconciliations.receipt.json on default-off bundle rejected.
    rogue = tmp_path / "rogue_default"
    shutil.copytree(default_out, rogue)
    (rogue / RECONCILIATIONS_RECEIPT).write_bytes(rec_raw)
    with pytest.raises(ValueError, match="census"):
        verify_shared_ann_c_run(
            rogue, trusted_receipt_sha256=default_res["receipt_sha256"]
        )

    # 1-byte flip in reconciliations.receipt.json rejected.
    flipped = tmp_path / "flipped"
    shutil.copytree(opt_out, flipped)
    (flipped / RECONCILIATIONS_RECEIPT).write_bytes(rec_raw + b" ")
    with pytest.raises(ValueError, match="digest mismatch"):
        verify_shared_ann_c_run(
            flipped, trusted_receipt_sha256=opt_res["receipt_sha256"]
        )

    # Deleted reconciliations.receipt.json rejected.
    deleted = tmp_path / "deleted"
    shutil.copytree(opt_out, deleted)
    (deleted / RECONCILIATIONS_RECEIPT).unlink()
    with pytest.raises(ValueError, match="census"):
        verify_shared_ann_c_run(
            deleted, trusted_receipt_sha256=opt_res["receipt_sha256"]
        )

    # Symlink reconciliations.receipt.json rejected.
    symlinked = tmp_path / "symlinked"
    shutil.copytree(opt_out, symlinked)
    (symlinked / RECONCILIATIONS_RECEIPT).unlink()
    (symlinked / RECONCILIATIONS_RECEIPT).symlink_to(rec_file)
    with pytest.raises(ValueError, match="non-symlink"):
        verify_shared_ann_c_run(
            symlinked, trusted_receipt_sha256=opt_res["receipt_sha256"]
        )

    # Mutated finance_eligible, hold_union, metadata, and inner per-producer digest.
    dst, pin = _clone_and_repin(
        "mut_shared_fe",
        mutate_shared=lambda s: s["reconciliations"].__setitem__(
            "finance_eligible", True
        ),
    )
    with pytest.raises(ValueError, match="non-reliant"):
        verify_shared_ann_c_run(dst, trusted_receipt_sha256=pin)

    dst, pin = _clone_and_repin(
        "mut_hold",
        mutate_shared=lambda s: s["reconciliations"].__setitem__("hold_union", []),
    )
    with pytest.raises(ValueError, match="non-reliant"):
        verify_shared_ann_c_run(dst, trusted_receipt_sha256=pin)

    dst, pin = _clone_and_repin(
        "mut_bad_order",
        mutate_shared=lambda s: s["reconciliations"].__setitem__(
            "executed", ["producer_reconciliation", "hub_height_binding"]
        ),
    )
    with pytest.raises(ValueError, match="executed reconciliations"):
        verify_shared_ann_c_run(dst, trusted_receipt_sha256=pin)

    dst, pin = _clone_and_repin(
        "mut_bad_digest_hex",
        mutate_shared=lambda s: s["reconciliations"]["digests"].__setitem__(
            "hub_height_binding", "bad"
        ),
    )
    with pytest.raises(ValueError, match="digest metadata"):
        verify_shared_ann_c_run(dst, trusted_receipt_sha256=pin)

    dst, pin = _clone_and_repin(
        "mut_bad_meta_keys",
        mutate_shared=lambda s: s["reconciliations"].__setitem__("extra", 1),
    )
    with pytest.raises(ValueError, match="invalid reconciliations metadata"):
        verify_shared_ann_c_run(dst, trusted_receipt_sha256=pin)

    dst, pin = _clone_and_repin(
        "mut_inner_fe",
        mutate_rec=lambda d: d["results"]["hub_height_binding"].__setitem__(
            "finance_eligible", True
        ),
    )
    with pytest.raises(ValueError, match="not held non-reliant"):
        verify_shared_ann_c_run(dst, trusted_receipt_sha256=pin)

    dst, pin = _clone_and_repin(
        "mut_inner_digest",
        mutate_rec=lambda d: d["results"]["hub_height_binding"].__setitem__(
            "baseline_id", "tampered"
        ),
    )
    with pytest.raises(ValueError, match="hub_height_binding digest mismatch"):
        verify_shared_ann_c_run(dst, trusted_receipt_sha256=pin)

    dst, pin = _clone_and_repin(
        "mut_results_keys",
        mutate_rec=lambda d: d["results"].pop("hub_height_binding"),
    )
    with pytest.raises(ValueError, match="results keys mismatch"):
        verify_shared_ann_c_run(dst, trusted_receipt_sha256=pin)

    dst, pin = _clone_and_repin(
        "mut_doc_payload",
        mutate_rec=lambda d: d.__setitem__("synthetic_only", False),
    )
    with pytest.raises(ValueError, match="payload mismatch"):
        verify_shared_ann_c_run(dst, trusted_receipt_sha256=pin)

    # Duplicate key and NaN JSON inside reconciliations.receipt.json rejected.
    for label, bad_bytes in (
        ("dup_json", b'{"a": 1, "a": 2}\n'),
        ("nan_json", b'{"a": NaN}\n'),
    ):
        bad_dir = tmp_path / label
        shutil.copytree(opt_out, bad_dir)
        (bad_dir / RECONCILIATIONS_RECEIPT).write_bytes(bad_bytes)
        s_doc = json.loads((bad_dir / RECEIPT).read_text(encoding="utf-8"))
        s_doc["reconciliations"]["reconciliations_sha256"] = hashlib.sha256(
            bad_bytes
        ).hexdigest()
        s_raw = (json.dumps(s_doc, sort_keys=True, indent=2) + "\n").encode()
        (bad_dir / RECEIPT).write_bytes(s_raw)
        with pytest.raises(ValueError, match="duplicate JSON key|non-finite"):
            verify_shared_ann_c_run(
                bad_dir, trusted_receipt_sha256=hashlib.sha256(s_raw).hexdigest()
            )

    # FIFO rejected fail-closed without hanging.
    fifo_dir = tmp_path / "fifo_bundle"
    shutil.copytree(opt_out, fifo_dir)
    (fifo_dir / RECONCILIATIONS_RECEIPT).unlink()
    os.mkfifo(fifo_dir / RECONCILIATIONS_RECEIPT)
    with pytest.raises(ValueError, match="regular file"):
        verify_shared_ann_c_run(
            fifo_dir, trusted_receipt_sha256=opt_res["receipt_sha256"]
        )


def test_reconciliation_hostile_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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

    # A2630-02: upfront type validation refuses before invoking earlier producers.
    import app.reports.ann_c_shared_run as shared_mod

    called = False

    def _fail_if_called(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("producer must not run before all sub-requests validate")

    with monkeypatch.context() as mp:
        mp.setattr(shared_mod, "bind_hub_height_candidates", _fail_if_called)
        with pytest.raises(ValueError, match="ProducerReconciliationRequest"):
            execute_shared_reconciliations(
                SharedReconciliationRequest(
                    hub_height_binding=_hub_height_req(),
                    producer_reconciliation="bad",  # type: ignore[arg-type]
                )
            )
    assert called is False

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
