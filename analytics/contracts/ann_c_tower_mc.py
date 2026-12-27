"""Bounded synthetic tower BoQ requests consumed by the canonical MC engine.

Only the pinned example_a fixture is admitted. Trial approvals are synthetic
derivations of an explicitly supplied fixture request, never project authority.
"""

from copy import deepcopy
from dataclasses import dataclass, replace
from decimal import Decimal
from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path
from typing import Any, Mapping

import yaml

from analytics.contracts.ann_c_cost import (
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_coverage import CoveragePlan
from analytics.contracts.ann_c_tower_boq import (
    TowerBoqInputs,
    TowerBoqRequest,
    execute_tower_boq,
    fixture_payload,
    prepare_tower_boq,
)
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.evaluation_v14 import merge_evaluation_overrides, resolved_trial_config
from analytics.run_manifest import config_sha256

FIXTURE_SHA256 = "bc4f21dbeae161d682c61b3105e650ddc725b73bd7ff1e4e77dc105446d77e29"
DRIVER = "ann_c_mc_fixture"
NAMES = (
    DRIVER + ".mass_multiplier",
    DRIVER + ".steel_rate_usd_per_t",
    "project.capacity_factor_pct",
    "fx.annual_depr",
)


@dataclass(frozen=True)
class SyntheticTowerMcPlan:
    """Candidate, synthetic replacement scope and four paired-driver bounds."""

    fixture_sha256: str
    base_config_sha256: str
    base_tower: TowerBoqRequest
    section_id: str
    replaced_tower_usd: int
    bounds: tuple[tuple[float, float], ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _fixture() -> dict[str, Any]:
    raw = (
        Path(__file__).resolve().parents[2] / "scenarios/example_a.yaml"
    ).read_bytes()
    if sha256(raw).hexdigest() != FIXTURE_SHA256:
        raise ValueError("pinned synthetic fixture source changed")
    cfg: dict[str, Any] = yaml.safe_load(raw)
    return cfg


def prepare_tower_mc_base(
    config: Mapping[str, Any], plan: SyntheticTowerMcPlan
) -> dict[str, Any]:
    """Admit exact fixture and generate the canonical MC parameter list."""
    if (
        type(plan) is not SyntheticTowerMcPlan
        or type(plan.base_tower) is not TowerBoqRequest
    ):
        raise ValueError("exact typed synthetic MC plan required")
    fixture = _fixture()
    if (
        plan.fixture_sha256 != FIXTURE_SHA256
        or config_sha256(config) != config_sha256(fixture)
        or plan.base_config_sha256 != config_sha256(config)
        or type(plan.replaced_tower_usd) is not int
        or not 0 < plan.replaced_tower_usd < fixture["capex"]["usd_total"]
        or type(plan.bounds) is not tuple
        or len(plan.bounds) != len(NAMES)
    ):
        raise ValueError(
            "MC plan requires exact synthetic fixture and replacement scope"
        )
    for pair, limits in zip(
        plan.bounds,
        ((0.1, 10.0), (1.0, 1000000.0), (1.0, 99.0), (0.0, 0.2)),
        strict=True,
    ):
        if (
            type(pair) is not tuple
            or len(pair) != 2
            or any(type(x) not in (float, int) or not isfinite(x) for x in pair)
            or not limits[0] <= pair[0] < pair[1] <= limits[1]
        ):
            raise ValueError("invalid synthetic MC driver bounds")
    base = execute_tower_boq(plan.base_tower)
    d = plan.base_tower.inputs.design
    r = plan.base_tower.inputs.rate
    if (
        base is None
        or base.finance_eligible is not False
        or base.coverage.finance_eligible is not False
        or r.currency != "USD"
        or type(plan.section_id) is not str
        or sum(s.section_id == plan.section_id for s in d.sections) != 1
    ):
        raise ValueError("approved USD synthetic tower section required")
    nominal = (
        1.0,
        float(r.rate_per_t),
        float(fixture["project"]["capacity_factor_pct"]),
        float(fixture["fx"]["annual_depr"]),
    )
    if any(
        not low <= v <= high
        for v, (low, high) in zip(nominal, plan.bounds, strict=True)
    ):
        raise ValueError("synthetic MC bounds must contain nominal fixture values")
    identity = config_sha256(
        {
            "fixture_sha256": FIXTURE_SHA256,
            "base_config_sha256": plan.base_config_sha256,
            "base_a01": base.register_sha256,
            "boq_sha256": base.prepared.source_sha256,
            "approval": plan.base_tower.approval.approval_id,
            "section_id": plan.section_id,
            "replacement": plan.replaced_tower_usd,
            "bounds": plan.bounds,
        }
    )
    out = deepcopy(fixture)
    out[DRIVER] = {
        "mass_multiplier": 1.0,
        "steel_rate_usd_per_t": nominal[1],
        "plan_sha256": identity,
    }
    out["monte_carlo"] = {
        "allow_toy_fallback": False,
        "parameters": [
            {
                "name": name,
                "low": low,
                "high": high,
                "source": "explicit synthetic-only fixture plan",
            }
            for name, (low, high) in zip(NAMES, plan.bounds, strict=True)
        ],
    }
    return out


def project_tower_mc_trial(
    base: Mapping[str, Any],
    overrides: Mapping[str, Any],
    plan: SyntheticTowerMcPlan,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Use canonical merge and actual per-draw BoQ/A01/A06, not a cost proxy."""
    from finance.debt_v14 import _extract_capex_base_usd

    cfg = merge_evaluation_overrides(base, overrides)
    expected = prepare_tower_mc_base(_fixture(), plan)
    if config_sha256(base) != config_sha256(expected):
        raise ValueError("synthetic MC base or plan changed")
    drivers = cfg[DRIVER]
    draws = (
        drivers["mass_multiplier"],
        drivers["steel_rate_usd_per_t"],
        cfg["project"]["capacity_factor_pct"],
        cfg["fx"]["annual_depr"],
    )
    if any(
        type(v) not in (int, float) or not isfinite(v) or not low <= v <= high
        for v, (low, high) in zip(draws, plan.bounds, strict=True)
    ):
        raise ValueError("synthetic MC draw outside declared bounds")
    # The only accepted perturbations are the four generated parameters.
    allowed = deepcopy(expected)
    allowed[DRIVER]["mass_multiplier"], allowed[DRIVER]["steel_rate_usd_per_t"] = draws[
        :2
    ]
    allowed["project"]["capacity_factor_pct"], allowed["fx"]["annual_depr"] = draws[2:]
    if config_sha256(cfg) != config_sha256(allowed):
        raise ValueError("unexpected synthetic MC override")
    multiplier, rate = (
        Decimal(str(v)).quantize(Decimal("0.000001")) for v in draws[:2]
    )
    i = plan.base_tower.inputs
    design = replace(
        i.design,
        sections=tuple(
            (
                replace(s, mass_each_t=s.mass_each_t * multiplier)
                if s.section_id == plan.section_id
                else s
            )
            for s in i.design.sections
        ),
    )
    price = replace(i.rate, rate_per_t=rate)
    sources: dict[str, bytes] = {}

    def pin(record: Any) -> str:
        payload = fixture_payload(record)
        key = sha256(payload).hexdigest()
        sources[key] = payload
        return key

    new_plan = replace(
        i.plan, design_sha256=pin(design), rate_sha256=pin(price), fx_sha256=pin(i.fx)
    )
    trial_inputs = TowerBoqInputs(new_plan, design, price, i.fx, sources)
    prepared = prepare_tower_boq(trial_inputs)
    line = prepared.register.lines[0]
    line_hash = line_sha256(line)
    approval = SyntheticApproval(
        plan.base_tower.approval.approval_id + ":synthetic-mc-derivation",
        line_hash,
        prepared.source_sha256,
    )
    admitted = validate_ann_c_register(
        prepared.register,
        source_bytes={prepared.source_sha256: prepared.source_bytes},
        approvals={line.line_id: approval},
    )
    assignments = tuple(
        replace(a, line_sha256=line_hash) for a in plan.base_tower.coverage.assignments
    )
    request = TowerBoqRequest(
        trial_inputs, approval, CoveragePlan(admitted.manifest_sha256, assignments)
    )
    receipt = execute_tower_boq(request)
    if (
        receipt is None
        or receipt.finance_eligible is not False
        or receipt.coverage.finance_eligible is not False
    ):
        raise ValueError("synthetic MC producer admission mismatch")
    old_total = _extract_capex_base_usd(dict(base))
    remainder = old_total - plan.replaced_tower_usd
    tower = receipt.pre_levy_capex_usd
    cfg["capex"] = {
        "derive_from_breakdown": True,
        "breakdown": {"other_fixture_usd": remainder, "tower_steel_usd": tower},
    }
    total = _extract_capex_base_usd(cfg)
    if not isclose(total, remainder + tower, rel_tol=0, abs_tol=1e-6):
        raise ValueError("synthetic MC cost replacement mismatch")
    # Same canonical resolver supplies temporary strict-schema compatibility mirror.
    cfg["capex"]["usd_total"] = total
    schedule = base["Financing_Terms"]["construction_schedule"]
    if not isclose(sum(schedule) * 1e6, old_total, rel_tol=0, abs_tol=1e-6):
        raise ValueError("synthetic MC construction schedule mismatch")
    cfg["Financing_Terms"]["construction_schedule"] = [
        v * (total / old_total) for v in schedule
    ]
    binding = {
        "schema": "dutchbay.ann_c.tower_mc_trial.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "plan_sha256": drivers["plan_sha256"],
        "candidate_id": i.plan.candidate_id,
        "sample": dict(zip(NAMES, draws, strict=True)),
        "realized_multiplier": str(multiplier),
        "realized_rate_usd_per_t": str(rate),
        "design_sha256": new_plan.design_sha256,
        "rate_sha256": new_plan.rate_sha256,
        "boq_sha256": receipt.prepared.source_sha256,
        "a01_manifest_sha256": receipt.register_sha256,
        "a06_sha256": config_sha256(
            {
                "claims": [
                    {
                        "line_id": c.line_id,
                        "line_sha256": c.line_sha256,
                        "consumer_id": c.consumer_id,
                        "currency": c.currency,
                        "amount_native": str(c.amount_native),
                    }
                    for c in receipt.coverage.claims
                ]
            }
        ),
        "line_sha256": line_hash,
        "mass_t": str(receipt.prepared.mass_t),
        "tower_usd": tower,
        "pre_levy_capex_usd": total,
    }
    cfg[DRIVER]["trial_binding"] = deepcopy(binding)
    return cfg, binding


def bind_tower_mc_trial(
    config: Mapping[str, Any],
    binding: Mapping[str, Any],
    out: Mapping[str, Any],
    index: int,
) -> dict[str, Any]:
    """Bind the actual evaluator manifest and numerical surfaces."""
    from finance.debt_v14 import _extract_capex_base_usd

    resolved = resolved_trial_config(config, {}, out)
    if (
        resolved[DRIVER]["trial_binding"] != binding
        or out["status"] != "success"
        or out["run_manifest"]["validation_mode"] != "strict"
        or not isclose(
            _extract_capex_base_usd(resolved),
            binding["pre_levy_capex_usd"],
            rel_tol=0,
            abs_tol=1e-6,
        )
    ):
        raise ValueError("synthetic MC run receipt mismatch")
    return {
        **dict(binding),
        "trial_index": index,
        "run_manifest": dict(out["run_manifest"]),
        "annual_rows_sha256": config_sha256({"annual_rows": out["annual_rows"]}),
        "kpis_sha256": config_sha256({"kpis": out["kpis"]}),
        "debt_result_sha256": config_sha256({"debt_result": out["debt_result"]}),
        "debt_usd": out["debt_result"]["debt_total"],
    }
