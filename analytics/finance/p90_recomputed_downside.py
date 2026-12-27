"""Recomputed P90 downside, reported beside the CFADS-ratio approximation (#1836).

A scenario's debt sizing applies its own downside factor to CFADS, and which factor that
is depends on the scenario (``finance.debt.sizing._maybe_autosolve_dscr``). With
``Financing_Terms.bind_downside`` it is ``_resolve_downside_ratio``'s factor (an explicit
``downside_cfads_factor``, else the P90/P50 energy ratio, else the flat factor) and that
case binds the gearing. Without it, the flat ``dscr_p99_downside_factor`` is used, and
only in the dual-DSCR capacity detail; it does not bind the gearing. Scenarios with no
DSCR sizing mode have no sizing downside at all. Whatever the factor, scaling CFADS by
one number is not the same as re-running the cash flow at P90 energy: fixed opex does
not fall with production, and tax, levies, reserves and FX make the response nonlinear.
This module measures the difference.

For a scenario that declares an ``expected_results`` P50/P90 pair it runs two cases
through the canonical gateway (:func:`analytics.evaluation_v14.evaluate_with_overrides`):

* the base case, unchanged, which fixes the committed debt (its service and fee);
* a P90 case: every billed capacity factor (the project headline and each generation
  technology in ``generation.technologies``) scaled by P90/P50, all else unchanged, so
  opex, tax, levies, the waterfall and reserves are recomputed by the engine.

Three scaled or recomputed CFADS series are then set against the base case's FIXED debt
service on the covenant basis
(:func:`analytics.mc.fixed_debt_coverage.fixed_debt_coverage_by_row`):

* ``sizing_downside``: base CFADS x the factor the scenario's own sizing used, read from
  the engine's published ``debt_result["dual_dscr"]`` (``downside_ratio`` and
  ``downside_source``), with whether it binds the gearing (the engine's
  ``binding_production_case``); ``None`` when the scenario has no DSCR sizing mode;
* ``ratio_method``: base CFADS x P90/P50, the energy-ratio approximation;
* ``recomputed``: the P90 case's CFADS, taxed on the committed debt's interest.

The minimum and average annual DSCR and the LLCR are reported for each, with the
recomputed case's difference from each approximation. Whether the recomputed P90 is
milder or harsher than a scenario's sizing downside depends on that scenario's factor;
the summary reports it per scenario and claims no general direction.

The recomputed case is taxed on the committed debt. The covenant CFADS the engine
publishes carries levered tax: the interest of the case's OWN debt is deducted. The P90
case sizes its own debt, which differs from the committed loan (smaller where the flat
factor applies, larger on a ``bind_downside`` scenario, whose P90 case declares P90 as
its P50 and so no longer binds). So its CFADS is rebuilt with the committed loan's
deductible interest (and interest paid, for withholding tax) in every operating year, by
the same cashflow builder the engine sizes on (:func:`finance.cashflow_v14.build_annual_rows`,
the call ``_size_debt_on_levered_cfads`` makes). Before it is used, the rebuild is
checked against the engine: the P90 case rebuilt with its OWN interest must reproduce the
engine's published covenant CFADS in every mapped year, or the run fails. The P90 case's
own-debt figure is also reported (``recomputed_own_debt_tax``), with the difference the
tax re-basing makes (``tax_rebase_effect``).

What it is not: it changes no sizing, no input and no KPI. It is a modelled one-year
exceedance on the scenario's own resource basis, not a lender P90 claim, and not the
``dscr_p90`` KPI. On a multi-technology scenario the declared P90 is the scenario's own
figure (on the hybrids here, the sum of the technologies' P90s, which is more severe than
a P90 of the combined output). Figures are annual only (no quarterly CFADS or
intra-year DSCR). Stated limit: a refinanced balloon falls outside the committed debt
service, as for the Monte Carlo stress (#1728 L-2).
"""

from __future__ import annotations

import copy
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from analytics.evaluation_v14 import evaluate_with_overrides, evaluated_scenario_config
from analytics.mc.fixed_debt_coverage import fixed_debt_coverage_by_row
from finance.cashflow_v14_utils import CAPACITY_FACTOR_PATHS
from finance.irr import npv
from finance.tech_types import is_storage_type
from wind_resource.resource_assurance import (
    is_screening_grade_resource,
    resolve_declared_yield_uncertainty,
)

LABEL = (
    "Modelled 1-year exceedance (P90) on the scenario's own resource basis, against the "
    "base case's committed debt and taxed on its interest. Not a lender P90 claim and not "
    "the dscr_p90 KPI. Annual figures only. Sizing, inputs and KPIs are unchanged "
    "(#1836)."
)


def _section(config: Mapping[str, Any], name: str) -> Optional[Mapping[str, Any]]:
    """A top-level section by case-insensitive name, or ``None``."""
    for key, value in config.items():
        if str(key).lower() == name.lower() and isinstance(value, Mapping):
            return value
    return None


def _positive(value: Any) -> Optional[float]:
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        return None
    out = float(value)
    return out if math.isfinite(out) and out > 0.0 else None


def p90_energy_ratio(config: Mapping[str, Any]) -> Optional[Tuple[float, float, float]]:
    """``(p50_gwh, p90_gwh, p90/p50)`` from ``expected_results``, or ``None`` without a pair."""
    er = _section(config, "expected_results") or {}
    p50 = _positive(er.get("net_aep_p50_gwh"))
    p90 = _positive(er.get("net_aep_p90_gwh"))
    if p50 is None or p90 is None:
        return None
    ratio = p90 / p50
    if ratio > 1.0:
        raise ValueError(
            f"net_aep_p90_gwh ({p90}) cannot exceed net_aep_p50_gwh ({p50}); "
            f"got P90/P50 ratio={ratio:.6g} > 1.0"
        )
    return p50, p90, ratio


def resolve_p90_basis(config: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """Resolve P50/P90 ratio from ``expected_results`` or explicit resource uncertainty.

    Preserves ``expected_results`` verbatim when both ``net_aep_p50_gwh`` and
    ``net_aep_p90_gwh`` are present. Otherwise delegates to
    :func:`wind_resource.resource_assurance.resolve_declared_yield_uncertainty` without
    inventing any fallback default; returns ``None`` when no net-AEP uncertainty exists.
    """
    pair = p90_energy_ratio(config)
    if pair is not None:
        p50, p90, ratio = pair
        return {
            "p50_gwh": p50,
            "p90_gwh": p90,
            "ratio": ratio,
            "source": "expected_results_p50_p90",
            "sigma_pct": None,
        }

    resolved = resolve_declared_yield_uncertainty(config)
    if resolved is None:
        return None
    source, sigma_pct, ratio = resolved
    if ratio > 1.0:
        raise ValueError(f"P90/P50 ratio must be <= 1.0; got {ratio:.6g}")
    er = _section(config, "expected_results") or {}
    p50_opt = _positive(er.get("net_aep_p50_gwh"))
    return {
        "p50_gwh": p50_opt,
        "p90_gwh": (p50_opt * ratio) if p50_opt is not None else None,
        "ratio": ratio,
        "source": source,
        "sigma_pct": sigma_pct,
    }


def p90_production_config(config: Mapping[str, Any], ratio: float) -> Dict[str, Any]:
    """A copy of ``config`` producing ``ratio`` x its billed energy, all else unchanged.

    Scales the capacity factor the engine bills off (the first present of
    ``finance.cashflow_v14_utils.CAPACITY_FACTOR_PATHS``, the engine's own resolution) and
    each generation technology's ``capacity_factor``, so the multi-technology
    reconciliation still holds. Storage blocks are not generation and are left alone.
    ``expected_results.net_aep_p50_gwh`` is set to the P90 energy, so the case declares
    the energy it bills.

    Raises:
        ValueError: When no billed capacity factor resolves.
    """
    if (
        isinstance(ratio, bool)
        or not math.isfinite(float(ratio))
        or not 0.0 < float(ratio) <= 1.0
    ):
        raise ValueError(
            f"P90/P50 ratio must be a finite scalar in (0.0, 1.0]; got {ratio!r}"
        )
    out: Dict[str, Any] = copy.deepcopy(dict(config))
    scaled = False
    for path in CAPACITY_FACTOR_PATHS:
        keys = (path,) if isinstance(path, str) else tuple(path)
        node: Any = out
        for key in keys[:-1]:
            node = node.get(key) if isinstance(node, dict) else None
        if isinstance(node, dict) and _positive(node.get(keys[-1])) is not None:
            node[keys[-1]] = float(node[keys[-1]]) * ratio
            scaled = True
            break
    if not scaled:
        raise ValueError("no billed capacity factor resolves; cannot build a P90 case")
    generation = out.get("generation")
    techs = generation.get("technologies") if isinstance(generation, dict) else None
    if isinstance(techs, dict):
        for block in techs.values():
            if not isinstance(block, dict) or is_storage_type(block.get("type")):
                continue
            if _positive(block.get("capacity_factor")) is not None:
                block["capacity_factor"] = float(block["capacity_factor"]) * ratio
    er = _section(out, "expected_results")
    if isinstance(er, dict) and _positive(er.get("net_aep_p90_gwh")) is not None:
        er["net_aep_p50_gwh"] = float(er["net_aep_p90_gwh"])
    return out


def _present_value(values: Sequence[float], rate: float) -> float:
    """Present value of ``values`` received at the end of periods 1, 2, ... (finance.irr)."""
    return float(npv(rate, [0.0, *values]))


def _llcr_discount_rate(config: Mapping[str, Any], debt: Mapping[str, Any]) -> float:
    """The engine's LLCR rate: a declared covenant rate, else the average debt rate."""
    fin = _section(config, "Financing_Terms") or {}
    cov = fin.get("covenants") if isinstance(fin.get("covenants"), Mapping) else {}
    declared = cov.get("llcr_discount_rate") if isinstance(cov, Mapping) else None
    if declared is not None:
        return float(declared)
    return float(debt.get("avg_debt_rate") or 0.0)


def _summary(rows: List[Tuple[int, float, float]]) -> Dict[str, Optional[float]]:
    dscr = [d for _, _, d in rows]
    return {
        "min_dscr": min(dscr) if dscr else None,
        "avg_dscr": sum(dscr) / len(dscr) if dscr else None,
    }


def _cfads_map(debt: Mapping[str, Any], scale: float = 1.0) -> Dict[str, Any]:
    """A debt-result view whose row CFADS is ``scale`` x the given case's."""
    return {
        "annual_row_debt_period_map": [
            {**dict(m), "cfads_usd": float(m["cfads_usd"]) * scale}
            for m in debt.get("annual_row_debt_period_map") or []
            if isinstance(m, Mapping) and m.get("cfads_usd") is not None
        ]
    }


def _llcr(
    rows_case: Dict[str, Any],
    base_debt: Mapping[str, Any],
    base_llcr: Optional[float],
    tenor: int,
    rate: float,
) -> Optional[float]:
    """LLCR of a case against the base debt: base LLCR x NPV(case) / NPV(base).

    Same tenor window, fee netting and discount rate as the engine's LLCR
    (``finance.debt.layer._coverage_ratios``), so the base principal cancels.
    """
    if base_llcr is None:
        return None
    fee_by_row: Dict[int, float] = {}
    fees = list(base_debt.get("senior_fee_usd") or [])
    for m in base_debt.get("annual_row_debt_period_map") or []:
        period = int(m["debt_period"])
        if 0 <= period < len(fees):
            fee_by_row[int(m["annual_row_index"])] = float(fees[period] or 0.0)

    def net(view: Mapping[str, Any]) -> List[float]:
        rows = sorted(
            (int(m["annual_row_index"]), float(m["cfads_usd"]))
            for m in view["annual_row_debt_period_map"]
        )
        return [c - fee_by_row.get(r, 0.0) for r, c in rows][:tenor]

    base_npv = _present_value(net(_cfads_map(base_debt)), rate)
    if tenor <= 0 or base_npv <= 0.0:
        return None
    return base_llcr * _present_value(net(rows_case), rate) / base_npv


def _difference(
    case: Mapping[str, Any], other: Mapping[str, Any]
) -> Dict[str, Optional[float]]:
    """``case - other`` for each covenant figure, ``None`` where either is missing."""
    out: Dict[str, Optional[float]] = {}
    for key in ("min_dscr", "avg_dscr", "llcr"):
        a, b = case.get(key), other.get(key)
        out[key] = float(a) - float(b) if a is not None and b is not None else None
    return out


def _sizing_downside(base_debt: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """The downside factor the scenario's own sizing used, as the engine published it.

    Read from ``debt_result["dual_dscr"]`` (``downside_ratio``, ``downside_source``), so
    no sizing rule is restated here. ``None`` when the scenario has no DSCR sizing mode
    (the engine publishes no detail) or the detail carries no factor.
    """
    detail = base_debt.get("dual_dscr")
    if not isinstance(detail, Mapping):
        return None
    factor = _positive(detail.get("downside_ratio"))
    if factor is None:
        return None
    return {
        "factor": factor,
        "source": detail.get("downside_source"),
        # The case that set the gearing, as the engine published it.
        "binds_gearing": detail.get("binding_production_case") == "P90",
    }


#: The enriched-row column a balloon's post-maturity interest is deducted from, per
#: ``tax.balloon_interest_tax_basis`` (the engine's ``_BALLOON_INTEREST_ROW_KEY``).
_BALLOON_INTEREST_ROW_KEY = {
    "paid": "balloon_interest_paid_usd",
    "accrued": "balloon_interest_accrued_usd",
}

#: Largest per-year gap, in USD, allowed between the engine's covenant CFADS and the
#: rebuild of the same case on its own interest before the run is refused.
REBUILD_TOLERANCE_USD = 1e-6


def _balloon_basis(config: Mapping[str, Any]) -> str:
    tax_keys = [k for k in config if isinstance(k, str) and k.lower() == "tax"]
    if len(tax_keys) > 1:
        raise ValueError("conflicting tax configuration keys")
    raw_tax = config[tax_keys[0]] if tax_keys else None
    if raw_tax is None:
        tax: Mapping[str, Any] = {}
    elif isinstance(raw_tax, Mapping):
        tax = raw_tax
    else:
        raise ValueError("invalid tax configuration")
    raw = tax.get("balloon_interest_tax_basis")
    if raw is None:
        return "paid"
    if not isinstance(raw, str):
        raise ValueError("unsupported balloon interest tax basis")
    basis = raw.strip().lower()
    if basis not in ("paid", "accrued", "none"):
        raise ValueError("unsupported balloon interest tax basis")
    return basis


def _interest_lkr(rows: Sequence[Mapping[str, Any]], basis: str) -> List[float]:
    """Translate explicit model USD-equivalent interest, not native obligations."""
    if basis not in ("paid", "accrued", "none"):
        raise ValueError("unsupported balloon interest tax basis")
    if isinstance(rows, (str, bytes)) or not rows:
        raise ValueError("missing P90 interest rows")
    key = _BALLOON_INTEREST_ROW_KEY.get(basis)
    out: List[float] = []
    for i, row in enumerate(rows, start=1):
        if not isinstance(row, Mapping):
            raise ValueError("invalid P90 interest row")
        raw_year = row.get("year")
        if (
            isinstance(raw_year, bool)
            or not isinstance(raw_year, (int, float))
            or not math.isfinite(float(raw_year))
            or not float(raw_year).is_integer()
            or int(raw_year) != i
        ):
            raise ValueError("invalid P90 interest operating-year identity")
        fields = ["interest_usd", "fx_rate"]
        if key is not None:
            fields.append(key)
        values: Dict[str, float] = {}
        for field in fields:
            raw = row.get(field)
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise ValueError(f"missing or invalid P90 interest field: {field}")
            value = float(raw)
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"invalid P90 interest field: {field}")
            values[field] = value
        fx = values["fx_rate"]
        if fx <= 0:
            raise ValueError("P90 interest FX must be positive")
        usd = values["interest_usd"] + (values[key] if key is not None else 0.0)
        lkr = usd * fx
        if not math.isfinite(lkr):
            raise ValueError("nonfinite P90 interest translation")
        out.append(lkr)
    return out


def _covenant_cfads_on_interest(
    config: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]
) -> List[float]:
    """Covenant (levered-tax) CFADS via the shared canonical seam (#2010).

    Delegates annual levered-tax reconstruction and quarterly ``month_adverse``
    aggregation to :func:`finance.cashflow_v14.build_covenant_cfads_on_interest`
    while verifying that the source rows' FX matches the evaluated P90 FX.
    """
    from finance.cashflow_v14 import (
        CovenantInterestInput,
        build_covenant_cfads_on_interest,
    )

    eval_cfg = evaluated_scenario_config(dict(config))
    deductible = _interest_lkr(rows, _balloon_basis(eval_cfg))
    paid = _interest_lkr(rows, "paid")
    inputs = [
        CovenantInterestInput(i, d, p)
        for i, (d, p) in enumerate(zip(deductible, paid, strict=True), start=1)
    ]
    rebuilt = build_covenant_cfads_on_interest(eval_cfg, inputs)
    # P90 changes production only. The source interest conversion and rebuilt
    # operating FX must still coincide; never silently freeze a changed FX basis.
    for source, target in zip(rows, rebuilt, strict=True):
        if not math.isclose(
            float(source["fx_rate"]), target.fx_rate, rel_tol=1e-12, abs_tol=1e-9
        ):
            raise ValueError("P90 source interest FX differs from evaluated FX")
    return [r.covenant_cfads_usd for r in rebuilt]


def _view_with_cfads(debt: Mapping[str, Any], cfads: Sequence[float]) -> Dict[str, Any]:
    """A debt-result view of ``debt``'s mapped rows carrying ``cfads`` by row index."""
    view = []
    for m in debt.get("annual_row_debt_period_map") or []:
        if not isinstance(m, Mapping) or m.get("cfads_usd") is None:
            continue
        row = int(m["annual_row_index"])
        if 0 <= row < len(cfads):
            view.append({**dict(m), "cfads_usd": float(cfads[row])})
    return {"annual_row_debt_period_map": view}


def _rebuild_matches_engine(
    debt: Mapping[str, Any], rebuilt: Sequence[float], case: str
) -> None:
    """Refuse the run unless ``rebuilt`` equals the engine's covenant CFADS for ``case``.

    Raises:
        RuntimeError: When a mapped year differs by more than ``REBUILD_TOLERANCE_USD``,
            or the engine maps no year.
    """
    published = _cfads_map(debt)["annual_row_debt_period_map"]
    if not published:
        raise RuntimeError(f"{case}: the engine publishes no covenant CFADS to check")
    for m in published:
        row = int(m["annual_row_index"])
        got = float(rebuilt[row]) if 0 <= row < len(rebuilt) else math.nan
        if not abs(got - float(m["cfads_usd"])) <= REBUILD_TOLERANCE_USD:
            raise RuntimeError(
                f"{case}: rebuilt covenant CFADS in row {row} is {got!r}, the engine's "
                f"is {float(m['cfads_usd'])!r}; the tax re-basing cannot be trusted"
            )


def _annual_rows(full: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    rows = full.get("annual_rows")
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, Mapping)]


def _debt_result(full: Mapping[str, Any]) -> Mapping[str, Any]:
    debt = full.get("debt_result")
    return debt if isinstance(debt, Mapping) else {}


def recomputed_p90_downside(config: Mapping[str, Any]) -> Dict[str, Any]:
    """The recomputed P90 downside beside the ratio method, for one scenario config."""
    try:
        basis = resolve_p90_basis(config)
    except ValueError as exc:
        return {"status": "unavailable", "reason": str(exc)}
    if basis is None:
        return {
            "status": "unavailable",
            "reason": (
                "no expected_results net_aep_p50_gwh / net_aep_p90_gwh pair "
                "and no declared resource uncertainty"
            ),
        }
    p50 = basis["p50_gwh"]
    p90 = basis["p90_gwh"]
    ratio = float(basis["ratio"])
    basis_source = str(basis["source"])
    sigma_pct = basis["sigma_pct"]
    screening_hold = is_screening_grade_resource(config)
    label = LABEL
    if basis_source != "expected_results_p50_p90":
        label = (
            f"{LABEL} Derived via normal exceedance (NormalDist().inv_cdf(0.90) "
            f"assuming a normal 1-year net-AEP uncertainty basis) from {basis_source} "
            f"(sigma={float(sigma_pct):.2f}%)."
        )
        if screening_hold:
            label = f"{label} SCREENING-GRADE / HOLD resource basis."
    base = evaluate_with_overrides(
        raw_config=dict(config), overrides={}, return_full_result=True
    )
    p90_config = p90_production_config(config, ratio)
    down = evaluate_with_overrides(
        raw_config=p90_config, overrides={}, return_full_result=True
    )
    base_debt = _debt_result(base)
    down_debt = _debt_result(down)
    base_rows = fixed_debt_coverage_by_row(base_debt, base_debt)
    if not base_rows:
        return {
            "status": "unavailable",
            "reason": "no complete base fixed-debt covenant coverage",
        }
    # The P90 case taxed on the committed debt's interest. The rebuild is first checked:
    # on the P90 case's own interest it must reproduce the engine's covenant CFADS.
    _rebuild_matches_engine(
        down_debt,
        _covenant_cfads_on_interest(p90_config, _annual_rows(down)),
        "P90 case",
    )
    rebased = _covenant_cfads_on_interest(p90_config, _annual_rows(base))
    ratio_view = _cfads_map(base_debt, ratio)
    down_view = _view_with_cfads(base_debt, rebased)
    own_view = _cfads_map(down_debt)
    ratio_rows = fixed_debt_coverage_by_row(base_debt, ratio_view)
    down_rows = fixed_debt_coverage_by_row(base_debt, down_view)
    own_rows_cov = fixed_debt_coverage_by_row(base_debt, own_view)
    expected_rows = {row for row, _, _ in base_rows}
    if any(
        {row for row, _, _ in rows} != expected_rows
        for rows in (ratio_rows, down_rows, own_rows_cov)
    ):
        return {
            "status": "unavailable",
            "reason": "incomplete fixed-debt covenant-year CFADS coverage",
        }
    tenor = int(base_debt.get("tenor_years") or 0)
    rate = _llcr_discount_rate(config, base_debt)
    raw_llcr = base_debt.get("llcr")
    base_llcr: Optional[float] = (
        float(raw_llcr)
        if raw_llcr is not None
        and not isinstance(raw_llcr, bool)
        and math.isfinite(float(raw_llcr))
        else None
    )
    sizing = _sizing_downside(base_debt)
    sizing_rows: Optional[List[Tuple[int, float, float]]] = None
    if sizing is not None:
        sizing_view = _cfads_map(base_debt, sizing["factor"])
        sizing_rows = fixed_debt_coverage_by_row(base_debt, sizing_view)
        if {row for row, _, _ in sizing_rows} != expected_rows:
            return {
                "status": "unavailable",
                "reason": "incomplete fixed-debt sizing downside coverage",
            }
        sizing.update(_summary(sizing_rows))
        sizing["llcr"] = _llcr(sizing_view, base_debt, base_llcr, tenor, rate)
    cases: Dict[str, Any] = {
        "base": {**_summary(base_rows), "llcr": base_llcr},
        "ratio_method": {
            **_summary(ratio_rows),
            "llcr": _llcr(ratio_view, base_debt, base_llcr, tenor, rate),
        },
        "recomputed": {
            **_summary(down_rows),
            "llcr": _llcr(down_view, base_debt, base_llcr, tenor, rate),
        },
        "recomputed_own_debt_tax": {
            **_summary(own_rows_cov),
            "llcr": _llcr(own_view, base_debt, base_llcr, tenor, rate),
        },
    }
    cases["sizing_downside"] = sizing
    by_row = {r: d for r, _, d in down_rows}
    by_row_ratio = {r: d for r, _, d in ratio_rows}
    by_row_sizing = {r: d for r, _, d in sizing_rows or []}
    payload: Dict[str, Any] = {
        "status": "ok",
        "label": label,
        "net_aep_p50_gwh": p50,
        "net_aep_p90_gwh": p90,
        "p90_over_p50": ratio,
        "llcr_discount_rate": rate,
        "cases": cases,
        "recomputed_minus_ratio": _difference(
            cases["recomputed"], cases["ratio_method"]
        ),
        "tax_rebase_effect": _difference(
            cases["recomputed"], cases["recomputed_own_debt_tax"]
        ),
        "recomputed_minus_sizing_downside": (
            _difference(cases["recomputed"], sizing) if sizing is not None else None
        ),
        "dscr_by_operating_year": [
            {
                "operating_year": r + 1,
                "base": d,
                "sizing_downside": by_row_sizing.get(r),
                "ratio_method": by_row_ratio.get(r),
                "recomputed": by_row.get(r),
            }
            for r, _, d in base_rows
        ],
    }
    if basis_source != "expected_results_p50_p90":
        payload["p90_basis_source"] = basis_source
        payload["p90_sigma_pct"] = sigma_pct
        payload["screening_grade_hold"] = screening_hold
    return payload


__all__ = [
    "LABEL",
    "p90_energy_ratio",
    "p90_production_config",
    "recomputed_p90_downside",
    "resolve_p90_basis",
]
