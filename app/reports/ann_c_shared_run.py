"""Opt-in shared ANN-C execution for the joint and lifecycle report bundles.

The joint and lifecycle emitters each execute the joint ANN baseline and the
canonical MC on their own, so two bundles never share one execution even when
every input matches. Here the baseline and the MC run once, both native writers
consume deep copies of that one execution, and an invocation receipt binds the
two native receipts. Synthetic scope, F-5 non-reliance and ``finance_eligible``
are unchanged: one shared execution is not a release or reliance decision.
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping

from analytics.contracts.ann_c_cost import (
    SYNTHETIC_ONLY,
    AnnCCostRegister,
    SyntheticApproval,
)
from analytics.contracts.ann_c_coverage import CoveragePlan
from analytics.contracts.ann_c_hub_height_binding import (
    HubHeightBindingPlan,
    SyntheticHubHeightInput,
    bind_hub_height_candidates,
)
from analytics.contracts.ann_c_import_preview import ImportBinding
from analytics.contracts.ann_c_import_risk_reconciliation import (
    ImportRiskPlan,
    reconcile_import_risk,
)
from analytics.contracts.ann_c_joint_mc import SyntheticJointMcPlan
from analytics.contracts.ann_c_joint_mc import _digest as _plan_digest
from analytics.contracts.ann_c_joint_pipeline import execute_joint_ann
from analytics.contracts.ann_c_producer_reconciliation import (
    ProducerPlan,
    reconcile_bess_producers,
)
from analytics.mc.engine import run_monte_carlo_analysis
from analytics.run_identity import HOLD_UNION
from analytics.run_manifest import config_sha256
from finance.ann_c_accounting_risk import SyntheticAccountingStress

SCHEMA = "dutchbay.ann_c.shared_run.v1"
RECEIPT = "shared_run.receipt.json"
RECONCILIATIONS_SCHEMA = "dutchbay.ann_c.shared_reconciliations.v1"
RECONCILIATIONS_RECEIPT = "reconciliations.receipt.json"
JOINT_DIR = "joint"
LIFECYCLE_DIR = "lifecycle"


def _require(condition: bool, label: str) -> None:
    if not condition:
        raise ValueError(f"ANN-C shared run: {label}")


def _bounded(plan: Any, n_trials: Any, seed: Any) -> None:
    _require(type(plan) is SyntheticJointMcPlan, "explicit joint MC plan required")
    _require(
        type(plan.accounting_stress) is SyntheticAccountingStress,
        "shared plan must carry explicit accounting stress terms used by both reports",
    )
    _require(type(n_trials) is int and 2 <= n_trials <= 200, "trials must be 2 to 200")
    _require(type(seed) is int, "explicit integer seed required")


@dataclass(frozen=True)
class SharedJointExecution:
    """One joint ANN baseline and one canonical MC, bound to their inputs."""

    config_sha256: str
    plan_sha256: str
    n_trials: int
    seed: int
    joint: Mapping[str, Any]
    mc: Any

    def take(
        self,
        config: Mapping[str, Any],
        plan: SyntheticJointMcPlan,
        *,
        n_trials: int,
        seed: int,
    ) -> tuple[dict[str, Any], Any]:
        """Return private copies after checking the caller's inputs match."""
        _require(
            config_sha256(config) == self.config_sha256
            and type(plan) is SyntheticJointMcPlan
            and _plan_digest(plan) == self.plan_sha256
            and n_trials == self.n_trials
            and seed == self.seed,
            "emitter inputs differ from the shared execution",
        )
        return deepcopy(dict(self.joint)), deepcopy(self.mc)


def execute_shared_joint_run(
    config: Mapping[str, Any],
    plan: SyntheticJointMcPlan,
    *,
    n_trials: int,
    seed: int,
) -> SharedJointExecution:
    """Run the joint baseline and the canonical MC exactly once."""
    _bounded(plan, n_trials, seed)
    frozen = deepcopy(dict(config))
    joint = execute_joint_ann(frozen, plan.request)
    mc = run_monte_carlo_analysis(
        base_config=frozen, n_trials=n_trials, seed=seed, ann_joint_plan=plan
    )
    _require(
        mc.iterations == n_trials
        and not mc.metadata["toy_fallback_count"]
        and not mc.metadata["evaluation_exception_count"],
        "incomplete canonical MC",
    )
    return SharedJointExecution(
        config_sha256(config), _plan_digest(plan), n_trials, seed, joint, mc
    )


@dataclass(frozen=True)
class HubHeightBindingRequest:
    """Explicit opt-in inputs for ``bind_hub_height_candidates``."""

    plan: HubHeightBindingPlan
    candidates: tuple[SyntheticHubHeightInput, ...]


@dataclass(frozen=True)
class ImportRiskReconciliationRequest:
    """Explicit opt-in inputs for ``reconcile_import_risk``."""

    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    approvals: Mapping[str, SyntheticApproval]
    plan: ImportRiskPlan
    bindings: tuple[ImportBinding, ...]


@dataclass(frozen=True)
class ProducerReconciliationRequest:
    """Explicit opt-in inputs for ``reconcile_bess_producers``."""

    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    approvals: Mapping[str, SyntheticApproval]
    plan: ProducerPlan
    mode: str = SYNTHETIC_ONLY
    coverage: CoveragePlan | None = None


@dataclass(frozen=True)
class SharedReconciliationRequest:
    """Opt-in bundle of one or more canonical ANN-C reconciliation producers."""

    hub_height_binding: HubHeightBindingRequest | None = None
    import_risk_reconciliation: ImportRiskReconciliationRequest | None = None
    producer_reconciliation: ProducerReconciliationRequest | None = None


def _json(data: Any) -> bytes:
    return (json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _reconciliation_payload(request: SharedReconciliationRequest) -> dict[str, Any]:
    _require(
        type(request) is SharedReconciliationRequest,
        "explicit SharedReconciliationRequest required",
    )
    _require(
        any(
            item is not None
            for item in (
                request.hub_height_binding,
                request.import_risk_reconciliation,
                request.producer_reconciliation,
            )
        ),
        "at least one reconciliation request required",
    )
    executed: list[str] = []
    results: dict[str, dict[str, Any]] = {}
    digests: dict[str, str] = {}

    if request.hub_height_binding is not None:
        hh = request.hub_height_binding
        _require(
            type(hh) is HubHeightBindingRequest,
            "explicit HubHeightBindingRequest required",
        )
        hh_res = bind_hub_height_candidates(hh.plan, hh.candidates)
        _require(hh_res.finance_eligible is False, "hub-height result not non-reliant")
        hh_summary = {
            "baseline_id": hh_res.plan.baseline_id,
            "price_basis_id": hh_res.plan.price_basis_id,
            "price_vintage": hh_res.plan.price_vintage.isoformat(),
            "evidence_grade": hh_res.report.evidence_grade,
            "complete": hh_res.report.complete,
            "optimum_selection_allowed": hh_res.report.optimum_selection_allowed,
            "feasible_candidate_ids": list(hh_res.report.feasible_candidate_ids),
            "failed_candidate_ids": list(hh_res.report.failed_candidate_ids),
            "blocked_candidate_ids": list(hh_res.report.blocked_candidate_ids),
            "candidate_line_hashes": {
                cid: [[lid, h] for lid, h in pairs]
                for cid, pairs in hh_res.candidate_line_hashes
            },
            "finance_eligible": hh_res.finance_eligible,
        }
        executed.append("hub_height_binding")
        results["hub_height_binding"] = hh_summary
        digests["hub_height_binding"] = sha256(_json(hh_summary)).hexdigest()

    if request.import_risk_reconciliation is not None:
        ir = request.import_risk_reconciliation
        _require(
            type(ir) is ImportRiskReconciliationRequest,
            "explicit ImportRiskReconciliationRequest required",
        )
        ir_res = reconcile_import_risk(
            ir.register,
            source_bytes=ir.source_bytes,
            approvals=ir.approvals,
            plan=ir.plan,
            bindings=ir.bindings,
        )
        _require(ir_res.finance_eligible is False, "import/risk result not non-reliant")
        ir_summary = {
            "register_sha256": ir_res.plan.register_sha256,
            "import_manifest_sha256": ir_res.imports.manifest_sha256,
            "risk_manifest_sha256": ir_res.risk.manifest_sha256,
            "invoice_count": len(ir_res.imports.rows),
            "risk_base_usd": str(ir_res.risk.base_usd),
            "risk_fixed_provision_usd": (
                None
                if ir_res.risk.fixed_provision_usd is None
                else str(ir_res.risk.fixed_provision_usd)
            ),
            "contingency_usd": ir_res.risk.canonical_contingency.contingency_usd,
            "native_costs": [
                [ledger.value, currency, str(amount)]
                for ledger, currency, amount in ir_res.native_costs
            ],
            "held_ids": list(ir_res.plan.held_ids),
            "finance_eligible": ir_res.finance_eligible,
        }
        executed.append("import_risk_reconciliation")
        results["import_risk_reconciliation"] = ir_summary
        digests["import_risk_reconciliation"] = sha256(_json(ir_summary)).hexdigest()

    if request.producer_reconciliation is not None:
        pr = request.producer_reconciliation
        _require(
            type(pr) is ProducerReconciliationRequest,
            "explicit ProducerReconciliationRequest required",
        )
        pr_res = reconcile_bess_producers(
            pr.register,
            source_bytes=pr.source_bytes,
            approvals=pr.approvals,
            plan=pr.plan,
            mode=pr.mode,
            coverage=pr.coverage,
        )
        _require(pr_res.finance_eligible is False, "producer result not non-reliant")
        pr_summary = {
            "register_sha256": pr_res.register_sha256,
            "allocation_manifest_sha256": pr_res.allocation.register_manifest_sha256,
            "escalation_manifest_sha256": pr_res.escalation.manifest_sha256,
            "allocation_line_count": len(pr_res.allocation.rows),
            "escalation_line_count": len(pr_res.escalation.rows),
            "native_cost_by_ledger_currency": [
                [ledger.value, currency, str(amount)]
                for ledger, currency, amount in pr_res.native_cost_by_ledger_currency
            ],
            "held_ids": list(pr_res.held_ids),
            "coverage_attached": pr_res.coverage is not None,
            "finance_eligible": pr_res.finance_eligible,
        }
        executed.append("producer_reconciliation")
        results["producer_reconciliation"] = pr_summary
        digests["producer_reconciliation"] = sha256(_json(pr_summary)).hexdigest()

    return {
        "schema": RECONCILIATIONS_SCHEMA,
        "synthetic_only": True,
        "finance_eligible": False,
        "hold_union": list(HOLD_UNION),
        "executed": executed,
        "results": results,
        "digests": digests,
    }


def execute_shared_reconciliations(
    request: SharedReconciliationRequest,
) -> dict[str, Any]:
    """Run requested canonical ANN-C reconciliations and return receipt with SHA-256."""
    payload = _reconciliation_payload(request)
    return {
        **payload,
        "reconciliations_sha256": sha256(_json(payload)).hexdigest(),
    }


def emit_shared_ann_c_run(
    config: Mapping[str, Any],
    plan: SyntheticJointMcPlan,
    out: Path,
    *,
    n_trials: int,
    seed: int,
    reconciliations: SharedReconciliationRequest | None = None,
) -> dict[str, Any]:
    """Emit both native bundles from one execution plus an invocation receipt.

    The caller must retain the returned ``receipt_sha256`` independently; the
    receipt file alone is not evidence of anything. Optional ``reconciliations``
    is default-off (``None``), keeping default outputs and receipts byte-identical.
    """
    from app.reports.ann_c_joint_emit import emit_joint_ann_report
    from app.reports.ann_c_lifecycle_emit import emit_lifecycle_accounting

    _require(not out.exists(), "fresh output directory required")
    rec_payload: dict[str, Any] | None = None
    rec_raw: bytes | None = None
    if reconciliations is not None:
        rec_payload = _reconciliation_payload(reconciliations)
        rec_raw = _json(rec_payload)
    shared = execute_shared_joint_run(config, plan, n_trials=n_trials, seed=seed)
    out.mkdir(parents=True)
    jr = emit_joint_ann_report(
        config, plan, out / JOINT_DIR, n_trials=n_trials, seed=seed, shared=shared
    )
    lr = emit_lifecycle_accounting(
        config, plan, out / LIFECYCLE_DIR, trials=n_trials, seed=seed, shared=shared
    )
    _require(
        jr["canonical_cohort_content_id"] == lr["cohort"],
        "bundles disagree on the MC cohort",
    )
    receipt: dict[str, Any] = {
        "schema": SCHEMA,
        "synthetic_only": True,
        "finance_eligible": False,
        "config_sha256": shared.config_sha256,
        "plan_sha256": shared.plan_sha256,
        "n_trials": n_trials,
        "seed": seed,
        "generated_at": shared.joint["plant_run_manifest"]["generated_at"],
        "joint": {
            "directory": JOINT_DIR,
            "receipt_sha256": jr["receipt_sha256"],
            "input_binding_sha256": jr["input_binding_sha256"],
            "cohort": jr["canonical_cohort_content_id"],
        },
        "lifecycle": {
            "directory": LIFECYCLE_DIR,
            "receipt_sha256": lr["receipt_sha256"],
            "source_binding_sha256": lr["source_binding_sha256"],
            "cohort": lr["cohort"],
        },
    }
    if rec_payload is not None and rec_raw is not None:
        (out / RECONCILIATIONS_RECEIPT).write_bytes(rec_raw)
        receipt["reconciliations"] = {
            "file": RECONCILIATIONS_RECEIPT,
            "schema": RECONCILIATIONS_SCHEMA,
            "finance_eligible": False,
            "hold_union": rec_payload["hold_union"],
            "executed": rec_payload["executed"],
            "digests": rec_payload["digests"],
            "reconciliations_sha256": sha256(rec_raw).hexdigest(),
        }
    raw = _json(receipt)
    (out / RECEIPT).write_bytes(raw)
    return {**receipt, "receipt_sha256": sha256(raw).hexdigest()}
