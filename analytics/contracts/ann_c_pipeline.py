"""Explicit synthetic tower BoQ integration at the canonical finance gateway.

This is a bounded, non-reliance fixture lane, not effective scenario admission.
"""

from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path
from typing import Any, Mapping

import yaml

from analytics.contracts.ann_c_cost import line_sha256
from analytics.contracts.ann_c_multi_pipeline import (
    SyntheticAnnMultiRequest,
    prepare_multi_config,
)
from analytics.contracts.ann_c_tower_boq import TowerBoqRequest, execute_tower_boq
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.run_manifest import config_sha256

FIXTURE_SHA256 = "bc4f21dbeae161d682c61b3105e650ddc725b73bd7ff1e4e77dc105446d77e29"
BINDING_KEY = "ann_c_synthetic_binding"


@dataclass(frozen=True)
class SyntheticAnnPipelineRequest:
    """Explicit fixture identity, replacement scope and admitted BoQ request."""

    fixture_sha256: str
    base_config_sha256: str
    replaced_tower_usd: int
    tower: TowerBoqRequest

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def prepare_synthetic_ann_config(
    config: Mapping[str, Any],
    request: SyntheticAnnPipelineRequest | SyntheticAnnMultiRequest,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Replace a declared tower fixture component once; refuse other scenarios."""
    from finance.debt_v14 import _extract_capex_base_usd

    if type(request) is SyntheticAnnMultiRequest:
        return prepare_multi_config(config, request)
    if type(request) is not SyntheticAnnPipelineRequest:
        raise ValueError("exact typed ANN synthetic request required")
    if BINDING_KEY in config:
        raise ValueError("pre-existing ANN binding is not an admissible input")
    raw = (
        Path(__file__).resolve().parents[2] / "scenarios/example_a.yaml"
    ).read_bytes()
    if (
        sha256(raw).hexdigest() != FIXTURE_SHA256
        or request.fixture_sha256 != FIXTURE_SHA256
    ):
        raise ValueError("pinned synthetic fixture source mismatch")
    fixture = yaml.safe_load(raw)
    digest = config_sha256(config)
    if digest != config_sha256(fixture) or request.base_config_sha256 != digest:
        raise ValueError(
            "ANN synthetic gateway requires exact unmodified example_a fixture"
        )
    if (
        type(request.replaced_tower_usd) is not int
        or not 0 < request.replaced_tower_usd < fixture["capex"]["usd_total"]
    ):
        raise ValueError("explicit positive replaced tower fixture amount required")
    receipt = execute_tower_boq(request.tower)
    if (
        receipt is None
        or receipt.finance_eligible is not False
        or receipt.coverage.finance_eligible is not False
    ):
        raise ValueError("synthetic-only BoQ receipt required")
    tower = receipt.pre_levy_capex_usd
    if not isfinite(tower) or tower <= 0 or receipt.annual_opex_usd != 0:
        raise ValueError("invalid tower cost producer output")
    old_total = _extract_capex_base_usd(dict(config))
    remainder = old_total - request.replaced_tower_usd
    out = deepcopy(dict(config))
    out["capex"] = {
        "derive_from_breakdown": True,
        "breakdown": {"other_fixture_usd": remainder, "tower_steel_usd": tower},
    }
    total = _extract_capex_base_usd(out)
    if not isclose(total, remainder + tower, abs_tol=1e-6, rel_tol=0):
        raise ValueError("canonical cost replacement mismatch")
    # Temporary compatibility with the existing strict scalar guard on the base
    # branch. The scalar is derived once from the same resolver, never authored.
    out["capex"]["usd_total"] = total
    old_schedule = config["Financing_Terms"]["construction_schedule"]
    if not isclose(sum(old_schedule) * 1e6, old_total, abs_tol=1e-6, rel_tol=0):
        raise ValueError("fixture construction schedule mismatch")
    out["Financing_Terms"]["construction_schedule"] = [
        amount * (total / old_total) for amount in old_schedule
    ]
    line = receipt.prepared.register.lines[0]
    binding = {
        "schema": "dutchbay.ann_c.synthetic_pipeline.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "fixture_sha256": FIXTURE_SHA256,
        "base_config_sha256": digest,
        "candidate_id": request.tower.inputs.plan.candidate_id,
        "design_sha256": request.tower.inputs.plan.design_sha256,
        "rate_sha256": request.tower.inputs.plan.rate_sha256,
        "fx_sha256": request.tower.inputs.plan.fx_sha256,
        "boq_sha256": receipt.prepared.source_sha256,
        "a01_manifest_sha256": receipt.register_sha256,
        "a06_claim_sha256": config_sha256(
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
        "line_sha256": line_sha256(line),
        "mass_t": str(receipt.prepared.mass_t),
        "replaced_tower_usd": request.replaced_tower_usd,
        "tower_usd": tower,
        "other_fixture_usd": remainder,
        "pre_levy_capex_usd": total,
    }
    out[BINDING_KEY] = deepcopy(binding)
    return out, binding


def bind_synthetic_ann_result(
    config: Mapping[str, Any], binding: Mapping[str, Any], result: Mapping[str, Any]
) -> dict[str, Any]:
    """Verify actual evaluated config and expose source-safe execution receipt."""
    from finance.debt_v14 import _extract_capex_base_usd

    manifest = result["run_manifest"]
    if (
        config.get(BINDING_KEY) != binding
        or manifest["config_sha256"] != config_sha256(config)
        or manifest["validation_mode"] != "strict"
        or result["status"] != "success"
        or not isclose(
            _extract_capex_base_usd(dict(config)),
            binding["pre_levy_capex_usd"],
            rel_tol=0,
            abs_tol=1e-6,
        )
    ):
        raise ValueError("ANN evaluated config or run receipt mismatch")
    if binding.get("schema") == "dutchbay.ann_c.synthetic_multi_pipeline.v1":
        rows = binding.get("lifecycle_rows", [])
        if rows:
            actual = result["annual_rows"]
            if len(rows) != len(actual) or any(
                r["year"] != a["year"]
                or not isclose(
                    r["capex_lkr"],
                    a["bess_augmentation_capex_lkr"],
                    rel_tol=1e-12,
                    abs_tol=0.01,
                )
                or not isclose(
                    r["revenue_lkr"], a["bess_revenue_lkr"], rel_tol=1e-12, abs_tol=0.01
                )
                for r, a in zip(rows, actual, strict=True)
            ):
                raise ValueError("ANN evaluated BESS lifecycle mismatch")
    return {
        **dict(binding),
        "run_manifest": dict(manifest),
        "annual_rows_sha256": config_sha256({"annual_rows": result["annual_rows"]}),
        "kpis_sha256": config_sha256({"kpis": result["kpis"]}),
        "debt_result_sha256": config_sha256({"debt_result": result["debt_result"]}),
    }
