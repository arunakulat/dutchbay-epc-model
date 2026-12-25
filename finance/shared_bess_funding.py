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
from dataclasses import asdict, dataclass, replace
from datetime import date
from fractions import Fraction
from typing import Any, Literal, Mapping, Sequence

from analytics.feasibility_report_contract.assessment_scope import (
    resolved_config_sha256,
)
from analytics.grid.capabilities.shared_bess_ledger import ExternalEvent, allocate
from finance.bess_revenue import resolve_bess_specs
from finance.debt_v14 import _resolve_construction_periods
from finance.import_levies import (
    capex_uplift_lines_usd,
    has_taxes_indirect,
    resolve_indirect_taxes,
)


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


@dataclass(frozen=True)
class SettlementFX:
    """Positive dated LKR/USD settlement FX quote with source provenance."""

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
        try:
            numeric_rate = float(self.lkr_per_usd)
        except OverflowError as exc:
            raise ValueError("unrepresentable dated FX") from exc
        if not math.isfinite(numeric_rate):
            raise ValueError("nonfinite dated FX")
        if numeric_rate <= 0:
            raise ValueError("unrepresentable dated FX")

    def payload(self) -> dict[str, str]:
        """Serialize quote to a JSON-safe string mapping."""
        return {
            "date": self.day.isoformat(),
            "lkr_per_usd": str(self.lkr_per_usd),
            "source": self.source,
        }


def exact_fx(
    quotes: Sequence[SettlementFX], required: set[date]
) -> dict[date, SettlementFX]:
    """Index unique FX quotes by date and require exact coverage of ``required``."""
    result: dict[date, SettlementFX] = {}
    for q in quotes:
        if not isinstance(q, SettlementFX) or q.day in result:
            raise ValueError("duplicate or invalid dated FX")
        result[q.day] = q
    if set(result) != required:
        raise ValueError("dated FX must exactly cover foreign settlement dates")
    return result


@dataclass(frozen=True)
class CapitalComponent:
    """Tax classification and import fraction for one CAPEX settlement identity."""

    # One exact invoice identity; no inferred asset classification.
    settlement_identity: str
    wbs_key: str
    imported_fraction: Fraction
    tax_class: Literal["plant", "civil"]
    source_reference: str


@dataclass(frozen=True)
class SharedCapitalPlan:
    """Shared BESS close-dated CAPEX allocation plan across entities A and B."""

    asset_identity: str
    financial_close: SettlementFX
    events: tuple[ExternalEvent, ...]
    source: str
    declared_nonoverlap: bool
    depreciation_years: int
    components: tuple[CapitalComponent, ...] = ()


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
    if plan.components:
        return _allocate_component_capital(plan, ca, cb)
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
            or project.get("cod_month", 1) != 1  # arch01: only a 1 January start
            or project.get("cod_day", 1) != 1  # arch01: only a 1 January start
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
        # Canonical disclosure: import levies are already inside gross CAPEX.
        uses = {k: v for k, v in ledger["uses"].items() if k != "import_levies_usd"}
        levy = ledger["uses"].get("import_levies_usd", 0.0)
        sources = ledger["sources"]
        # Canonical public ledger rounds each line and total independently to cents.
        # Bound the residual by the sum of half-cent rounding errors, not a relative
        # tolerance that grows with project size.
        balance_bound = (len(uses) + len(sources)) * 0.005 + 1e-7
        total_bound = (len(uses) + 1) * 0.005 + 1e-7
        source_total_bound = (len(sources) + 1) * 0.005 + 1e-7
        if not 0 <= levy <= uses["capex_usd"]:
            raise ValueError("invalid levy of-which disclosure")
        if (
            not ledger["balanced"]
            or not math.isclose(
                math.fsum(sources.values()),
                ledger["sources_total_usd"],
                rel_tol=0,
                abs_tol=source_total_bound,
            )
            or not math.isclose(
                math.fsum(uses.values()),
                math.fsum(sources.values()),
                rel_tol=0,
                abs_tol=balance_bound,
            )
            or not math.isclose(
                math.fsum(uses.values()),
                ledger["uses_total_usd"],
                rel_tol=0,
                abs_tol=total_bound,
            )
        ):
            raise ValueError("unbalanced canonical funding")
        rows = build_annual_rows(cfg)
        records.append(
            {
                "uses": uses,
                "import_levies_in_capex_usd": levy,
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
        rel_tol=0,
        abs_tol=2 * balance_bound,
    ):
        raise ValueError("incremental funding does not balance")
    return {
        "basis": "full_project_financing_delta_not_dedicated_asset_loan",
        "original": old,
        "funded": new,
        "uses_delta_usd": uses_delta,
        "sources_delta_usd": sources_delta,
        "import_levies_in_capex_delta_usd": new["import_levies_in_capex_usd"]
        - old["import_levies_in_capex_usd"],
        "funding_rounding_residual_usd": math.fsum(uses_delta.values())
        - math.fsum(sources_delta.values()),
        "depreciation_delta_lkr": [
            b - a
            for a, b in zip(
                old["depreciation_lkr"], new["depreciation_lkr"], strict=True
            )
        ],
    }


def _allocate_component_capital(
    plan: SharedCapitalPlan, ca: dict[str, Any], cb: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Add close-priced WBS components; canonical levy and two-class tax resolution.

    Each SPV may have its own declared import/relief policy. Preserve its
    original aggregate plant/civil gross tax base, then add each new component
    at the applicable levy-inclusive basis. The weighted import fraction is
    mathematically equivalent to the sum of the component cascades because the
    canonical cascade is affine in imported and domestic cost. No new tax rate,
    exemption, allowance eligibility or dedicated loan is inferred.
    """
    import re

    from finance.cashflow_v14_tax import TaxConfig
    from finance.debt_v14 import _extract_capex_base_usd, _extract_capex_usd

    def number(value: Any, where: str) -> Fraction:
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{where}: nonnegative finite numeric amount required")
        return Fraction(str(value))

    def near(a: float, b: float, where: str) -> None:
        if not math.isclose(a, b, rel_tol=1e-11, abs_tol=1e-5):
            raise ValueError(f"{where}: canonical amount differs from component ledger")

    fx = plan.financial_close
    if any(
        e.kind != "capex" or e.settlement_date != fx.day or e.minor_units <= 0
        for e in plan.events
    ):
        raise ValueError("capital events must be positive CAPEX dated at common close")
    components = {}
    for c in plan.components:
        if (
            not isinstance(c, CapitalComponent)
            or not isinstance(c.settlement_identity, str)
            or c.settlement_identity in components
            or not isinstance(c.wbs_key, str)
            or not re.fullmatch(r"shared_bess_[a-z0-9_]+_usd", c.wbs_key)
            or not isinstance(c.imported_fraction, Fraction)
            or not 0 <= c.imported_fraction <= 1
            or c.tax_class not in ("plant", "civil")
            or not isinstance(c.source_reference, str)
            or not c.source_reference.strip()
        ):
            raise ValueError(
                "invalid or duplicate explicit shared component classification"
            )
        components[c.settlement_identity] = c
    allocations = allocate(plan.asset_identity, plan.events)
    if set(components) != {a.event.settlement_identity for a in allocations}:
        raise ValueError(
            "component classifications must exactly cover the capital invoices"
        )
    # Multiple invoices may belong to one WBS line only under identical tax/import classification.
    by_line: dict[str, tuple[str, Fraction]] = {}
    for c in components.values():
        classification = (c.tax_class, c.imported_fraction)
        if c.wbs_key in by_line and by_line[c.wbs_key] != classification:
            raise ValueError("conflicting component classification within WBS line")
        by_line[c.wbs_key] = classification

    rows = []
    amounts: dict[str, dict[str, Fraction]] = {"A": {}, "B": {}}
    for a in allocations:
        e = a.event
        c = components[e.settlement_identity]
        paid_a = round(a.a_minor_units)
        paid_b = e.minor_units - paid_a
        scale = fx.lkr_per_usd if e.currency == "USD" else Fraction(1)
        av, bv = paid_a * scale, paid_b * scale
        amounts["A"][e.settlement_identity] = av
        amounts["B"][e.settlement_identity] = bv
        rows.append(
            {
                **asdict(e),
                "settlement_date": e.settlement_date.isoformat(),
                "a_native_minor": paid_a,
                "b_native_minor": paid_b,
                "a_lkr_minor": str(av),
                "b_lkr_minor": str(bv),
                "wbs_key": c.wbs_key,
                "imported_fraction": str(c.imported_fraction),
                "tax_class": c.tax_class,
                "classification_source": c.source_reference,
            }
        )
    outputs = []
    details = {}
    for entity, cfg in zip(("A", "B"), (ca, cb), strict=True):
        cap = cfg.get("capex")
        tax = cfg.get("tax")
        project = cfg.get("project")
        spot = cfg.get("fx")
        if not all(isinstance(v, dict) for v in (cap, tax, project, spot)):
            raise ValueError("explicit WBS, tax, project and FX required")
        assert (
            isinstance(cap, dict)
            and isinstance(tax, dict)
            and isinstance(project, dict)
            and isinstance(spot, dict)
        )
        if any(not isinstance(k, str) or k != k.lower() for k in cap) or set(cap) - {
            "usd_total",
            "breakdown",
            "derive_from_breakdown",
            "cost_basis_year",
            "estimate_class",
            "capex_per_kw_usd",
        }:
            raise ValueError(
                "unsupported WBS pricing/contingency basis; close-priced numeric WBS required"
            )
        if cap.get("cost_basis_year", fx.day.year) != fx.day.year:
            raise ValueError("WBS cost basis must match financial-close year")
        if (
            "derive_from_breakdown" in cap
            and type(cap["derive_from_breakdown"]) is not bool
        ):
            raise ValueError("explicit boolean WBS authority required")
        if any(
            isinstance(cfg.get(s), Mapping)
            and any("capex" in str(k).lower() for k in cfg[s])
            for s in ("finance", "costs", "project")
        ) or any("capex" in str(k).lower() and k != "capex" for k in cfg):
            raise ValueError("ambiguous capital aliases")
        if resolve_bess_specs(cfg):
            raise ValueError("embedded storage overlaps shared capital")
        if (
            type(project.get("cod_year")) is not int
            or fx.day
            != date(project["cod_year"] - _resolve_construction_periods(cfg), 1, 1)
            or project.get("cod_month", 1) != 1  # arch01: only a 1 January start
            or project.get("cod_day", 1) != 1  # arch01: only a 1 January start
            or number(spot.get("start_lkr_per_usd"), "close FX") != fx.lkr_per_usd
        ):
            raise ValueError("WBS capital financial-close calendar/FX mismatch")
        base = number(cap.get("usd_total"), "pre-levy CAPEX")
        wbs = cap.get("breakdown")
        if (
            not isinstance(wbs, dict)
            or not wbs
            or any(
                not isinstance(k, str) or not re.fullmatch(r"[a-z0-9_]+_usd", k)
                for k in wbs
            )
        ):
            raise ValueError("explicit complete USD WBS required")
        if base <= 0 or sum(number(v, k) for k, v in wbs.items()) != base:
            raise ValueError("WBS must exactly reconcile to stated pre-levy total")
        if set(wbs) & set(by_line):
            raise ValueError("shared WBS line already present")
        if any(not isinstance(k, str) or k != k.lower() for k in tax):
            raise ValueError("canonical lowercase tax keys required")
        tc = TaxConfig.from_yaml(cfg)
        if (
            tc.plant_capex_share is None
            or tc.plant_depreciation_years is None
            or tc.civil_depreciation_years is None
            or tc.depreciation_method != "straight_line"
            or tc.depreciation_start_year != 1
            or tc.enhanced_allowance_applies
        ):
            raise ValueError(
                "explicit unenhanced canonical plant/civil tax bases required"
            )
        # Explicit tax-only base is pre-levy under the canonical engine contract.
        if "depreciable_capex_lkr" in tax and "dep_base_lkr" in tax:
            raise ValueError("ambiguous explicit tax base aliases")
        base_tax = number(
            tax.get(
                "depreciable_capex_lkr",
                tax.get("dep_base_lkr", float(base * fx.lkr_per_usd)),
            ),
            "pre-levy depreciable LKR",
        )
        if base_tax > base * fx.lkr_per_usd:
            raise ValueError("pre-levy depreciable base exceeds capital cost")
        indirect = resolve_indirect_taxes(cfg)
        if indirect is None or not isinstance(cfg.get("taxes_indirect"), dict):
            raise ValueError(
                "explicit canonical indirect-tax policy required (including zero rates)"
            )
        near(_extract_capex_base_usd(cfg), float(base), "original WBS")
        original_levies = capex_uplift_lines_usd(float(base), indirect)
        original_tax_gross = float(base_tax) + original_levies["total_usd"] * float(
            fx.lkr_per_usd
        )
        original_plant = original_tax_gross * tc.plant_capex_share
        plant_add = 0.0
        civil_add = 0.0
        added = Fraction(0)
        imported = Fraction(0)
        new_wbs: dict[str, Fraction] = {}
        component_rows: list[dict[str, Any]] = []
        for key, c in components.items():
            usd = amounts[entity][key] / (100 * fx.lkr_per_usd)
            added += usd
            imported += usd * c.imported_fraction
            new_wbs[c.wbs_key] = new_wbs.get(c.wbs_key, Fraction(0)) + usd
            levy = capex_uplift_lines_usd(
                float(usd),
                replace(indirect, import_share_pct=float(c.imported_fraction)),
            )
            gross = float(usd) + levy["total_usd"]
            tax_lkr = gross * float(fx.lkr_per_usd)
            if c.tax_class == "plant":
                plant_add += tax_lkr
            else:
                civil_add += tax_lkr
            component_rows.append(
                {
                    "settlement_identity": key,
                    "wbs_key": c.wbs_key,
                    "tax_class": c.tax_class,
                    "imported_fraction": str(c.imported_fraction),
                    "pre_levy_usd": str(usd),
                    "levies_usd": levy,
                    "gross_usd": gross,
                    "depreciable_lkr": tax_lkr,
                    "depreciation_years": (
                        tc.plant_depreciation_years
                        if c.tax_class == "plant"
                        else tc.civil_depreciation_years
                    ),
                }
            )
        new = copy.deepcopy(cfg)
        new["capex"]["breakdown"].update({k: float(v) for k, v in new_wbs.items()})
        new["capex"]["usd_total"] = float(base + added)
        if "capex_per_kw_usd" in cap:
            new["capex"]["capex_per_kw_usd"] = float(
                number(cap["capex_per_kw_usd"], "CAPEX per kW") * (base + added) / base
            )
        new["taxes_indirect"]["import_share_pct"] = float(
            (base * Fraction(str(indirect.import_share_pct)) + imported)
            / (base + added)
        )
        funded_indirect = resolve_indirect_taxes(new)
        assert funded_indirect is not None
        funded_levies = capex_uplift_lines_usd(float(base + added), funded_indirect)
        for line, v in original_levies.items():
            near(
                funded_levies[line] - v,
                math.fsum(r["levies_usd"][line] for r in component_rows),
                line,
            )
        gross_add = math.fsum(r["gross_usd"] for r in component_rows)
        near(
            _extract_capex_usd(new) - _extract_capex_usd(cfg),
            gross_add,
            "gross financed CAPEX",
        )
        new_tax_gross = original_tax_gross + plant_add + civil_add
        if new_tax_gross <= 0:
            raise ValueError("nonpositive funded tax base")
        new["tax"].pop("dep_base_lkr", None)
        # Explicit tax base excludes levies, which the canonical tax engine adds once.
        new["tax"]["depreciable_capex_lkr"] = float(base_tax + added * fx.lkr_per_usd)
        new["tax"]["plant_capex_share"] = (original_plant + plant_add) / new_tax_gross
        # Validate the resolved tax class lives did not change through pack resolution.
        new_tc = TaxConfig.from_yaml(new)
        if (new_tc.plant_depreciation_years, new_tc.civil_depreciation_years) != (
            tc.plant_depreciation_years,
            tc.civil_depreciation_years,
        ):
            raise ValueError("funded tax class life changed")
        details[entity] = {
            "components": component_rows,
            "pre_levy_delta_usd": str(added),
            "gross_delta_usd": gross_add,
            "original_levies_usd": original_levies,
            "funded_levies_usd": funded_levies,
            "plant_delta_lkr": plant_add,
            "civil_delta_lkr": civil_add,
            "plant_life": tc.plant_depreciation_years,
            "civil_life": tc.civil_depreciation_years,
            "original_plant_share": tc.plant_capex_share,
            "funded_plant_share": new["tax"]["plant_capex_share"],
            "original_import_share": indirect.import_share_pct,
            "funded_import_share": new["taxes_indirect"]["import_share_pct"],
        }
        outputs.append(new)
    sums = {k: sum(v.values(), Fraction(0)) for k, v in amounts.items()}
    result = {
        "schema": "shared-capital-wbs-v2",
        "authority": "declared_model_funding_not_authenticated",
        "asset_identity": plan.asset_identity,
        "source": plan.source,
        "financial_close": fx.payload(),
        "declared_nonoverlap": True,
        "events": rows,
        "allocation_lkr_minor": {
            "A": str(sums["A"]),
            "B": str(sums["B"]),
            "total": str(sum(sums.values())),
        },
        "parent_config_digests": [
            resolved_config_sha256(ca),
            resolved_config_sha256(cb),
        ],
        "funded_config_digests": [resolved_config_sha256(v) for v in outputs],
        "entities": details,
        "financing_attribution_policy": "signed full-project incremental sources/uses pro rata by component gross financed cost; not dedicated asset debt",
    }
    return outputs[0], outputs[1], {**result, "receipt_sha256": _digest(result)}


def reconcile_component_funding(
    allocation: Mapping[str, Any], funding: Mapping[str, Any]
) -> dict[str, Any]:
    """Conserve every signed canonical funding delta and verify class allowances."""
    output = {}
    for entity, detail in allocation["entities"].items():
        delta = funding[entity]
        if not math.isclose(
            delta["uses_delta_usd"]["capex_usd"],
            detail["gross_delta_usd"],
            rel_tol=0,
            abs_tol=0.010001,
        ):
            raise ValueError(
                "component gross CAPEX differs from canonical funding delta"
            )
        if not math.isclose(
            delta["import_levies_in_capex_delta_usd"],
            math.fsum(r["levies_usd"]["total_usd"] for r in detail["components"]),
            rel_tol=0,
            abs_tol=0.010001,
        ):
            raise ValueError(
                "component levy disclosure differs from canonical funding delta"
            )
        for i, actual in enumerate(delta["depreciation_delta_lkr"], 1):
            expected = (
                detail["plant_delta_lkr"] / detail["plant_life"]
                if i <= detail["plant_life"]
                else 0
            ) + (
                detail["civil_delta_lkr"] / detail["civil_life"]
                if i <= detail["civil_life"]
                else 0
            )
            if not math.isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-5):
                raise ValueError("canonical component depreciation delta mismatch")
        gross = [Fraction(str(r["gross_usd"])) for r in detail["components"]]
        total = sum(gross)
        if not total:
            if any(
                v != 0
                for basis in ("sources_delta_usd", "uses_delta_usd")
                for v in delta[basis].values()
            ):
                raise ValueError("zero shared allocation has nonzero funding delta")
            weights = [Fraction(0)] * len(gross)
        else:
            weights = [v / total for v in gross]
        rows = []
        for r, w in zip(detail["components"], weights, strict=True):
            rows.append(
                {
                    "settlement_identity": r["settlement_identity"],
                    "wbs_key": r["wbs_key"],
                    "gross_weight": str(w),
                    **{
                        basis: {
                            k: str(Fraction(str(v)) * w)
                            for k, v in delta[basis].items()
                        }
                        for basis in ("sources_delta_usd", "uses_delta_usd")
                    },
                }
            )
        for basis in ("sources_delta_usd", "uses_delta_usd"):
            for k, v in delta[basis].items():
                if sum(Fraction(r[basis][k]) for r in rows) != Fraction(str(v)):
                    raise ValueError(
                        "component attribution does not conserve funding line"
                    )
        output[entity] = rows
    return {"basis": allocation["financing_attribution_policy"], "entities": output}
