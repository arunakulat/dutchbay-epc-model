"""Debt sizing: the dual-DSCR solve and the gearing autosolve."""

from __future__ import annotations

import copy
import functools
import logging
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from finance.debt.capex import _extract_capex_usd
from finance.debt.dscr_contract import _clean_public_dscr_series
from finance.debt.helpers import (
    _as_float,
    _config_at_debt_ratio,
    _npv,
    _required_number,
    _section_case_insensitive,
    _truthy_flag,
)
from finance.debt.layer import apply_debt_layer
from finance.debt.terms import (
    load_post_fee_sizing_defaults,
    resolve_sizing_dscr_basis,
)

# The engine logged as ``finance.debt_v14`` before the split; keep that name so
# log filters and caplog assertions still see these records.
logger = logging.getLogger("finance.debt_v14")


def _extract_solver_min_dscr(core: Mapping[str, Any], *, covenant_basis: bool) -> float:
    """Extract the minimum period/covenant DSCR used by :func:`_solve_gearing_for_dscr`."""
    qs_detail = core.get("quarterly_sculpting")
    if isinstance(qs_detail, Mapping):
        public = [
            float(q["dscr"])
            for q in qs_detail.get("operating_quarters", [])
            if q.get("dscr") is not None
        ]
        bridge = qs_detail.get("bridge_period")
        if isinstance(bridge, Mapping) and bridge.get("dscr") is not None:
            public.append(float(bridge["dscr"]))
    else:
        public = _clean_public_dscr_series(core.get("dscr_series", []) or [])
    if covenant_basis:
        public = public + [
            float(v) for v in (core.get("dscr_by_year") or {}).values() if v is not None
        ]
    return min(public) if public else float(core.get("dscr_min", 0.0))


def _solve_gearing_post_fee_bisection(
    base: Dict[str, Any],
    target_dscr: float,
    max_ratio: float,
    *,
    step: float,
    fp_eps: float,
    start_hint: Optional[float],
    quarterly_cfads_scale: float,
    covenant_basis: bool,
    sculpts_quarterly: bool,
    trial_rows_builder: Callable[[float], List[Dict[str, Any]]],
    bisection_tol: float,
) -> float:
    """Continuous monotone bracket + bisection solver on post-fee trial CFADS rows."""
    from finance.quarterly_sculpting_v14 import sculpting_cascade

    def _min_dscr_at(ratio: float) -> float:
        cfg = _config_at_debt_ratio(base, ratio)
        rows_at_ratio = trial_rows_builder(ratio)
        if sculpts_quarterly:
            core = apply_debt_layer(
                params=cfg,
                annual_rows=rows_at_ratio,
                quarterly_cfads_scale=quarterly_cfads_scale,
                cascade_source=lambda: sculpting_cascade(cfg, rows_at_ratio),
            )
        elif quarterly_cfads_scale != 1.0:
            core = apply_debt_layer(
                params=cfg,
                annual_rows=rows_at_ratio,
                quarterly_cfads_scale=quarterly_cfads_scale,
            )
        else:
            core = apply_debt_layer(params=cfg, annual_rows=rows_at_ratio)
        return _extract_solver_min_dscr(core, covenant_basis=covenant_basis)

    plateau_eps = min(fp_eps, 1e-11)

    def _meets_ratio(ratio: float) -> bool:
        return _min_dscr_at(ratio) >= target_dscr - plateau_eps

    if max_ratio <= 0.0:
        return 0.0
    if _meets_ratio(max_ratio):
        return float(max_ratio)

    grid: List[float] = []
    cur = max_ratio
    while cur > 0.0:
        grid.append(cur)
        cur -= step

    lo: Optional[float] = None
    hi: float = max_ratio

    if start_hint is not None and grid:
        start_idx = min(range(len(grid)), key=lambda i: abs(grid[i] - start_hint))
        if _meets_ratio(grid[start_idx]):
            idx = start_idx
            while idx > 0 and _meets_ratio(grid[idx - 1]):
                idx -= 1
            lo = grid[idx]
            hi = grid[idx - 1] if idx > 0 else max_ratio
        else:
            hi = grid[start_idx]
            for idx in range(start_idx + 1, len(grid)):
                if _meets_ratio(grid[idx]):
                    lo = grid[idx]
                    break
                hi = grid[idx]
    else:
        for idx in range(1, len(grid)):
            if _meets_ratio(grid[idx]):
                lo = grid[idx]
                hi = grid[idx - 1]
                break
            hi = grid[idx]

    if lo is None:
        floor_probe = min(bisection_tol, hi / 2.0)
        if floor_probe > 0.0 and _meets_ratio(floor_probe):
            lo = floor_probe
        else:
            logger.warning(
                "Gearing solver did not converge: no gearing in (0, %.4f] holds min DSCR >= "
                "target %.3f. Falling back to the conservative floor %.4f (least debt).",
                max_ratio,
                target_dscr,
                step,
            )
            return round(step, 6)

    while (hi - lo) > bisection_tol:
        mid = (lo + hi) / 2.0
        if mid <= lo or mid >= hi:
            break
        if _meets_ratio(mid):
            lo = mid
        else:
            hi = mid
    return float(lo)


def _solve_gearing_for_dscr(
    config: Dict[str, Any],
    annual_rows: List[Dict[str, Any]],
    target_dscr: float,
    max_ratio: float,
    *,
    step: float = 0.0025,
    fp_eps: float = 1e-6,
    start_hint: Optional[float] = None,
    quarterly_cfads_scale: float = 1.0,
    trial_rows_builder: Optional[Callable[[float], List[Dict[str, Any]]]] = None,
) -> float:
    """Largest gearing whose REAL-schedule min DSCR still meets ``target_dscr``.

    Min DSCR is non-increasing in gearing and PLATEAUS at the sculpt target for low
    gearing, then drops once the debt is too large for the schedule to hold the target.
    The goal is the MAX gearing on that plateau (maximum leverage at the target DSCR), so
    a tolerance ``dscr_tol`` is used to treat the plateau as "meets target" and converge on
    its upper edge rather than chasing floating-point noise deep inside it. Unlike the
    closed-form :func:`size_debt_with_dual_dscr`, this drives the actual amortization engine
    (interest-only period, declining-CFADS tail), so the achieved DSCR lands on target. If min DSCR
    at ``max_ratio`` already meets the target, ``max_ratio`` is returned unchanged.
    """

    # One deep copy per solve isolates the caller's config; each trial gearing then
    # path-copies only the two mappings it changes (see _config_at_debt_ratio).
    base = copy.deepcopy(config)
    covenant_basis = resolve_sizing_dscr_basis(config) == "annual_covenant"

    from finance.quarterly_sculpting_v14 import (
        is_quarterly_sculpting_enabled,
        sculpting_cascade,
    )

    # The monthly cascade does not depend on the gearing, and building it took most of a
    # trial. The first trial that needs it builds it; plan_debt still builds its own for
    # the schedule it publishes.
    sculpts_quarterly = is_quarterly_sculpting_enabled(base)
    if trial_rows_builder is not None:
        bisection_tol = load_post_fee_sizing_defaults().post_fee_gearing_bisection_tol
        return _solve_gearing_post_fee_bisection(
            base,
            target_dscr,
            max_ratio,
            step=step,
            fp_eps=fp_eps,
            start_hint=start_hint,
            quarterly_cfads_scale=quarterly_cfads_scale,
            covenant_basis=covenant_basis,
            sculpts_quarterly=sculpts_quarterly,
            trial_rows_builder=trial_rows_builder,
            bisection_tol=bisection_tol,
        )
    cascade_source = functools.cache(lambda: sculpting_cascade(base, annual_rows))

    def _min_dscr_at(ratio: float) -> float:
        cfg = _config_at_debt_ratio(base, ratio)
        if sculpts_quarterly:
            core = apply_debt_layer(
                params=cfg,
                annual_rows=annual_rows,
                quarterly_cfads_scale=quarterly_cfads_scale,
                cascade_source=cascade_source,
            )
        elif quarterly_cfads_scale != 1.0:
            core = apply_debt_layer(
                params=cfg,
                annual_rows=annual_rows,
                quarterly_cfads_scale=quarterly_cfads_scale,
            )
        else:
            core = apply_debt_layer(params=cfg, annual_rows=annual_rows)
        # Target the minimum over every DEFINED period, bridge included. This is NOT
        # plan_debt's published min_dscr: since F-2/F-3 that headline excludes
        # non-operating periods and folds dscr_by_year, whereas the solve deliberately
        # keeps the wider set. Two reasons. (1) Including the bridge can only LOWER the
        # metric, so the solve is weakly MORE conservative — it never sizes debt up on
        # the strength of the exclusion. (2) It is held byte-identical because changing
        # the solver's target changes which trial gearing is accepted, and that moves
        # canon (DOC-02) — out of scope for a KPI-neutral dolphin. Revisiting it is a
        # separate, re-baselined decision.
        # NOTE (#737): deliberately NOT the bridge-corrected per-year fold. With senior
        # credit-support fees, operating year 1 — which covers its own service PLUS the
        # orphaned bridge service out of fee-netted CFADS — can read slightly below the
        # per-period floor (the pre-fee slack absorbed it); binding the fold here was
        # tried and rejected: at interest_only_years=0 the fold is quasi-insensitive to
        # gearing (year 1 is sculpt-targeted, so extra de-leveraging cannot lift it)
        # and the solve degenerates to a near-zero facility. plan_debt's conservative
        # min_dscr (round-5 #3) still REPORTS the fold honestly.
        qs_detail = core.get("quarterly_sculpting")
        if isinstance(qs_detail, Mapping):
            public = [
                float(q["dscr"])
                for q in qs_detail.get("operating_quarters", [])
                if q.get("dscr") is not None
            ]
            bridge = qs_detail.get("bridge_period")
            if isinstance(bridge, Mapping) and bridge.get("dscr") is not None:
                public.append(float(bridge["dscr"]))
        else:
            public = _clean_public_dscr_series(core.get("dscr_series", []) or [])
        if covenant_basis:
            # #1845 (owner, 2026-11-22): also hold every covenant year (dscr_by_year,
            # bridge folded into year 1) at the target. The #737 degeneration below
            # does not arise here: on this basis the sculpt already lands an amortising
            # year 1's fold on target, so the fold binds only where year 1 is
            # interest-only, and there it falls with gearing.
            public = public + [
                float(v)
                for v in (core.get("dscr_by_year") or {}).values()
                if v is not None
            ]
        return min(public) if public else float(core.get("dscr_min", 0.0))

    # Scan gearing high -> low and return the MAX gearing whose achieved min DSCR meets
    # the target (an FP epsilon absorbs the sculpt's near-target rounding). min DSCR is
    # monotonic in gearing, so the first pass scanning down is the boundary -> max leverage
    # at the target, without the bisection's plateau/FP fragility.
    if start_hint is None:
        ratio = max_ratio
        while ratio > 0.0:
            if _min_dscr_at(ratio) >= target_dscr - fp_eps:
                return round(ratio, 6)
            ratio -= step
    else:
        # Warm start (#1514 follow-up). The levered-tax fixed point re-solves the same
        # scenario on CFADS that moves by cents to dollars between passes, so the answer
        # sits at or next to the previous pass's. Rather than rescan ~130 trials from
        # max_ratio, start at the previous answer's grid point and walk to the boundary.
        # The grid is built by the same accumulated subtraction as the cold scan, so
        # every candidate is the same float the cold scan would have tried, and the
        # boundary found is the one the cold scan returns whenever min DSCR is
        # non-increasing in gearing (the property the cold scan's own comment relies
        # on). tests/finance/test_gearing_warm_start.py pins hinted == cold on every
        # pass of the lender case (plain, P90 bind, amortize); it and
        # tests/finance/test_gearing_warm_start_walk.py pin each branch of the walk.
        # #1527 checked every committed scenario once, outside the suite.
        grid: List[float] = []
        ratio = max_ratio
        while ratio > 0.0:
            grid.append(ratio)
            ratio -= step
        hint = round(start_hint, 6)
        start = next((i for i, r in enumerate(grid) if round(r, 6) == hint), None)
        if start is None:
            # The hint is not a point of this grid (a caller passed a value this
            # scan would never return): fall back to the cold scan.
            return _solve_gearing_for_dscr(
                config,
                annual_rows,
                target_dscr,
                max_ratio,
                step=step,
                fp_eps=fp_eps,
                quarterly_cfads_scale=quarterly_cfads_scale,
            )

        def _meets(index: int) -> bool:
            return _min_dscr_at(grid[index]) >= target_dscr - fp_eps

        if _meets(start):
            # Walk up toward max_ratio while the next-higher gearing still holds.
            index = start
            while index > 0 and _meets(index - 1):
                index -= 1
            return round(grid[index], 6)
        # Walk down until a gearing holds the target.
        for index in range(start + 1, len(grid)):
            if _meets(index):
                return round(grid[index], 6)
    # Non-convergence: no gearing down to the floor holds the target DSCR (an unbankable
    # CFADS profile). Fail LOUD and size DOWN to the conservative floor (least debt) — the
    # old fallback returned max_ratio - step (near-MAXIMUM leverage), silently sizing an
    # unbankable structure UP, the opposite of prudent and with no signal.
    logger.warning(
        "Gearing solver did not converge: no gearing in (0, %.4f] holds min DSCR >= "
        "target %.3f. Falling back to the conservative floor %.4f (least debt).",
        max_ratio,
        target_dscr,
        step,
    )
    return round(step, 6)


def _resolve_downside_ratio(
    config: Dict[str, Any], fin: Mapping[str, Any]
) -> Tuple[float, str]:
    """Per-period CFADS downside scale for the P90 (bankable downside) sizing case.

    Config-first: an explicit ``Financing_Terms.downside_cfads_factor`` override, else the
    REAL bankable P90/P50 AEP ratio from ``expected_results`` (when
    ``downside_aep_source: p90``), else the legacy flat ``dscr_p99_downside_factor`` (0.80
    proxy). Returns ``(ratio, source)``. None of the three has a code default (#1429):
    a declared factor must be a number, and the flat factor must be declared when the
    other two do not resolve.
    """
    override = fin.get("downside_cfads_factor")
    if override is not None:
        return (
            _required_number(override, "Financing_Terms.downside_cfads_factor"),
            "explicit_factor",
        )
    source = str(fin.get("downside_aep_source", "p90")).lower()
    if source == "p90":
        er = _section_case_insensitive(config, "expected_results") or {}
        p50 = _as_float(er.get("net_aep_p50_gwh"), 0.0)
        p90 = _as_float(er.get("net_aep_p90_gwh"), 0.0)
        if p50 > 0.0 and p90 > 0.0:
            return p90 / p50, "p90_aep"
    return (
        _required_number(
            fin.get("dscr_p99_downside_factor"),
            "Financing_Terms.dscr_p99_downside_factor (needed because neither "
            "Financing_Terms.downside_cfads_factor nor an expected_results "
            "net_aep_p50_gwh / net_aep_p90_gwh pair resolves)",
        ),
        "flat_factor",
    )


#: Financing_Terms.debt_sizing modes that run the DSCR autosolve (_maybe_autosolve_dscr).
_DSCR_SIZING_MODES = ("dual_dscr", "auto_dscr", "dscr_sculpt")

#: Where each financing section may declare the gearing, in the extractor's order.
_GEARING_KEYS: Dict[str, Tuple[str, ...]] = {
    "Financing_Terms.": ("debt_ratio", "debt_pct", "leverage_pct"),
    "financing.": ("debt_ratio",),
    "debt.": ("debt_ratio", "debt_ratio_pct", "leverage_pct"),
    "": ("debt_ratio",),
}

#: Where each financing section may declare the senior-debt tenor, in the order the
#: extractor reads them (``Financing_Terms.term_years`` and ``debt.term_years`` are the
#: aliases the strict debt schema in :mod:`finance.debt.schema` also accepts).
_TENOR_KEYS: Dict[str, Tuple[str, ...]] = {
    "Financing_Terms.": ("tenor_years", "term_years"),
    "financing.": ("tenor_years",),
    "debt.": ("tenor_years", "term_years"),
    "": ("tenor_years",),
}


def _ft_tenor(fin: Mapping[str, Any]) -> Any:
    """``Financing_Terms``'s declared tenor, ``tenor_years`` first, then ``term_years``."""
    tenor = fin.get("tenor_years")
    return fin.get("term_years") if tenor is None else tenor


def _first_declared(
    section: Mapping[str, Any], keys: Tuple[str, ...]
) -> Tuple[str, Any]:
    """The first of ``keys`` that ``section`` declares, with its value (else the first key)."""
    key = next((k for k in keys if section.get(k) is not None), keys[0])
    return key, section.get(key)


def resolve_debt_sizing_terms(config: Mapping[str, Any]) -> Dict[str, float]:
    """The required debt-sizing terms, refused at pre-flight when absent (#1429).

    The engine used to fill an absent gearing, target DSCR or flat P99 downside factor
    with Dutch Bay figures (0.70, 1.30, 0.80). Each is now read from YAML only and
    refused where the engine uses it; this resolver makes the same reads up front so
    ``analytics.schema_guard`` can refuse before evaluation, naming the path:

    * the gearing, the target DSCR and the tenor, from the section the debt layer reads
      (``Financing_Terms``, else ``financing``, else ``debt``, else the top level), with
      a percentage gearing alias scaled to a fraction as the extractor scales it;
    * the construction-period count, through the engine's own resolver (the financing
      section, else ``timeline.construction_years``);
    * under a DSCR sizing mode, ``Financing_Terms.debt_ratio`` and
      ``Financing_Terms.target_dscr`` themselves (the autosolve reads those keys), the
      capacity discount rate ``Financing_Terms.interest_rate_nominal``, and the flat
      ``Financing_Terms.dscr_p99_downside_factor`` whenever the autosolve would read it:
      always without ``bind_downside``, and with it only when neither
      ``downside_cfads_factor`` nor a P50/P90 AEP pair resolves.

    The tenor, the construction-period count and the capacity rate used to fall back to
    15 years, two periods and 8% (#1429, second step).

    Args:
        config: The scenario configuration.

    Returns:
        The resolved terms, keyed ``debt_ratio``, ``target_dscr``, ``tenor_years`` and
        ``construction_periods`` (and ``interest_rate_nominal`` and
        ``dscr_p99_downside_factor`` when they are read).

    Raises:
        ValueError: Naming the first required term that is absent or not a number.
    """
    from finance.debt.terms import _financing_key_prefix, _resolve_construction_periods

    prefix = _financing_key_prefix(config)
    if prefix:
        section = _section_case_insensitive(config, prefix[:-1]) or {}
    else:
        section = config
    gearing_key, gearing = _first_declared(section, _GEARING_KEYS[prefix])
    debt_ratio = _required_number(gearing, f"{prefix}{gearing_key}")
    if gearing_key != "debt_ratio":
        if debt_ratio == 1.0:
            raise ValueError(
                f"{prefix}{gearing_key}=1.0 is ambiguous at the decimal/percent cliff; "
                f"use {prefix}debt_ratio: 0.01 (1%) or 1.0 (100%)."
            )
        if debt_ratio > 1.0:
            # A percentage alias, scaled as the extractor scales it, so the resolved
            # gearing is the one the engine uses.
            debt_ratio /= 100.0
    tenor_key, tenor = _first_declared(section, _TENOR_KEYS[prefix])
    terms: Dict[str, float] = {
        "debt_ratio": debt_ratio,
        "target_dscr": _required_number(
            section.get("target_dscr"), f"{prefix}target_dscr"
        ),
        "tenor_years": _required_number(tenor, f"{prefix}{tenor_key}"),
        "construction_periods": float(_resolve_construction_periods(config)),
    }
    fin = _section_case_insensitive(config, "Financing_Terms") or {}
    if str(fin.get("debt_sizing", "")).lower() not in _DSCR_SIZING_MODES:
        return terms
    terms["debt_ratio"] = _required_number(
        fin.get("debt_ratio"), "Financing_Terms.debt_ratio"
    )
    terms["target_dscr"] = _required_number(
        fin.get("target_dscr"), "Financing_Terms.target_dscr"
    )
    terms["interest_rate_nominal"] = _required_number(
        fin.get("interest_rate_nominal"), "Financing_Terms.interest_rate_nominal"
    )
    if _truthy_flag(fin.get("bind_downside")):
        ratio, source = _resolve_downside_ratio(dict(config), fin)
        if source == "flat_factor":
            terms["dscr_p99_downside_factor"] = ratio
    else:
        terms["dscr_p99_downside_factor"] = _required_number(
            fin.get("dscr_p99_downside_factor"),
            "Financing_Terms.dscr_p99_downside_factor",
        )
    return terms


def _gearing_hint(
    hints: Optional[Mapping[str, Tuple[float, float, float]]],
    case: str,
    max_ratio: float,
    target: float,
) -> Optional[float]:
    """The previous pass's solved gearing for ``case``, if it was solved on the same terms."""
    if not hints or case not in hints:
        return None
    hint_max, hint_target, solved = hints[case]
    if hint_max != max_ratio or hint_target != target:
        return None
    return solved


def _maybe_autosolve_dscr(
    config: Dict[str, Any],
    annual_rows: List[Dict[str, Any]],
    gearing_hints: Optional[Dict[str, Tuple[float, float, float]]] = None,
    *,
    trial_rows_builder: Optional[Callable[[float], List[Dict[str, Any]]]] = None,
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """Opt-in DSCR-based debt sizing (``Financing_Terms.debt_sizing: dual_dscr``).

    Solves the gearing on the real engine to hit ``target_dscr`` (capped at the configured
    ``debt_ratio``), and computes the dual-DSCR (P50 / P99) debt-capacity detail for the
    lender pack. Returns ``(config, dual_dscr_detail)`` -- ``config`` is resized only when
    the mode is active; ``dual_dscr_detail`` is ``None`` otherwise.

    When ``Financing_Terms.bind_downside`` is true, the bankable P90 (downside) production
    case ALSO binds the gearing: the engine solves a second gearing against a P90 schedule
    (annual CFADS rescaled by the real P90/P50 AEP ratio) at ``target_dscr_p90``, and the
    resized gearing is ``min(P50, P90)`` -- so the structure clears both the base DSCR and a
    downside DSCR floor. Default-off leaves the P50 solve as the sole driver (canonical
    gearing unchanged).

    ``gearing_hints`` (optional, read and written) carries each case's last solve between
    the passes of the levered-tax fixed point: ``{"P50" | "P90": (max_ratio, target,
    solved)}``. A hint is used only when its ``max_ratio`` and target match this solve's,
    and it only changes where the scan starts (see :func:`_solve_gearing_for_dscr`).
    """
    fin = _section_case_insensitive(config, "Financing_Terms") or {}
    mode = str(fin.get("debt_sizing", "")).lower()
    if mode not in _DSCR_SIZING_MODES:
        return config, None

    target = _required_number(fin.get("target_dscr"), "Financing_Terms.target_dscr")
    max_ratio = _required_number(fin.get("debt_ratio"), "Financing_Terms.debt_ratio")
    p50_hint = _gearing_hint(gearing_hints, "P50", max_ratio, target)
    solved = (
        _solve_gearing_for_dscr(
            config,
            annual_rows,
            target,
            max_ratio,
            start_hint=p50_hint,
        )
        if trial_rows_builder is None
        else _solve_gearing_for_dscr(
            config,
            annual_rows,
            target,
            max_ratio,
            start_hint=p50_hint,
            trial_rows_builder=trial_rows_builder,
        )
    )
    if gearing_hints is not None:
        gearing_hints["P50"] = (max_ratio, target, solved)

    # Optionally let the bankable P90 (downside) case BIND the gearing: size to
    # min(P50 gearing, P90 gearing). Default-off keeps the P50 solve as sole driver.
    bind_downside = _truthy_flag(fin.get("bind_downside"))
    binding_case = "P50"
    binding_gearing = solved
    solved_p90: Optional[float] = None
    target_p90: Optional[float] = None
    if bind_downside:
        from finance.quarterly_sculpting_v14 import is_quarterly_sculpting_enabled

        downside_ratio, downside_source = _resolve_downside_ratio(config, fin)
        target_p90 = _as_float(fin.get("target_dscr_p90"), target)
        p90_hint = _gearing_hint(gearing_hints, "P90", max_ratio, target_p90)
        if is_quarterly_sculpting_enabled(config):
            # Pass unscaled annual_rows so build_monthly_cascade_from_annual_rows
            # reconciles against the full cascade lines and scales quarterly CFADS
            # once by downside_ratio (avoiding p90_rows reconciliation conflict or
            # downside_ratio**2 double-scaling).
            solved_p90 = (
                _solve_gearing_for_dscr(
                    config,
                    annual_rows,
                    target_p90,
                    max_ratio,
                    start_hint=p90_hint,
                    quarterly_cfads_scale=downside_ratio,
                )
                if trial_rows_builder is None
                else _solve_gearing_for_dscr(
                    config,
                    annual_rows,
                    target_p90,
                    max_ratio,
                    start_hint=p90_hint,
                    quarterly_cfads_scale=downside_ratio,
                    trial_rows_builder=trial_rows_builder,
                )
            )
        else:
            p90_rows = [
                {**r, "cfads_usd": _as_float(r.get("cfads_usd"), 0.0) * downside_ratio}
                for r in annual_rows
            ]
            if trial_rows_builder is None:
                solved_p90 = _solve_gearing_for_dscr(
                    config,
                    p90_rows,
                    target_p90,
                    max_ratio,
                    start_hint=p90_hint,
                )
            else:
                tb = trial_rows_builder
                solved_p90 = _solve_gearing_for_dscr(
                    config,
                    p90_rows,
                    target_p90,
                    max_ratio,
                    start_hint=p90_hint,
                    trial_rows_builder=lambda ratio: [
                        {
                            **r,
                            "cfads_usd": _as_float(r.get("cfads_usd"), 0.0)
                            * downside_ratio,
                        }
                        for r in tb(ratio)
                    ],
                )
        if gearing_hints is not None:
            gearing_hints["P90"] = (max_ratio, target_p90, solved_p90)
        if solved_p90 < binding_gearing:
            binding_gearing, binding_case = solved_p90, "P90"
        downside = downside_ratio
    else:
        downside = _required_number(
            fin.get("dscr_p99_downside_factor"),
            "Financing_Terms.dscr_p99_downside_factor",
        )
        downside_source = "flat_factor"

    resized = copy.deepcopy(config)
    fin_resized = _section_case_insensitive(resized, "Financing_Terms")
    if isinstance(fin_resized, dict):
        fin_resized["debt_ratio"] = binding_gearing

    capacity_rows = (
        trial_rows_builder(binding_gearing)
        if trial_rows_builder is not None
        else annual_rows
    )
    cfads = [_as_float(r.get("cfads_usd"), 0.0) for r in capacity_rows]
    tenor = max(
        1,
        int(_required_number(_ft_tenor(fin), "Financing_Terms.tenor_years")),
    )
    capex = _extract_capex_usd(config)
    # NOTE: interest_rate_nominal here only discounts the dual-DSCR *capacity*
    # detail (lender-pack metadata). The real amortization uses the per-tranche
    # rates, so overriding Financing_Terms.interest_rate_nominal does NOT change
    # the achieved schedule or equity_irr.
    rate = _required_number(
        fin.get("interest_rate_nominal"), "Financing_Terms.interest_rate_nominal"
    )
    detail: Optional[Dict[str, Any]] = None
    if cfads and capex > 0:
        try:
            detail = size_debt_with_dual_dscr(
                cfads[:tenor],
                [c * downside for c in cfads[:tenor]],
                dscr_target_p50=target,
                dscr_target_p99=_as_float(fin.get("dscr_target_p99"), 1.00),
                capex=capex,
                debt_ratio_max=max_ratio,
                debt_rate=rate,
            )
            detail["solved_gearing"] = binding_gearing
            detail["sizing_mode"] = mode
            detail["binding_production_case"] = binding_case
            detail["solved_gearing_p50"] = solved
            if solved_p90 is not None:
                detail["solved_gearing_p90"] = solved_p90
            if target_p90 is not None:
                detail["target_dscr_p90"] = target_p90
            detail["downside_ratio"] = round(downside, 6)
            detail["downside_source"] = downside_source
        except ValueError:
            detail = None
    logger.debug(
        "DSCR debt sizing (%s): gearing %.3f (P50 %.3f%s) for target DSCR %.2f",
        mode,
        binding_gearing,
        solved,
        (
            f"; P90 {solved_p90:.3f} -> binds {binding_case}"
            if solved_p90 is not None
            else ""
        ),
        target,
    )
    return resized, detail


def size_debt_with_dual_dscr(
    cfads_p50: Sequence[float],
    cfads_p99: Sequence[float],
    *,
    dscr_target_p50: float,
    dscr_target_p99: float,
    capex: float,
    debt_ratio_max: float,
    debt_rate: float,
) -> Dict[str, Any]:
    """Size project debt under a dual DSCR (P50 / P99) constraint.

    Implements the standard lender dual-DSCR methodology (e.g. Bolinger 2017,
    DNV GL 2019): debt service is sculpted so the achieved DSCR equals the target
    in each scenario, the conservative ``min(Debt_P50, Debt_P99)`` is taken, and
    the result is capped at ``debt_ratio_max * capex``.

    For each period the sustainable debt service is ``CFADS / DSCR_target`` (so
    the achieved DSCR equals the target), and the scenario debt capacity is the
    present value of that debt-service stream discounted at ``debt_rate`` over
    periods 1..N (matching :func:`_npv`).

    Args:
        cfads_p50: Per-period Cash Flow Available for Debt Service, P50 (central)
            scenario. Must be non-empty.
        cfads_p99: Per-period CFADS, P99 (downside) scenario. Must be the same
            length as ``cfads_p50``.
        dscr_target_p50: Minimum DSCR target for the P50 scenario (must be > 0).
        dscr_target_p99: Minimum DSCR target for the P99 scenario (must be > 0).
        capex: Total project capital cost (must be > 0); sets the gearing cap.
        debt_ratio_max: Maximum debt-to-CAPEX gearing, in ``(0, 1]``.
        debt_rate: Periodic cost of debt used to discount debt service.

    Returns:
        Mapping with the sized debt and supporting detail. Keys: ``debt_sized``,
        ``debt_p50``, ``debt_p99``, ``binding_constraint`` (``"P50"`` |
        ``"P99"`` | ``"RATIO_CAP"``), ``debt_service_p50`` / ``debt_service_p99``,
        ``dscr_profile_p50`` / ``dscr_profile_p99``, ``min_dscr_p50`` /
        ``min_dscr_p99``, ``dscr_target_p50`` / ``dscr_target_p99``,
        ``debt_ratio_cap``, ``capex`` and ``downside_impact_pct`` (the P99-vs-P50
        debt-capacity reduction, in percent).

    Raises:
        ValueError: If CFADS arrays are empty or different lengths, if a DSCR
            target is non-positive, if ``debt_ratio_max`` is outside ``(0, 1]``,
            or if ``capex`` is non-positive.
    """
    cfads_p50 = [float(x) for x in cfads_p50]
    cfads_p99 = [float(x) for x in cfads_p99]

    if not cfads_p50 or not cfads_p99:
        raise ValueError("CFADS arrays cannot be empty")
    if len(cfads_p50) != len(cfads_p99):
        raise ValueError("CFADS P50 and P99 arrays must have the same length")
    if dscr_target_p50 <= 0.0 or dscr_target_p99 <= 0.0:
        raise ValueError("DSCR target must be positive")
    if not (0.0 < debt_ratio_max <= 1.0):
        raise ValueError("Debt ratio must be in (0, 1]")
    if capex <= 0.0:
        raise ValueError("CAPEX must be positive")

    def _size_one(
        cfads: Sequence[float], target: float
    ) -> Tuple[List[float], float, List[float], float]:
        service = [cf / target for cf in cfads]
        capacity = _npv(service, debt_rate)
        profile = [
            (cf / svc) if svc > 0 else float("inf")
            for cf, svc in zip(cfads, service, strict=True)
        ]
        min_dscr = min(profile) if profile else 0.0
        return service, capacity, profile, min_dscr

    service_p50, debt_p50, profile_p50, min_dscr_p50 = _size_one(
        cfads_p50, dscr_target_p50
    )
    service_p99, debt_p99, profile_p99, min_dscr_p99 = _size_one(
        cfads_p99, dscr_target_p99
    )

    ratio_cap = capex * debt_ratio_max
    debt_uncapped = min(debt_p50, debt_p99)
    debt_sized = min(debt_uncapped, ratio_cap)

    if debt_sized < debt_uncapped:
        binding_constraint = "RATIO_CAP"
    elif debt_p99 <= debt_p50:
        binding_constraint = "P99"
    else:
        binding_constraint = "P50"

    downside_impact_pct = (
        (debt_p50 - debt_p99) / debt_p50 * 100.0 if debt_p50 > 0 else 0.0
    )

    return {
        "debt_sized": debt_sized,
        "debt_p50": debt_p50,
        "debt_p99": debt_p99,
        "binding_constraint": binding_constraint,
        "debt_service_p50": service_p50,
        "debt_service_p99": service_p99,
        "dscr_profile_p50": profile_p50,
        "dscr_profile_p99": profile_p99,
        "min_dscr_p50": min_dscr_p50,
        "min_dscr_p99": min_dscr_p99,
        "dscr_target_p50": dscr_target_p50,
        "dscr_target_p99": dscr_target_p99,
        "debt_ratio_cap": ratio_cap,
        "capex": capex,
        "downside_impact_pct": downside_impact_pct,
    }
