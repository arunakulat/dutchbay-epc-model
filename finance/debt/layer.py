"""The debt layer: schedules, service, coverage ratios and fees per period."""

from __future__ import annotations

import logging
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from finance.debt.capex import _extract_capex_usd
from finance.debt.constants import (
    _AMORT_ANNUITY_STYLES,
    _AMORT_DEFAULT_STYLE,
    _AMORT_SCULPTED_STYLES,
    _AMORT_VALID_STYLES,
)
from finance.debt.construction import calculate_construction_drawdowns, calculate_idc
from finance.debt.dated_schedule import (
    apply_dated_schedule_lkr,
    apply_dated_schedule_usd,
    resolve_dated_schedules,
)
from finance.debt.helpers import _as_float, _npv, _required_number
from finance.debt.placeholders import _allow_toy_capex_fallback
from finance.debt.schedules import _annuity_schedule, _sculpted_schedule, _solve_mix
from finance.debt.terms import (
    _build_cfads_timeline,
    _extract_financing_terms,
    _financing_key_prefix,
    _resolve_construction_periods,
    placeholder_construction_schedule,
    placeholder_debt_drawdown_pct,
    resolve_sizing_dscr_basis,
    rows_carry_post_fee_cfads,
)
from finance.debt.tranche_currency import (
    fx_by_debt_period,
    native_lkr_schedule,
    resolve_tranche_currency,
)

if TYPE_CHECKING:
    from finance.monthly_cascade_v14 import MonthlyCascade

# The engine logged as ``finance.debt_v14`` before the split; keep that name so
# log filters and caplog assertions still see these records.
logger = logging.getLogger("finance.debt_v14")

# Match finance.equity_distribution_v14_hydra._DSCR_LOCKUP_EPS so sub-ULP sculpt
# representation noise does not flip audit_status from PASS to REVIEW (#1508).
_DSCR_LOCKUP_EPS = 1e-9


def apply_debt_layer(
    params: Dict[str, Any],
    annual_rows: List[Dict[str, Any]],
    *,
    quarterly_cfads_scale: float = 1.0,
    cascade_source: Optional[Callable[[], MonthlyCascade]] = None,
) -> Dict[str, Any]:
    """Core v14 debt engine.

    Returns a rich dict used internally by plan_debt and the analytics layer.
    ``cascade_source`` is passed on to
    :func:`finance.quarterly_sculpting_v14.build_quarterly_sculpted_schedule`.
    """
    p = _extract_financing_terms(params)

    construction_periods = _resolve_construction_periods(params)
    # The compact ``financing`` schema passes through extraction without
    # placeholders; size them to the period count here too (#1570).
    construction_schedule = p.get("construction_schedule")
    if construction_schedule is None:
        construction_schedule = placeholder_construction_schedule(construction_periods)
    drawdown_pct = p.get("debt_drawdown_pct")
    if drawdown_pct is None:
        drawdown_pct = placeholder_debt_drawdown_pct(construction_periods)
    prefix = _financing_key_prefix(params)
    debt_ratio = _required_number(p.get("debt_ratio"), f"{prefix}debt_ratio")
    if debt_ratio < 0.0 or debt_ratio > 1.0:
        raise ValueError(
            f"{prefix}debt_ratio must lie in [0.0, 1.0] (0%–100% of CAPEX); got {debt_ratio!r}"
        )
    tenor = max(0, int(_required_number(p.get("tenor_years"), f"{prefix}tenor_years")))
    years_io = max(0, int(_as_float(p.get("interest_only_years"), 0)))
    amort_raw = p.get("amortization_style", _AMORT_DEFAULT_STYLE)
    if amort_raw is not None and not isinstance(amort_raw, str):
        # A present-but-non-string style (YAML `5`, `true`) is a config error, not
        # a stylistic typo: reject it loudly instead of warn-falling-back (#683 —
        # the #585 cluster's one tolerance increase, reverted to fail-loud).
        raise ValueError(
            "amortization_style (under Financing_Terms / financing / debt) must be "
            f"a string (got {amort_raw!r}); "
            f"valid: {'/'.join(sorted(_AMORT_VALID_STYLES))}"
        )
    amortization = str(amort_raw or _AMORT_DEFAULT_STYLE).lower()
    if amortization not in _AMORT_VALID_STYLES:
        logger.warning(
            "Unknown amortization_style %r; falling back to %s "
            "(valid: %s -> annuity schedule; %s -> DSCR-sculpted schedule)",
            amortization,
            _AMORT_DEFAULT_STYLE,
            "/".join(_AMORT_ANNUITY_STYLES),
            "/".join(_AMORT_SCULPTED_STYLES),
        )
        amortization = _AMORT_DEFAULT_STYLE
    target_dscr = _required_number(p.get("target_dscr"), f"{prefix}target_dscr")

    # Annual credit-support fees (#737): DFI partial-credit-guarantee fee + PRI premium,
    # each an annual rate on the OUTSTANDING senior debt (ADB PCG convention). Config
    # decimals under Financing_Terms.fees; absent keys -> 0.0 -> byte-identical. The
    # combined rate is charged senior to debt service (reduces the CFADS used for
    # sculpting AND the reported DSCR/LLCR/PLCR coverage bases) and is exposed per
    # period as senior_fee_usd for the pipeline's reported rows. USD throughout — the
    # tranche balances and cfads_usd share the numeraire, so no FX enters here.
    fees_cfg = p.get("fees")
    fees_map: Mapping[str, Any] = fees_cfg if isinstance(fees_cfg, Mapping) else {}
    guarantee_fee_rate = _as_float(fees_map.get("guarantee_fee_pct_per_year"), 0.0)
    pri_premium_rate = _as_float(fees_map.get("pri_premium_pct_per_year"), 0.0)
    senior_fee_rate = guarantee_fee_rate + pri_premium_rate
    if guarantee_fee_rate < 0.0 or pri_premium_rate < 0.0 or senior_fee_rate >= 1.0:
        raise ValueError(
            "Financing_Terms.fees guarantee_fee_pct_per_year / pri_premium_pct_per_year "
            f"must be non-negative decimals well below 1.0 (got {guarantee_fee_rate!r} "
            f"and {pri_premium_rate!r}); e.g. 75 bps -> 0.0075."
        )
    post_fee_rows = rows_carry_post_fee_cfads(params, annual_rows)

    capex = _extract_capex_usd(params)
    debt_total = capex * debt_ratio

    logger.debug(
        "V14 Debt: %d-yr construction, %d-yr tenor, CAPEX=%.2f, debt=%.2f",
        construction_periods,
        tenor,
        capex,
        debt_total,
    )

    tranches = _solve_mix(p, debt_total)
    # #2295 T7 (slice 3): per-tranche currency terms. Default-off: undeclared, every
    # tranche stays on the USD numeraire.
    tranche_currency = resolve_tranche_currency(params)
    native_lkr = tranche_currency["LKR"].native_lkr
    # #2295 T8 (slice 3b): per-tranche dated repayment schedule. Default-off: undeclared,
    # every tranche uses the engine-built annuity or sculpted schedule.
    dated_schedules = resolve_dated_schedules(params)

    # A1/#65/#93: refuse to silently model COST-FREE debt. _solve_mix falls back to a 0.0
    # tranche rate when a scenario sizes debt but omits an explicit Financing_Terms.rates /
    # debt.rates block — servicing the whole facility at zero interest, which flatters
    # CFADS-after-debt, DSCR and equity IRR (and, separately, defaults the currency split to
    # 100% USD, stripping the LKR natural hedge). Fail loud unless allow_toy_fallback is
    # explicitly set (the same opt-in already guarding toy CAPEX). Canonical scenarios
    # declare their tranche rates, so this never trips for them.
    if debt_total > 0 and not _allow_toy_capex_fallback(params):
        funded_rates = [tr.rate for tr in tranches.values() if tr.principal > 0]
        if funded_rates and all(rate <= 0.0 for rate in funded_rates):
            raise ValueError(
                f"Debt of {debt_total:,.0f} sized but every funded tranche resolves to a "
                "0.0 interest rate — no explicit Financing_Terms.rates / debt.rates block. "
                "Refusing to model cost-free debt; declare the tranche rates "
                "(lkr_nominal / usd_nominal / dfi_nominal) or set allow_toy_fallback=true."
            )

    idc_schedule: Dict[str, List[float]] = {}
    total_idc_by_tranche: Dict[str, float] = {}

    for name, tr in tranches.items():
        drawn = calculate_construction_drawdowns(
            tr.principal, construction_schedule, drawdown_pct
        )
        idc_list, idc_cap = calculate_idc(drawn, tr.rate, construction_periods)
        idc_schedule[name] = idc_list
        total_idc_by_tranche[name] = idc_cap
        tr.principal += idc_cap

    principal_after_idc = {n: t.principal for n, t in tranches.items()}

    from finance.quarterly_sculpting_v14 import (
        QuarterlySculptingResult,
        build_quarterly_sculpted_schedule,
        is_quarterly_sculpting_enabled,
    )

    qs_result: Optional[QuarterlySculptingResult] = None
    if dated_schedules and is_quarterly_sculpting_enabled(params):
        first_dated = next(iter(dated_schedules.values()))
        raise ValueError(
            f"{first_dated.source}: a dated repayment schedule is not modelled with "
            "quarterly sculpting yet (#2295 T8)."
        )
    if native_lkr and is_quarterly_sculpting_enabled(params):
        raise ValueError(
            f"{tranche_currency['LKR'].source}: an LKR-denominated tranche is not "
            "modelled with quarterly sculpting yet (#2295 T7)."
        )
    if is_quarterly_sculpting_enabled(params):
        qs_result = build_quarterly_sculpted_schedule(
            config=params,
            annual_rows=annual_rows,
            tranches=tranches,
            tenor_years=tenor,
            years_io=years_io,
            target_dscr=target_dscr,
            senior_fee_rate=senior_fee_rate,
            amortization_style=amortization,
            quarterly_cfads_scale=quarterly_cfads_scale,
            cascade_source=cascade_source,
            rows_already_net_of_fee=post_fee_rows,
        )
        has_bridge = qs_result.bridge_period is not None
        bridge_debt_period = construction_periods if has_bridge else None
        first_op_period = construction_periods + (1 if has_bridge else 0)
        cfads_ext = [0.0] * construction_periods + list(qs_result.annual_cfads_usd)
        timeline_periods = max(first_op_period + tenor, len(cfads_ext))
        while len(cfads_ext) < timeline_periods:
            cfads_ext.append(0.0)
        annual_row_debt_period_map = [
            {
                "annual_row_index": row_index,
                "year": row.get("year", row_index + 1),
                "debt_period": first_op_period + row_index,
                "cfads_usd": float(cfads_ext[first_op_period + row_index]),
            }
            for row_index, row in enumerate(annual_rows)
        ]
        cfads = [float(m["cfads_usd"]) for m in annual_row_debt_period_map]
        schedules = {
            k: list(qs_result.annual_aggregated_schedules[k]) for k in tranches
        }
    else:
        cfads = [float(a.get("cfads_usd", 0.0)) for a in annual_rows]
        (
            cfads_ext,
            annual_row_debt_period_map,
            timeline_periods,
            bridge_debt_period,
        ) = _build_cfads_timeline(annual_rows, cfads, construction_periods, tenor)

        amort_years = max(0, tenor - years_io)
        if amortization in _AMORT_ANNUITY_STYLES:
            schedules = {
                k: _annuity_schedule(t, amort_years) for k, t in tranches.items()
            }
        else:
            schedules = _sculpted_schedule(
                tranches,
                amort_years,
                cfads_ext[construction_periods:],
                target_dscr,
                senior_fee_rate=0.0 if post_fee_rows else senior_fee_rate,
                # #1845: on the annual-covenant basis the bridge's service, which
                # dscr_by_year folds into operating year 1, comes out of year 1's sculpt.
                folded_index=(
                    bridge_debt_period - construction_periods
                    if bridge_debt_period is not None
                    and resolve_sizing_dscr_basis(params) == "annual_covenant"
                    else None
                ),
            )

    for k in schedules:
        schedules[k] = [(0.0, 0.0, 0.0)] * construction_periods + schedules[k]

    # #2295 T8 (slice 3b): apply any declared USD dated repayment schedules.
    for k, dated in dated_schedules.items():
        if dated.currency == "USD":
            schedules[k] = apply_dated_schedule_usd(
                dated,
                principal_after_idc.get(k, 0.0),
                construction_periods,
                timeline_periods,
            )

    # #2295 T7: an LKR-denominated tranche keeps the repayment profile built above, in
    # LKR, and each period's service is converted to USD at that period's fx_rate.
    native_lkr_detail: Optional[Dict[str, Any]] = None
    lkr_fx: List[Optional[float]] = []
    lkr_opening_usd: List[float] = []
    lkr_closing_usd: List[float] = []
    if native_lkr and principal_after_idc.get("LKR", 0.0) > 0.0:
        lkr_fx = fx_by_debt_period(
            annual_rows,
            annual_row_debt_period_map,
            timeline_periods,
            None if bridge_debt_period is None else int(bridge_debt_period),
        )
        if "LKR" in dated_schedules and dated_schedules["LKR"].currency == "LKR":
            (
                schedules["LKR"],
                lkr_opening_usd,
                lkr_closing_usd,
                native_lkr_detail,
            ) = apply_dated_schedule_lkr(
                dated_schedules["LKR"],
                principal_after_idc["LKR"],
                construction_periods,
                timeline_periods,
                lkr_fx,
            )
        else:
            (
                schedules["LKR"],
                lkr_opening_usd,
                lkr_closing_usd,
                native_lkr_detail,
            ) = native_lkr_schedule(
                schedules["LKR"],
                principal_after_idc["LKR"],
                tranches["LKR"].rate,
                lkr_fx,
            )
    elif "LKR" in dated_schedules and dated_schedules["LKR"].currency == "LKR":
        raise ValueError(
            f"{dated_schedules['LKR'].source}: an LKR-denominated dated schedule "
            "requires positive LKR tranche principal after IDC (#2295 T8)."
        )

    dscr_series: List[Optional[float]] = []
    debt_service_total: List[float] = []
    # Per-period INTEREST (the [0] element of each (interest, principal, service) tuple),
    # parallel to debt_service_total and on the SAME period index. Used by the equity
    # waterfall to charge a grossed-up non-resident interest WHT (CESSPIT wht_gross_up).
    interest_total: List[float] = []
    debt_outstanding: List[float] = []
    # Per-period senior credit-support fee (#737): senior_fee_rate x the OPENING
    # outstanding balance — the SAME base the sculpt netted, so the reported DSCR lands
    # exactly on the sculpt target. Charged for operating periods only; 0.0 during
    # construction (no operations to bear an ops-period fee) and for the synthetic
    # half-year bridge period (it maps to no operating row, so a fee there could never
    # reach the reported CFADS rows — the consistency requirement wins).
    senior_fee_schedule: List[float] = []

    out_bals = {k: t.principal for k, t in tranches.items()}

    for period in range(timeline_periods):
        if native_lkr_detail:
            # The LKR balance's USD value moves with the period's fx_rate.
            if period < len(lkr_opening_usd):
                out_bals["LKR"] = lkr_opening_usd[period]
            elif period < len(lkr_fx) and lkr_fx[period]:
                out_bals["LKR"] = (
                    float(native_lkr_detail["balance_lkr_remaining"]) / lkr_fx[period]  # type: ignore[operator]
                )
        opening_outstanding = sum(out_bals.values())
        debt_outstanding.append(opening_outstanding)
        fee_applies = period >= construction_periods and (
            bridge_debt_period is None or period != int(bridge_debt_period)
        )
        if not fee_applies:
            fee_period = 0.0
        elif qs_result is not None and (
            0 <= (period - construction_periods) < len(qs_result.annual_senior_fees_usd)
        ):
            fee_period = qs_result.annual_senior_fees_usd[period - construction_periods]
        else:
            fee_period = senior_fee_rate * opening_outstanding
        senior_fee_schedule.append(fee_period)
        svc = 0.0
        intr = 0.0
        for k in schedules:
            if period < len(schedules[k]):
                interest_k, princ, service = schedules[k][period]
                svc += service
                intr += interest_k
                if native_lkr_detail and k == "LKR":
                    out_bals[k] = lkr_closing_usd[period]
                else:
                    out_bals[k] = max(0.0, out_bals[k] - princ)
        debt_service_total.append(svc)
        interest_total.append(intr)
        cf = cfads_ext[period] if period < len(cfads_ext) else 0.0
        cf_net = cf if post_fee_rows else (cf - fee_period)

        if period < construction_periods:
            dscr_series.append(None)
        elif svc > 0:
            dscr_series.append(cf_net / svc)
        else:
            dscr_series.append(None)

    # The "bridge" lead-in period carries real scheduled debt service but maps to no
    # operating row. Fold its service into operating year 1's reported DSCR so the
    # per-year covenant coverage matches what equity actually bears (audit finding 2.2):
    # year 1 covers its OWN period's service PLUS the orphaned bridge service. Without
    # this, year 1 read the phantom interest-only period's ~2.6x instead of the ~1.30 it
    # truly achieves once the bridge service is included.
    mapped_periods = {int(m["debt_period"]) for m in annual_row_debt_period_map}
    bridge_extra_service = 0.0
    if (
        bridge_debt_period is not None
        and int(bridge_debt_period) not in mapped_periods
        and 0 <= int(bridge_debt_period) < len(debt_service_total)
    ):
        bridge_extra_service = float(debt_service_total[int(bridge_debt_period)])

    dscr_by_year: Dict[Any, Optional[float]] = {}
    for row_i, mapping in enumerate(annual_row_debt_period_map):
        debt_period = int(mapping["debt_period"])
        year_key = mapping.get("year", mapping["annual_row_index"] + 1)
        if debt_period >= len(dscr_series) or dscr_series[debt_period] is None:
            dscr_by_year[year_key] = None
        elif row_i == 0 and bridge_extra_service > 0.0:
            cf = cfads_ext[debt_period] if debt_period < len(cfads_ext) else 0.0
            # Net year 1's own senior fee (#737), same as dscr_series does; the bridge
            # period itself carries no fee (see senior_fee_schedule above).
            fee = (
                senior_fee_schedule[debt_period]
                if debt_period < len(senior_fee_schedule)
                else 0.0
            )
            svc = float(debt_service_total[debt_period]) + bridge_extra_service
            cf_y1_net = cf if post_fee_rows else (cf - fee)
            dscr_by_year[year_key] = (cf_y1_net / svc) if svc > 0 else None
        else:
            dscr_by_year[year_key] = dscr_series[debt_period]

    dscr_op = [
        d
        for i, d in enumerate(dscr_series)
        if i >= construction_periods and d is not None
    ]
    dscr_min = min(dscr_op) if dscr_op else 0.0
    folded_dscr_op = [float(v) for v in dscr_by_year.values() if v is not None]
    if dscr_op and folded_dscr_op:
        audit_dscr_min = min(min(dscr_op), min(folded_dscr_op))
    elif folded_dscr_op:
        audit_dscr_min = min(folded_dscr_op)
    else:
        audit_dscr_min = dscr_min
    if qs_result is not None and qs_result.quarterly_dscr_min is not None:
        audit_dscr_min = min(audit_dscr_min, float(qs_result.quarterly_dscr_min))

    debt_principal_total = sum(principal_after_idc.values())

    if debt_principal_total > 0:
        weighted_rate_num = 0.0
        for name, tr in tranches.items():
            principal = principal_after_idc.get(name, tr.principal)
            weighted_rate_num += principal * tr.rate
        avg_debt_rate = weighted_rate_num / debt_principal_total
    else:
        avg_debt_rate = 0.0

    # LLCR/PLCR discount convention (CCCDIR, single source): coverage ratios discount CFADS
    # at the COST OF DEBT — avg_debt_rate (the weighted tranche rate) — which is the textbook
    # LLCR/PLCR convention. Override per scenario via Financing_Terms.covenants.{llcr,plcr}
    # _discount_rate. NOTE: the old top-level `metrics.{llcr,plcr}_discount_rate: 0.10` keys
    # were DECORATIVE — never read here (this reads Financing_Terms.covenants) so they were
    # silently ignored; they were removed from the scenarios (round-8) rather than honoured,
    # since avg_debt_rate is the intended convention (honouring 0.10 would have understated
    # coverage ~11-12%: LLCR 1.243->1.108, PLCR 1.340->1.174).
    cov_cfg = (p.get("covenants") or {}) if isinstance(p, dict) else {}
    llcr_discount_rate = _as_float(cov_cfg.get("llcr_discount_rate"), avg_debt_rate)
    plcr_discount_rate = _as_float(cov_cfg.get("plcr_discount_rate"), avg_debt_rate)

    # cfads is built from annual_rows, which are OPERATING years only (no construction
    # periods) — see the `cfads = [... for a in annual_rows]` above. The old
    # `cfads[construction_periods:]` therefore dropped the first construction_periods
    # OPERATING years (the highest-CFADS years, which DO carry debt service from operating
    # year 1) and pushed the window past the loan life — understating LLCR/PLCR. The loan
    # amortises over operating years 1..tenor (debt service starts in operating year 1, debt
    # period = construction_periods+1), and the project life is all operating years, so:
    #
    # LLCR-WINDOW CONVENTION (round-5 #2, deliberate — keep tenor window): the LLCR
    # numerator is CFADS over the loan LIFE measured in operating years, i.e. cfads[:tenor]
    # (the first `tenor` operating years). Note this is NOT byte-identical to the set of
    # internal debt-service periods: the sculpting introduces a synthetic half-year "bridge"
    # lead-in period that bears scheduled service but maps to no operating row (its service
    # is folded into operating year 1 for the per-year DSCR — see dscr_by_year above). As a
    # result cfads[:tenor] skips that sub-operating bridge period and includes one trailing
    # operating year beyond the last service period; re-aligning the numerator to the exact
    # debt-service-bearing periods would move LLCR by ~1.7% (≈1.243 -> ~1.222 on the lender
    # case). We KEEP the tenor-in-operating-years window: it is the standard loan-life
    # convention, internally consistent with PLCR (full operating horizon) and the project
    # life, and the divergence is an artifact of the bridge period, not an economic extra
    # year of loan life. PLCR uses the full operating horizon.
    # #737: LLCR/PLCR discount CFADS *available for debt service*, and the senior
    # credit-support fee ranks above debt service — so the numerator nets the SAME
    # per-period fee the DSCR series charges (via the canonical row->debt-period map).
    # Leaving the numerator pre-fee would overstate coverage relative to the reported
    # (fee-netted) CFADS rows and the DSCR series. 0.0 fees -> byte-identical.
    llcr, plcr = _coverage_ratios(
        cfads=cfads,
        senior_fee_schedule=(
            [0.0] * len(senior_fee_schedule) if post_fee_rows else senior_fee_schedule
        ),
        annual_row_debt_period_map=annual_row_debt_period_map,
        tenor=tenor,
        debt_principal_total=debt_principal_total,
        llcr_discount_rate=llcr_discount_rate,
        plcr_discount_rate=plcr_discount_rate,
    )

    fx_values: List[float] = []
    for row in annual_rows:
        fx_val = row.get("fx_rate")
        if fx_val is not None:
            try:
                fx_values.append(float(fx_val))
            except (TypeError, ValueError):
                continue

    fx_min = min(fx_values) if fx_values else None
    fx_max = max(fx_values) if fx_values else None
    fx_avg = sum(fx_values) / len(fx_values) if fx_values else None

    result: Dict[str, Any] = {
        "dscr_series": dscr_series,
        "dscr_by_year": dscr_by_year,
        "dscr_min": dscr_min,
        "debt_service_total": debt_service_total,
        "interest_total": interest_total,
        "debt_outstanding": debt_outstanding,
        "senior_fee_usd": senior_fee_schedule,
        "senior_fee_rate": senior_fee_rate,
        "balloon_remaining": sum(out_bals.values()),
        "construction_periods": construction_periods,
        "construction_schedule": construction_schedule,
        "idc_schedule": idc_schedule,
        "idc_by_tranche": total_idc_by_tranche,
        "principal_after_idc": principal_after_idc,
        "total_idc_capitalized": sum(total_idc_by_tranche.values()),
        "timeline_periods": timeline_periods,
        "tenor_years": tenor,
        "tenor_outruns_operating_life": bool(annual_rows and tenor > len(annual_rows)),
        "cfads_extended": cfads_ext,
        "cfads_bridge_debt_period": bridge_debt_period,
        "cfads_bridge_usd": (
            float(cfads_ext[bridge_debt_period])
            if bridge_debt_period is not None
            and 0 <= bridge_debt_period < len(cfads_ext)
            else 0.0
        ),
        "annual_row_debt_period_map": annual_row_debt_period_map,
        "debt_schedules": schedules,
        "audit_status": (
            "PASS" if audit_dscr_min >= target_dscr - _DSCR_LOCKUP_EPS else "REVIEW"
        ),
        "debt_total": debt_total,
        "avg_debt_rate": avg_debt_rate,
        "llcr": llcr,
        "plcr": plcr,
        "llcr_discount_rate": llcr_discount_rate,
        "plcr_discount_rate": plcr_discount_rate,
        "fx_min": fx_min,
        "fx_max": fx_max,
        "fx_avg": fx_avg,
    }
    if qs_result is not None:
        result["quarterly_sculpting"] = qs_result.to_dict()
    if any(tc.source != "not_declared" for tc in tranche_currency.values()):
        # #2295 T7: published only when the scenario declares tranche currencies.
        result["tranche_currency"] = {
            name: {
                "denomination": tc.denomination,
                "repayment_currency": tc.repayment_currency,
                "source": tc.source,
                **(
                    (native_lkr_detail or {}) if name == "LKR" and tc.native_lkr else {}
                ),
            }
            for name, tc in tranche_currency.items()
        }
    if dated_schedules:
        # #2295 T8: published only when the scenario declares dated schedules.
        result["dated_schedule"] = {
            name: {
                "currency": ds.currency,
                "source": ds.source,
                "source_reference": ds.source_reference,
                "authority": ds.native_schedule.authority,
                "event_count": len(ds.native_schedule.payments),
                "period_count": len(ds.native_schedule.periods),
                "total_interest": ds.total_interest_native,
                "total_principal": ds.total_principal_native,
                "total_service": ds.total_service_native,
            }
            for name, ds in dated_schedules.items()
        }
    return result


def _coverage_ratios(
    *,
    cfads: Sequence[float],
    senior_fee_schedule: Sequence[float],
    annual_row_debt_period_map: Sequence[Mapping[str, Any]],
    tenor: int,
    debt_principal_total: float,
    llcr_discount_rate: float,
    plcr_discount_rate: float,
) -> Tuple[float, float]:
    """LLCR and PLCR on per-row CFADS net of each row's senior credit-support fee.

    The window and discount conventions are documented where
    :func:`apply_debt_layer` calls this. :func:`plan_debt` calls it again once the
    balloon's post-maturity fee is known, so both ratios net the fee on the balance
    actually outstanding.
    """
    fee_by_row: Dict[int, float] = {}
    for mapping in annual_row_debt_period_map:
        debt_period = int(mapping["debt_period"])
        if 0 <= debt_period < len(senior_fee_schedule):
            fee_by_row[int(mapping["annual_row_index"])] = senior_fee_schedule[
                debt_period
            ]
    project_cfads = [
        value - fee_by_row.get(row_i, 0.0) for row_i, value in enumerate(cfads)
    ]
    cfads_for_llcr = project_cfads[:tenor] if tenor > 0 else []

    llcr = (
        _npv(cfads_for_llcr, llcr_discount_rate) / debt_principal_total
        if debt_principal_total > 0 and cfads_for_llcr
        else 0.0
    )
    plcr = (
        _npv(project_cfads, plcr_discount_rate) / debt_principal_total
        if debt_principal_total > 0 and project_cfads
        else 0.0
    )
    return llcr, plcr
