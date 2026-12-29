#!/usr/bin/env python3
"""
analytics.core.metrics
======================

Canonical v14 KPI computation engine.

This module is the single source of truth for all scenario-level KPI aggregation:
- Project NPV/IRR (via finance.irr singleton - R7 compliance)
- DSCR statistics (min/max/mean/median)
- Equity performance metrics (IRR, MOIC, DPI)
- CFADS aggregates (total, mean, final year)
- Lender KPIs (avg_dscr, llcr, plcr, equity_irr)
"""

from __future__ import annotations

import logging
import math
import numbers
from statistics import median
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence

from finance.irr import approx_project_irr, project_npv_from_cfads

logger = logging.getLogger(__name__)

#: Where every scenario declares its project discount rate (#1429). There is no code
#: default: the rate is a project input, so a scenario that omits it is refused at v14
#: pre-flight rather than discounted at a figure nobody chose for that site.
PROJECT_DISCOUNT_RATE_PATH = "returns.project_discount_rate"


def resolve_project_discount_rate(config: Optional[Mapping[str, Any]]) -> float:
    """Return the scenario's declared project discount rate, or refuse (#1429).

    Reads ``returns.project_discount_rate`` as a fraction (0.10 for 10%). The value
    must be a finite number in ``[0, 1)``; a missing, null, boolean, non-numeric or
    out-of-range value raises ``ValueError`` naming the path. v14 pre-flight
    (``analytics.schema_guard``) and the pipeline both call this, so they cannot
    disagree about what is accepted.
    """
    returns = config.get("returns") if isinstance(config, Mapping) else None
    value = (
        returns.get("project_discount_rate") if isinstance(returns, Mapping) else None
    )
    if value is None:
        raise ValueError(
            f"{PROJECT_DISCOUNT_RATE_PATH} is required: declare the project discount "
            "rate as a fraction (e.g. 0.10); there is no code default (#1429)"
        )
    if isinstance(value, bool):
        raise ValueError(
            f"{PROJECT_DISCOUNT_RATE_PATH} must be a number, not a boolean: {value!r}"
        )
    try:
        rate = float(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"{PROJECT_DISCOUNT_RATE_PATH} must be a number: {value!r}"
        ) from None
    if not math.isfinite(rate) or not 0.0 <= rate < 1.0:
        raise ValueError(
            f"{PROJECT_DISCOUNT_RATE_PATH} must be a finite fraction in [0, 1): {value!r}"
        )
    return rate


#: ``project_irr_status`` vocabulary (#1494). The status says which of three different
#: statements a ``project_irr`` value makes, so a consumer never has to guess from the
#: number alone.
#:
#: - ``computed``: a finite rate solved the project cashflows (a genuine 0.0 included).
#: - ``undefined``: the solver ran and returned no rate, or raised. ``project_irr`` and
#:   ``irr`` are ``None``. This is "unresolved by ``finance.irr.approx_project_irr``",
#:   not proof that no root exists: the solver needs the NPV to change sign between the
#:   ends of its search range, so it also returns no rate for a root above that range,
#:   and for cashflows that change sign more than once and so have several roots (CFADS
#:   that turn negative late in life, for example).
#: - ``not_computed``: the inputs needed to attempt a solve (CFADS and capex) were absent.
#:   ``project_irr`` keeps its 0.0 API-stability default, which this status marks as a
#:   placeholder rather than a result.
PROJECT_IRR_COMPUTED = "computed"
PROJECT_IRR_UNDEFINED = "undefined"
PROJECT_IRR_NOT_COMPUTED = "not_computed"

#: Status vocabulary for ``kpi_statuses`` entries attached only when a KPI
#: cannot be computed or is undefined (#2914). Omitted when all KPIs compute so
#: the canonical 43-KPI lender vector stays unchanged.
KPI_UNDEFINED = "undefined"
KPI_NOT_COMPUTED = "not_computed"


def _summary_stats(values: Iterable[float]) -> Dict[str, float]:
    """Return robust statistics for a numeric series."""
    cleaned = [
        float(v)
        for v in values
        if v is not None
        and not isinstance(v, bool)
        and type(v).__name__ not in ("bool", "bool_")
        and isinstance(v, (int, float))
        and math.isfinite(v)
    ]
    if not cleaned:
        return {
            "n": 0.0,
            "mean": 0.0,
            "std": 0.0,
            "min": 0.0,
            "p10": 0.0,
            "median": 0.0,
            "p90": 0.0,
            "max": 0.0,
        }

    cleaned.sort()
    n = len(cleaned)
    mu = sum(cleaned) / n
    sd = math.sqrt(sum((x - mu) ** 2 for x in cleaned) / n) if n > 1 else 0.0

    def _percentile(sorted_vals: list[float], q: float) -> float:
        # Linear interpolation between order statistics (the same convention
        # statistics.median uses), so the bundle is internally consistent: a p50
        # from this helper equals the reported `median`. The previous nearest-rank
        # rounding gave p50 != median for even-length series (a latent footgun the
        # moment any p50 were surfaced).
        if not sorted_vals:
            return 0.0
        if q <= 0:
            return sorted_vals[0]
        if q >= 1:
            return sorted_vals[-1]
        pos = q * (len(sorted_vals) - 1)
        lo = math.floor(pos)
        hi = math.ceil(pos)
        if lo == hi:
            return sorted_vals[int(lo)]
        frac = pos - lo
        return sorted_vals[int(lo)] * (1.0 - frac) + sorted_vals[int(hi)] * frac

    return {
        "n": float(n),
        "mean": mu,
        "std": sd,
        "min": cleaned[0],
        "p10": _percentile(cleaned, 0.10),
        "median": median(cleaned),
        "p90": _percentile(cleaned, 0.90),
        "max": cleaned[-1],
    }


def _clean_dscr_series(raw: Optional[Sequence[Any]]) -> Sequence[float]:
    """Clean DSCR series: drop only None and non-finite (inf/nan) values.

    A FINITE DSCR of 0.0 (CFADS == 0 against live debt service) or negative (CFADS
    negative) is a REAL total-coverage BREACH and is RETAINED — it is not a missing/inf
    sentinel. Previously finite values <= 0.0 were filtered, which conflated a genuine
    breach with the undefined sentinel and let the KPI-surface min_dscr optimistically
    DISAGREE with the debt engine's authoritative min (finance/debt_v14._clean_public_dscr_series,
    which already retains finite <= 0.0). The two cleaners must use the same contract so the
    lender-facing min_dscr cannot hide a breach year (it also feeds the optimizer floor and
    the DSCR VaR/CVaR tail).
    """
    if not raw:
        return []
    out: list[float] = []
    for v in raw:
        if v is None or isinstance(v, bool) or type(v).__name__ in ("bool", "bool_"):
            continue
        try:
            x = float(v)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(x):
            continue
        out.append(x)
    return out


def _lookup_case_insensitive(mapping: Mapping[str, Any], key: str) -> Any:
    if key in mapping:
        return mapping[key]
    key_lower = key.lower()
    for existing_key, value in mapping.items():
        if str(existing_key).lower() == key_lower:
            return value
    return None


def _section_case_insensitive(
    config: Mapping[str, Any], key: str
) -> Mapping[str, Any] | None:
    value = _lookup_case_insensitive(config, key)
    return value if isinstance(value, Mapping) else None


def _derive_scenario_name(config: Optional[Mapping[str, Any]]) -> str:
    """Extract scenario name from config using exact/case-insensitive keys."""
    if not config:
        return ""
    for key in ("scenario_name", "name", "id"):
        value = _lookup_case_insensitive(config, key)
        if value is not None:
            return str(value)
    meta = _section_case_insensitive(config, "meta")
    if meta:
        for key in ("scenario_name", "name", "id"):
            value = _lookup_case_insensitive(meta, key)
            if value is not None:
                return str(value)
    project = _section_case_insensitive(config, "project")
    if project:
        value = _lookup_case_insensitive(project, "name")
        if value is not None:
            return str(value)
    return ""


def _derive_capex_usd(config: Optional[Mapping[str, Any]]) -> float:
    """Extract total CAPEX from canonical, legacy, or compact lender schemas.

    When ``capex.derive_from_breakdown`` is set, the capex is the bottom-up breakdown
    sum (recomputed via the AACE QRA contingency when ``contingency.method == 'qra'``).
    This MUST match the basis the debt engine sizes on, so we delegate to the single
    resolver ``finance.debt_v14._extract_capex_usd`` rather than reading the flat
    ``usd_total`` here — otherwise the NPV/IRR capex base could silently diverge from the
    debt capex base (up to the 0.5% breakdown tolerance, or the full QRA delta). #738
    extends the same delegation to any config declaring a ``taxes_indirect:`` block, so
    the NPV base is the identical LEVY-INCLUSIVE gross the debt engine sizes on. The flat
    ``usd_total`` path below is unchanged for scenarios that do neither (levy-free flat
    configs), so they stay byte-identical.
    """
    if not config:
        return 0.0

    from finance.capex_price_basis import refuse_unapplied_price_basis
    from finance.native_cost_inputs import normalize_native_capex

    config = normalize_native_capex(config)
    refuse_unapplied_price_basis(config, "the KPI capex resolver")
    from finance.bess_project_economics import has_folded_bess_capex
    from finance.import_levies import has_taxes_indirect

    capex_section = _section_case_insensitive(config, "capex")
    if (
        (
            capex_section
            and _lookup_case_insensitive(capex_section, "derive_from_breakdown")
        )
        or has_taxes_indirect(config)
        or has_folded_bess_capex(config)
    ):
        from finance.debt_v14 import _extract_capex_usd as _resolve_capex_bottom_up

        return float(_resolve_capex_bottom_up(dict(config)))

    section_candidates = [
        ("finance", ("capex_total_usd", "capex_usd")),
        ("capex", ("usd_total", "capex_total_usd", "total_capex_usd", "total_capex")),
        ("costs", ("capex_total_usd", "capex_usd", "total_capex_usd", "total_capex")),
    ]
    for section_name, keys in section_candidates:
        section = _section_case_insensitive(config, section_name)
        if not section:
            continue
        for key in keys:
            value = _lookup_case_insensitive(section, key)
            if value is None:
                continue
            try:
                return float(value)
            except (TypeError, ValueError):
                continue

    for key in ("capex_usd_total", "capex_total_usd", "total_capex_usd"):
        value = _lookup_case_insensitive(config, key)
        if value is None:
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue

    return 0.0


def _is_bool_scalar(value: Any) -> bool:
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _coerce_optional_finite_float(value: Any) -> Optional[float]:
    """Return a finite float, or ``None`` for ``None``/bool/non-numeric/non-finite."""
    if value is None or _is_bool_scalar(value):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _require_finite_non_bool(value: Any, *, context: str) -> float:
    if value is None or _is_bool_scalar(value) or not isinstance(value, numbers.Real):
        raise ValueError(f"{context} must be a finite numeric value, got {value!r}")
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"{context} must be finite, got {value!r}")
    return parsed


def _require_positive_fx_rate(value: Any, *, context: str) -> float:
    rate = _require_finite_non_bool(value, context=context)
    if rate <= 0.0:
        raise ValueError(
            f"{context} must be a finite positive FX rate (> 0), got {value!r}"
        )
    return rate


def _derive_cfads_series(
    annual_rows: Optional[Sequence[Mapping[str, Any]]],
) -> list[float]:
    """Extract CFADS series in USD, failing closed on missing/invalid FX during LKR->USD conversion."""
    if not annual_rows:
        return []

    out: list[float] = []
    for idx, row in enumerate(annual_rows):
        if "cfads_usd" in row and row["cfads_usd"] is not None:
            out.append(
                _require_finite_non_bool(
                    row["cfads_usd"], context=f"annual_rows[{idx}]['cfads_usd']"
                )
            )
            continue

        cfads_lkr = row.get("cfads_final_lkr")
        if cfads_lkr is None:
            cfads_lkr = row.get("cfads_lkr")
        if cfads_lkr is None:
            cfads_lkr = row.get("cfads")

        has_fx_key = "fx_rate" in row or "start_lkr_per_usd" in row
        raw_fx = (
            row["fx_rate"]
            if "fx_rate" in row and row["fx_rate"] is not None
            else row.get("start_lkr_per_usd")
        )

        if cfads_lkr is None:
            if has_fx_key:
                _require_positive_fx_rate(raw_fx, context=f"annual_rows[{idx}] FX rate")
            out.append(0.0)
            continue

        lkr_val = _require_finite_non_bool(
            cfads_lkr, context=f"annual_rows[{idx}] LKR CFADS"
        )
        fx_val = _require_positive_fx_rate(
            raw_fx,
            context=f"annual_rows[{idx}] FX rate for LKR->USD CFADS conversion",
        )
        out.append(lkr_val / fx_val)
    return out


def calculate_scenario_kpis(
    *,
    config: Optional[Mapping[str, Any]] = None,
    annual_rows: Optional[Sequence[Mapping[str, Any]]] = None,
    debt_result: Optional[Mapping[str, Any]] = None,
    discount_rate: Optional[float] = None,
    prudential_rate: Optional[float] = None,
    cfads_series_usd: Optional[Sequence[float]] = None,
    valuation: Optional[Mapping[str, Any]] = None,
    scenario_name: Optional[str] = None,
    wacc_is_real: Optional[bool] = None,
    wacc_label: Optional[str] = None,
    defer_equity_irr: bool = False,
) -> Dict[str, Any]:
    """Canonical v14 KPI computation surface.

    ``wacc_is_real`` / ``wacc_label`` describe the discount basis. The pipeline
    passes the resolved truth (whether the build-up WACC actually drove the
    project discount); when omitted they are derived from ``config['wacc']``
    (config-first, ARCH-01), so standalone callers stay correct too.

    ``discount_rate`` is the rate the caller resolved (the pipeline passes the
    driving WACC or the declared rate). When it is omitted the rate comes from
    ``config['returns']['project_discount_rate']``; with neither, the call raises
    ``ValueError`` instead of assuming a rate (#1429).
    """
    drate = (
        float(discount_rate)
        if discount_rate is not None
        else resolve_project_discount_rate(config)
    )
    capex_total = _derive_capex_usd(config)

    if cfads_series_usd:
        cfads = [float(x) for x in cfads_series_usd]
    else:
        cfads = [float(x) for x in _derive_cfads_series(annual_rows)]

    if scenario_name is None:
        scenario_name = _derive_scenario_name(config)

    total_cfads = float(sum(cfads)) if cfads else 0.0
    final_cfads = float(cfads[-1]) if cfads else 0.0
    mean_cfads = float(total_cfads / len(cfads)) if cfads else 0.0

    result: Dict[str, Any] = {
        "scenario_name": scenario_name,
        "total_cfads_usd": total_cfads,
        "final_cfads_usd": final_cfads,
        "mean_operational_cfads_usd": mean_cfads,
    }

    raw_dscr: Sequence[Any] = []
    max_debt_usd: Optional[float] = None
    final_debt_usd: Optional[float] = None
    total_idc_usd: Optional[float] = None

    if debt_result:
        series = debt_result.get("dscr_series")
        raw_dscr = series if isinstance(series, Sequence) else []
        for source_key, target_name in (
            ("max_debt_usd", "max_debt_usd"),
            ("debt_total", "max_debt_usd"),
            ("final_debt_usd", "final_debt_usd"),
            ("total_idc_usd", "total_idc_usd"),
            ("total_idc", "total_idc_usd"),
        ):
            value = debt_result.get(source_key)
            if value is None:
                continue
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                continue
            if target_name == "max_debt_usd" and max_debt_usd is None:
                max_debt_usd = numeric
            elif target_name == "final_debt_usd" and final_debt_usd is None:
                final_debt_usd = numeric
            elif target_name == "total_idc_usd" and total_idc_usd is None:
                total_idc_usd = numeric

    clean_dscr = list(_clean_dscr_series(raw_dscr))
    dscr_stats = _summary_stats(clean_dscr)

    # #790 (user decision 2026-07-05): the HEADLINE min_dscr is the CONSERVATIVE
    # minimum over (a) the per-period sculpt series and (b) the debt engine's own
    # reported min_dscr, which (round-5 #3) already folds the bridge-corrected
    # per-year covenant table (dscr_by_year) into its minimum. Post-#737 the
    # fee-netted year-1 fold (~1.2884 on the lender case) sits BELOW the 1.30
    # per-period sculpt floor, so the two lender-facing surfaces diverged and the
    # KPI headline overstated coverage relative to the per-year table covenants
    # are actually tested on. The per-period sculpt floor stays surfaced as
    # min_dscr_period; min() over both views means the headline can never
    # overstate against EITHER surface.
    engine_min: Optional[float] = None
    if debt_result and debt_result.get("min_dscr") is not None:
        try:
            candidate = float(debt_result["min_dscr"])
        except (TypeError, ValueError):
            candidate = float("nan")
        if math.isfinite(candidate):
            engine_min = candidate
    # 0.0 sentinel when the series is empty (pre-existing _summary_stats contract).
    # Do not let the empty-series sentinel override an authoritative engine_min.
    period_min = float(dscr_stats["min"])
    if clean_dscr:
        headline_min = (
            min(engine_min, period_min) if engine_min is not None else period_min
        )
    else:
        headline_min = engine_min if engine_min is not None else period_min

    result.update(
        dscr_series=clean_dscr,
        min_dscr=headline_min,
        dscr_min=headline_min,
        min_dscr_period=period_min,
        dscr_max=dscr_stats["max"],
        dscr_mean=dscr_stats["mean"],
        dscr_median=dscr_stats["median"],
        # Surface the previously-computed-but-discarded DSCR distribution tails so a
        # lender sees the spread, not just min/mean/median. Additive keys — the
        # existing min/max/mean/median are unchanged (byte-identical).
        dscr_p10=dscr_stats["p10"],
        dscr_p90=dscr_stats["p90"],
        dscr_std=dscr_stats["std"],
    )

    if max_debt_usd is not None:
        result["max_debt_usd"] = max_debt_usd
    if final_debt_usd is not None:
        result["final_debt_usd"] = final_debt_usd
    if total_idc_usd is not None:
        result["total_idc_usd"] = total_idc_usd

    project_npv: Optional[float] = None
    project_npv_invalid = False
    project_irr: Optional[float] = None
    kpi_statuses: Dict[str, str] = {}

    if valuation is not None:
        if "npv" in valuation:
            raw_npv = valuation["npv"]
            project_npv = _coerce_optional_finite_float(raw_npv)
            if raw_npv is not None and project_npv is None:
                project_npv_invalid = True
        if "irr" in valuation:
            try:
                project_irr = float(valuation["irr"])
            except (TypeError, ValueError):
                project_irr = None
            if project_irr is not None and not math.isfinite(project_irr):
                project_irr = None

    # Construction lag for project NPV/IRR: operating CFADS must be discounted
    # AFTER the build period, not from t=0 (audit 2026-06-22, finding 2.0). Use the
    # value the debt engine actually resolved so the discount timeline matches the
    # financing timeline; fall back to config, then 0 (off-by-one fix only).
    construction_years = 0
    if debt_result:
        try:
            construction_years = max(
                0, int(debt_result.get("construction_years", 0) or 0)
            )
        except (TypeError, ValueError):
            construction_years = 0
    if construction_years == 0 and config is not None:
        cfg_cy = _lookup_case_insensitive(config, "construction_years")
        if cfg_cy is None:
            fin_terms = _section_case_insensitive(config, "Financing_Terms")
            if fin_terms is not None:
                cfg_cy = _lookup_case_insensitive(fin_terms, "construction_periods")
                if cfg_cy is None:
                    cfg_cy = _lookup_case_insensitive(fin_terms, "construction_years")
        try:
            construction_years = (
                max(0, int(cfg_cy))
                if cfg_cy is not None and not isinstance(cfg_cy, bool)
                else 0
            )
        except (TypeError, ValueError):
            construction_years = 0

    project_npv_failed = False
    if project_npv is None and cfads and capex_total > 0.0:
        try:
            computed_npv = project_npv_from_cfads(
                drate, cfads, capex_total, construction_years=construction_years
            )
            project_npv = _coerce_optional_finite_float(computed_npv)
            if project_npv is None:
                project_npv_failed = True
        except Exception as exc:  # pragma: no cover - defensive
            logger.error("Project NPV calculation failed: %s", exc)
            project_npv = None
            project_npv_failed = True

    # Prudential-basis project NPV: discount the SAME time-aligned CFADS at the prudential
    # (haircut) rate when one is supplied. prudential_rate was previously accepted by the
    # signature and passed by the pipeline (wacc_prudential) but never consumed — decorative.
    # It is now surfaced as a distinct key (additive; the base project_npv is unchanged).
    if prudential_rate is not None and cfads and capex_total > 0.0:
        try:
            pr_val = (
                None
                if isinstance(prudential_rate, bool)
                else _coerce_optional_finite_float(prudential_rate)
            )
            if pr_val is not None:
                computed_prud_npv = _coerce_optional_finite_float(
                    project_npv_from_cfads(
                        pr_val,
                        cfads,
                        capex_total,
                        construction_years=construction_years,
                    )
                )
                if computed_prud_npv is not None:
                    result["project_npv_prudential"] = computed_prud_npv
                    result["prudential_rate_used"] = pr_val
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Prudential NPV calculation failed: %s", exc)

    project_irr_status = (
        PROJECT_IRR_COMPUTED if project_irr is not None else PROJECT_IRR_NOT_COMPUTED
    )
    if project_irr is None and cfads and capex_total > 0.0:
        try:
            project_irr = approx_project_irr(
                cfads, capex_total, construction_years=construction_years
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Project IRR calculation failed: %s", exc)
            project_irr = None
        if project_irr is not None and math.isfinite(project_irr):
            project_irr_status = PROJECT_IRR_COMPUTED
        else:
            # #1494: the solver ran and could not resolve a single rate for the project
            # cashflows. Report that as undefined (None), never as 0.0: a 0.0 here is
            # finite and reads as a genuine break-even (#782), which is the same
            # substitution #1436 removed for the equity IRR.
            project_irr = None
            project_irr_status = PROJECT_IRR_UNDEFINED
            logger.warning(
                "Project IRR undefined (the solver found no root it could bracket in "
                "its search range); reporting project_irr=None, not 0.0."
            )

    if project_npv is not None:
        result["project_npv"] = project_npv
        result["npv"] = project_npv
    else:
        # #2914: never substitute 0.0 for an uncomputed or failed project NPV; a 0.0
        # reads as break-even rather than missing CAPEX/CFADS or calculation failure.
        result["project_npv"] = None
        result["npv"] = None
        kpi_statuses["project_npv"] = (
            KPI_UNDEFINED
            if (project_npv_failed or project_npv_invalid)
            else KPI_NOT_COMPUTED
        )
        logger.warning(
            "project_npv not computed (missing CFADS/capex or invalid calculation); "
            "reporting project_npv=None and npv=None rather than 0.0."
        )

    result["project_irr_status"] = project_irr_status
    if project_irr_status == PROJECT_IRR_UNDEFINED:
        # Present and None means "undefined", as distinct from the 0.0 placeholder of
        # "not computed". The ``irr`` alias always mirrors ``project_irr``.
        result["project_irr"] = None
        result["irr"] = None
    elif project_irr is not None:
        result["project_irr"] = project_irr
        result["irr"] = project_irr

    # WACC reporting basis. Prefer the caller-resolved truth (the pipeline knows
    # whether the build-up WACC actually drove `drate`); else derive from config
    # so the label/flag never silently contradict the rate actually used.
    if wacc_is_real is None or wacc_label is None:
        wacc_cfg = (config or {}).get("wacc", {}) or {}
        _drives = bool(wacc_cfg.get("drives_discount_rate"))
        _mode = str(wacc_cfg.get("mode") or "")
        if wacc_is_real is None:
            wacc_is_real = _drives
        if wacc_label is None:
            wacc_label = _mode if (_drives and _mode) else "base"
    result["discount_rate_used"] = drate
    result["wacc_label"] = wacc_label
    result["wacc_is_real"] = bool(wacc_is_real)

    result["avg_dscr"] = result["dscr_mean"]
    if "equity_irr" not in result:
        # Do NOT substitute the (unlevered) project IRR for the (levered) equity IRR — that
        # silently presents one metric as another. When no real equity IRR is available
        # (no equity-distribution waterfall ran), emit None rather than 0.0 so consumers
        # never confuse an uncomputed metric with a break-even 0% (#2914). When the live
        # pipeline invokes this surface right before running the equity waterfall, it
        # passes ``defer_equity_irr=True`` so transient per-trial warnings are suppressed
        # while direct callers omitting equity distribution still receive the warning.
        if not defer_equity_irr:
            logger.warning(
                "equity_irr not computed (no equity-distribution result); reporting None "
                "rather than 0.0 or substituting the unlevered project_irr."
            )
        result["equity_irr"] = None
        kpi_statuses["equity_irr"] = KPI_NOT_COMPUTED

    if debt_result and isinstance(debt_result, Mapping):
        for metric_name in ("llcr", "plcr"):
            raw_cov = debt_result.get(metric_name)
            parsed_cov = _coerce_optional_finite_float(raw_cov)
            if parsed_cov is not None:
                result[metric_name] = parsed_cov
                continue
            # #2914: never substitute undiscounted dscr_mean for missing/invalid LLCR/PLCR.
            result[metric_name] = None
            kpi_statuses[metric_name] = (
                KPI_NOT_COMPUTED if raw_cov is None else KPI_UNDEFINED
            )
            logger.warning(
                "%s not populated by debt_result (got %r); reporting %s=None "
                "rather than substituting dscr_mean.",
                metric_name,
                raw_cov,
                metric_name,
            )
        # Balloon covenant surface (numeric, so it survives KPI normalisation and
        # can be used as an optimisation constraint key, e.g. balloon_pct <= 0.10).
        result["balloon_pct"] = float(debt_result.get("balloon_pct") or 0.0)
        result["balloon_residual"] = float(debt_result.get("balloon_residual") or 0.0)
        # #1539: senior fee a cash sweep deferred and had not paid by the horizon, beside
        # the unpaid balloon. This is the debt engine's figure; when the equity waterfall
        # runs, the pipeline overwrites it with what is still unpaid after the waterfall.
        # Since #1736 the engine's sweep reads the waterfall's own cash, so the waterfall
        # has nothing left to settle and the two figures are the same.
        result["senior_fee_deferred_residual"] = float(
            debt_result.get("senior_fee_deferred_residual") or 0.0
        )
        result["balloon_covenant_breach"] = (
            1.0 if bool(debt_result.get("balloon_covenant_breach")) else 0.0
        )
    else:
        # #2914: unlevered / absent debt_result has no LLCR or PLCR.
        result["llcr"] = None
        result["plcr"] = None
        kpi_statuses["llcr"] = KPI_NOT_COMPUTED
        kpi_statuses["plcr"] = KPI_NOT_COMPUTED
        logger.warning(
            "llcr and plcr not computed (no debt_result); reporting None rather "
            "than substituting dscr_mean."
        )

    # Stable lender KPI surface. Keep keys present even when a metric cannot be
    # computed from a minimal/hand-authored scenario. Missing/uncomputed project_npv,
    # npv, equity_irr, llcr and plcr are emitted as None (never 0.0 or dscr_mean)
    # and disclosed in ``kpi_statuses`` (#2914); when all are computed, ``kpi_statuses``
    # is omitted so canonical lender vectors retain their exact 43-key contract.
    # ``project_irr`` keeps #1494's contract (None when undefined, 0.0 placeholder when
    # ``project_irr_status == "not_computed"``).
    result.setdefault("project_npv", None)
    result.setdefault("npv", result.get("project_npv"))
    result.setdefault("project_irr", 0.0)
    result.setdefault("irr", result.get("project_irr", 0.0))
    result.setdefault("equity_irr", None)
    result.setdefault("avg_dscr", float(result.get("dscr_mean", 0.0)))
    result.setdefault("llcr", None)
    result.setdefault("plcr", None)
    if kpi_statuses:
        result["kpi_statuses"] = kpi_statuses

    return result


def compute_kpis(
    *,
    config: Mapping[str, Any],
    annual_rows: Sequence[Mapping[str, Any]],
    debt_result: Mapping[str, Any],
    discount_rate: Optional[float] = None,
    prudential_rate: Optional[float] = None,
    valuation: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Thin adapter for backwards compatibility."""
    return calculate_scenario_kpis(
        config=config,
        annual_rows=annual_rows,
        debt_result=debt_result,
        discount_rate=discount_rate,
        prudential_rate=prudential_rate,
        valuation=valuation,
    )


__all__ = [
    "PROJECT_DISCOUNT_RATE_PATH",
    "_summary_stats",
    "calculate_scenario_kpis",
    "compute_kpis",
    "resolve_project_discount_rate",
]
