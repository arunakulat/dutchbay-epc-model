from __future__ import annotations

import logging
import math
from dataclasses import asdict, dataclass
from datetime import date
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    List,
    Literal,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

if TYPE_CHECKING:
    from finance.debt_v14 import (
        ModelFinancingSchedule,
        NativeFinancingSchedule,
    )

from analytics.config_schema import RequiredFieldSpec, register_required_fields

from .bess_project_economics import resolve_bess_spv_cfads_fold_series
from .bess_revenue import (
    bess_augmentation_capex_lkr_for_year,
    bess_revenue_lkr_for_year,
    bess_standby_cost_lkr_for_year,
    resolve_bess_specs,
)
from .cashflow_v14_contracts import CashflowParams, FxHedge
from .cashflow_v14_fx import (
    _financial_close_spot,
    _fx_curve,
    _hedged_usd,
    _resolve_fx_hedge,
)
from .cashflow_v14_params import (
    PROJECT_LIFE_FIELDS,
    _build_cashflow_params,
    validate_parameters,
)
from .cashflow_v14_production import (
    _apply_risk_haircut,
    _calculate_revenue_lkr,
    _calculate_statutory_deductions,
    calculate_net_production_for_year,
    opex_for_year,
    resolve_tech_generation_specs,
    validate_storage_capex_declared,
)
from .cashflow_v14_tax import (
    DepreciationSchedule,
    TaxConfig,
    TaxProfile,
    TaxResult,
    build_tax_profile,
    build_tax_series,
    calculate_tax,
)
from .cashflow_v14_utils import CAPEX_TOTAL_PATHS, as_float, get_nested, resolve_first
from .import_levies import capex_uplift_from_config
from .tariff_indexation import (
    OmIndexation,
    resolve_om_indexation,
    tariff_lkr_per_kwh_for_year,
)

logger = logging.getLogger(__name__)

"""
Cash flow engine for DutchBay V14 (CFADS and annual rows).

This module is the **canonical** place where project CFADS is defined
for the v14 finance stack. It is designed to be:

- Lender-grade (DFI / World Bank / IFC compatible)
- Statute-aware for Sri Lanka BOI / Inland Revenue Act (interest shield,
  tax holidays, enhanced capital allowances)
- YAML-driven (scenarios feed a single config dict)
- Stable and schema-guard-friendly for the v14 pipeline.

Public surface
--------------

- validate_parameters(config) -> [] or raises ValueError
- build_annual_cfads(config, ...) -> list[float]
- build_annual_rows(config, ...) -> list[dict[str, float]]
- build_annual_rows_efficient(config, ...) -> list[dict[str, float]] (NEW: with loss carry-forward)
- calculate_single_year_cfads(params, ...) -> dict[str, float]

`build_annual_rows` is the primary feedstock for:

- debt_v14.plan_debt (DSCR / covenants)
- contracts_v14.build_cashflow_result_from_annual_rows (CashflowResult)

CFADS DEFINITION (v14)
----------------------

For each year t, this engine defines CFADS as:

cfads_final_lkr[t] =
    revenue_lkr
    - statutory_deductions
    - opex_lkr
    - tax_lkr(pretax_cfads, interest_shield, depreciation, loss_carryforward)
    - risk_haircut

This is the only definition that debt_v14 and the analytics stack are
allowed to rely on. Any alternative "CFADS" views must be derived from
the row-wise breakdown returned here.

Tax Engine (v14)
----------------

The new TaxProfile engine provides:

1. TaxConfig: YAML contract (immutable)
2. TaxProfile: Execution-ready config (with pre-computed depreciation schedule)
3. TaxResult: Per-year result (immutable)
4. build_tax_series: Batch processing with loss carry-forward tracking
5. calculate_tax: Per-year calculation (for single-year views)

Key improvements over v13:
- Loss carry-forward correctly accumulated across years
- Tax holiday years explicit (no ambiguity)
- Interest deductibility config-driven
- WHT separated from CIT (correct cash flow modeling)
- All tax parameters unified in TaxProfile (not scattered across calls)
"""

# =============================================================================
# Internal context preparation
# =============================================================================


def _resolve_tariff_om_indexation(
    config: Dict[str, Any], params_dict: Dict[str, Any]
) -> Optional[OmIndexation]:
    """Resolve ``tariff.om_indexation`` (L-9) and check the BESS specs that ride it.

    Returns ``None`` when the scenario declares no block. A ``type: bess`` energy-tariff
    block that declares an ``escalable_om_lkr_per_kwh`` needs the scenario's index, so
    without the block it is refused rather than silently held flat (FRAMEWORK-02).
    """
    indexation = resolve_om_indexation(
        config, base_tariff_lkr_per_kwh=float(params_dict["tariff_lkr_per_kwh"])
    )
    if indexation is None:
        for spec in params_dict.get("bess_revenue_specs") or []:
            if float(spec.get("escalable_om_lkr_per_kwh", 0.0)) > 0.0:
                raise ValueError(
                    f"generation.technologies['{spec.get('technology')}'].revenue declares "
                    "escalable_om_lkr_per_kwh, but the scenario has no "
                    "tariff.om_indexation block to index it on"
                )
    return indexation


def _tax_base_capex_usd(config: Dict[str, Any]) -> Optional[float]:
    """Return the pre-levy project capex in USD that debt sizing and NPV resolve.

    The tax base reads the debt engine's resolver
    (``finance.debt.capex._extract_capex_base_usd``), the one ``analytics.core.metrics``
    delegates to, so ``capex.usd_total``, its aliases (``capex.total_capex``,
    ``finance.capex_usd`` and the rest) and a ``derive_from_breakdown`` sum all give
    the same base. The levy uplift is added by the caller, as before.

    The resolver's toy fallback is never taken here: a toy capex is a debt-sizing
    convenience, not a cost to depreciate.

    Args:
        config: Scenario configuration, after native capex normalisation.

    Returns:
        The capex in USD, or ``None`` when the configuration states no project capex
        (no depreciation, as before).

    Raises:
        ValueError: A project capex is stated but does not resolve to an amount, so
            the run would otherwise book no tax depreciation without saying so.
    """
    from .cost_input_currency import has_usd_capex
    from .debt_v14 import _FORBID_TOY_FALLBACK_KEY, _extract_capex_base_usd

    if not has_usd_capex(config):
        return None
    # A malformed canonical amount still fails naming its key (#683); the resolver
    # alone would skip it and report only that no capex was found.
    as_float(get_nested(config, ["capex", "usd_total"], None), key="capex.usd_total")
    # Two different totals are refused as such, not as a cost that is missing (#3061).
    resolve_first(config, *CAPEX_TOTAL_PATHS)
    try:
        return _extract_capex_base_usd({**config, _FORBID_TOY_FALLBACK_KEY: True})
    except ValueError as exc:
        raise ValueError(
            "tax depreciation base: a project capex is stated but does not resolve "
            f"to an amount, so no capex would be depreciated ({exc}). State it under "
            "capex.usd_total, or give the tax base explicitly as "
            "tax.depreciable_capex_lkr."
        ) from exc


def _prepare_cashflow_context(
    config: Dict[str, Any],
    fx_curve: Optional[List[float]],
    capex_depreciable_lkr: Optional[float],
    interest_expense_series: Optional[List[float]],
    extra_depreciable_usd: Optional[float] = None,
    senior_fee_lkr_series: Optional[List[float]] = None,
) -> Tuple[
    Dict[str, Any],
    List[float],
    Optional[float],
    List[float],
    int,
    TaxProfile,
    DepreciationSchedule,
    FxHedge,
    List[float],
]:
    """
    Shared context builder for build_annual_cfads and build_annual_rows.

    Returns
    -------
    (params_dict, fx_curve_resolved, capex_depreciable_resolved,
     interest_series, years, tax_profile, depreciation_schedule, fx_hedge,
     senior_fee_series)

    The TaxProfile and DepreciationSchedule are now built upfront and
    reused for all years, avoiding repeated computation and ensuring
    consistent loss carry-forward tracking.

    ``fx_hedge`` carries the resolved FX-forward hedge state (ratio, spread, CIP forward
    curve). It is the null :class:`FxHedge` unless ``fx.hedge_ratio > 0`` — in which case
    the USD-view conversion blends spot with the locked forward (see ``_hedged_usd``).
    """
    from finance.native_cost_inputs import normalize_native_capex

    config = normalize_native_capex(config)
    # Validate parameters before expensive calculations
    validate_parameters(config)

    params_obj: CashflowParams = _build_cashflow_params(config)
    params_dict: Dict[str, Any] = asdict(params_obj)

    # Multi-tech generation (M3): when a generation.technologies block is present,
    # carry per-tech specs so production sums each tech with its own degradation.
    # None for the legacy single-tech path (byte-identical wind-only behaviour).
    params_dict["tech_generation_specs"] = resolve_tech_generation_specs(
        config, params_dict
    )

    # BESS (storage) capacity-charge revenue: a `type: bess` technology earns an
    # availability-based Capacity Charge (LKR/MW/month), NOT generation revenue.
    # None when no BESS block is present -> wind/solar runs stay byte-identical.
    params_dict["bess_revenue_specs"] = resolve_bess_specs(config)
    # #1403: the first-year grid-unavailability lever scales generated energy only. A
    # BESS capacity charge is not energy and is not scaled, so a grid-delayed BESS
    # would keep earning it. Refuse the combination rather than report that revenue.
    if (
        params_dict["bess_revenue_specs"]
        and params_obj.first_year_grid_unavailable_months
    ):
        raise ValueError(
            "project.first_year_grid_unavailable_months is not supported with a "
            "type: bess revenue block: the lever scales generated energy only, so "
            "the BESS capacity charge would still be earned while the grid is "
            "unavailable."
        )

    # L-9: yearly indexation of the tariff's escalable O&M component (PUCSL 2026
    # methodology s.3.1 item 2). None without a tariff.om_indexation block -> the
    # tariff is flat and every run is byte-identical.
    params_dict["tariff_om_indexation"] = _resolve_tariff_om_indexation(
        config, params_dict
    )

    # BESS-3 / CESSPIT: reject a storage asset booked as free revenue — a revenue-
    # producing type:bess block must declare a positive capex_usd (it must then be
    # included in the financed capex.usd_total; full per-tech coupling is ARCH-3).
    validate_storage_capex_declared(config)

    # Tax-loss carry-forward ledger (vintage-aware): the live per-year builders thread
    # this through calculate_single_year_cfads so losses expire after the statutory
    # window (loss_carryforward_years) and survive holiday years. Starts empty.
    params_dict["loss_vintages"] = ()

    years = int(params_obj.project_life_years)
    fold_series = resolve_bess_spv_cfads_fold_series(config, project_years=years)
    params_dict["bess_spv_fold_series"] = fold_series

    # One timeline resolver governs both debt construction and the operating FX
    # start.  The call-time import preserves the finance module's cycle-safe lazy
    # dependency pattern.
    from .debt_v14 import _resolve_construction_periods

    construction_periods = _resolve_construction_periods(config)
    financial_close_spot = _financial_close_spot(config)

    if fx_curve is None:
        fx_curve_resolved = _fx_curve(config, years, period_offset=construction_periods)
    else:
        fx_curve_resolved = list(fx_curve)

    # Ensure we have at least `years` FX points; extend with last known.
    if len(fx_curve_resolved) < years and fx_curve_resolved:
        fx_curve_resolved = fx_curve_resolved + [fx_curve_resolved[-1]] * (
            years - len(fx_curve_resolved)
        )
    elif not fx_curve_resolved:
        fx_curve_resolved = _fx_curve(config, years, period_offset=construction_periods)

    # Authored scalar spot is the financial-close tax/hedge anchor. Explicit config
    # curves and caller-provided ``fx_curve=`` values are already operating paths and
    # are never shifted. Legacy explicit-only, unhedged configs retain curve[0] as the
    # tax basis; an active hedge without a close anchor fails in _resolve_fx_hedge.
    tax_basis_fx = (
        financial_close_spot
        if financial_close_spot is not None
        else fx_curve_resolved[0]
    )

    # Opex currency split (opex.currency_split): the LKR share is fixed in LKR at the
    # same financial-close FX the capex is translated at; the USD share may carry its own
    # parametric FX path (usd_lkr_depreciation_pct), anchored on the financial-close spot
    # and advanced through construction exactly as the model curve is. Unset -> no keys
    # are read and the opex line is byte-identical.
    if params_dict.get("opex_usd_share") is not None:
        params_dict["opex_lkr_base_fx"] = tax_basis_fx
        depr = params_dict.get("opex_usd_lkr_depreciation_pct")
        if depr is None:
            params_dict["opex_usd_fx_path"] = None
        else:
            if financial_close_spot is None:
                raise ValueError(
                    "opex.currency_split.usd_lkr_depreciation_pct needs a scalar "
                    "fx.start_lkr_per_usd (the financial-close spot) to anchor the USD "
                    "share's FX path"
                )
            usd_path = [
                financial_close_spot * (1.0 + float(depr)) ** (construction_periods + i)
                for i in range(years)
            ]
            # An override that moved the model FX curve (an FX stress or a Monte Carlo
            # drift draw) REPLACES the USD share's own path: the share is then
            # translated on the stressed model curve, so a drift of x runs it at x, not
            # at x on top of the authored rate (owner ruling, 2026-11-15). The reference
            # is the fx block the path was authored against. Each curve is compared
            # relative to its own spot: a spot-only or curve-neutral change leaves the
            # shape equal, and the own path (already anchored on the merged spot) is
            # kept. A drift that departs from the authored curve only in a later year
            # replaces the own path from that first drifted year onward; the years
            # before it keep the own path (owner ruling, 2026-11-16 14:28Z), and the
            # drift carries on from the level the own path had reached (14:47Z). An
            # override that named a drift key is a stress whatever its value (owner
            # ruling, 2026-11-16): when its curve never departs from the authored one
            # (the authored drift itself), the model curve replaces the whole path, so
            # there is no jump at that boundary. No reference (every authored scenario)
            # leaves the path as built.
            reference = params_dict.get("opex_usd_fx_reference")
            if reference is not None:
                ref_config = {"fx": reference}
                ref_spot = _financial_close_spot(ref_config)
                if ref_spot is None:
                    raise ValueError(
                        "opex.currency_split.usd_fx_reference needs a scalar "
                        "financial-close spot (start_lkr_per_usd)"
                    )
                ref_curve = _fx_curve(
                    ref_config, years, period_offset=construction_periods
                )
                model_shape = [
                    fx_curve_resolved[i] / financial_close_spot for i in range(years)
                ]
                ref_shape = [ref_curve[i] / ref_spot for i in range(years)]
                # Compared to a relative tolerance: the same curve anchored on two
                # different spots can differ in the last bit once divided back out.
                first_drifted = next(
                    (
                        i
                        for i, (m, r) in enumerate(
                            zip(model_shape, ref_shape, strict=True)
                        )
                        if not math.isclose(m, r, rel_tol=1e-12, abs_tol=0.0)
                    ),
                    None,
                )
                replace_from: Optional[int]
                if params_dict.get("opex_usd_fx_drift_override"):
                    replace_from = 0 if first_drifted is None else first_drifted
                else:
                    # An explicit curve does not scale with the spot, so a spot-only
                    # override changes its spot-relative shape while the curve itself
                    # has not moved. A curve that has not moved is no drift stress, so
                    # the own path (anchored on the merged spot) is kept (#1578, #1730
                    # review).
                    curve_moved = any(
                        not math.isclose(
                            float(fx_curve_resolved[i]), r, rel_tol=1e-12, abs_tol=0.0
                        )
                        for i, r in enumerate(ref_curve[:years])
                    )
                    replace_from = first_drifted if curve_moved else None
                if replace_from == 0:
                    usd_path = [float(fx_curve_resolved[i]) for i in range(years)]
                elif replace_from is not None:
                    # From the first drifted year the stressed curve's year-on-year
                    # moves carry on from the level the own path had reached, so the
                    # path does not step onto the model curve there (owner ruling,
                    # 2026-11-16 14:47Z). From year 1 both start at the
                    # financial-close spot, so the branch above is the same rule.
                    level = usd_path[replace_from - 1]
                    anchor = float(fx_curve_resolved[replace_from - 1])
                    usd_path = usd_path[:replace_from] + [
                        level * float(fx_curve_resolved[i]) / anchor
                        for i in range(replace_from, years)
                    ]
            params_dict["opex_usd_fx_path"] = usd_path

    # Depreciable capex base in LKR – explicit tax base takes precedence.
    capex_dep_resolved = capex_depreciable_lkr
    explicit_tax_dep_lkr = False

    if capex_dep_resolved is None:
        # 1) Explicit tax base if provided
        dep_lkr = as_float(
            get_nested(config, ["tax", "depreciable_capex_lkr"], None),
            key="tax.depreciable_capex_lkr",
        )

        if dep_lkr is None:
            dep_lkr = as_float(
                get_nested(config, ["tax", "dep_base_lkr"], None),
                key="tax.dep_base_lkr",
            )

        if dep_lkr is not None:
            capex_dep_resolved = dep_lkr
            explicit_tax_dep_lkr = True
        else:
            # 2) Project-wide LKR capex
            capex_lkr = as_float(
                get_nested(config, ["capex", "lkr_total"], None),
                key="capex.lkr_total",
            )

            if capex_lkr is not None:
                capex_dep_resolved = capex_lkr
            else:
                # 3) USD capex translated at financial-close FX, read through the
                # same resolver debt sizing and NPV use, so a capex stated under an
                # alias is depreciated too (#1578 next-20 item 3).
                capex_usd = _tax_base_capex_usd(config)

                if capex_usd is not None:
                    capex_dep_resolved = capex_usd * tax_basis_fx

    # #738: capitalized import levies + unrecoverable capex VAT augment the
    # depreciable base. Single uplift source: finance.import_levies — the SAME
    # pure cascade the debt engine's _extract_capex_usd wrapper grosses debt
    # sizing / IDC / equity with — translated at the SAME financial-close FX the USD capex
    # rung above and the IDC augment below use, so tax base, debt and NPV carry
    # the identical uplift on a consistent basis. No double count: the ladder
    # above reads the explicit tax keys or the PRE-LEVY capex resolver, never the
    # levy-inclusive one. Applied additively regardless of which rung resolved (the
    # documented extra_depreciable_usd precedent below); 0.0 when the
    # taxes_indirect block is absent -> byte-identical.
    levies_uplift_usd = capex_uplift_from_config(config)
    if levies_uplift_usd and capex_dep_resolved is not None:
        capex_dep_resolved += levies_uplift_usd * tax_basis_fx

    if (
        fold_series is not None
        and fold_series.incremental_landed_capex_usd > 0.0
        and capex_dep_resolved is not None
        and capex_depreciable_lkr is None
        and not explicit_tax_dep_lkr
    ):
        capex_dep_resolved += fold_series.incremental_landed_capex_usd * tax_basis_fx

    # Optionally augment the depreciable base with extra USD capex — used by the
    # equity-facing pass to capitalize debt IDC into the tax base (#36/#75). The IDC is a
    # debt-financing artifact (interest during construction), so it belongs to the levered
    # equity view, exactly like the interest tax shield; the project/unlevered pass leaves
    # this None and stays byte-identical. Translated at the SAME financial-close FX the USD capex
    # base above uses, so the two are consistent. Applied only when a base was resolved
    # (no base -> no depreciation regardless of any extra).
    if extra_depreciable_usd is not None and capex_dep_resolved is not None:
        capex_dep_resolved += float(extra_depreciable_usd) * tax_basis_fx

    # Interest series alignment
    if interest_expense_series is None:
        interest_series = [0.0] * years
    else:
        interest_series = list(interest_expense_series)

    # Pad or trim to project life
    if len(interest_series) < years:
        interest_series = interest_series + [0.0] * (years - len(interest_series))
    elif len(interest_series) > years:
        interest_series = interest_series[:years]

    # Senior credit-support fee series (#737): per-operating-year LKR fee (guarantee +
    # PRI on outstanding senior debt), computed by the debt engine and FX-translated by
    # the pipeline. Aligned exactly like the interest series; None -> zeros ->
    # byte-identical rows.
    if senior_fee_lkr_series is None:
        senior_fee_series = [0.0] * years
    else:
        senior_fee_series = [float(v or 0.0) for v in senior_fee_lkr_series]
    if len(senior_fee_series) < years:
        senior_fee_series = senior_fee_series + [0.0] * (years - len(senior_fee_series))
    elif len(senior_fee_series) > years:
        senior_fee_series = senior_fee_series[:years]

    # === NEW: Build TaxConfig and TaxProfile upfront ===
    # This avoids repeated computation and ensures consistent tax modeling
    # across all years (especially important for loss carry-forward).

    tax_config = TaxConfig.from_yaml(config)

    # Build depreciation schedule
    _split_mode = tax_config.plant_capex_share is not None
    if tax_config.depreciation_method == "none":
        depreciation_schedule = DepreciationSchedule(
            method="none",
            capex_base=0.0,
            useful_life_years=0,
            annual_amounts=[0.0] * years,
            accumulated_depreciation=[0.0] * years,
            book_value=[0.0] * years,
        )
    elif tax_config.depreciation_method != "straight_line":
        raise ValueError(
            f"tax.depreciation_method unsupported: {tax_config.depreciation_method}"
        )
    elif capex_dep_resolved is not None and (
        _split_mode or tax_config.depreciation_years > 0
    ):
        # Apply enhancement factor if enabled (to the whole base, before any split)
        capex_for_depreciation = capex_dep_resolved * (
            tax_config.enhanced_capital_allowance_multiple
            if tax_config.enhanced_allowance_applies
            else 1.0
        )
        if _split_mode:
            # Post-2025 SL Fourth-Schedule split: plant (short life) + civils (long life).
            # TaxConfig.validate guarantees all three fields are populated whenever
            # plant_capex_share is set (the _split_mode trigger); re-assert here so the
            # contract is explicit and fail-loud at the call site (CESSPIT).
            plant_share = tax_config.plant_capex_share
            plant_life = tax_config.plant_depreciation_years
            civil_life = tax_config.civil_depreciation_years
            if plant_share is None or plant_life is None or civil_life is None:
                raise ValueError(
                    "Split-depreciation mode requires tax.plant_capex_share, "
                    "tax.plant_depreciation_years and tax.civil_depreciation_years "
                    "to all be set."
                )
            depreciation_schedule = DepreciationSchedule.build_split_straight_line(
                total_capex=capex_for_depreciation,
                plant_capex_share=plant_share,
                plant_useful_life=plant_life,
                civil_useful_life=civil_life,
                project_life=years,
                start_year=tax_config.depreciation_start_year,
            )
        else:
            depreciation_schedule = DepreciationSchedule.build_straight_line(
                capex_lkr=capex_for_depreciation,
                useful_life=tax_config.depreciation_years,
                project_life=years,
                start_year=tax_config.depreciation_start_year,
            )
        # Guard the newly-wired depreciation_start_year: if start_year pushes the useful-life
        # window past project_life the tail years are silently forfeited. Warn so the
        # truncated capital allowance is visible (dormant at the canonical start_year=1).
        # FIN-7 (#482, reviewed): forfeiting the tail allowance is the INTENTIONAL, correct
        # treatment — under the SL Inland Revenue Act the unrecovered basis on an asset held
        # only to project end-of-life is not carried forward as a deduction. The warning is
        # the right response (no silent understatement); no further change. KPI-neutral for
        # the committed scenarios (all use start_year=1, so nothing is forfeited).
        _scheduled = sum(depreciation_schedule.annual_amounts)
        if capex_for_depreciation > 0.0 and _scheduled < capex_for_depreciation - 1.0:
            logger.warning(
                "Depreciation recovers only %.0f of %.0f capex base: "
                "depreciation_start_year=%d plus the useful life overruns project_life=%d, "
                "forfeiting the tail-year allowance.",
                _scheduled,
                capex_for_depreciation,
                tax_config.depreciation_start_year,
                years,
            )
    else:
        # No depreciation: all-zero schedule
        depreciation_schedule = DepreciationSchedule.build_straight_line(
            capex_lkr=0.0,
            useful_life=1,
            project_life=years,
        )

    # Build execution-ready TaxProfile
    tax_profile = build_tax_profile(
        config=tax_config,
        depreciation_schedule=depreciation_schedule,
        project_life_years=years,
    )

    # Resolve the FX-forward hedge AFTER fx_curve_resolved is finalized. Its maturity
    # advances with construction while its CIP anchor remains the financial-close spot.
    # Null (pure spot) unless fx.hedge_ratio > 0.
    fx_hedge = _resolve_fx_hedge(
        config,
        fx_curve_resolved,
        financial_close_spot=financial_close_spot,
        period_offset=construction_periods,
    )

    return (
        params_dict,
        fx_curve_resolved,
        capex_dep_resolved,
        interest_series,
        years,
        tax_profile,
        depreciation_schedule,
        fx_hedge,
        senior_fee_series,
    )


# =============================================================================
# Public CFADS API
# =============================================================================


@dataclass(frozen=True)
class OperatingCashAdjustment:
    """Explicit incremental operating income and deductible cash cost in LKR.

    Costs are declared gross of nonrecoverable taxes; no capex, depreciation,
    entitlement, or invoice-to-collection assumptions are inferred here.
    """

    operating_year: int
    revenue_lkr: float
    cost_lkr: float
    source_receipt_sha256: str


def calculate_single_year_cfads(
    params: Dict[str, Any],
    fx_rate: float,
    year: int,
    tax_profile: TaxProfile,
    depreciation_schedule: DepreciationSchedule,
    interest_expense_lkr: float = 0.0,
    verbose: bool = False,
    prior_year_losses: float = 0.0,
    hedge_ratio: float = 0.0,
    spread: float = 0.0,
    forward_rate: float = 0.0,
    senior_fee_lkr: float = 0.0,
    interest_paid_lkr: Optional[float] = None,
    operating_adjustment: OperatingCashAdjustment | None = None,
) -> Dict[str, float]:
    """
    Compute detailed CFADS breakdown for a single year.

    Parameters
    ----------
    params :
        Normalized parameter dict from _extract_parameters.

    fx_rate :
        LKR per USD spot FX rate for the given year.

    hedge_ratio :
        Fraction (0-1) of this year's LKR CFADS/revenue converted to USD at the CIP
        forward instead of spot. Default 0.0 -> pure-spot conversion (byte-identical).

    spread :
        Hedging cost (decimal) loaded onto the forward rate as ``forward * (1 + spread)``.

    forward_rate :
        LKR per USD CIP forward rate for the given year (used only when hedge_ratio > 0).

    year :
        Project year (1-based, matching tax_profile.tax_holidays_by_year keys).

    tax_profile :
        Pre-built TaxProfile with unified tax config and depreciation schedule.

    depreciation_schedule :
        Pre-computed DepreciationSchedule (includes annual amounts and metadata).

    interest_expense_lkr :
        Interest expense in LKR for the year.

    interest_paid_lkr :
        Interest settled in cash in the year (LKR), the base of the reported
        ``wht_on_interest`` (#1539 DOM-4). ``None`` takes ``interest_expense_lkr``.

    verbose :
        If True, log the per-year CFADS breakdown.

    prior_year_losses :
        Losses carried from prior year (for multi-year loss tracking).

    Returns
    -------
    dict[str, float]
        Per-year breakdown, including:
        - `cfads_final_lkr`: Canonical CFADS (used by debt_v14)
        - `effective_tax_rate`: Actual tax rate (for transparency)
        - `tax_holiday_applied`: 1.0 or 0.0 (for audit)
        - `carried_forward_losses`: Losses for next year (for tracking)
        - `wht_on_interest`: Withholding tax on interest AIT (for lender reporting)
    """

    # --- Production and revenue ------------------------------------------------
    # Year is 1-based; production calculation expects 0-based index
    year_index = year - 1

    gross_kwh, net_kwh = calculate_net_production_for_year(params, year_index)

    # L-9: the escalable O&M part of the tariff is indexed yearly when the scenario
    # declares tariff.om_indexation; otherwise this is the flat tariff (byte-identical).
    om_indexation = params.get("tariff_om_indexation")
    tariff_lkr_per_kwh = tariff_lkr_per_kwh_for_year(
        float(params["tariff_lkr_per_kwh"]), om_indexation, year_index
    )
    generation_revenue_lkr = _calculate_revenue_lkr(net_kwh, tariff_lkr_per_kwh)

    # BESS capacity-charge revenue (availability tolling), additive to generation
    # revenue. 0.0 when no `type: bess` block -> byte-identical wind/solar behaviour.
    bess_revenue_lkr = bess_revenue_lkr_for_year(
        params.get("bess_revenue_specs"), year_index, om_indexation
    )
    revenue_lkr = generation_revenue_lkr + bess_revenue_lkr
    if operating_adjustment is not None:
        revenue_lkr += operating_adjustment.revenue_lkr

    # --- Statutory charges and OPEX -------------------------------------------
    statutory = _calculate_statutory_deductions(
        revenue_lkr,
        float(params["success_fee_pct"]),
        float(params["env_surcharge_pct"]),
        float(params["social_levy_pct"]),
    )

    # OpEx: the shared helper (cashflow_v14_production.opex_for_year). Without an
    # opex.currency_split the whole amount escalates in USD at opex_escalation_pct/yr and
    # is translated at the per-year FX rate (inflation AND FX effect). With a split, the
    # USD share does that at its own escalation and the LKR share is fixed in LKR at the
    # financial-close FX and escalates at LKR inflation. year_index is 0-based (ops year
    # 1 = base). #738: unrecoverable O&M input VAT multiplies the sum inside the helper
    # (0.0 -> byte-identical); deductible automatically (EBITDA line).
    opex_usd_year, opex_lkr = opex_for_year(params, year_index, fx_rate)
    if operating_adjustment is not None:
        opex_lkr += operating_adjustment.cost_lkr

    # BESS auxiliary standby & converter idle loss cost (deductible operating cost,
    # 0.0 when unconfigured -> byte-identical).
    bess_standby_cost_lkr = bess_standby_cost_lkr_for_year(
        params.get("bess_revenue_specs"), year_index, tariff_lkr_per_kwh
    )

    fold_series = params.get("bess_spv_fold_series")
    bess_charging_cost_lkr = (
        float(fold_series.charging_cost_lkr[year_index])
        if fold_series is not None
        else 0.0
    )
    bess_warranty_draw_lkr = (
        float(fold_series.warranty_draw_lkr[year_index])
        if fold_series is not None
        else 0.0
    )

    # For this engine, EBITDA and EBIT coincide (no other non-cash items)
    # Depreciation is NOT in EBIT; it's a tax deduction.
    # senior_fee_lkr (#737) is the annual credit-support fee (guarantee + PRI on
    # outstanding senior debt, computed by the debt engine and FX-translated by the
    # pipeline). It ranks senior/above debt service, so it comes out at this line —
    # reducing CFADS and, because ebit == ebitda feeds the tax engine, taxable income
    # and tax automatically (deductible opex). 0.0 -> byte-identical.
    ebitda_lkr = (
        revenue_lkr
        - statutory["total_statutory_deductions"]
        - opex_lkr
        - bess_standby_cost_lkr
        - senior_fee_lkr
    )
    if bess_charging_cost_lkr:
        ebitda_lkr -= bess_charging_cost_lkr
    if bess_warranty_draw_lkr:
        ebitda_lkr -= bess_warranty_draw_lkr
    ebit = ebitda_lkr

    # --- Tax and depreciation (with loss carry-forward) ----------------------
    # Use new calculate_tax with unified TaxProfile
    depreciation_for_year = depreciation_schedule.annual_amounts[year_index]

    # Loss carry-forward state threads through the per-evaluation params context as a
    # vintage ledger (so losses expire after the statutory window and survive holiday
    # years). When params carries no ledger (direct unit-test callers) we fall back to
    # the legacy scalar prior_year_losses path (byte-identical).
    loss_vintages = params.get("loss_vintages")
    tax_result: TaxResult = calculate_tax(
        year=year,  # 1-based (matches tax_profile.tax_holidays_by_year keys)
        ebit=ebit,
        interest_expense=interest_expense_lkr,
        depreciation=depreciation_for_year,
        tax_profile=tax_profile,
        prior_year_losses=prior_year_losses,
        prior_loss_vintages=loss_vintages,
        interest_paid=interest_paid_lkr,
    )
    if loss_vintages is not None:
        # FIN-8 (#482, reviewed): this writes the carried-forward loss VINTAGES back onto the
        # caller's params dict to thread them across years (parallel to the scalar
        # carried_losses, which threads via prior_year_losses + the returned row key). It is a
        # callee side-effect, but a DELIBERATE and contained one: the vintages are a tuple and
        # the per-year row is typed Dict[str, float], so they cannot ride back in the row —
        # the params channel is the only float-free path. The behaviour is correct and
        # byte-identical to build_annual_rows_efficient (build_tax_series), which the
        # both-builders-agree tests pin. A full explicit-threading refactor (a (row, vintages)
        # return tuple) is tracked but deferred as risk-disproportionate to a low-severity,
        # KPI-neutral code-smell.
        params["loss_vintages"] = tax_result.carried_forward_vintages

    tax = tax_result.tax_liability
    total_depr = tax_result.depreciation
    wht_on_interest = tax_result.wht_on_interest

    posttax_cfads = ebit - tax

    # --- Risk haircut on post-tax CFADS (v14 definition) ----------------------
    risk_haircut_pct = float(params.get("risk_haircut_pct", 0.0))

    cfads_final_lkr = _apply_risk_haircut(posttax_cfads, risk_haircut_pct)

    risk_haircut_amount = posttax_cfads - cfads_final_lkr

    # --- Mid-life BESS augmentation capex (cash outflow) ----------------------
    # A scheduled cell top-up is a cash outflow netted out of CFADS in its year (so it
    # depresses that year's DSCR). 0.0 without an augmentation_schedule -> byte-identical.
    # Conservative tax basis (#920, FIND-B02A-17): mid-life BESS augmentation capex is
    # deducted post-tax from CFADS without entering the initial tax depreciation base
    # (no tax shield credited pending Sri Lanka tax counsel confirmation under #920).
    bess_augmentation_capex_lkr = bess_augmentation_capex_lkr_for_year(
        params.get("bess_revenue_specs"), year_index, fx_rate
    )
    cfads_final_lkr = cfads_final_lkr - bess_augmentation_capex_lkr

    # --- USD views ------------------------------------------------------------
    # FX risk enters the USD-numeraire engine ONLY here. With a null hedge (hedge_ratio
    # 0.0, the default) _hedged_usd returns exactly `value_lkr / fx_rate` — byte-identical
    # to the pre-hedge path. With a hedge, part of the flow is converted at the locked CIP
    # forward instead of the projected spot (see finance.cashflow_v14_fx._hedged_usd).
    if isinstance(fx_rate, bool) or not math.isfinite(fx_rate) or fx_rate <= 0.0:
        raise ValueError(
            f"fx_rate must be finite and strictly positive (> 0), got {fx_rate!r}"
        )
    revenue_usd = _hedged_usd(revenue_lkr, fx_rate, forward_rate, hedge_ratio, spread)
    cfads_usd = _hedged_usd(cfads_final_lkr, fx_rate, forward_rate, hedge_ratio, spread)

    result: Dict[str, float] = {
        "year": float(year),
        "gross_kwh": gross_kwh,
        "grid_loss": gross_kwh - net_kwh,
        "net_kwh": net_kwh,
        "revenue_lkr": revenue_lkr,
        "generation_revenue_lkr": generation_revenue_lkr,
        "bess_revenue_lkr": bess_revenue_lkr,
        "success_fee_lkr": statutory["success_fee"],
        "env_surcharge_lkr": statutory["environmental_surcharge"],
        "social_levy_lkr": statutory["social_services_levy"],
        "total_statutory_deductions_lkr": statutory["total_statutory_deductions"],
        "opex_usd": opex_usd_year,  # pre-VAT, escalated; with a split, LKR cost / fx_rate
        "fx_rate": fx_rate,
        "opex_lkr": opex_lkr,
        "bess_standby_cost_lkr": bess_standby_cost_lkr,
        "bess_charging_cost_lkr": bess_charging_cost_lkr,
        "bess_warranty_draw_lkr": bess_warranty_draw_lkr,
        "senior_fee_lkr": senior_fee_lkr,
        "ebitda_lkr": ebitda_lkr,
        "pretax_cfads_lkr": ebit,
        "total_depreciation_lkr": total_depr,
        "interest_expense_lkr": interest_expense_lkr,
        "taxable_income_lkr": tax_result.taxable_income,
        "tax_lkr": tax,
        "posttax_cfads_lkr": posttax_cfads,
        "risk_haircut_pct": risk_haircut_pct,
        "risk_haircut_amount_lkr": risk_haircut_amount,
        "bess_augmentation_capex_lkr": bess_augmentation_capex_lkr,
        # Canonical CFADS after haircut (existing name, used by build_annual_rows logging, debt, etc.)
        "cfads_final_lkr": cfads_final_lkr,
        # Alias for readability in exports / dashboards
        "cfads_risk_adjusted_lkr": cfads_final_lkr,
        "revenue_usd": revenue_usd,
        "cfads_usd": cfads_usd,
        # === NEW: Enhanced transparency fields ===
        "effective_tax_rate": tax_result.effective_tax_rate,
        "tax_holiday_applied": float(tax_result.tax_holiday_applied),  # 1.0 or 0.0
        "carried_forward_losses": tax_result.carried_forward_losses,
        "wht_on_interest": wht_on_interest,
    }

    if operating_adjustment is not None:
        result["external_shared_revenue_lkr"] = operating_adjustment.revenue_lkr
        result["external_shared_cost_lkr"] = operating_adjustment.cost_lkr

    if verbose:
        logger.info("Year %d CFADS: %s", year, result)

    return result


def build_annual_cfads(
    config: Dict[str, Any],
    fx_curve: Optional[List[float]] = None,
    capex_depreciable_lkr: Optional[float] = None,
    interest_expense_series: Optional[List[float]] = None,
    verbose: bool = False,
    senior_fee_lkr_series: Optional[List[float]] = None,
) -> List[float]:
    """
    Return list of CFADS (LKR) for each project year.

    This is the primary numeric surface used by debt_v14 and covenant tests.
    """

    (
        params,
        fx_curve_resolved,
        capex_dep_resolved,
        interest_series,
        years,
        tax_profile,
        depreciation_schedule,
        fx_hedge,
        senior_fee_series,
    ) = _prepare_cashflow_context(
        config,
        fx_curve,
        capex_depreciable_lkr,
        interest_expense_series,
        senior_fee_lkr_series=senior_fee_lkr_series,
    )

    cfads_list: List[float] = []
    results: List[Dict[str, float]] = []
    carried_losses = 0.0

    for year in range(1, years + 1):
        year_index = year - 1
        fx_rate = fx_curve_resolved[year_index]
        interest_lkr = interest_series[year_index]
        forward_rate = (
            fx_hedge.forward_curve[year_index] if fx_hedge.forward_curve else 0.0
        )

        result = calculate_single_year_cfads(
            params=params,
            fx_rate=fx_rate,
            year=year,
            tax_profile=tax_profile,
            depreciation_schedule=depreciation_schedule,
            interest_expense_lkr=interest_lkr,
            verbose=verbose,
            prior_year_losses=carried_losses,
            hedge_ratio=fx_hedge.hedge_ratio,
            spread=fx_hedge.spread,
            forward_rate=forward_rate,
            senior_fee_lkr=senior_fee_series[year_index],
        )

        results.append(result)
        carried_losses = result["carried_forward_losses"]

    # #1893 dolphin 2: the same receivables lag as build_annual_rows, so the two agree.
    from .monthly_cascade_v14 import apply_receivables_lag

    results = apply_receivables_lag(results, config, fx_hedge)
    cfads_list = [float(r["cfads_final_lkr"]) for r in results]

    if cfads_list:
        logger.debug(
            "Calculated CFADS for %d years, range: %.0f to %.0f",
            years,
            min(cfads_list),
            max(cfads_list),
        )
    else:
        logger.info("Calculated CFADS for 0 years")

    return cfads_list


def build_annual_rows(
    config: Dict[str, Any],
    fx_curve: Optional[List[float]] = None,
    capex_depreciable_lkr: Optional[float] = None,
    interest_expense_series: Optional[List[float]] = None,
    extra_depreciable_usd: Optional[float] = None,
    senior_fee_lkr_series: Optional[List[float]] = None,
    interest_paid_series: Optional[List[float]] = None,
    *,
    operating_adjustments: Sequence[OperatingCashAdjustment] = (),
) -> List[Dict[str, float]]:
    """
    Return list of per-year breakdown rows including CFADS in LKR and USD.

    This is the canonical *row-wise* surface for:

    - debt_v14.plan_debt (DSCR / covenants)
    - CashflowResult (via contracts_v14)
    - analytics exports and dashboards.

    NOTE: This function now correctly tracks loss carry-forward across years.

    ``extra_depreciable_usd`` augments the depreciable tax base by an extra USD capex
    amount (translated at year-0 FX). It is used by the equity-facing pass to capitalize
    debt IDC (#36/#75); the unlevered project pass leaves it None and is byte-identical.

    ``senior_fee_lkr_series`` charges the per-operating-year senior credit-support fee
    (#737: guarantee + PRI on outstanding senior debt, LKR-translated by the pipeline)
    at the EBITDA line — reducing CFADS and, through ebit == ebitda, taxable income.
    None is byte-identical.

    ``interest_paid_series`` is the per-operating-year interest settled in cash (LKR),
    the base of each row's reported ``wht_on_interest`` when it differs from the
    deduction basis of ``interest_expense_series`` (#1539 DOM-4). It moves no CFADS or
    tax figure. None takes ``interest_expense_series`` and is byte-identical.
    """

    (
        params,
        fx_curve_resolved,
        capex_dep_resolved,
        interest_series,
        years,
        tax_profile,
        depreciation_schedule,
        fx_hedge,
        senior_fee_series,
    ) = _prepare_cashflow_context(
        config,
        fx_curve,
        capex_depreciable_lkr,
        interest_expense_series,
        extra_depreciable_usd=extra_depreciable_usd,
        senior_fee_lkr_series=senior_fee_lkr_series,
    )
    adjustments: dict[int, OperatingCashAdjustment] = {}
    if operating_adjustments:
        from finance.monthly_cascade_v14 import resolve_monthly_spec
        from finance.quarterly_sculpting_v14 import is_quarterly_sculpting_enabled

        monthly = resolve_monthly_spec(config)
        if (
            params["bess_revenue_specs"]
            or is_quarterly_sculpting_enabled(config)
            or (monthly is not None and monthly.receivable_days != 0)
        ):
            raise ValueError(
                "external shared operating adjustment overlaps storage or unsupported collection/quarterly basis"
            )
        for item in operating_adjustments:
            if (
                not isinstance(item, OperatingCashAdjustment)
                or type(item.operating_year) is not int
                or not 1 <= item.operating_year <= years
                or item.operating_year in adjustments
            ):
                raise ValueError("invalid or duplicate operating adjustment year")
            for value in (item.revenue_lkr, item.cost_lkr):
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                    or value < 0
                ):
                    raise ValueError("invalid operating adjustment amount")
            h = item.source_receipt_sha256
            if (
                not isinstance(h, str)
                or len(h) != 64
                or any(x not in "0123456789abcdef" for x in h)
            ):
                raise ValueError("invalid operating adjustment receipt identity")
            adjustments[item.operating_year] = item

    paid_series: Optional[List[float]] = None
    if interest_paid_series is not None:
        paid_series = [float(v or 0.0) for v in interest_paid_series][:years]
        paid_series += [0.0] * (years - len(paid_series))

    rows: List[Dict[str, float]] = []
    carried_losses = 0.0

    for year in range(1, years + 1):
        year_index = year - 1
        fx_rate = fx_curve_resolved[year_index]
        interest_lkr = interest_series[year_index]
        forward_rate = (
            fx_hedge.forward_curve[year_index] if fx_hedge.forward_curve else 0.0
        )

        row = calculate_single_year_cfads(
            params=params,
            fx_rate=fx_rate,
            year=year,
            tax_profile=tax_profile,
            depreciation_schedule=depreciation_schedule,
            interest_expense_lkr=interest_lkr,
            verbose=False,
            prior_year_losses=carried_losses,
            hedge_ratio=fx_hedge.hedge_ratio,
            spread=fx_hedge.spread,
            forward_rate=forward_rate,
            senior_fee_lkr=senior_fee_series[year_index],
            interest_paid_lkr=(
                None if paid_series is None else paid_series[year_index]
            ),
            operating_adjustment=adjustments.get(year),
        )

        rows.append(row)
        carried_losses = row["carried_forward_losses"]

    if rows:
        logger.debug(
            "Built annual cashflow rows for %d years, CFADS range: %.0f to %.0f, "
            "with loss carry-forward tracking",
            years,
            min(r["cfads_final_lkr"] for r in rows),
            max(r["cfads_final_lkr"] for r in rows),
        )
    else:
        logger.info("Built annual cashflow rows for 0 years")

    # #1893 dolphin 2: deduct the change in offtaker receivables when the scenario
    # declares cashflow.monthly.receivable_days. Absent or 0, rows are untouched.
    from .monthly_cascade_v14 import apply_receivables_lag

    rows = apply_receivables_lag(rows, config, fx_hedge)

    return rows


@dataclass(frozen=True)
class CovenantInterestInput:
    """Explicit operating-year interest inputs in LKR, before tax calculation."""

    operating_year: int
    deductible_lkr: float
    paid_lkr: float


@dataclass(frozen=True)
class CovenantCFADSRow:
    """Levered-tax coverage on the existing pre-senior-fee covenant basis."""

    operating_year: int
    fx_rate: float
    deductible_interest_lkr: float
    paid_interest_lkr: float
    taxable_income_lkr: float
    tax_lkr: float
    carried_forward_losses_lkr: float
    wht_on_interest_lkr: float
    covenant_cfads_usd: float


def _covenant_number(value: Any, label: str, *, nonnegative: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ValueError(f"{label}: expected finite numeric value")
    try:
        v = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label}: numeric overflow") from exc
    if not math.isfinite(v) or (nonnegative and v < 0):
        raise ValueError(f"{label}: invalid numeric value")
    return v


def _covenant_index(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{label}: expected finite numeric value")
    if isinstance(value, int):
        if value < 0:
            raise ValueError(f"{label}: invalid numeric value")
        return value
    v = _covenant_number(value, label, nonnegative=True)
    if not v.is_integer():
        raise ValueError(f"{label}: expected integral identity")
    return int(v)


def _resolve_covenant_tax_section(
    evaluated_config: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Resolve the ``tax`` config section case-insensitively and fail closed."""
    keys = [k for k in evaluated_config if isinstance(k, str) and k.lower() == "tax"]
    if len(keys) > 1:
        raise ValueError("conflicting tax configuration keys")
    if not keys:
        return {}
    raw = evaluated_config[keys[0]]
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("invalid tax configuration")
    return raw


def _resolve_covenant_mc_section(
    evaluated_config: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Resolve the ``monte_carlo`` config section case-insensitively and fail closed."""
    keys = [
        k for k in evaluated_config if isinstance(k, str) and k.lower() == "monte_carlo"
    ]
    if len(keys) > 1:
        raise ValueError("conflicting monte_carlo configuration keys")
    if not keys:
        return {}
    raw = evaluated_config[keys[0]]
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("invalid monte_carlo configuration")
    return raw


def _resolve_balloon_tax_basis(
    tax: Mapping[str, Any],
) -> Literal["paid", "accrued", "none"]:
    """Resolve and validate ``balloon_interest_tax_basis`` without silent coercion."""
    raw_basis = tax.get("balloon_interest_tax_basis")
    if raw_basis is None:
        return "paid"
    if not isinstance(raw_basis, str):
        raise ValueError("unsupported balloon interest tax basis")
    basis = raw_basis.strip().lower()
    if basis == "paid":
        return "paid"
    if basis == "accrued":
        return "accrued"
    if basis == "none":
        return "none"
    raise ValueError("unsupported balloon interest tax basis")


def covenant_interest_from_model_schedule(
    schedule: ModelFinancingSchedule,
    evaluated_config: Mapping[str, Any],
    operating_rows: Sequence[Mapping[str, Any]],
    *,
    require_bridge_treatment: bool = False,
) -> tuple[CovenantInterestInput, ...]:
    """Translate a frozen #2009 model schedule into operating-year LKR interest inputs.

    Reads ``tax.balloon_interest_tax_basis`` case-insensitively and translates
    each operating obligation at the corresponding operating row's ``fx_rate``.
    Model schedule amounts remain USD-equivalent assumptions, not authenticated
    native loan commitments.

    Args:
        schedule: Frozen :class:`finance.debt.committed_schedule.ModelFinancingSchedule`.
        evaluated_config: Evaluated operating scenario configuration mapping.
        operating_rows: Operating-year rows supplying the target ``fx_rate`` per year.
        require_bridge_treatment: When ``True``, each operating row must explicitly
            declare ``bridge_period_treatment`` matching ``schedule.bridge_treatment``.
            When ``False`` (default), the field is verified whenever present on a row.

    Returns:
        Tuple of :class:`CovenantInterestInput` ordered by operating year ``1..N``.

    Raises:
        ValueError: If schedule, configuration, horizon, operating-year identity,
            bridge treatment, or FX validation fails.
    """
    from finance.debt_v14 import (
        ModelFinancingSchedule,
        OperatingObligation,
    )

    if not isinstance(schedule, ModelFinancingSchedule):
        raise ValueError("invalid committed model financing schedule")
    if not schedule.operating_rows:
        raise ValueError("committed model schedule has no operating rows")
    if not isinstance(evaluated_config, Mapping):
        raise ValueError("invalid evaluated configuration")
    if isinstance(operating_rows, (str, bytes)) or not operating_rows:
        raise ValueError("missing operating rows")
    if len(operating_rows) != len(schedule.operating_rows):
        raise ValueError("operating horizon differs from committed model schedule")
    tax = _resolve_covenant_tax_section(evaluated_config)
    basis = _resolve_balloon_tax_basis(tax)
    inputs: list[CovenantInterestInput] = []
    for i, (row, obligation) in enumerate(
        zip(operating_rows, schedule.operating_rows, strict=True), start=1
    ):
        if not isinstance(obligation, OperatingObligation):
            raise ValueError("invalid committed model schedule obligation")
        if _covenant_index(obligation.operating_year, "schedule operating year") != i:
            raise ValueError("misaligned committed model schedule operating year")
        if (
            not isinstance(row, Mapping)
            or _covenant_index(row.get("year"), "operating row year") != i
        ):
            raise ValueError("operating row year differs from committed model schedule")
        if require_bridge_treatment:
            if (
                "bridge_period_treatment" not in row
                or row["bridge_period_treatment"] != schedule.bridge_treatment
            ):
                raise ValueError(
                    "operating row bridge treatment differs from committed model schedule"
                )
        elif (
            "bridge_period_treatment" in row
            and row["bridge_period_treatment"] != schedule.bridge_treatment
        ):
            raise ValueError(
                "operating row bridge treatment differs from committed model schedule"
            )
        fx = _covenant_number(row.get("fx_rate"), "operating row FX", nonnegative=True)
        if fx <= 0:
            raise ValueError("operating row FX must be positive")
        deductible, paid = obligation.interest_lkr(
            lkr_per_usd=fx,
            balloon_basis=basis,
        )
        inputs.append(CovenantInterestInput(i, deductible, paid))
    return tuple(inputs)


def covenant_interest_from_native_schedule(
    schedule: NativeFinancingSchedule,
    evaluated_config: Mapping[str, Any],
    *,
    fx_by_date: Mapping[date, float],
) -> tuple[CovenantInterestInput, ...]:
    """Translate a #2009 native schedule into operating-year LKR interest inputs.

    Delegates dated settlement FX valuation to
    :meth:`finance.debt.committed_schedule.NativeFinancingSchedule.value_lkr`
    (native LKR tranches stay invariant to FX; USD tranches value at explicit
    event-date FX). Refuses any non-operating period carrying positive interest
    rather than silently dropping or guessing bridge/construction folding.

    Args:
        schedule: Validated :class:`finance.debt.committed_schedule.NativeFinancingSchedule`.
        evaluated_config: Evaluated operating scenario configuration mapping.
        fx_by_date: Mapping of settlement dates to positive LKR/USD spot rates.

    Returns:
        Tuple of :class:`CovenantInterestInput` ordered by operating year ``1..N``.

    Raises:
        ValueError: If schedule, configuration, dated FX valuation, non-operating
            interest presence, or operating-year contiguity fails validation.
    """
    from finance.debt_v14 import NativeFinancingSchedule

    if not isinstance(schedule, NativeFinancingSchedule):
        raise ValueError("invalid native financing schedule")
    if not isinstance(evaluated_config, Mapping):
        raise ValueError("invalid evaluated configuration")
    if not isinstance(fx_by_date, Mapping):
        raise ValueError("invalid native FX mapping")
    tax = _resolve_covenant_tax_section(evaluated_config)
    basis = _resolve_balloon_tax_basis(tax)
    valued = schedule.value_lkr(fx_by_date=fx_by_date, balloon_basis=basis)
    inputs: list[CovenantInterestInput] = []
    expected_year = 1
    for period_val in valued:
        if period_val.operating_year is None:
            if (
                period_val.deductible_interest_lkr > 0.0
                or period_val.paid_interest_lkr > 0.0
            ):
                raise ValueError(
                    "non-operating native period carries positive interest; "
                    "bridge/construction folding is not defined"
                )
            continue
        year = _covenant_index(period_val.operating_year, "native operating year")
        if year != expected_year:
            raise ValueError("misaligned native schedule operating year")
        inputs.append(
            CovenantInterestInput(
                year,
                _covenant_number(
                    period_val.deductible_interest_lkr,
                    "native deductible interest",
                    nonnegative=True,
                ),
                _covenant_number(
                    period_val.paid_interest_lkr,
                    "native paid interest",
                    nonnegative=True,
                ),
            )
        )
        expected_year += 1
    if not inputs:
        raise ValueError("native financing schedule has no operating periods")
    return tuple(inputs)


def build_covenant_cfads_on_interest(
    evaluated_config: Dict[str, Any],
    interest: Sequence[CovenantInterestInput],
    *,
    operating_adjustments: Sequence[OperatingCashAdjustment] = (),
) -> tuple[CovenantCFADSRow, ...]:
    """Re-run canonical levered-tax rows on a complete explicit interest series.

    The caller supplies the evaluated operating configuration (not a separate
    loan-pricing config), and a complete operating-year interest series in LKR.
    The canonical builder tracks loss vintages, expiry, holidays, depreciation
    and WHT. Do not duplicate its tax algebra or supply the senior fee here:
    the engine's covenant numerator is pre-fee and the base fee is netted
    separately on the fixed-debt coverage basis.

    Quarterly opt-in follows the existing month-adverse cascade, returning
    annual sums, not a new intra-year covenant or lender representation.

    Args:
        evaluated_config: Evaluated operating scenario configuration mapping.
        interest: Complete operating-year ``1..N`` interest inputs in LKR.

    Returns:
        Tuple of annual ``CovenantCFADSRow`` records ordered by operating year.

    Raises:
        ValueError: If configuration, interest series, or rebuilt rows fail
            completeness, alignment, or numeric-finiteness guards.
    """
    if not isinstance(evaluated_config, Mapping):
        raise ValueError("invalid evaluated configuration")
    if not interest:
        raise ValueError("missing covenant interest series")
    by_year: dict[int, tuple[float, float]] = {}
    for item in interest:
        if not isinstance(item, CovenantInterestInput):
            raise ValueError("invalid covenant interest input")
        year = _covenant_index(item.operating_year, "interest operating year")
        if year == 0 or year in by_year:
            raise ValueError("duplicate or invalid interest operating year")
        by_year[year] = (
            _covenant_number(
                item.deductible_lkr, "deductible interest", nonnegative=True
            ),
            _covenant_number(item.paid_lkr, "paid interest", nonnegative=True),
        )
    if set(by_year) != set(range(1, len(by_year) + 1)):
        raise ValueError("incomplete covenant interest operating years")
    deductible = [by_year[y][0] for y in range(1, len(by_year) + 1)]
    paid = [by_year[y][1] for y in range(1, len(by_year) + 1)]
    rows = build_annual_rows(
        evaluated_config,
        interest_expense_series=deductible,
        interest_paid_series=None if deductible == paid else paid,
        operating_adjustments=operating_adjustments,
    )
    if len(rows) != len(by_year):
        raise ValueError(
            "interest series does not cover the complete operating horizon"
        )
    for i, row in enumerate(rows, start=1):
        if _covenant_index(row.get("year"), "rebuilt year") != i:
            raise ValueError("rebuilt operating-year identity mismatch")
        if (
            _covenant_number(row.get("interest_expense_lkr"), "rebuilt interest")
            != deductible[i - 1]
        ):
            raise ValueError("cashflow builder changed the supplied interest basis")
    from finance.monthly_cascade_v14 import (
        HAIRCUT_RULE_MONTH_ADVERSE,
        MONTHS_PER_YEAR,
        build_monthly_cascade_from_annual_rows,
    )
    from finance.quarterly_sculpting_v14 import is_quarterly_sculpting_enabled

    if is_quarterly_sculpting_enabled(evaluated_config):
        cascade = build_monthly_cascade_from_annual_rows(
            evaluated_config, rows, risk_haircut_rule=HAIRCUT_RULE_MONTH_ADVERSE
        )
        if len(cascade.rows) != len(rows) * MONTHS_PER_YEAR:
            raise ValueError("incomplete monthly covenant cascade")
        cfads = []
        for i in range(len(rows)):
            months = cascade.rows[i * MONTHS_PER_YEAR : (i + 1) * MONTHS_PER_YEAR]
            if any(
                _covenant_index(m.get("year"), "cascade year") != i + 1
                or _covenant_index(m.get("month_in_year"), "cascade month") != j
                for j, m in enumerate(months, start=1)
            ):
                raise ValueError("misaligned monthly covenant cascade")
            cfads.append(
                math.fsum(
                    _covenant_number(m.get("cfads_usd"), "monthly CFADS")
                    for m in months
                )
            )
    else:
        cfads = [_covenant_number(row.get("cfads_usd"), "annual CFADS") for row in rows]
    result = []
    for i, row in enumerate(rows):
        fx = _covenant_number(row.get("fx_rate"), "rebuilt FX", nonnegative=True)
        if fx <= 0:
            raise ValueError("rebuilt FX must be positive")
        result.append(
            CovenantCFADSRow(
                i + 1,
                fx,
                deductible[i],
                paid[i],
                _covenant_number(row.get("taxable_income_lkr"), "taxable income"),
                _covenant_number(row.get("tax_lkr"), "tax", nonnegative=True),
                _covenant_number(
                    row.get("carried_forward_losses"),
                    "carried losses",
                    nonnegative=True,
                ),
                _covenant_number(
                    row.get("wht_on_interest"), "withholding", nonnegative=True
                ),
                _covenant_number(cfads[i], "covenant CFADS"),
            )
        )
    return tuple(result)


def covenant_cfads_convergence_tolerance_usd(cfg: Mapping[str, Any]) -> float:
    """The existing #1397/#1893 solver tolerance, not the exact rebuild tolerance."""
    from finance.quarterly_sculpting_v14 import is_quarterly_sculpting_enabled

    return 1e-7 if is_quarterly_sculpting_enabled(cfg) else 0.01


def _verify_sizing_interest_basis(
    evaluated_config: Dict[str, Any],
    evidence: Any,
    published: Mapping[int, float],
    final_inputs: Sequence[CovenantInterestInput],
    final_rows: Sequence[CovenantCFADSRow],
) -> None:
    """Replay the actual accepted sizing inputs exactly, then check solver residual."""
    if (
        not isinstance(evidence, Mapping)
        or evidence.get("schema") != "dutchbay.covenant_sizing_interest.v1"
    ):
        raise ValueError("missing or invalid covenant sizing-interest evidence")
    if _covenant_index(evidence.get("iteration"), "sizing iteration") < 1:
        raise ValueError("invalid sizing iteration")
    tolerance = covenant_cfads_convergence_tolerance_usd(evaluated_config)
    if (
        _covenant_number(evidence.get("convergence_tolerance_usd"), "sizing tolerance")
        != tolerance
    ):
        raise ValueError("sizing evidence tolerance differs from canonical solver")
    rows = evidence.get("rows")
    if not isinstance(rows, (list, tuple)) or len(rows) != len(final_inputs):
        raise ValueError("incomplete actual sizing-interest rows")
    recorded = []
    for i, row in enumerate(rows, start=1):
        if (
            not isinstance(row, Mapping)
            or _covenant_index(row.get("operating_year"), "sizing year") != i
        ):
            raise ValueError("misaligned actual sizing-interest row")
        recorded.append(
            CovenantInterestInput(
                i,
                _covenant_number(
                    row.get("deductible_interest_lkr"),
                    "sizing deductible interest",
                    nonnegative=True,
                ),
                _covenant_number(
                    row.get("paid_interest_lkr"),
                    "sizing paid interest",
                    nonnegative=True,
                ),
            )
        )
    replay = build_covenant_cfads_on_interest(evaluated_config, recorded)
    for i, (source, actual, final) in enumerate(
        zip(rows, replay, final_rows, strict=True)
    ):
        if not math.isclose(
            actual.fx_rate,
            _covenant_number(source.get("fx_rate"), "sizing FX"),
            rel_tol=1e-12,
            abs_tol=1e-9,
        ):
            raise ValueError(f"actual sizing-interest FX mismatch in year {i+1}")
        for key, value in (
            ("tax_lkr", actual.tax_lkr),
            ("carried_forward_losses_lkr", actual.carried_forward_losses_lkr),
            ("wht_on_interest_lkr", actual.wht_on_interest_lkr),
        ):
            if not math.isclose(
                value,
                _covenant_number(source.get(key), key, nonnegative=True),
                rel_tol=0,
                abs_tol=1e-6,
            ):
                raise ValueError(
                    f"actual sizing-interest {key} parity failed in year {i+1}"
                )
        if not math.isclose(
            actual.covenant_cfads_usd, published[i], rel_tol=0, abs_tol=1e-6
        ):
            raise ValueError(
                f"actual sizing-interest CFADS parity failed in year {i+1}"
            )
        if not math.isclose(
            final.covenant_cfads_usd,
            actual.covenant_cfads_usd,
            rel_tol=0,
            abs_tol=tolerance,
        ):
            raise ValueError(
                f"final schedule exceeds canonical CFADS convergence tolerance in year {i+1}"
            )


def reconstruct_covenant_cfads(
    evaluated_config: Dict[str, Any],
    own_annual_rows: Sequence[Mapping[str, Any]],
    own_debt_result: Mapping[str, Any],
    committed_interest: Sequence[CovenantInterestInput],
    *,
    parity_tol_usd: Optional[float] = None,
    operating_adjustments: Sequence[OperatingCashAdjustment] = (),
) -> tuple[CovenantCFADSRow, ...]:
    """Verify the trial's own-interest CFADS, then rebase tax on committed interest.

    No surviving-subset coverage, positional padding or base FX fallback.
    The committed inputs must already have been translated using the trial's
    appropriate FX (or native dated settlement FX). This function intentionally
    does not change service, fees, gearing, IRR or NPV, nor assert source admission.

    Args:
        evaluated_config: Evaluated operating scenario configuration mapping.
        own_annual_rows: Trial operating-year annual rows from the model run.
        own_debt_result: Trial published debt result carrying the period taxonomy
            and complete ``annual_row_debt_period_map``.
        committed_interest: Target operating-year committed interest inputs in LKR.
        parity_tol_usd: Optional positive USD tolerance for the own-interest CFADS
            parity check. Defaults to ``1e-6`` USD when quarterly sculpting is
            enabled (matching the ``1e-7`` quarterly fixed-point contract) and
            ``0.01`` USD for non-quarterly runs (matching
            ``_CFADS_FIXED_POINT_TOL_USD`` in ``pipeline_v14_enhanced``).

    Returns:
        Tuple of rebuilt ``CovenantCFADSRow`` records on ``committed_interest``.

    Raises:
        ValueError: If inputs, tax configuration, debt period taxonomy, FX parity,
            or own-interest CFADS parity fail validation.
    """
    if not isinstance(evaluated_config, Mapping):
        raise ValueError("invalid evaluated configuration")
    if not isinstance(own_debt_result, Mapping):
        raise ValueError("invalid own debt result")
    if isinstance(own_annual_rows, (str, bytes)) or not own_annual_rows:
        raise ValueError("missing own annual rows")
    tax = _resolve_covenant_tax_section(evaluated_config)
    basis = _resolve_balloon_tax_basis(tax)
    from finance.quarterly_sculpting_v14 import is_quarterly_sculpting_enabled

    if parity_tol_usd is None:
        tol_usd = 1e-6 if is_quarterly_sculpting_enabled(evaluated_config) else 0.01
    else:
        tol_usd = _covenant_number(parity_tol_usd, "parity tolerance", nonnegative=True)
        if tol_usd <= 0:
            raise ValueError("parity tolerance must be positive")
    own_inputs = []
    own_fx = []
    for i, row in enumerate(own_annual_rows, start=1):
        if (
            not isinstance(row, Mapping)
            or _covenant_index(row.get("year"), "own year") != i
        ):
            raise ValueError("invalid own annual row identity")
        fx = _covenant_number(row.get("fx_rate"), "own FX", nonnegative=True)
        if fx <= 0:
            raise ValueError("own FX must be positive")
        scheduled = _covenant_number(
            row.get("interest_usd"), "scheduled interest", nonnegative=True
        )
        paid = _covenant_number(
            row.get("balloon_interest_paid_usd"),
            "paid balloon interest",
            nonnegative=True,
        )
        accrued = _covenant_number(
            row.get("balloon_interest_accrued_usd"),
            "accrued balloon interest",
            nonnegative=True,
        )
        extra = paid if basis == "paid" else accrued if basis == "accrued" else 0.0
        own_inputs.append(
            CovenantInterestInput(i, (scheduled + extra) * fx, (scheduled + paid) * fx)
        )
        own_fx.append(fx)
    from .debt_v14 import _resolve_construction_periods

    timeline = _covenant_index(
        own_debt_result.get("timeline_periods"), "timeline periods"
    )
    construction = _covenant_index(
        own_debt_result.get("construction_periods"), "construction periods"
    )
    if not timeline or construction > timeline:
        raise ValueError("invalid debt timeline")
    if construction != _resolve_construction_periods(evaluated_config):
        raise ValueError("construction periods mismatch evaluated configuration")
    if "bridge_debt_period" not in own_debt_result:
        raise ValueError("missing bridge period")
    raw_bridge = own_debt_result["bridge_debt_period"]
    bridge = (
        None
        if raw_bridge is None
        else _covenant_index(raw_bridge, "bridge debt period")
    )
    if bridge is not None and (bridge != construction or bridge >= timeline):
        raise ValueError("invalid bridge period")
    first_period = _covenant_index(
        own_debt_result.get("first_operating_period"), "first operating period"
    )
    if first_period != construction + int(bridge is not None):
        raise ValueError("inconsistent first operating period")
    row_map = own_debt_result.get("annual_row_debt_period_map")
    if not isinstance(row_map, (list, tuple)) or len(row_map) != len(own_inputs):
        raise ValueError("incomplete published covenant row map")
    published: dict[int, float] = {}
    periods: set[int] = set()
    for entry in row_map:
        if not isinstance(entry, Mapping):
            raise ValueError("invalid covenant row map entry")
        i = _covenant_index(entry.get("annual_row_index"), "row index")
        year = _covenant_index(entry.get("year"), "mapped year")
        period = _covenant_index(entry.get("debt_period"), "mapped debt period")
        if (
            i >= len(own_inputs)
            or year != i + 1
            or i in published
            or period in periods
            or period != first_period + i
            or period >= timeline
        ):
            raise ValueError("duplicate or misaligned covenant row")
        periods.add(period)
        published[i] = _covenant_number(entry.get("cfads_usd"), "published CFADS")
    if set(published) != set(range(len(own_inputs))):
        raise ValueError("incomplete published covenant rows")
    own = build_covenant_cfads_on_interest(evaluated_config, own_inputs)
    mc = _resolve_covenant_mc_section(evaluated_config)
    evidence_required = (
        mc.get("fixed_debt_stress") is True
        and mc.get("fixed_debt_tax_basis") == "committed_model_interest"
    )
    evidence = own_debt_result.get("covenant_sizing_interest_basis")
    if evidence_required or evidence is not None:
        _verify_sizing_interest_basis(
            evaluated_config, evidence, published, own_inputs, own
        )
    for i, own_row in enumerate(own):
        if not math.isclose(own_row.fx_rate, own_fx[i], rel_tol=1e-12, abs_tol=1e-9):
            raise ValueError(f"own FX mismatch in operating year {i+1}")
        if (evidence is None or parity_tol_usd is not None) and not math.isclose(
            own_row.covenant_cfads_usd, published[i], rel_tol=0, abs_tol=tol_usd
        ):
            raise ValueError(
                f"own-interest CFADS parity failed in operating year {i+1}"
            )
    rebased = build_covenant_cfads_on_interest(
        evaluated_config,
        committed_interest,
        operating_adjustments=operating_adjustments,
    )
    if any(
        not math.isclose(a.fx_rate, b.fx_rate, rel_tol=1e-12, abs_tol=1e-9)
        for a, b in zip(own, rebased, strict=True)
    ):
        raise ValueError("committed-interest rebuild changed operating horizon or FX")
    return rebased


def build_annual_rows_efficient(
    config: Dict[str, Any],
    fx_curve: Optional[List[float]] = None,
    capex_depreciable_lkr: Optional[float] = None,
    interest_expense_series: Optional[List[float]] = None,
    senior_fee_lkr_series: Optional[List[float]] = None,
    interest_paid_series: Optional[List[float]] = None,
) -> List[Dict[str, float]]:
    """
    Build annual rows using batch tax calculation (build_tax_series).

    This version processes all taxes at once using build_tax_series(),
    ensuring consistent loss carry-forward across the entire project life.
    It is slightly more efficient than build_annual_rows() for large projects.

    Returns
    -------
    List[Dict[str, float]]
        Identical structure to build_annual_rows().
    """

    (
        params,
        fx_curve_resolved,
        capex_dep_resolved,
        interest_series,
        years,
        tax_profile,
        depreciation_schedule,
        fx_hedge,
        senior_fee_series,
    ) = _prepare_cashflow_context(
        config,
        fx_curve,
        capex_depreciable_lkr,
        interest_expense_series,
        senior_fee_lkr_series=senior_fee_lkr_series,
    )

    # Step 1: Compute all production/revenue/opex data
    ebit_series: List[float] = []
    production_data: List[Dict[str, float]] = []

    for year_index in range(years):
        year = year_index + 1
        fx_rate = fx_curve_resolved[year_index]

        gross_kwh, net_kwh = calculate_net_production_for_year(params, year_index)

        # L-9 tariff indexation and BESS revenue — mirror calculate_single_year_cfads
        # so the two builders stay identical (flat without tariff.om_indexation).
        om_indexation = params.get("tariff_om_indexation")
        tariff_lkr_per_kwh = tariff_lkr_per_kwh_for_year(
            float(params["tariff_lkr_per_kwh"]), om_indexation, year_index
        )
        generation_revenue_lkr = _calculate_revenue_lkr(net_kwh, tariff_lkr_per_kwh)
        bess_revenue_lkr = bess_revenue_lkr_for_year(
            params.get("bess_revenue_specs"), year_index, om_indexation
        )
        revenue_lkr = generation_revenue_lkr + bess_revenue_lkr

        statutory = _calculate_statutory_deductions(
            revenue_lkr,
            float(params["success_fee_pct"]),
            float(params["env_surcharge_pct"]),
            float(params["social_levy_pct"]),
        )

        # OpEx (currency split and #738 VAT) through the shared helper — mirrors
        # calculate_single_year_cfads so the two builders stay identical.
        opex_usd_year, opex_lkr = opex_for_year(params, year_index, fx_rate)

        # BESS auxiliary standby & converter idle loss cost — mirrors
        # calculate_single_year_cfads so the two builders stay identical.
        bess_standby_cost_lkr = bess_standby_cost_lkr_for_year(
            params.get("bess_revenue_specs"), year_index, tariff_lkr_per_kwh
        )
        fold_series = params.get("bess_spv_fold_series")
        bess_charging_cost_lkr = (
            float(fold_series.charging_cost_lkr[year_index])
            if fold_series is not None
            else 0.0
        )
        bess_warranty_draw_lkr = (
            float(fold_series.warranty_draw_lkr[year_index])
            if fold_series is not None
            else 0.0
        )

        # Senior credit-support fee at the EBITDA line (#737) — mirrors
        # calculate_single_year_cfads so the two builders stay identical.
        senior_fee_lkr = senior_fee_series[year_index]
        ebitda_lkr = (
            revenue_lkr
            - statutory["total_statutory_deductions"]
            - opex_lkr
            - bess_standby_cost_lkr
            - senior_fee_lkr
        )
        if bess_charging_cost_lkr:
            ebitda_lkr -= bess_charging_cost_lkr
        if bess_warranty_draw_lkr:
            ebitda_lkr -= bess_warranty_draw_lkr

        production_data.append(
            {
                "year": float(year),
                "gross_kwh": gross_kwh,
                "grid_loss": gross_kwh - net_kwh,
                "net_kwh": net_kwh,
                "revenue_lkr": revenue_lkr,
                "generation_revenue_lkr": generation_revenue_lkr,
                "bess_revenue_lkr": bess_revenue_lkr,
                "success_fee_lkr": statutory["success_fee"],
                "env_surcharge_lkr": statutory["environmental_surcharge"],
                "social_levy_lkr": statutory["social_services_levy"],
                "total_statutory_deductions_lkr": statutory[
                    "total_statutory_deductions"
                ],
                "opex_usd": opex_usd_year,  # pre-VAT, escalated; with a split, LKR cost / fx_rate
                "fx_rate": fx_rate,
                "opex_lkr": opex_lkr,
                "bess_standby_cost_lkr": bess_standby_cost_lkr,
                "bess_charging_cost_lkr": bess_charging_cost_lkr,
                "bess_warranty_draw_lkr": bess_warranty_draw_lkr,
                "senior_fee_lkr": senior_fee_lkr,
                "ebitda_lkr": ebitda_lkr,
            }
        )

        ebit_series.append(ebitda_lkr)

    # Step 2: Compute all taxes at once (with loss carry-forward)
    paid_series: Optional[List[float]] = None
    if interest_paid_series is not None:
        paid_series = [float(v or 0.0) for v in interest_paid_series][:years]
        paid_series += [0.0] * (years - len(paid_series))
    years_list = list(range(1, years + 1))
    tax_results = build_tax_series(
        years=years_list,
        ebit_series=ebit_series,
        interest_series=interest_series,
        depreciation_schedule=depreciation_schedule,
        tax_profile=tax_profile,
        interest_paid_series=paid_series,
    )

    # Step 3: Combine production + tax data
    rows: List[Dict[str, float]] = []

    for year_index, (prod_data, tax_result) in enumerate(
        zip(production_data, tax_results, strict=True)
    ):
        fx_rate = fx_curve_resolved[year_index]

        # Start with production data
        row = prod_data.copy()

        # Add tax data
        row.update(
            {
                "pretax_cfads_lkr": tax_result.ebit,
                "total_depreciation_lkr": tax_result.depreciation,
                "interest_expense_lkr": tax_result.interest_expense,
                "taxable_income_lkr": tax_result.taxable_income,
                "tax_lkr": tax_result.tax_liability,
                "effective_tax_rate": tax_result.effective_tax_rate,
                "tax_holiday_applied": float(tax_result.tax_holiday_applied),
                "carried_forward_losses": tax_result.carried_forward_losses,
                "wht_on_interest": tax_result.wht_on_interest,
            }
        )

        # Post-tax CFADS
        posttax_cfads = tax_result.ebit - tax_result.tax_liability
        risk_haircut_pct = float(params.get("risk_haircut_pct", 0.0))
        cfads_final_lkr = _apply_risk_haircut(posttax_cfads, risk_haircut_pct)
        risk_haircut_amount = posttax_cfads - cfads_final_lkr
        # Mid-life BESS augmentation capex netted out of CFADS (mirrors
        # calculate_single_year_cfads so the two builders stay identical).
        bess_augmentation_capex_lkr = bess_augmentation_capex_lkr_for_year(
            params.get("bess_revenue_specs"), year_index, fx_rate
        )
        cfads_final_lkr = cfads_final_lkr - bess_augmentation_capex_lkr

        row.update(
            {
                "posttax_cfads_lkr": posttax_cfads,
                "risk_haircut_pct": risk_haircut_pct,
                "risk_haircut_amount_lkr": risk_haircut_amount,
                "bess_augmentation_capex_lkr": bess_augmentation_capex_lkr,
                "cfads_final_lkr": cfads_final_lkr,
                "cfads_risk_adjusted_lkr": cfads_final_lkr,
            }
        )

        # USD views — spot/forward blend (mirrors calculate_single_year_cfads so the two
        # builders stay identical). Null hedge -> byte-identical `value_lkr / fx_rate`.
        forward_rate = (
            fx_hedge.forward_curve[year_index] if fx_hedge.forward_curve else 0.0
        )
        if isinstance(fx_rate, bool) or not math.isfinite(fx_rate) or fx_rate <= 0.0:
            raise ValueError(
                f"fx_rate must be finite and strictly positive (> 0), got {fx_rate!r}"
            )
        row.update(
            {
                "revenue_usd": _hedged_usd(
                    row["revenue_lkr"],
                    fx_rate,
                    forward_rate,
                    fx_hedge.hedge_ratio,
                    fx_hedge.spread,
                ),
                "cfads_usd": _hedged_usd(
                    cfads_final_lkr,
                    fx_rate,
                    forward_rate,
                    fx_hedge.hedge_ratio,
                    fx_hedge.spread,
                ),
            }
        )

        rows.append(row)

    if rows:
        logger.debug(
            "Built annual cashflow rows (efficient) for %d years, "
            "CFADS range: %.0f to %.0f, with loss carry-forward tracking",
            years,
            min(r["cfads_final_lkr"] for r in rows),
            max(r["cfads_final_lkr"] for r in rows),
        )
    else:
        logger.info("Built annual cashflow rows (efficient) for 0 years")

    # #1893 dolphin 2: deduct the change in offtaker receivables when the scenario
    # declares cashflow.monthly.receivable_days. Absent or 0, rows are untouched.
    from .monthly_cascade_v14 import apply_receivables_lag

    rows = apply_receivables_lag(rows, config, fx_hedge)

    return rows


# =============================================================================
# Schema registration for v14 cashflow
# =============================================================================


def _is_positive_whole_years(value: Any) -> bool:
    """Schema validator for year-count fields: a positive whole number of years.

    Accepts ``int`` (20) and integral ``float`` (20.0) — YAML authors write
    both, and the engine's own extraction (``as_int_or_none`` -> ``int(value)``)
    already treats 20.0 as 20, so the pre-flight guard must not be stricter
    than the engine it protects (#586). Rejects ``bool`` (a subclass of int,
    never a year count — the old ``isinstance(v, int)`` check let ``True``
    through), non-integral floats (fail loud rather than let the engine
    silently truncate 20.5 -> 20), and anything <= 0. Strings stay rejected:
    schema-strict configs must carry numeric year counts (CESSPIT).
    """
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value > 0
    if isinstance(value, float):
        return value > 0.0 and value.is_integer()
    return False


def _register_cashflow_schema() -> None:
    """
    Register the core v14 cashflow-required fields with the global schema
    registry. Mirrors the checks in _extract_parameters and validate_parameters.

    This gives schema_guard a precise view of what cashflow_v14 expects.
    """
    # Imported inside the registration so the engine keeps no module-level dependency
    # on the period-grid modules, which import nothing from the engine in return.
    from analytics.core.strict_validation import is_finite_real
    from finance.cashflow_v14_params import OPEX_USD_PER_YEAR_PATHS, TARIFF_SCHEMA_PATHS
    from finance.cashflow_v14_tax import CORPORATE_TAX_RATE_PATHS
    from finance.cashflow_v14_utils import (
        CAPACITY_FACTOR_PATHS,
        CAPACITY_MW_PATHS,
        as_path_tuples,
    )
    from finance.event_calendar_v14 import EVENT_CALENDAR_KEY
    from finance.period_grid_v14 import CASHFLOW_RESOLUTION_KEY
    from finance.subannual_rows_v14 import WITHIN_YEAR_PROFILE_KEY

    specs = [
        RequiredFieldSpec(
            module="cashflow",
            name="project_life_years",
            paths=PROJECT_LIFE_FIELDS,
            required=True,
            severity="error",
            description="Project life in years; drives CFADS horizon.",
            # #586: int OR integral float (20.0), matching the engine's own
            # as_int_or_none coercion; bool / non-integral / <=0 rejected.
            validator=_is_positive_whole_years,
        ),
        RequiredFieldSpec(
            module="cashflow",
            name="capacity_mw",
            paths=as_path_tuples(CAPACITY_MW_PATHS),
            required=True,
            severity="error",
            description="Net installed capacity in MW.",
            validator=lambda v: is_finite_real(v) and float(v) > 0.0,
        ),
        RequiredFieldSpec(
            module="cashflow",
            name="capacity_factor",
            paths=as_path_tuples(CAPACITY_FACTOR_PATHS),
            required=True,
            severity="error",
            description="Net capacity factor (percent or decimal); 0 for a "
            "storage-only scenario whose revenue is the BESS capacity charge.",
            # BESS-5 (#486): allow 0.0 — a standalone-BESS scenario has no generation
            # capacity factor (its revenue is the capacity charge), so a literal 0 is
            # valid rather than the former 0.0001 placeholder. Still reject negatives.
            validator=lambda v: is_finite_real(v) and 0.0 <= float(v) <= 100.0,
        ),
        RequiredFieldSpec(
            module="cashflow",
            name="tariff_lkr_per_kwh",
            paths=TARIFF_SCHEMA_PATHS,
            required=True,
            severity="error",
            description="Front-of-meter tariff in LKR per kWh (or USD/MWh, USD/kWh).",
            validator=lambda v: is_finite_real(v) and float(v) >= 0.0,
        ),
        RequiredFieldSpec(
            module="cashflow",
            name="opex_usd_per_year",
            paths=as_path_tuples(OPEX_USD_PER_YEAR_PATHS),
            required=True,
            severity="error",
            description="Steady-state operating expenditure in USD per year.",
            validator=lambda v: is_finite_real(v) and float(v) >= 0.0,
        ),
        RequiredFieldSpec(
            module="cashflow",
            name="corporate_tax_rate",
            paths=CORPORATE_TAX_RATE_PATHS,
            required=True,
            severity="error",
            description="Headline corporate income tax rate for the project company.",
            validator=lambda v: is_finite_real(v) and 0.0 <= float(v) <= 100.0,
        ),
        RequiredFieldSpec(
            module="cashflow",
            name="fx_start_lkr_per_usd",
            paths=(("fx", "start_lkr_per_usd"),),
            required=True,
            severity="error",
            description=(
                "FX base rate in LKR per USD (fx.start_lkr_per_usd). "
                "Ensures structured FX config instead of scalar fallbacks."
            ),
            validator=lambda v: is_finite_real(v) and float(v) > 0.0,
        ),
        # F-03 (#1394): the two A3 period fields. Declared here so the v14 field-spec
        # surface LISTS them -- `build_schema_dataframe` and anyone reading the schema
        # now sees both -- while their RULES stay in their owning resolvers, which
        # `analytics.schema_guard._validate_cashflow_period_fields` delegates to at
        # pre-flight.
        #
        # Deliberately `validator=None`, which is the one thing a reader will query.
        # A flat predicate cannot express either field: the accepted resolution set
        # lives in `finance.period_grid_v14.SUPPORTED_RESOLUTIONS` and is intersected
        # with what the engine can build, and a profile's required LENGTH depends on
        # the grid the sibling key resolves to, which a single-value predicate never
        # sees. A partial copy here would be a second authority to drift from -- the
        # failure mode `require_mapping_node` was written to undo -- so enforcement is
        # left in one place and this spec carries the declaration only. Same reasoning
        # as the `irr` module registering no specs at all.
        #
        # Paths are derived from the resolvers' own public dotted keys, so renaming a
        # key cannot leave this registration pointing at the old path.
        RequiredFieldSpec(
            module="cashflow",
            name="cashflow_resolution",
            paths=(tuple(CASHFLOW_RESOLUTION_KEY.split(".")),),
            required=False,
            severity="error",
            description=(
                "Operating-period resolution (opt-in; absent means the annual grid). "
                "Validated at pre-flight by finance.period_grid_v14.resolve_period_grid "
                "and require_engine_support, which name the accepted values."
            ),
            validator=None,
        ),
        RequiredFieldSpec(
            module="cashflow",
            name="cashflow_within_year_profile",
            paths=(tuple(WITHIN_YEAR_PROFILE_KEY.split(".")),),
            required=False,
            severity="error",
            description=(
                "Within-year allocation weights, one per period of the resolved grid "
                "(opt-in; absent means an even split). Validated at pre-flight by "
                "finance.subannual_rows_v14.resolve_within_year_profile."
            ),
            validator=None,
        ),
        RequiredFieldSpec(
            module="cashflow",
            name="cashflow_event_calendar",
            paths=(tuple(EVENT_CALENDAR_KEY.split(".")),),
            required=False,
            severity="error",
            description=(
                "Within-year event dates for discrete items on a sub-annual grid. An "
                "undeclared kind takes an illustrative default date, flagged as an "
                "assumption; 'profile' keeps a kind on the within-year profile. "
                "Validated at pre-flight by "
                "finance.event_calendar_v14.resolve_event_calendar."
            ),
            validator=None,
        ),
    ]

    register_required_fields("cashflow", specs)


try:  # pragma: no cover
    _register_cashflow_schema()
except Exception:
    # Never allow schema registration to break the core finance engine.
    logger.exception("Failed to register cashflow schema; proceeding without it.")


__all__ = [
    "validate_parameters",
    "calculate_single_year_cfads",
    "build_annual_cfads",
    "build_annual_rows",
    "build_annual_rows_efficient",
    "CovenantInterestInput",
    "CovenantCFADSRow",
    "covenant_cfads_convergence_tolerance_usd",
    "covenant_interest_from_model_schedule",
    "covenant_interest_from_native_schedule",
    "build_covenant_cfads_on_interest",
    "reconstruct_covenant_cfads",
]
