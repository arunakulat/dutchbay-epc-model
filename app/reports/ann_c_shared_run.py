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

from analytics.contracts.ann_c_joint_mc import SyntheticJointMcPlan
from analytics.contracts.ann_c_joint_mc import _digest as _plan_digest
from analytics.contracts.ann_c_joint_pipeline import execute_joint_ann
from analytics.mc.engine import run_monte_carlo_analysis
from analytics.run_manifest import config_sha256
from finance.ann_c_accounting_risk import SyntheticAccountingStress

SCHEMA = "dutchbay.ann_c.shared_run.v1"
RECEIPT = "shared_run.receipt.json"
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


def _json(data: Any) -> bytes:
    return (json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def emit_shared_ann_c_run(
    config: Mapping[str, Any],
    plan: SyntheticJointMcPlan,
    out: Path,
    *,
    n_trials: int,
    seed: int,
) -> dict[str, Any]:
    """Emit both native bundles from one execution plus an invocation receipt.

    The caller must retain the returned ``receipt_sha256`` independently; the
    receipt file alone is not evidence of anything.
    """
    from app.reports.ann_c_joint_emit import emit_joint_ann_report
    from app.reports.ann_c_lifecycle_emit import emit_lifecycle_accounting

    _require(not out.exists(), "fresh output directory required")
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
    receipt = {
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
    raw = _json(receipt)
    (out / RECEIPT).write_bytes(raw)
    return {**receipt, "receipt_sha256": sha256(raw).hexdigest()}
