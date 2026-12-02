"""Explicit shared CAPEX allocation and dated settlement FX, screening only.

The funded scenario is a copy. A single flat pre-levy CAPEX amount is augmented
once at the model financial-close FX, and the canonical model derives tax and
project-level financing. It is not evidence of title, tax eligibility, a
dedicated BESS loan, or an authenticated contractual settlement.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import date
from fractions import Fraction
from typing import Any, Mapping, Sequence

from analytics.feasibility_report_contract.assessment_scope import (
    resolved_config_sha256,
)
from analytics.grid.capabilities.shared_bess_ledger import ExternalEvent, allocate
from finance.bess_revenue import resolve_bess_specs
from finance.debt.terms import _resolve_construction_periods
from finance.import_levies import has_taxes_indirect


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


@dataclass(frozen=True)
class SettlementFX:
    day: date
    lkr_per_usd: Fraction
    source: str

    def __post_init__(self) -> None:
        if (
            type(self.day) is not date
            or not isinstance(self.lkr_per_usd, Fraction)
            or self.lkr_per_usd <= 0
            or not isinstance(self.source, str)
            or not self.source.strip()
        ):
            raise ValueError("explicit positive dated FX and source required")
        if not math.isfinite(float(self.lkr_per_usd)):
            raise ValueError("nonfinite dated FX")

    def payload(self) -> dict[str, str]:
        return {
            "date": self.day.isoformat(),
            "lkr_per_usd": str(self.lkr_per_usd),
            "source": self.source,
        }


def exact_fx(
    quotes: Sequence[SettlementFX], required: set[date]
) -> dict[date, SettlementFX]:
    result: dict[date, SettlementFX] = {}
    for q in quotes:
        if not isinstance(q, SettlementFX) or q.day in result:
            raise ValueError("duplicate or invalid dated FX")
        result[q.day] = q
    if set(result) != required:
        raise ValueError("dated FX must exactly cover foreign settlement dates")
    return result


@dataclass(frozen=True)
class SharedCapitalPlan:
    asset_identity: str
    financial_close: SettlementFX
    events: tuple[ExternalEvent, ...]
    source: str
    declared_nonoverlap: bool
    depreciation_years: int


def allocate_capital(
    plan: SharedCapitalPlan, ca: dict[str, Any], cb: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """One close-dated CAPEX ledger, both project cost/tax bases, no debt double count."""
    if (
        not isinstance(plan, SharedCapitalPlan)
        or plan.declared_nonoverlap is not True
        or not isinstance(plan.source, str)
        or not plan.source.strip()
        or not plan.events
        or type(plan.depreciation_years) is not int
        or plan.depreciation_years < 1
    ):
        raise ValueError(
            "explicit capital plan, depreciation life and nonoverlap required"
        )
    fx = plan.financial_close
    # Exact amounts in original minor units, then translate to LKR minor units
    # as rational values. Round each native invoice only once, before FX.
    if any(
        e.kind != "capex" or e.settlement_date != fx.day or e.minor_units <= 0
        for e in plan.events
    ):
        raise ValueError("capital events must be positive CAPEX dated at common close")
    allocations = allocate(plan.asset_identity, plan.events)
    sums = [Fraction(0), Fraction(0)]
    event_rows = []
    for a in allocations:
        e = a.event
        a_minor = round(a.a_minor_units)
        b_minor = e.minor_units - a_minor
        scale = fx.lkr_per_usd if e.currency == "USD" else Fraction(1)
        av = a_minor * scale
        bv = b_minor * scale
        sums[0] += av
        sums[1] += bv
        if av + bv != e.minor_units * scale:
            raise AssertionError("capital conversion conservation")
        event_rows.append(
            {
                **asdict(e),
                "settlement_date": e.settlement_date.isoformat(),
                "a_native_minor": a_minor,
                "b_native_minor": b_minor,
                "a_lkr_minor": str(av),
                "b_lkr_minor": str(bv),
            }
        )
    outputs = []
    for cfg, amount in zip((ca, cb), sums, strict=True):
        cap = cfg.get("capex")
        tax = cfg.get("tax")
        project = cfg.get("project")
        raw_fx = cfg.get("fx")
        if not all(isinstance(v, Mapping) for v in (cap, tax, project, raw_fx)):
            raise ValueError("explicit flat capex, tax, project and FX required")
        assert (
            isinstance(cap, Mapping)
            and isinstance(tax, Mapping)
            and isinstance(project, Mapping)
            and isinstance(raw_fx, Mapping)
        )
        if (
            set(cap) != {"usd_total"}
            or type(cap["usd_total"]) not in (float, int)
            or not math.isfinite(cap["usd_total"])
            or cap["usd_total"] <= 0
            or has_taxes_indirect(cfg)
            or resolve_bess_specs(cfg)
        ):
            raise ValueError("shared capital requires an unencumbered flat CAPEX basis")
        if any(
            isinstance(cfg.get(s), Mapping)
            and any("capex" in str(k).lower() for k in cfg[s])
            for s in ("finance", "costs", "project")
        ) or any("capex" in str(k).lower() and k != "capex" for k in cfg):
            raise ValueError("ambiguous capital aliases")
        if (
            any(
                k in tax
                for k in (
                    "depreciable_capex_lkr",
                    "dep_base_lkr",
                    "plant_capex_share",
                    "plant_depreciation_years",
                    "civil_depreciation_years",
                )
            )
            or tax.get("enhanced_allowance_applies") is not False
            or tax.get("depreciation_method") != "straight_line"
            or tax.get("depreciation_years") != plan.depreciation_years
            or tax.get("depreciation_start_year") != 1
        ):
            raise ValueError(
                "shared capital requires same explicit unenhanced straight-line tax life"
            )
        if (
            type(project.get("cod_year")) is not int
            or fx.day
            != date(project["cod_year"] - _resolve_construction_periods(cfg), 1, 1)
            or project.get("cod_month", 1) != 1
            or project.get("cod_day", 1) != 1
        ):
            raise ValueError(
                "capital plan does not align with model financial-close calendar"
            )
        if (
            type(raw_fx.get("start_lkr_per_usd")) not in (float, int)
            or Fraction(str(raw_fx["start_lkr_per_usd"])) != fx.lkr_per_usd
        ):
            raise ValueError("capital and model financial-close FX disagree")
        increment = amount / (100 * fx.lkr_per_usd)
        new = copy.deepcopy(cfg)
        new["capex"]["usd_total"] = float(Fraction(str(cap["usd_total"])) + increment)
        # Canonical tax base derives from augmented capex and the same close FX.
        # Freeze close FX for this scope; variable close FX would reprice historical costs.
        if not math.isfinite(new["capex"]["usd_total"]):
            raise ValueError("capital amount overflow")
        outputs.append(new)
    result = {
        "schema": "shared-capital-close-v1",
        "authority": "declared_model_funding_not_authenticated",
        "asset_identity": plan.asset_identity,
        "source": plan.source,
        "financial_close": fx.payload(),
        "depreciation_years": plan.depreciation_years,
        "declared_nonoverlap": True,
        "events": event_rows,
        "allocation_lkr_minor": {
            "A": str(sums[0]),
            "B": str(sums[1]),
            "total": str(sum(sums)),
        },
        "parent_config_digests": [
            resolved_config_sha256(ca),
            resolved_config_sha256(cb),
        ],
        "funded_config_digests": [resolved_config_sha256(v) for v in outputs],
    }
    return outputs[0], outputs[1], {**result, "receipt_sha256": _digest(result)}


def canonical_funding_delta(
    original: dict[str, Any], funded: dict[str, Any]
) -> dict[str, Any]:
    """Reconcile full-project sources/uses and depreciation; not asset-specific debt."""
    from analytics.evaluation_v14 import evaluate_with_overrides
    from finance.cashflow_v14 import build_annual_rows

    records = []
    for cfg in (original, funded):
        full: dict[str, Any] = evaluate_with_overrides(
            raw_config=cfg, overrides={}, return_full_result=True
        )
        ledger = full["debt_result"]["funding"]["sources_and_uses"]
        uses = ledger["uses"]
        sources = ledger["sources"]
        if (
            not ledger["balanced"]
            or not math.isclose(
                math.fsum(uses.values()),
                math.fsum(sources.values()),
                rel_tol=1e-10,
                abs_tol=1e-5,
            )
            or not math.isclose(
                math.fsum(uses.values()),
                ledger["uses_total_usd"],
                rel_tol=1e-10,
                abs_tol=1e-5,
            )
        ):
            raise ValueError("unbalanced canonical funding")
        rows = build_annual_rows(cfg)
        records.append(
            {
                "uses": uses,
                "sources": sources,
                "total_uses_usd": ledger["uses_total_usd"],
                "depreciation_lkr": [r["total_depreciation_lkr"] for r in rows],
            }
        )
    old, new = records
    if set(old["uses"]) != set(new["uses"]) or set(old["sources"]) != set(
        new["sources"]
    ):
        raise ValueError("funding ledger schema changed")
    uses_delta = {k: new["uses"][k] - v for k, v in old["uses"].items()}
    sources_delta = {k: new["sources"][k] - v for k, v in old["sources"].items()}
    if not math.isclose(
        math.fsum(uses_delta.values()),
        math.fsum(sources_delta.values()),
        rel_tol=1e-10,
        abs_tol=1e-5,
    ):
        raise ValueError("incremental funding does not balance")
    return {
        "basis": "full_project_financing_delta_not_dedicated_asset_loan",
        "original": old,
        "funded": new,
        "uses_delta_usd": uses_delta,
        "sources_delta_usd": sources_delta,
        "depreciation_delta_lkr": [
            b - a
            for a, b in zip(
                old["depreciation_lkr"], new["depreciation_lkr"], strict=True
            )
        ],
    }
