"""Enhanced Pipeline v14 - Production-Ready Analytics Orchestration.

GWTF Compliance:
- Single evaluation gateway (lazy-loaded)
- No direct finance imports by external modules
- Config-driven behavior
- Type-safe throughout

CASPER Compliance:
- Full metadata tracking (timestamps, config paths)
- Audit trail for all calculations
- Tail risk integration ready
- Covenant breach detection built-in

CESSPIT Compliance:
- Pre-flight schema validation
- Fail-fast error handling
- Defensive rehydration
- Graceful degradation for optional features

CCCDIR Compliance:
- Config-driven (not hardcoded)
- Clear, DRY implementation
- Pragmatic typing: Pydantic models for the equity-distribution config and dataclass
  contracts where they add value, with Mapping[str, Any] / dict[str, Any] kept at the
  flexible config-in / result-out boundary. Fully typed ScenarioConfig / DebtResult /
  CashflowRow / KPIResult models are a tracked refinement, NOT a current guarantee — do
  not read this as "no dict[str, Any] in any signature".
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Optional, Sequence

from analytics.aep_reconciliation import build_yield_reconciliation_record
from analytics.contracts_v14 import (
    DebtCovenantSnapshot,
    EquityPerformance,
    ScenarioResult,
    TrancheDebtProfile,
)
from analytics.contracts_v14 import WaccComponents as ContractWaccComponents
from analytics.contracts_v14 import (
    WaccResult,
)
from analytics.core.metrics import (
    KPI_UNDEFINED,
    _coerce_optional_finite_float,
    calculate_scenario_kpis,
    resolve_project_discount_rate,
)
from analytics.run_identity import HOLD_UNION
from analytics.run_manifest import build_run_manifest, engine_version
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import validate_config_for_v14
from finance.debt_v14 import (
    _BALLOON_TOL,
    _FORBID_TOY_FALLBACK_KEY,
    _as_float,
    _balloon_resolution_path,
    _build_dscr_periods,
    _clean_public_dscr_series,
    _config_at_debt_ratio,
    _extract_capex_usd,
    _finite_dscr,
    _ft_tenor,
    _required_number,
    _revenue_guarantee_enabled,
    _section_case_insensitive,
    apply_debt_layer,
    load_post_fee_sizing_defaults,
    plan_debt,
    resolve_balloon_treatment,
    resolve_refinance_terms,
    resolve_size_on_post_fee_cfads,
)
from finance.utils import get_nested
from finance.wacc_v14 import compute_build_up_wacc, compute_wacc_from_config

if TYPE_CHECKING:
    from analytics.contracts.ann_c_pipeline import (
        SyntheticAnnMultiRequest,
        SyntheticAnnPipelineRequest,
    )

logger = logging.getLogger(__name__)


@dataclass
class PipelineMetrics:
    """CASPER: Pipeline execution metrics for monitoring and audit."""

    total_runtime_sec: float
    config_load_time_sec: float
    validation_time_sec: float
    cashflow_time_sec: float
    debt_time_sec: float
    kpi_time_sec: float
    wacc_time_sec: float
    fx_integration_time_sec: float
    annual_rows_count: int
    kpis_count: int
    equity_distribution_time_sec: float = 0.0
    validation_errors: list[str] = field(default_factory=list)
    validation_warnings: list[str] = field(default_factory=list)
    fx_integration_attempted: bool = False
    fx_integration_succeeded: bool = False
    # Tz-aware UTC (was the deprecated naive ``datetime.utcnow()``); the ISO string
    # now carries an explicit ``+00:00`` offset, matching the tz-aware run manifest.
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    # Read from the repo VERSION file (single source of truth) — was a hardcoded
    # 'v14.3.0' literal that had drifted from the real version (CESSPIT/CCCDIR).
    pipeline_version: str = field(default_factory=engine_version)


class PipelineValidationError(Exception):
    """CESSPIT: Raised when pipeline validation fails in strict mode."""

    pass


class ScenarioKindError(PipelineValidationError):
    """The scenario's kind and the operating cashflow model do not fit (#2698).

    The message is authored for the user and holds no path, so any surface may show it.
    """


class ScenarioNotApplicableError(ScenarioKindError):
    """The scenario is of a kind the operating cashflow model does not evaluate."""


class PipelineConfigError(Exception):
    """CCCDIR: Raised when config is invalid or missing required fields."""

    pass


def require_operating_scenario(config: Mapping[str, Any]) -> None:
    """Refuse a scenario that the operating cashflow model does not evaluate (#2698).

    A tool that changes a scenario before it runs asks this first, on the scenario as the
    user wrote it. Otherwise a block that the tool adds would look like the user's own.

    Raises:
        ScenarioNotApplicableError: The scenario is construction-only.
        ScenarioKindError: It says it is construction-only and contradicts itself.
    """
    from finance.epc_margin import operating_model_not_applicable

    try:
        reason = operating_model_not_applicable(config)
    except ValueError as exc:
        raise ScenarioKindError(str(exc)) from exc
    if reason is not None:
        raise ScenarioNotApplicableError(reason)


def _validate_config_type_and_structure(config: Any) -> dict[str, Any]:
    """CESSPIT: Strict type and structure validation for config."""
    if isinstance(config, (str, Path)):
        try:
            cfg = load_scenario_config(str(config))
            if not isinstance(cfg, dict):
                raise PipelineConfigError(
                    f"Loaded config from {config} is not a dict: {type(cfg)}"
                )
            return cfg
        except Exception as exc:
            raise PipelineConfigError(
                f"Failed to load config from {config}: {exc}"
            ) from exc

    if isinstance(config, Mapping):
        cfg = dict(config)
        if not cfg:
            raise PipelineConfigError("Config mapping is empty")
        # NOTE: the FX spot cross-assert is deliberately NOT run here. Like the AEP
        # reconciliation / provenance guards, it is a LOAD-TIME (authored-config) check —
        # run_v14_pipeline is also the per-trial entry for Monte-Carlo / sensitivity, which
        # legitimately perturb fx.start_lkr_per_usd in-memory while leaving fx.rates/pinned
        # at the base. Enforcing it here would reject every MC draw. Authored inline/API
        # configs are cross-asserted at their own entry point (api.pipeline_api).
        return cfg

    raise PipelineConfigError(
        f"Config must be str, Path, or Mapping; got {type(config).__name__}"
    )


def _validate_annual_rows_structure(
    annual_rows: Any, require_debt_fields: bool = False
) -> list[dict[str, Any]]:
    """CESSPIT: Strict validation of annual_rows structure."""
    if not isinstance(annual_rows, list):
        raise PipelineValidationError(
            f"annual_rows must be list, got {type(annual_rows).__name__}"
        )

    if len(annual_rows) == 0:
        raise PipelineValidationError("annual_rows cannot be empty")

    required_keys = {"year"}
    if require_debt_fields:
        required_keys.update({"cf_pre_debt", "debt_service_total"})

    for idx, row in enumerate(annual_rows):
        if not isinstance(row, dict):
            raise PipelineValidationError(
                f"annual_rows[{idx}] must be dict, got {type(row).__name__}"
            )
        missing_keys = required_keys - set(row.keys())
        if missing_keys:
            raise PipelineValidationError(
                f"annual_rows[{idx}] missing required keys: {missing_keys}"
            )
        for key in required_keys:
            raw_val = row[key]
            if isinstance(raw_val, bool) or type(raw_val).__name__ == "bool_":
                raise PipelineValidationError(
                    f"annual_rows[{idx}]['{key}'] must not be boolean: {raw_val!r}"
                )
            try:
                f_val = float(raw_val)
            except (TypeError, ValueError):
                raise PipelineValidationError(
                    f"annual_rows[{idx}]['{key}'] not convertible to float: {raw_val}"
                ) from None
            if not math.isfinite(f_val):
                raise PipelineValidationError(
                    f"annual_rows[{idx}]['{key}'] must be finite, got: {raw_val!r}"
                )

    first_row = annual_rows[0]
    logger.debug(
        "Validated annual_rows: %d rows, first_row_keys=%s",
        len(annual_rows),
        list(first_row.keys()),
    )
    return annual_rows


def _validate_debt_result_structure(debt_result: Any) -> dict[str, Any]:
    """CESSPIT: Strict validation of debt_result from plan_debt()."""
    if not isinstance(debt_result, dict):
        raise PipelineValidationError(
            f"debt_result must be dict, got {type(debt_result).__name__}"
        )

    required_keys = {"min_dscr", "dscr_series", "balloon_remaining"}
    missing_keys = required_keys - set(debt_result.keys())
    if missing_keys:
        raise PipelineValidationError(
            f"debt_result missing required keys: {missing_keys}"
        )

    try:
        for scalar_key in ("min_dscr", "balloon_remaining"):
            raw_val = debt_result[scalar_key]
            if isinstance(raw_val, bool) or type(raw_val).__name__ == "bool_":
                raise TypeError(f"{scalar_key} must not be boolean")
            f_val = float(raw_val)
            if not math.isfinite(f_val):
                raise ValueError(f"{scalar_key} must be finite, got {raw_val!r}")
        if isinstance(debt_result["dscr_series"], (str, bytes)):
            raise TypeError("dscr_series must be a sequence, not string/bytes")
        list(debt_result["dscr_series"])
    except (TypeError, ValueError) as exc:
        raise PipelineValidationError(
            f"debt_result critical field type validation failed: {exc}"
        ) from exc

    logger.debug(
        "Validated debt_result: %d keys, min_dscr=%.2f",
        len(debt_result),
        float(debt_result["min_dscr"]),
    )
    return debt_result


def _period_value(series: Sequence[Any], period_idx: int) -> float:
    """``series[period_idx]`` as a float, 0.0 outside the series or when not numeric."""
    if not 0 <= period_idx < len(series):
        return 0.0
    try:
        return float(series[period_idx] or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _enrich_annual_rows_with_debt(
    annual_rows: list[dict[str, Any]],
    debt_result: dict[str, Any],
    config: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Overlay lender-facing debt columns onto annual rows."""
    debt_service = list(debt_result.get("debt_service_total") or [])
    # Per-period scheduled INTEREST, same PERIOD index as debt_service_total. Surfaced on
    # each operating row (interest_usd) so the equity waterfall can charge a grossed-up
    # non-resident interest WHT; informational here — it does NOT touch cf_after_debt
    # (which feeds DSCR). The WHT deduction happens only in the equity path.
    interest_series = list(debt_result.get("interest_total") or [])
    # Post-maturity cash diverted from equity to retire the balloon (sweep/refi/
    # bullet). Same PERIOD index as debt_service_total; senior to equity but NOT
    # part of scheduled debt service, so it does not enter the DSCR.
    balloon_resolution = list(debt_result.get("balloon_resolution") or [])
    # Interest on the balloon after maturity, inside balloon_resolution: accrued, and
    # settled in cash (#1505). Same PERIOD index. Surfaced on each row so the levered
    # tax pass can deduct it on the basis `tax.balloon_interest_tax_basis` names, and
    # so the WHT gross-up sees the interest actually paid. Like interest_usd, neither
    # touches cf_after_debt.
    balloon_interest_accrued = list(debt_result.get("balloon_interest") or [])
    balloon_interest_paid = list(debt_result.get("balloon_interest_paid") or [])
    # Senior fee a cash sweep could not pay, carried at the end of each balloon period
    # (#1539). Same PERIOD index; None where the balloon path does not govern. Surfaced
    # on each row so the equity waterfall settles the arrears ahead of any distribution.
    senior_fee_deferred = list(debt_result.get("senior_fee_deferred_usd") or [])
    # debt_service_total is PERIOD-indexed (offset by the construction + bridge
    # lead-in). Align each annual row to its debt period via the canonical map;
    # positional indexing attributed each year an earlier (higher-CFADS) year's
    # service, collapsing the achieved DSCR ~3 years out of phase and triggering a
    # phantom covenant lockup. Falls back to positional when no map is present.
    period_map = debt_result.get("annual_row_debt_period_map") or []
    row_to_period: dict[int, int] = {}
    for mapping in period_map:
        try:
            row_to_period[int(mapping["annual_row_index"])] = int(
                mapping["debt_period"]
            )
        except (KeyError, TypeError, ValueError):
            continue

    # Resolve bridge-period treatment (#1564). Defaults to "historical_fold"
    # for exact backward-compatible baseline scenario reproducibility.
    treatment = "historical_fold"
    if config is not None:
        try:
            from finance.debt_v14 import resolve_bridge_period_treatment

            treatment = resolve_bridge_period_treatment(config)
        except Exception:
            treatment = "historical_fold"
    elif "bridge_period_treatment" in debt_result:
        treatment = str(debt_result["bridge_period_treatment"]).lower().strip()

    # The "bridge" lead-in period carries real scheduled debt service but maps to no
    # operating row, so without this it was ORPHANED from the equity waterfall: ~$8.5M
    # of debt service never reduced equity distributions, flattering equity IRR (audit
    # finding 2.1). It is the first post-construction period, so fold its service into
    # operating year 1 (the nearest equity period). Years 2+ stay aligned to their own
    # sculpted period, so the per-year DSCR and covenant timing are unchanged for them.
    mapped_periods = set(row_to_period.values())
    bridge_period = debt_result.get("cfads_bridge_debt_period")
    bridge_extra_service = 0.0
    if (
        bridge_period is not None
        and int(bridge_period) not in mapped_periods
        and 0 <= int(bridge_period) < len(debt_service)
    ):
        try:
            bridge_extra_service = float(debt_service[int(bridge_period)] or 0.0)
        except (TypeError, ValueError):
            bridge_extra_service = 0.0

    # Bridge-period interest, folded into operating year 1 the same way as its service.
    bridge_extra_interest = 0.0
    if (
        bridge_period is not None
        and int(bridge_period) not in mapped_periods
        and 0 <= int(bridge_period) < len(interest_series)
    ):
        try:
            bridge_extra_interest = float(interest_series[int(bridge_period)] or 0.0)
        except (TypeError, ValueError):
            bridge_extra_interest = 0.0

    # Bridge-period CFADS: in _build_cfads_timeline, bridge period CFADS is defined as
    # 0.5 * year-1 CFADS.
    bridge_extra_cfads = 0.0
    if (
        bridge_period is not None
        and int(bridge_period) not in mapped_periods
        and annual_rows
    ):
        try:
            bridge_extra_cfads = float(debt_result.get("cfads_bridge_usd") or 0.0)
            if bridge_extra_cfads == 0.0:
                qs_bridge = (debt_result.get("quarterly_sculpting") or {}).get(
                    "bridge_period"
                )
                if (
                    isinstance(qs_bridge, Mapping)
                    and qs_bridge.get("cfads_usd") is not None
                ):
                    bridge_extra_cfads = float(qs_bridge["cfads_usd"])
            if bridge_extra_cfads == 0.0:
                first_row_cf = annual_rows[0].get(
                    "cfads_usd", annual_rows[0].get("cf_pre_debt", 0.0)
                )
                bridge_extra_cfads = float(first_row_cf or 0.0) * 0.5
        except (TypeError, ValueError):
            bridge_extra_cfads = 0.0

    enriched: list[dict[str, Any]] = []

    for idx, row in enumerate(annual_rows):
        out = dict(row)
        cfads_usd = out.get("cfads_usd", out.get("cf_pre_debt", 0.0))
        try:
            cf_pre_debt = float(cfads_usd or 0.0)
        except (TypeError, ValueError):
            cf_pre_debt = 0.0

        period_idx = row_to_period.get(idx, idx)
        service = (
            debt_service[period_idx] if 0 <= period_idx < len(debt_service) else 0.0
        )
        try:
            debt_service_value = float(service or 0.0)
        except (TypeError, ValueError):
            debt_service_value = 0.0

        # Bridge period folding logic (#1564):
        # - "historical_fold" (default): folds bridge service & interest into operating year 1
        #   without matching bridge CFADS (exact existing behavior, zero KPI change).
        # - "equity_cfads_match": folds bridge service & interest into operating year 1 AND
        #   credits matching bridge CFADS to year-1 cashflow, curing synthetic shortfalls.
        # - "construction_capitalized": treats bridge debt service as capitalized
        #   construction financing cost; operating year 1 bears only its own debt service.
        if idx == 0:
            if treatment in ("historical_fold", "equity_cfads_match"):
                if bridge_extra_service > 0.0:
                    debt_service_value += bridge_extra_service
                if bridge_extra_interest > 0.0:
                    interest_value_bridge = bridge_extra_interest
                else:
                    interest_value_bridge = 0.0
            else:
                interest_value_bridge = 0.0

            if treatment == "equity_cfads_match":
                if bridge_extra_cfads > 0.0:
                    cf_pre_debt += bridge_extra_cfads
        else:
            interest_value_bridge = 0.0

        resolution = (
            balloon_resolution[period_idx]
            if 0 <= period_idx < len(balloon_resolution)
            else 0.0
        )
        try:
            balloon_resolution_value = float(resolution or 0.0)
        except (TypeError, ValueError):
            balloon_resolution_value = 0.0

        interest = (
            interest_series[period_idx]
            if 0 <= period_idx < len(interest_series)
            else 0.0
        )
        try:
            interest_value = float(interest or 0.0)
        except (TypeError, ValueError):
            interest_value = 0.0
        if idx == 0 and interest_value_bridge > 0.0:
            interest_value += interest_value_bridge

        out["cf_pre_debt"] = cf_pre_debt
        out["debt_service_total"] = debt_service_value
        out["interest_usd"] = interest_value
        out["balloon_resolution"] = balloon_resolution_value
        out["balloon_interest_accrued_usd"] = _period_value(
            balloon_interest_accrued, period_idx
        )
        out["balloon_interest_paid_usd"] = _period_value(
            balloon_interest_paid, period_idx
        )
        # None (not 0.0) where the balloon path does not govern this period: the
        # waterfall then carries the last governed balance forward (#1539).
        deferred_value = (
            senior_fee_deferred[period_idx]
            if 0 <= period_idx < len(senior_fee_deferred)
            else None
        )
        out["senior_fee_deferred_usd"] = (
            None if deferred_value is None else float(deferred_value)
        )
        out["cf_after_debt"] = (
            cf_pre_debt - debt_service_value - balloon_resolution_value
        )
        out["bridge_period_treatment"] = treatment
        out["bridge_debt_service_usd"] = (
            bridge_extra_service
            if (idx == 0 and treatment in ("historical_fold", "equity_cfads_match"))
            else 0.0
        )
        out["bridge_cfads_usd"] = (
            bridge_extra_cfads
            if (idx == 0 and treatment == "equity_cfads_match")
            else 0.0
        )
        enriched.append(out)

    return _validate_annual_rows_structure(enriched, require_debt_fields=True)


def _cfads_fixed_point_tolerance(cfg: Mapping[str, Any]) -> float:
    """Use the same solver convergence contract as the CFADS verifier."""
    from finance.cashflow_v14 import covenant_cfads_convergence_tolerance_usd

    return covenant_cfads_convergence_tolerance_usd(cfg)


def _record_covenant_sizing_interest(
    cfg: Mapping[str, Any],
    debt: dict[str, Any],
    rows: Sequence[Mapping[str, Any]],
    paid_series: list[float] | None,
    iteration: int,
    tolerance: float,
) -> None:
    """Opt-in provenance: exact cashflow inputs used by the accepted sizing pass."""
    mc_keys = [k for k in cfg if isinstance(k, str) and k.lower() == "monte_carlo"]
    if len(mc_keys) > 1:
        raise PipelineValidationError("conflicting monte_carlo configuration keys")
    mc = cfg[mc_keys[0]] if mc_keys else None
    if mc is None:
        return
    if not isinstance(mc, Mapping):
        raise PipelineValidationError("invalid monte_carlo configuration")
    if not (
        mc.get("fixed_debt_stress") is True
        and mc.get("fixed_debt_tax_basis") == "committed_model_interest"
    ):
        return
    if paid_series is not None and len(paid_series) != len(rows):
        raise PipelineValidationError("incomplete sizing paid-interest series")
    debt["covenant_sizing_interest_basis"] = {
        "schema": "dutchbay.covenant_sizing_interest.v1",
        "iteration": iteration,
        "convergence_tolerance_usd": tolerance,
        "rows": [
            {
                "operating_year": row["year"],
                "fx_rate": row["fx_rate"],
                "deductible_interest_lkr": row["interest_expense_lkr"],
                "paid_interest_lkr": (
                    row["interest_expense_lkr"]
                    if paid_series is None
                    else paid_series[i]
                ),
                "tax_lkr": row["tax_lkr"],
                "carried_forward_losses_lkr": row["carried_forward_losses"],
                "wht_on_interest_lkr": row["wht_on_interest"],
            }
            for i, row in enumerate(rows)
        ],
    }


# A ceiling, not an expectation. The map is a contraction in practice -- each iteration's
# interest change feeds tax at the marginal rate, so the CFADS correction shrinks by
# roughly the tax rate each time and the lender case converges in a handful of passes.
# Hitting the ceiling means the schedule is oscillating, and an oscillating schedule is
# reported as a failure rather than silently truncated at whatever the last pass held.
#
# #1505 raised it from 25. Deducting the balloon interest a cash sweep pays adds a
# slower loop: the tax saved is swept, and all of it is more interest paid while the
# sweep cannot clear, so that correction shrinks by exactly the marginal rate and no
# faster. At 30% the base case settles in 17 passes (4 before), at 40% in about 23, and
# a 90% stress rate needs about 90. A universal model meets rates above Sri Lanka's, so
# the ceiling is set for the slow loop, not the scheduled-interest one. A pass costs
# milliseconds, so the higher ceiling costs nothing on a case that converges early.
_CFADS_FIXED_POINT_MAX_ITERATIONS = 200


def _size_debt_on_post_fee_levered_cfads(
    cfg: dict[str, Any],
    *,
    build_annual_rows: Any,
    forbid_toy_fallback: bool,
    sweep_cash_usd: list[float | None] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
    """Converged post-fee levered-CFADS debt sizing when ``debt.size_on_post_fee_cfads`` is true.

    Eliminates the ``RS-A8`` discrete ``0.0025`` 2-cycle oscillation by converging the
    senior credit-support fee inside each trial gearing evaluation ``g`` and solving gearing
    via continuous monotone bisection before iterating the outer levered-interest tax loop.
    """
    tax_block = cfg.get("tax", {}) or {}
    if not isinstance(tax_block, Mapping):
        raise PipelineValidationError("tax block must be a mapping")
    raw_int_ded = tax_block.get("interest_deductibility", True)
    if type(raw_int_ded) is not bool:
        raise PipelineValidationError(
            f"tax.interest_deductibility must be a boolean, got {raw_int_ded!r}"
        )
    interest_deductible = raw_int_ded
    balloon_basis = _balloon_interest_tax_basis(cfg)
    fixed_point_tol = _cfads_fixed_point_tolerance(cfg)
    pf_defaults = load_post_fee_sizing_defaults()
    treatment = resolve_balloon_treatment(cfg)
    try:
        refi_terms = resolve_refinance_terms(cfg)
    except ValueError as exc:
        raise PipelineValidationError(str(exc)) from exc
    refi_tenor, refi_premium = refi_terms if refi_terms is not None else (0, 0.0)
    trial_base_cfg: dict[str, Any] = (
        {**cfg, _FORBID_TOY_FALLBACK_KEY: True} if forbid_toy_fallback else dict(cfg)
    )

    interest_lkr: list[float] | None = None
    interest_paid_lkr: list[float] | None = None
    previous_cfads: list[float] | None = None
    gearing_hints: dict[str, tuple[float, float, float]] = {}

    for iteration in range(1, _CFADS_FIXED_POINT_MAX_ITERATIONS + 1):
        pre_fee_rows = _validate_annual_rows_structure(
            build_annual_rows(
                cfg,
                interest_expense_series=interest_lkr,
                interest_paid_series=interest_paid_lkr,
            )
        )
        trial_cache: dict[float, list[dict[str, Any]]] = {}

        def _trial_rows_for_gearing(
            trial_ratio: float,
            *,
            _pre_rows: list[dict[str, Any]] = pre_fee_rows,
            _int_lkr: list[float] | None = interest_lkr,
            _int_paid_lkr: list[float] | None = interest_paid_lkr,
            _cache: dict[float, list[dict[str, Any]]] = trial_cache,
        ) -> list[dict[str, Any]]:
            cache_key = round(float(trial_ratio), 12)
            cached = _cache.get(cache_key)
            if cached is not None:
                return cached
            if cache_key <= 0.0:
                _cache[cache_key] = _pre_rows
                return _pre_rows

            cfg_at_ratio = _config_at_debt_ratio(trial_base_cfg, float(trial_ratio))
            rows_curr = _pre_rows
            prev_fee_lkr = [0.0] * len(_pre_rows)

            for _inner in range(1, pf_defaults.post_fee_inner_max_passes + 1):
                core = apply_debt_layer(params=cfg_at_ratio, annual_rows=rows_curr)
                fee_usd = [float(v or 0.0) for v in (core.get("senior_fee_usd") or [])]
                if not any(f > 0.0 for f in fee_usd):
                    _cache[cache_key] = _pre_rows
                    return _pre_rows

                structural_balloon = _as_float(core.get("balloon_remaining"), 0.0)
                if structural_balloon > _BALLOON_TOL and treatment != "amortize":
                    core_cfads_ext = list(core.get("cfads_extended", []) or [])
                    period_map = core.get("annual_row_debt_period_map", []) or []
                    embedded_usd = [0.0] * max(len(core_cfads_ext), len(fee_usd))
                    for mapping in period_map:
                        if not isinstance(mapping, Mapping):
                            continue
                        r_idx = mapping.get("annual_row_index")
                        p_idx = mapping.get("debt_period")
                        if (
                            type(r_idx) is int
                            and type(p_idx) is int
                            and 0 <= r_idx < len(_pre_rows)
                            and 0 <= p_idx < len(embedded_usd)
                        ):
                            fx_v = float(_pre_rows[r_idx].get("fx_rate") or 0.0)
                            if fx_v > 0.0:
                                embedded_usd[p_idx] = prev_fee_lkr[r_idx] / fx_v
                    balloon_cfads_ext = (
                        [
                            _as_float(cf_v, 0.0)
                            + (embedded_usd[idx] if idx < len(embedded_usd) else 0.0)
                            for idx, cf_v in enumerate(core_cfads_ext)
                        ]
                        if sweep_cash_usd is None
                        else core_cfads_ext
                    )
                    b_path = _balloon_resolution_path(
                        treatment=treatment,
                        balloon=structural_balloon,
                        senior_fee_rate=_as_float(core.get("senior_fee_rate"), 0.0),
                        cfads_ext=balloon_cfads_ext,
                        debt_service_total=core.get("debt_service_total", []) or [],
                        construction_periods=int(
                            core.get("construction_periods", 0) or 0
                        ),
                        timeline_periods=int(core.get("timeline_periods", 0) or 0),
                        avg_rate=_as_float(core.get("avg_debt_rate"), 0.0),
                        refi_tenor_years=refi_tenor,
                        refi_rate_premium=refi_premium,
                        sweep_cash=sweep_cash_usd,
                    )
                    for p_idx, opening in enumerate(b_path["outstanding"]):
                        if opening is None:
                            continue
                        b_fee = b_path["senior_fee"][p_idx]
                        if b_fee is not None and p_idx < len(fee_usd):
                            fee_usd[p_idx] = float(b_fee)

                next_fee_lkr = _senior_fee_lkr_series(
                    {
                        "senior_fee_usd": fee_usd,
                        "annual_row_debt_period_map": core.get(
                            "annual_row_debt_period_map"
                        ),
                    },
                    _pre_rows,
                )
                if next_fee_lkr is None:
                    _cache[cache_key] = _pre_rows
                    return _pre_rows

                max_fee_delta_usd = 0.0
                for now_lkr, prev_lkr, row in zip(
                    next_fee_lkr, prev_fee_lkr, _pre_rows, strict=True
                ):
                    row_fx = float(row["fx_rate"])
                    if row_fx <= 0.0:
                        raise PipelineValidationError(
                            f"Operating row fx_rate must be positive, got {row_fx!r}"
                        )
                    delta_usd = abs(now_lkr - prev_lkr) / row_fx
                    if delta_usd > max_fee_delta_usd:
                        max_fee_delta_usd = delta_usd
                rows_next = _validate_annual_rows_structure(
                    build_annual_rows(
                        cfg,
                        interest_expense_series=_int_lkr,
                        interest_paid_series=_int_paid_lkr,
                        senior_fee_lkr_series=next_fee_lkr,
                    )
                )
                if max_fee_delta_usd <= pf_defaults.post_fee_inner_fee_tol_usd:
                    _cache[cache_key] = rows_next
                    return rows_next
                prev_fee_lkr = next_fee_lkr
                rows_curr = rows_next

            raise PipelineValidationError(
                "Post-fee trial CFADS inner senior-fee loop did not converge within "
                f"{pf_defaults.post_fee_inner_max_passes} passes at trial gearing "
                f"{trial_ratio:.8f} (tolerance USD {pf_defaults.post_fee_inner_fee_tol_usd})."
            )

        debt_result = _validate_debt_result_structure(
            plan_debt(
                annual_rows=pre_fee_rows,
                config=cfg,
                forbid_toy_fallback=forbid_toy_fallback,
                gearing_hints=gearing_hints,
                sweep_cash_usd=sweep_cash_usd,
                trial_rows_builder=_trial_rows_for_gearing,
            )
        )
        settled_fee_lkr = _senior_fee_lkr_series(debt_result, pre_fee_rows)
        final_sizing_rows = (
            pre_fee_rows
            if settled_fee_lkr is None
            else _validate_annual_rows_structure(
                build_annual_rows(
                    cfg,
                    interest_expense_series=interest_lkr,
                    interest_paid_series=interest_paid_lkr,
                    senior_fee_lkr_series=settled_fee_lkr,
                )
            )
        )
        enriched = _enrich_annual_rows_with_debt(
            final_sizing_rows, debt_result, config=cfg
        )
        cfads = [float(row.get("cfads_usd") or 0.0) for row in enriched]

        if (
            previous_cfads is not None
            and len(previous_cfads) == len(cfads)
            and max(
                (
                    abs(now - before)
                    for now, before in zip(cfads, previous_cfads, strict=True)
                ),
                default=0.0,
            )
            <= fixed_point_tol
        ):
            logger.debug(
                "Debt sized on post-fee levered CFADS: converged in %d iteration(s)",
                iteration,
            )
            _record_covenant_sizing_interest(
                cfg,
                debt_result,
                enriched,
                interest_paid_lkr,
                iteration,
                fixed_point_tol,
            )
            debt_result["post_fee_cfads_sizing"] = {
                "schema": "dutchbay.post_fee_cfads_sizing.v1",
                "size_on_post_fee_cfads": True,
                "fixed_point_iterations": iteration,
                "convergence_tolerance_usd": fixed_point_tol,
            }
            return debt_result, enriched, iteration

        previous_cfads = cfads
        if interest_deductible:
            interest_lkr = _operating_interest_lkr_series(
                enriched, balloon_basis=balloon_basis
            )
            interest_paid_lkr = _interest_paid_lkr_series(enriched, balloon_basis)

    raise PipelineValidationError(
        "Debt sizing did not converge on a post-fee levered-tax CFADS basis within "
        f"{_CFADS_FIXED_POINT_MAX_ITERATIONS} iterations: the largest per-row CFADS "
        f"movement in the last pass stayed above USD {fixed_point_tol}."
    )


def _size_debt_on_levered_cfads(
    cfg: dict[str, Any],
    *,
    build_annual_rows: Any,
    forbid_toy_fallback: bool,
    sweep_cash_usd: list[float | None] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
    """Size debt against CFADS bearing the tax the SPV actually pays.

    ``sweep_cash_usd`` is passed to every ``plan_debt`` call: the cash a post-maturity
    cash sweep reads (see :func:`_settle_sweep_on_waterfall_cash`, #1736). It changes
    no period before maturity, so it leaves the sizing alone.

    Returns the converged ``(debt_result, debt-enriched sizing rows, iteration count)``.
    The sizing rows carry levered tax -- the real per-operating-year debt interest
    deducted -- and that is the basis the sculpt, the DSCR series and LLCR/PLCR are
    computed from.

    **The interest is the only thing this changes.** The rows fed to ``plan_debt`` carry
    no senior credit-support fee, which is exactly how the pre-#1397 code sized: the fee
    is derived from the sized facility afterwards and goes into the REPORTING rebuild,
    never into the sizing pass (architecture pointer RS-A8, "debt sized on pre-fee
    unlevered rows, reported on rebuilt rows"). Sizing on pre-fee rows overstates debt
    capacity, because the fee is senior to debt service, but that is RS-A8's finding and
    not this one; fixing it here would make the KPI delta below impossible to attribute.
    The consequence worth having is that the loop is a fixed point in the interest alone,
    so the fee cannot oscillate against the gearing solver, and a scenario with
    ``tax.interest_deductibility`` off settles on the first pass at the pre-#1397 answer,
    byte for byte.

    (Folding the fee in was tried and does not settle. On the lender case with interest
    deductibility off it gives a clean 2-cycle, ``debt_total`` alternating between USD
    56,652,513.75 and 57,072,162.00 forever with the largest per-row CFADS movement
    locked at USD 19,909.36: ``_solve_gearing_for_dscr`` steps gearing in discrete 0.0025
    increments, one step is worth about USD 419,648 of facility, and the fee computed at
    step k pushes the solve to step k-1 and back. Recorded for whoever takes RS-A8 on.)

    Raises:
        PipelineValidationError: If the schedule has not converged within
            ``_CFADS_FIXED_POINT_MAX_ITERATIONS``.
    """
    try:
        post_fee_mode = resolve_size_on_post_fee_cfads(cfg)
    except ValueError as exc:
        raise PipelineValidationError(str(exc)) from exc
    if post_fee_mode:
        return _size_debt_on_post_fee_levered_cfads(
            cfg,
            build_annual_rows=build_annual_rows,
            forbid_toy_fallback=forbid_toy_fallback,
            sweep_cash_usd=sweep_cash_usd,
        )

    tax_block = cfg.get("tax", {}) or {}
    if not isinstance(tax_block, Mapping):
        raise PipelineValidationError("tax block must be a mapping")
    raw_int_ded = tax_block.get("interest_deductibility", True)
    if type(raw_int_ded) is not bool:
        raise PipelineValidationError(
            f"tax.interest_deductibility must be a boolean, got {raw_int_ded!r}"
        )
    interest_deductible = raw_int_ded
    balloon_basis = _balloon_interest_tax_basis(cfg)
    fixed_point_tol = _cfads_fixed_point_tolerance(cfg)

    interest_lkr: list[float] | None = None
    interest_paid_lkr: list[float] | None = None
    previous_cfads: list[float] | None = None
    # Each pass's solved gearing seeds the next pass's scan (the warm start of
    # _solve_gearing_for_dscr in finance.debt.sizing, re-exported by the
    # finance.debt_v14 facade). It changes where the scan starts, not which gearing
    # it returns.
    gearing_hints: dict[str, tuple[float, float, float]] = {}

    for iteration in range(1, _CFADS_FIXED_POINT_MAX_ITERATIONS + 1):
        rows = _validate_annual_rows_structure(
            build_annual_rows(
                cfg,
                interest_expense_series=interest_lkr,
                interest_paid_series=interest_paid_lkr,
            )
        )
        debt_result = _validate_debt_result_structure(
            plan_debt(
                annual_rows=rows,
                config=cfg,
                forbid_toy_fallback=forbid_toy_fallback,
                gearing_hints=gearing_hints,
                sweep_cash_usd=sweep_cash_usd,
            )
        )
        enriched = _enrich_annual_rows_with_debt(rows, debt_result, config=cfg)
        cfads = [float(row.get("cfads_usd") or 0.0) for row in enriched]

        if (
            previous_cfads is not None
            and len(previous_cfads) == len(cfads)
            and max(
                (
                    abs(now - before)
                    for now, before in zip(cfads, previous_cfads, strict=True)
                ),
                default=0.0,
            )
            <= fixed_point_tol
        ):
            logger.debug(
                "Debt sized on levered CFADS: converged in %d iteration(s)", iteration
            )
            _record_covenant_sizing_interest(
                cfg,
                debt_result,
                enriched,
                interest_paid_lkr,
                iteration,
                fixed_point_tol,
            )
            return debt_result, enriched, iteration

        if not interest_deductible:
            # Nothing varies between passes, so the first pass IS the fixed point, and
            # it is the pre-#1397 sizing pass unchanged.
            logger.debug("Debt sized with interest non-deductible: no iteration needed")
            _record_covenant_sizing_interest(
                cfg,
                debt_result,
                enriched,
                interest_paid_lkr,
                iteration,
                fixed_point_tol,
            )
            return debt_result, enriched, iteration

        previous_cfads = cfads
        interest_lkr = _operating_interest_lkr_series(
            enriched, balloon_basis=balloon_basis
        )
        interest_paid_lkr = _interest_paid_lkr_series(enriched, balloon_basis)

    raise PipelineValidationError(
        "Debt sizing did not converge on a levered-tax CFADS basis within "
        f"{_CFADS_FIXED_POINT_MAX_ITERATIONS} iterations: the largest per-row CFADS "
        f"movement in the last pass stayed above USD {fixed_point_tol}. The "
        "schedule is oscillating rather than settling, so no sized facility, DSCR series "
        "or coverage ratio from this run is reportable."
    )


# #1736: passes allowed for the cash sweep to settle on the waterfall's cash. Each pass
# moves the sweep by the tax on the last pass's change in fee and interest paid (and
# the interest WHT, when grossed up), so it contracts by about the tax rate per pass.
_SWEEP_CASH_MAX_PASSES = 100


def _settle_sweep_on_waterfall_cash(
    cfg: dict[str, Any],
    *,
    build_annual_rows: Any,
    forbid_toy_fallback: bool,
    debt_result: dict[str, Any],
    sizing_rows: list[dict[str, Any]],
    fixed_point_iterations: int,
) -> tuple[dict[str, Any], list[dict[str, Any]], int, int]:
    """Re-run a post-maturity cash sweep on the cash the equity waterfall holds.

    Owner ruling on #1736 (2026-11-15): one cash basis decides both the balloon sweep
    and the senior-fee deferral, and the engine and the equity waterfall agree on it.
    This draft takes the waterfall's cash (``waterfall_sweep_cash``): the cash the SPV
    actually has after the tax it actually pays and the interest WHT, plus the cash it
    holds for the sponsor. The sizing basis, ``cfads_ext``, carries no senior fee and
    no fee deduction, so it misstates that cash in both directions.

    That cash depends on the fee and the interest the sweep pays (through tax and WHT),
    so the two are iterated to a fixed point: the sweep is re-run on the waterfall's
    cash until that cash moves by no more than ``_CFADS_FIXED_POINT_TOL_USD`` in any
    period. Before maturity nothing changes, so the sizing is untouched.

    Returns the inputs unchanged, and ``0`` passes, unless the run has a ``cash_sweep``
    balloon path that governs a period; so every other run is byte-identical.

    Raises:
        PipelineValidationError: If the sweep has not settled within
            ``_SWEEP_CASH_MAX_PASSES`` passes.
    """
    # Lazy import: the hydra module imports back into analytics (see the waterfall's
    # call site in run_v14_pipeline).
    from finance.equity_distribution_v14_hydra import waterfall_sweep_cash

    fixed_point_tol = _cfads_fixed_point_tolerance(cfg)
    sweep_cash: list[float | None] | None = None
    for passes in range(1, _SWEEP_CASH_MAX_PASSES + 1):
        senior_fee_lkr_series = _senior_fee_lkr_series(debt_result, sizing_rows)
        project_rows = _enrich_annual_rows_with_debt(
            _validate_annual_rows_structure(
                build_annual_rows(cfg, senior_fee_lkr_series=senior_fee_lkr_series)
            ),
            debt_result,
            config=cfg,
        )
        equity_rows = _equity_facing_rows(
            cfg,
            project_rows,
            debt_result,
            senior_fee_lkr_series,
            build_annual_rows=build_annual_rows,
        )
        settled = waterfall_sweep_cash(
            config=cfg, annual_rows=equity_rows, debt_result=debt_result
        )
        if settled is None:
            return debt_result, sizing_rows, fixed_point_iterations, 0
        if sweep_cash is not None and len(settled) == len(sweep_cash):
            gap = max(
                (
                    abs(float(now or 0.0) - float(before or 0.0))
                    for now, before in zip(settled, sweep_cash, strict=True)
                ),
                default=0.0,
            )
            if gap <= fixed_point_tol:
                logger.debug(
                    "Cash sweep settled on the waterfall's cash in %d pass(es)", passes
                )
                return debt_result, sizing_rows, fixed_point_iterations, passes
        sweep_cash = settled
        (
            debt_result,
            sizing_rows,
            fixed_point_iterations,
        ) = _size_debt_on_levered_cfads(
            cfg,
            build_annual_rows=build_annual_rows,
            forbid_toy_fallback=forbid_toy_fallback,
            sweep_cash_usd=sweep_cash,
        )

    raise PipelineValidationError(
        "The post-maturity cash sweep did not settle on the equity waterfall's cash "
        f"within {_SWEEP_CASH_MAX_PASSES} passes (#1736): the cash moved by more than "
        f"USD {fixed_point_tol} between the last two. No balloon sweep, fee "
        "deferral or equity figure from this run is reportable."
    )


def _equity_facing_rows(
    cfg: dict[str, Any],
    annual_rows_enriched: list[dict[str, Any]],
    debt_result: dict[str, Any],
    senior_fee_lkr_series: list[float] | None,
    *,
    build_annual_rows: Any,
) -> list[dict[str, Any]]:
    """The rows the equity waterfall pays from: levered tax, with the shields.

    The unlevered ``annual_rows_enriched`` stay the basis of the project KPIs, DSCR,
    LLCR and PLCR; the interest shield and the IDC depreciation are confined to the
    equity path (round-5 #5, #36/#75; see the call site). Default-off configurations
    return ``annual_rows_enriched`` itself.
    """
    tax_block = cfg.get("tax", {}) or {}
    if not isinstance(tax_block, Mapping):
        raise PipelineValidationError("tax block must be a mapping")
    raw_int_ded = tax_block.get("interest_deductibility", True)
    if type(raw_int_ded) is not bool:
        raise PipelineValidationError(
            f"tax.interest_deductibility must be a boolean, got {raw_int_ded!r}"
        )
    interest_deductible = raw_int_ded
    raw_cap_idc = tax_block.get("capitalize_idc_in_depreciable_base", False)
    if type(raw_cap_idc) is not bool:
        raise PipelineValidationError(
            f"tax.capitalize_idc_in_depreciable_base must be a boolean, got {raw_cap_idc!r}"
        )
    capitalize_idc = raw_cap_idc
    idc_usd = float(debt_result.get("total_idc") or 0.0) if capitalize_idc else None
    if not (interest_deductible or capitalize_idc):
        return annual_rows_enriched
    # Scheduled interest plus the balloon's, on the scenario's basis (#1505).
    op_interest_lkr = (
        _operating_interest_lkr_series(
            annual_rows_enriched,
            balloon_basis=_balloon_interest_tax_basis(cfg),
        )
        if interest_deductible
        else None
    )
    return _enrich_annual_rows_with_debt(
        build_annual_rows(
            cfg,
            interest_expense_series=op_interest_lkr,
            extra_depreciable_usd=idc_usd,
            # The equity waterfall bears the same senior fee (#737) the project pass
            # charged; None when no fees are configured.
            senior_fee_lkr_series=senior_fee_lkr_series,
            interest_paid_series=(
                _interest_paid_lkr_series(
                    annual_rows_enriched, _balloon_interest_tax_basis(cfg)
                )
                if interest_deductible
                else None
            ),
        ),
        debt_result,
        config=cfg,
    )


def _senior_fee_lkr_series(
    debt_result: Mapping[str, Any], annual_rows: Sequence[Mapping[str, Any]]
) -> list[float] | None:
    """Per-operating-row senior credit-support fee in LKR, or None when no fee is set.

    The debt engine sizes with the guarantee + PRI fee inside the sculpt and exposes the
    per-period USD fee (rate x opening outstanding). Translating it at each row's spot FX
    is the same basis as opex and interest -- the fee base is USD debt, so ``_hedged_usd``
    does not apply. Construction periods carry no operating row and a 0.0 engine fee.
    """
    senior_fee_usd = [
        float(v or 0.0) for v in (debt_result.get("senior_fee_usd") or [])
    ]
    if not any(fee > 0.0 for fee in senior_fee_usd):
        return None
    row_to_period: dict[int, int] = {}
    for mapping in debt_result.get("annual_row_debt_period_map") or []:
        try:
            row_to_period[int(mapping["annual_row_index"])] = int(
                mapping["debt_period"]
            )
        except (KeyError, TypeError, ValueError):
            continue
    series: list[float] = []
    for row_idx, row in enumerate(annual_rows):
        period_idx = row_to_period.get(row_idx, row_idx)
        fee_usd = (
            senior_fee_usd[period_idx] if 0 <= period_idx < len(senior_fee_usd) else 0.0
        )
        series.append(fee_usd * float(row.get("fx_rate") or 0.0))
    return series


# #1505. When the levered tax pass deducts the interest paid on the balloon after
# maturity. Read from ``tax.balloon_interest_tax_basis`` in the scenario YAML, so a
# site whose tax law differs sets its own basis:
#
# - ``paid``: deducted in the year it is settled in cash. Interest a sweep capitalises
#   is deducted in the later year that pays it, and never if it is never paid. This is
#   the basis scheduled interest already has, and the default when the key is absent
#   (the project owner's decision for #1505, 2026-11-01).
# - ``accrued``: deducted in the year it accrues, paid or not.
# - ``none``: not deducted (the treatment before #1505).
#
# ``tax.interest_deductibility: false`` still switches off every interest deduction,
# this one included.
BALLOON_INTEREST_TAX_BASES: tuple[str, ...] = ("paid", "accrued", "none")
_DEFAULT_BALLOON_INTEREST_TAX_BASIS = "paid"

# The enriched-row column each basis deducts.
_BALLOON_INTEREST_ROW_KEY: Mapping[str, str] = {
    "paid": "balloon_interest_paid_usd",
    "accrued": "balloon_interest_accrued_usd",
}


def _balloon_interest_tax_basis(cfg: Mapping[str, Any]) -> str:
    """The scenario's ``tax.balloon_interest_tax_basis``, validated.

    Raises:
        PipelineValidationError: If the key holds anything but one of
            ``BALLOON_INTEREST_TAX_BASES``.
    """
    tax_block = cfg.get("tax", {}) or {}
    raw = tax_block.get("balloon_interest_tax_basis")
    if raw is None:
        return _DEFAULT_BALLOON_INTEREST_TAX_BASIS
    basis = str(raw).strip().lower()
    if basis not in BALLOON_INTEREST_TAX_BASES:
        raise PipelineValidationError(
            f"tax.balloon_interest_tax_basis must be one of "
            f"{', '.join(BALLOON_INTEREST_TAX_BASES)}; got {raw!r}"
        )
    return basis


def _operating_interest_lkr_series(
    annual_rows: Sequence[Mapping[str, Any]],
    *,
    balloon_basis: str,
) -> list[float]:
    """Per-operating-row tax-deductible debt interest in LKR, from the enriched rows.

    Scheduled interest (``interest_usd``) plus the balloon's post-maturity interest on
    ``balloon_basis`` (see ``BALLOON_INTEREST_TAX_BASES``), translated at each row's FX.
    """
    balloon_key = _BALLOON_INTEREST_ROW_KEY.get(balloon_basis)
    series: list[float] = []
    for row in annual_rows:
        interest_usd = float(row.get("interest_usd") or 0.0)
        if balloon_key is not None:
            interest_usd += float(row.get(balloon_key) or 0.0)
        series.append(interest_usd * float(row.get("fx_rate") or 0.0))
    return series


def _interest_paid_lkr_series(
    annual_rows: Sequence[Mapping[str, Any]], balloon_basis: str
) -> list[float] | None:
    """Per-operating-row interest paid in cash (LKR), where it differs from the deduction.

    The base of each row's reported ``wht_on_interest``: withholding tax arises on
    payment, whatever the income-tax basis (#1539 DOM-4). ``None`` on the default
    ``paid`` basis, where the deducted interest already is the interest paid, so those
    rows are byte-identical.
    """
    if balloon_basis == "paid":
        return None
    return _operating_interest_lkr_series(annual_rows, balloon_basis="paid")


def _debt_fee_rate(config: Mapping[str, Any]) -> float:
    """Annualised debt fee load (guarantee/PRI + amortised upfront) for a fee-inclusive kd.

    The guarantee/PRI premium (guarantee_revenue_pct) loads the kd ONLY when the deal buys
    it — gated on Financing_Terms.use_revenue_guarantee (default off). Previously the premium
    was charged unconditionally, so a scenario with use_revenue_guarantee: false advertised
    the guarantee OFF yet still paid its 75bps fee in the WACC (round-9 fix). fees.upfront_pct
    (amortised over the tenor) always loads.
    NOTE: Financing_Terms.fees.commitment_pct was DECORATIVE — never read here, so it was
    removed from the scenarios (round-8) rather than wired. A commitment fee on the undrawn
    balance is a real cost, but modelling it needs the construction drawdown profile this
    function does not have; if added later, charge it on the committed-but-undrawn balance.
    """
    fin = config.get("Financing_Terms") or {}
    if not isinstance(fin, Mapping):
        return 0.0
    use_guarantee = _revenue_guarantee_enabled(config)
    guarantee_terms = _section_case_insensitive(config, "Financing_Terms") or {}
    guarantee = (
        float(guarantee_terms.get("guarantee_revenue_pct") or 0.0)
        if use_guarantee
        else 0.0
    )
    fees = fin.get("fees") or {}
    upfront = (
        float(fees.get("upfront_pct") or 0.0) if isinstance(fees, Mapping) else 0.0
    )
    if not upfront:
        return guarantee
    # The upfront fee is amortised over the tenor the debt layer uses
    # (``tenor_years``, else ``term_years``). Before #1429's second step an absent or
    # zero tenor became 15 years here; the debt layer and pre-flight already require a
    # declared, positive tenor, so this reads that figure and refuses otherwise.
    tenor = _required_number(_ft_tenor(fin), "Financing_Terms.tenor_years")
    if tenor <= 0.0:
        raise ValueError(
            f"Financing_Terms.tenor_years must be positive to amortise "
            f"fees.upfront_pct (got {tenor!r}); there is no code default (#1429)."
        )
    return guarantee + (upfront / tenor)


def _resolve_wacc_and_discounts(
    config: Mapping[str, Any], debt_result: Mapping[str, Any]
) -> tuple[dict[str, Any], float, float | None]:
    """Resolve the WACC dict and the project/equity discount rates.

    ``build_up`` mode computes the after-tax WACC from the ACTUAL sized debt (gearing
    + blended rate from the debt engine) plus the configured cost of equity. When
    ``wacc.drives_discount_rate`` is set, the project NPV is discounted at the WACC and
    equity at the cost of equity; otherwise the scenario's declared
    ``returns.project_discount_rate`` is used and the WACC stays informational
    (contract only); the equity rate is then ``None`` here, and the equity waterfall reads
    ``returns.equity_discount_rate`` itself (#2697). The declared rate is also the fallback when a driving WACC
    resolves no ``wacc_nominal``. There is no code default (#1429).
    """
    wacc_cfg = config.get("wacc", {}) or {}
    mode = str(wacc_cfg.get("mode", "")).lower()
    if mode == "build_up":
        capex = _extract_capex_usd(dict(config))
        debt_total = float(debt_result.get("debt_total") or 0.0)
        d_to_v = debt_total / capex if capex > 0 else 0.0
        kd_pretax = float(debt_result.get("avg_debt_rate") or 0.0)
        wacc_dict = compute_build_up_wacc(
            dict(config),
            debt_to_value=d_to_v,
            cost_of_debt_pretax=kd_pretax,
            debt_fee_rate=_debt_fee_rate(config),
        )
    else:
        wacc_dict = compute_wacc_from_config(dict(config))

    declared_discount = resolve_project_discount_rate(config)
    project_discount = declared_discount
    equity_discount: float | None = None
    if wacc_dict and wacc_cfg.get("drives_discount_rate"):
        project_discount = float(wacc_dict.get("wacc_nominal") or declared_discount)
        ke = wacc_dict.get("cost_of_equity")
        equity_discount = float(ke) if ke else None
    elif wacc_dict and not wacc_cfg.get("drives_discount_rate"):
        # A1/#45: the scenario built a WACC / cost-of-equity block but did not opt it in
        # (drives_discount_rate falsy), so the published NPV is discounted at the declared
        # returns.project_discount_rate — the computed WACC is informational-only. Surface that
        # loudly rather than let the gap pass silently. Equity NPV uses the scenario's own
        # returns.equity_discount_rate (#2697).
        logger.warning(
            "wacc block present but drives_discount_rate is not set — project NPV is "
            "discounted at the declared returns.project_discount_rate %.4f, NOT the computed "
            "WACC (wacc_nominal=%s). Set wacc.drives_discount_rate to discount at the built "
            "WACC.",
            declared_discount,
            wacc_dict.get("wacc_nominal"),
        )
    return wacc_dict, project_discount, equity_discount


def _build_wacc_contract(wacc_dict: Mapping[str, Any] | None) -> WaccResult | None:
    """CCCDIR: Adapter from finance.wacc_v14 dict to contracts_v14 WaccResult."""
    if not wacc_dict:
        logger.debug("WACC dict is None/empty; returning None")
        return None

    try:
        base = ContractWaccComponents(
            mode=str(wacc_dict.get("mode", "capm")),
            wacc_nominal=float(wacc_dict.get("wacc_nominal", 0.0)),
            wacc_real=wacc_dict.get("wacc_real"),
            wacc_prudential=float(
                wacc_dict.get("wacc_prudential", wacc_dict.get("wacc_nominal", 0.0))
            ),
            risk_free_rate=float(wacc_dict.get("risk_free_rate", 0.0)),
            market_risk_premium=float(wacc_dict.get("market_risk_premium", 0.0)),
            asset_beta=float(wacc_dict.get("asset_beta", 0.0)),
            target_debt_to_equity=float(wacc_dict.get("target_debt_to_equity", 0.0)),
            target_debt_to_value=float(wacc_dict.get("target_debt_to_value", 0.0)),
            target_equity_to_value=(
                None
                if wacc_dict.get("target_equity_to_value") is None
                else float(wacc_dict["target_equity_to_value"])
            ),
            cost_of_debt_pretax=float(wacc_dict.get("cost_of_debt_pretax", 0.0)),
            cost_of_debt_aftertax=float(wacc_dict.get("cost_of_debt_aftertax", 0.0)),
            equity_beta_levered=float(wacc_dict.get("equity_beta_levered", 0.0)),
            cost_of_equity=float(wacc_dict.get("cost_of_equity", 0.0)),
            tax_rate=float(wacc_dict.get("tax_rate", 0.0)),
            inflation_rate=wacc_dict.get("inflation_rate"),
            prudential_spread_bps=int(wacc_dict.get("prudential_spread_bps", 0)),
        )
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("WACC dict validation failed: %s; skipping WaccResult", exc)
        return None

    return WaccResult(
        base=base,
        prudential_rate=base.wacc_prudential,
        prudential_npv=None,
        meta={"mode": base.mode},
    )


def _stated_target_dscr(config: dict[str, Any]) -> float | None:
    """The target DSCR that the debt engine sizes on, or None when none is usable.

    The block is found as the engine finds it (``finance.debt.terms``), so a project whose
    terms stand in the short ``financing`` or ``debt`` block is judged on its own target
    too. There is no assumed figure: a verdict against one would describe no project's
    covenant (#2697).
    """
    terms: Mapping[str, Any] = next(
        (
            section
            for name in ("Financing_Terms", "financing", "debt")
            if (section := _section_case_insensitive(config, name))
        ),
        config,
    )
    raw = terms.get("target_dscr")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        target = float(raw)
    except (TypeError, ValueError):
        return None
    return target if math.isfinite(target) and target > 0.0 else None


def _build_tranche_debt_profile(
    config: dict[str, Any],
    debt_result: dict[str, Any],
) -> TrancheDebtProfile:
    """CCCDIR: Build TrancheDebtProfile from v14 debt_result."""
    principal_by = debt_result.get("principal_by_tranche") or {}
    lkr = debt_result.get("lkr") or {}
    usd = debt_result.get("usd") or {}
    dfi = debt_result.get("dfi") or {}

    construction_years = int(debt_result.get("construction_years") or 0)
    tenor_years = int(debt_result.get("tenor_years") or 0)
    timeline_periods = int(debt_result.get("timeline_periods") or 0)

    total_debt = float(sum(principal_by.values()) or 0.0)
    total_idc = float(debt_result.get("total_idc") or 0.0)

    rates = get_nested(config, ["Financing_Terms", "rates"], {}) or {}
    lkr_rate = (
        rates.get("lkr_nominal")
        if rates.get("lkr_nominal") is not None
        else rates.get("lkr_min")
    )
    usd_rate = (
        rates.get("usd_nominal")
        if rates.get("usd_nominal") is not None
        else rates.get("usd_commercial_min")
    )
    dfi_rate = (
        rates.get("dfi_nominal")
        if rates.get("dfi_nominal") is not None
        else rates.get("dfi_min")
    )

    interest_only_years = int(
        get_nested(config, ["Financing_Terms", "interest_only_years"]) or 0
    )

    amortization_style = (
        get_nested(config, ["Financing_Terms", "amortization_style"]) or "sculpted"
    )
    amortization_style = str(amortization_style).lower()

    return TrancheDebtProfile(
        construction_years=construction_years,
        tenor_years=tenor_years,
        timeline_periods=timeline_periods,
        total_debt=total_debt,
        total_idc=total_idc,
        lkr_principal=float(lkr.get("principal") or 0.0),
        usd_principal=float(usd.get("principal") or 0.0),
        dfi_principal=float(dfi.get("principal") or 0.0),
        lkr_idc=float(lkr.get("idc") or 0.0),
        usd_idc=float(usd.get("idc") or 0.0),
        dfi_idc=float(dfi.get("idc") or 0.0),
        lkr_rate=lkr_rate,
        usd_rate=usd_rate,
        dfi_rate=dfi_rate,
        interest_only_years=interest_only_years,
        amortization_style=amortization_style,
        dscr_target=_stated_target_dscr(config),
    )


def _validated_covenant_periods(debt_result: dict[str, Any]) -> list[dict[str, Any]]:
    """Require complete covenant observations consistent with their published sources.

    The labelled list is a redundant view of the positional series, row map and
    annual fold. Validate that relationship before any compliance verdict. Explicit
    undefined sentinels remain valid; an omitted or conflicting value cannot erase
    a defined observation. Synthetic callers must supply the same source contract.
    """
    for key in (
        "dscr_periods",
        "dscr_series",
        "annual_row_debt_period_map",
        "dscr_by_year",
    ):
        if key not in debt_result:
            raise PipelineValidationError(
                f"debt_result is missing {key!r}; build the complete result with "
                "finance.debt_v14.plan_debt"
            )
    periods = debt_result["dscr_periods"]
    series = debt_result["dscr_series"]
    row_map = debt_result["annual_row_debt_period_map"]
    by_year = debt_result["dscr_by_year"]
    if not all(isinstance(value, list) for value in (periods, series, row_map)):
        raise PipelineValidationError("DSCR periods, series and row map must be lists")
    if not isinstance(by_year, dict):
        raise PipelineValidationError("dscr_by_year must be a year-keyed mapping")
    if len(periods) != len(series):
        raise PipelineValidationError("dscr_periods must label every debt period")
    if "timeline_periods" in debt_result and debt_result["timeline_periods"] != len(
        series
    ):
        raise PipelineValidationError("DSCR series does not span timeline_periods")
    for row_index, mapping in enumerate(row_map):
        if not isinstance(mapping, dict):
            raise PipelineValidationError("DSCR row map entries must be mappings")
        if (
            type(mapping.get("debt_period")) is not int
            or type(mapping.get("annual_row_index")) is not int
            or mapping["annual_row_index"] != row_index
        ):
            raise PipelineValidationError(
                "DSCR row map has invalid period or row indices"
            )
        try:
            has_fold = mapping["year"] in by_year
        except (KeyError, TypeError) as exc:
            raise PipelineValidationError(
                "DSCR row map is missing a valid year"
            ) from exc
        if not has_fold:
            raise PipelineValidationError("dscr_by_year is missing a mapped year")
    try:
        expected = _build_dscr_periods(series, row_map, by_year)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise PipelineValidationError(f"Invalid DSCR source mapping: {exc}") from exc
    for period, (entry, reference) in enumerate(zip(periods, expected, strict=True)):
        if not isinstance(entry, dict) or not reference.keys() <= entry.keys():
            raise PipelineValidationError(
                f"dscr_periods[{period}] is missing required observation fields"
            )
        for field_name in ("period", "annual_row_index", "operating_year"):
            value = entry[field_name]
            if (
                type(value) is not type(reference[field_name])
                or value != reference[field_name]
            ):
                raise PipelineValidationError(
                    f"dscr_periods[{period}].{field_name} conflicts with the row map "
                    "or positional series"
                )
        for field_name in ("dscr", "covenant_dscr"):
            if _finite_dscr(entry[field_name]) != reference[field_name]:
                raise PipelineValidationError(
                    f"dscr_periods[{period}].{field_name} conflicts with its "
                    "published DSCR source"
                )
    # Assess the normalized observations that were validated, not raw equivalent
    # sentinels: NaN/inf/text must activate the same period fallback as None.
    return expected


DSCR_COVENANT_EPSILON: float = 1e-6
"""Tolerance for DSCR covenant comparison to absorb floating-point rounding noise.

Operating years sculpted to hit target_dscr (e.g. 1.30) can evaluate to 1.2999999999999996
(one ULP under the threshold). An epsilon well below the gearing step (0.0025) and credit
spread prevents sub-ULP noise from triggering false breach counts across platforms (#1588).
Matches the fp_eps tolerance used in debt sizing solvers.
"""


def _build_debt_covenant_snapshot(
    config: dict[str, Any],
    debt_result: dict[str, Any],
) -> DebtCovenantSnapshot:
    """CASPER: Build DebtCovenantSnapshot for tail risk tracking.

    Breach YEARS are taken from ``dscr_periods[*].operating_year`` — the label the debt
    engine derives from its own row->period map — never from a list position (F-3). The
    published series is PERIOD-indexed and its leading construction periods and synthetic
    bridge period map to no operating row, so ``enumerate(series, start=1)`` labelled
    operating year N as N + (non-operating periods before it): a config-dependent
    off-by-one that no consumer could correct downstream.

    The coverage tested per year is ``covenant_dscr``, the engine's ``dscr_by_year``
    figure, which folds the orphaned bridge period's scheduled service into operating
    year 1. That fold is what drives ``min_dscr`` on the CEB BESS scenarios (~0.87-0.91
    against a 1.3000 period floor); reading the bare period DSCR instead would let this
    snapshot report "all covenant requirements met" while ``dscr_min`` sits below the
    threshold. Where the authoritative annual table explicitly carries no folded
    figure, the period DSCR is used. Missing or contradictory representations are
    rejected before assessment.
    """
    dscr_periods = _validated_covenant_periods(debt_result)
    dscr_min = float(debt_result.get("min_dscr") or 0.0)

    dscr_threshold = _stated_target_dscr(config)
    if dscr_threshold is None:
        raise PipelineValidationError(
            "the DSCR covenant check needs the scenario's own target_dscr, "
            "a positive number in Financing_Terms (or the financing or debt block)"
        )

    years_below = 0
    first_breach_year: Optional[int] = None
    last_breach_year: Optional[int] = None

    for entry in dscr_periods:
        operating_year = entry["operating_year"]
        if operating_year is None:
            # Construction, the synthetic bridge, or post-tenor padding: the period
            # maps to no operating row, so its coverage ratio is not a covenant
            # observation and may not create or date a breach.
            continue
        value = entry["covenant_dscr"]
        if value is None:
            value = entry["dscr"]
        if value is None:
            continue
        dscr_value = float(value)
        if dscr_value < (dscr_threshold - DSCR_COVENANT_EPSILON):
            year_label = int(operating_year)
            years_below += 1
            first_breach_year = (
                min(first_breach_year, year_label)
                if first_breach_year is not None
                else year_label
            )
            last_breach_year = (
                max(last_breach_year, year_label)
                if last_breach_year is not None
                else year_label
            )

    raw_balloon = debt_result.get("balloon_remaining")
    if raw_balloon is None:
        balloon_remaining = 0.0
    else:
        if isinstance(raw_balloon, bool) or type(raw_balloon).__name__ == "bool_":
            raise PipelineValidationError(
                f"debt_result.balloon_remaining must not be boolean: {raw_balloon!r}"
            )
        balloon_remaining = float(raw_balloon)
        if not math.isfinite(balloon_remaining):
            raise PipelineValidationError(
                f"debt_result.balloon_remaining must be finite, got {raw_balloon!r}"
            )
    balloon_flag = not (balloon_remaining <= 1000.0)

    if years_below == 0:
        audit_status = "PASS"
        notes = "All DSCR covenant requirements met"
    elif years_below <= 2:
        audit_status = "REVIEW"
        notes = f"Minor breach in {years_below} year(s)"
    else:
        audit_status = "FAIL"
        notes = f"Significant breach in {years_below} year(s)"

    if balloon_flag:
        balloon_pct = float(debt_result.get("balloon_pct") or 0.0)
        treatment = str(debt_result.get("balloon_treatment") or "")
        notes += f"; Balloon: ${balloon_remaining:,.0f} ({balloon_pct:.1%}"
        if treatment:
            notes += f", {treatment}"
        notes += ")"
        if bool(debt_result.get("balloon_covenant_breach")):
            # #1429 D09: the limit is the scenario's own; the engine publishes it with
            # every breach, so there is no 10% fallback to print.
            max_pct = float(debt_result["max_balloon_pct"])
            notes += f" — BREACHES max_balloon_pct {max_pct:.0%}"

    return DebtCovenantSnapshot(
        dscr_min=dscr_min,
        dscr_threshold=dscr_threshold,
        years_below_threshold=years_below,
        first_breach_year=first_breach_year,
        last_breach_year=last_breach_year,
        balloon_remaining=balloon_remaining,
        balloon_flag=balloon_flag,
        audit_status=audit_status,
        notes=notes,
    )


def _format_irr_for_log(value: float | None) -> str:
    """Format an IRR for a log line, naming an undefined one rather than crashing.

    Args:
        value: The IRR as a fraction, or ``None`` when no rate solves the cashflows.

    Returns:
        ``"12.34%"`` for a defined rate, ``"undefined"`` for ``None``.
    """
    return "undefined" if value is None else f"{value * 100:.2f}%"


def _update_kpis_with_equity_distribution(
    kpis: dict[str, Any], equity_distribution: Mapping[str, Any]
) -> EquityPerformance | None:
    """Merge computed equity distribution metrics into the KPI surface."""
    status = str(equity_distribution.get("status", "failed"))
    kpis["equity_distribution_status"] = status

    if status not in {"computed", "defaulted"}:
        return None

    summary_raw = equity_distribution.get("equity_summary")
    if not isinstance(summary_raw, Mapping):
        return None

    for source_key, target_key in (
        ("equity_irr", "equity_irr"),
        ("equity_npv", "equity_npv"),
        ("equity_multiple", "equity_multiple"),
        ("moic", "equity_moic"),
        ("payback_period_years", "equity_payback_period_years"),
        ("total_equity_distributed_usd", "total_equity_distributed_usd"),
        ("average_cash_on_cash", "average_equity_cash_on_cash"),
        ("covenant_locked_years", "equity_covenant_locked_years"),
        # P2-F3-01 (#1398): a DSCR<1 year's shortfall and the sponsor cure that funded it.
        ("debt_service_shortfall_years", "equity_debt_service_shortfall_years"),
        ("total_sponsor_cure_usd", "equity_sponsor_cure_usd"),
        # #1539: the deferred senior fee still unpaid after the waterfall settled what
        # its cash could. Overwrites the engine-level figure metrics.py published; since
        # #1736 the sweep reads the waterfall's cash, so on this path they are equal.
        ("senior_fee_unpaid_at_horizon_usd", "senior_fee_deferred_residual"),
    ):
        value = summary_raw.get(source_key)
        if value is not None:
            kpis[target_key] = value

    # #1436 / #2914: the waterfall ran, so a missing or non-finite equity IRR means no
    # rate solved the equity cashflows (IRR undefined), not "not computed". Keep
    # kpis["equity_irr"] as None and set kpi_statuses["equity_irr"] = KPI_UNDEFINED;
    # pop "equity_irr" (and drop kpi_statuses when empty so canonical runs keep their
    # exact 43-key KPI surface) ONLY when a finite real value is merged.
    equity_irr = _coerce_optional_finite_float(summary_raw.get("equity_irr"))
    raw_statuses = kpis.get("kpi_statuses")
    if equity_irr is None:
        kpis["equity_irr"] = None
        statuses = (
            raw_statuses
            if isinstance(raw_statuses, dict)
            else dict(raw_statuses) if isinstance(raw_statuses, Mapping) else {}
        )
        statuses["equity_irr"] = KPI_UNDEFINED
        kpis["kpi_statuses"] = statuses
    elif isinstance(raw_statuses, Mapping):
        statuses = (
            raw_statuses if isinstance(raw_statuses, dict) else dict(raw_statuses)
        )
        statuses.pop("equity_irr", None)
        if statuses:
            kpis["kpi_statuses"] = statuses
        else:
            kpis.pop("kpi_statuses", None)

    return EquityPerformance(
        equity_irr=equity_irr,
        equity_npv=summary_raw.get("equity_npv"),
        equity_multiple=summary_raw.get("equity_multiple"),
        metadata={
            "source": "equity_distribution_v14_hydra",
            "status": status,
            "equity_investment_source": summary_raw.get("equity_investment_source"),
            # #1688: the #1456 ranking flag rides here for surfaces that hold only the
            # ScenarioResult (the CASPER payload). Metadata only: it stays out of kpis.
            "equity_irr_ranks_reliably": summary_raw.get("equity_irr_ranks_reliably"),
            "equity_cashflow_sign_changes": summary_raw.get(
                "equity_cashflow_sign_changes"
            ),
        },
    )


def run_v14_pipeline_enhanced(
    config: str | Path | Mapping[str, Any],
    validation_mode: str = "strict",
    validation_modules: list[str] | None = None,
    enable_monitoring: bool = True,
    allow_fx_degradation: bool = False,
    *,
    ann_synthetic_request: (
        SyntheticAnnPipelineRequest | SyntheticAnnMultiRequest | None
    ) = None,
) -> dict[str, Any]:
    """GWTF Gateway: Enhanced v14 pipeline with comprehensive hardening.

    The success result carries a ``run_manifest`` key (analytics.run_manifest):
    a reproducibility stamp whose ``config_sha256`` hashes the RESOLVED config
    this run evaluated, plus engine version, commit SHA, and validation mode
    (#577). Additive metadata only — no KPI is touched.
    """
    del allow_fx_degradation
    start_time = time.time()
    metrics = PipelineMetrics(
        total_runtime_sec=0,
        config_load_time_sec=0,
        validation_time_sec=0,
        cashflow_time_sec=0,
        debt_time_sec=0,
        kpi_time_sec=0,
        wacc_time_sec=0,
        fx_integration_time_sec=0,
        annual_rows_count=0,
        kpis_count=0,
    )

    mode = validation_mode.lower()
    if mode not in {"strict", "off"}:
        raise ValueError(
            f"validation_mode must be 'strict' or 'off', got: {validation_mode!r}"
        )

    try:
        phase_start = time.time()

        cfg = _validate_config_type_and_structure(config)
        # #2698: a construction-only scenario has no operating cashflow. Say so, in either
        # validation mode, instead of listing the operating inputs it does not have.
        require_operating_scenario(cfg)
        ann_binding = None
        if "ann_c_synthetic_binding" in cfg:
            raise PipelineValidationError(
                "Pre-existing ANN synthetic binding is not an input"
            )
        if ann_synthetic_request is not None and (
            mode != "strict" or not isinstance(config, Mapping)
        ):
            raise PipelineValidationError(
                "ANN synthetic request requires strict inline fixture evaluation"
            )
        # #1895: an opt-in Financing_Terms.p90_cover_min_dscr also sizes the debt against
        # the recomputed P90 case. Absent on every committed scenario, so this branch is
        # not taken and the run below is unchanged. Resolve before prepare_synthetic_ann_config
        # so the recursive call receives ann_synthetic_request cleanly and binds its receipt
        # to the priced run without tripping the pre-existing-binding guard.
        from analytics.finance.p90_cover import resolve_p90_cover, solve_p90_cover

        p90_cover = resolve_p90_cover(cfg)
        if p90_cover is not None:
            solve_basis = cfg
            if ann_synthetic_request is not None:
                from analytics.contracts.ann_c_pipeline import (
                    prepare_synthetic_ann_config,
                )

                solve_basis, _ = prepare_synthetic_ann_config(
                    cfg, ann_synthetic_request
                )
            priced, cover_block = solve_p90_cover(solve_basis, p90_cover)
            if ann_synthetic_request is not None and isinstance(priced, dict):
                priced = dict(priced)
                priced.pop("ann_c_synthetic_binding", None)
            covered = run_v14_pipeline_enhanced(
                priced,
                validation_mode=validation_mode,
                validation_modules=validation_modules,
                enable_monitoring=enable_monitoring,
                ann_synthetic_request=ann_synthetic_request,
            )
            covered["debt_result"]["p90_cover"] = cover_block
            # The priced run took a mapping; the scenario as loaded is what was gated.
            # Preserve the inner run_manifest config_sha256 explicitly alongside the outer
            # yield reconciliation record so provenance to the priced config is never lost.
            outer_yr = build_yield_reconciliation_record(
                cfg, gate_applied=isinstance(config, (str, Path))
            )
            inner_manifest = covered.get("run_manifest")
            if (
                isinstance(inner_manifest, Mapping)
                and "config_sha256" in inner_manifest
            ):
                outer_yr["evaluated_config_sha256"] = inner_manifest["config_sha256"]
            covered["yield_reconciliation"] = outer_yr
            return covered
        if ann_synthetic_request is not None:
            from analytics.contracts.ann_c_pipeline import prepare_synthetic_ann_config

            cfg, ann_binding = prepare_synthetic_ann_config(cfg, ann_synthetic_request)
        # #1768: describe the AEP <-> capacity-factor reconciliation on the configuration
        # exactly as loaded. A scenario file was loaded through load_scenario_config, whose
        # fail-loud gate has just passed on it; an inline mapping (an API case, or a Monte
        # Carlo / sensitivity trial that perturbs the capacity factor on purpose) was not
        # gated here. Disclosure only: it never raises and changes no figure.
        yield_reconciliation = build_yield_reconciliation_record(
            cfg, gate_applied=isinstance(config, (str, Path))
        )
        from finance.native_cost_inputs import normalize_native_capex

        cfg = normalize_native_capex(cfg)
        # #1823: a scenario whose storage_options block names a held headline_option carries
        # that battery in its own figures (capex, O&M, debt sizing, KPIs), built exactly as
        # the wind battery options analysis builds it. Once per evaluation; a scenario
        # without the declaration is returned unchanged.
        from analytics.storage_headline import apply_headline_storage_option

        cfg = apply_headline_storage_option(cfg)
        # #3015: evaluate any declared hydro block through hydro_resource before schema
        # validation and run manifest hashing so overrides move AEP/CF dynamically.
        from analytics.hydro_wiring import apply_hydro_resource_with_assessment

        cfg, hydro_assessment = apply_hydro_resource_with_assessment(cfg)
        config_path_label = (
            str(config) if isinstance(config, (str, Path)) else "<inline>"
        )

        _inline_eval = not isinstance(config, (str, Path))
        _stage_log = logger.debug if _inline_eval else logger.info

        metrics.config_load_time_sec = time.time() - phase_start
        _stage_log(
            "Config loaded in %.3f sec from %s",
            metrics.config_load_time_sec,
            config_path_label,
        )

        phase_start = time.time()
        if mode == "strict":
            modules = validation_modules or ["cashflow", "debt"]
            validate_config_for_v14(
                raw_config=cfg,
                config_path=config_path_label,
                modules=modules,
            )
            _stage_log("Schema validation passed: %s", ", ".join(modules))
        else:
            _stage_log("Schema validation skipped (mode=off)")

        metrics.validation_time_sec = time.time() - phase_start

        # #1569: a declared capex price date escalates capex.usd_total to the
        # construction draws, once, on the configuration evaluated below. Without a
        # capex.price_basis block the config is unchanged. #1591 D-1/A-1: any other
        # capex amount the engine reads is escalated automatically, and disclosed in
        # the result's "capex_price_basis" block (present only then) and the log.
        from finance.capex_price_basis import (
            apply_capex_price_basis,
            automatic_escalation,
        )

        cfg = apply_capex_price_basis(cfg)
        capex_price_basis_auto = automatic_escalation(cfg)
        if capex_price_basis_auto is not None:
            metrics.validation_warnings.append(capex_price_basis_auto["warning"])

        # Reproducibility stamp (#577): built INSIDE the engine from the ALREADY-
        # RESOLVED ``cfg`` (no config re-load), immediately after resolution + schema
        # validation, so ``config_sha256`` binds to the exact post-override config the
        # engine evaluates. Every caller — CLI, web API, evaluation_v14 gateway,
        # MC/sensitivity per-trial entries, scripts — now receives the manifest;
        # outer stampers defer to it (stamp-if-absent). Additive metadata only.
        run_manifest = build_run_manifest(cfg, validation_mode=mode).as_dict()
        # Bind the record to this run's manifest without changing the manifest's own field
        # set (the web API's ManifestBlock and the manifest schema version stay as they are).
        yield_reconciliation["config_sha256"] = run_manifest["config_sha256"]

        phase_start = time.time()
        # Lazy import: breaks the cashflow_v14 <-> analytics cold-import cycle
        # (cashflow_v14 imports analytics.config_schema, which pulls in this module
        # via the analytics package init). debt_v14 has no such edge, so its
        # imports above stay eager.
        from finance.cashflow_v14 import build_annual_rows

        annual_rows = build_annual_rows(cfg)
        annual_rows = _validate_annual_rows_structure(annual_rows)
        metrics.annual_rows_count = len(annual_rows)
        metrics.cashflow_time_sec = time.time() - phase_start
        _stage_log(
            "Cashflow built in %.3f sec: %d rows",
            metrics.cashflow_time_sec,
            len(annual_rows),
        )

        phase_start = time.time()
        # #733b: translate a declared run mode (run.mode / run_mode) into the debt
        # engine's toy-fallback ceiling. A lender/IC policy (allow_toy_capex=False)
        # hard-forbids the toy CAPEX=100 and cost-free-debt fallbacks even where the
        # config opted in; screening/developer (allow_toy_capex=True) and an
        # undeclared mode leave the engine's opt-in semantics untouched — the ceiling
        # is never applied as a default-on, so those runs stay byte-identical.
        from analytics.run_modes import POLICIES, resolve_run_mode

        _mode = resolve_run_mode(cfg)
        _forbid_toy_fallback = _mode is not None and not POLICIES[_mode].allow_toy_capex
        # P2-F4-01 (#1397): debt is sized, and DSCR/LLCR/PLCR reported, on CFADS that
        # bears the tax the SPV ACTUALLY pays — levered tax, with its real debt interest
        # deducted. Every pass here used to run on unlevered tax (interest_expense=0),
        # which overstates the tax outflow and so understates the CFADS the sculpt sizes
        # against: USD 14.29M over the lender case's 20 operating rows, measured at
        # 4204d6cd (#1397, issuecomment-6432605039). A DSCR is a cash-coverage ratio with
        # no WACC in it, so there is nothing for the interest shield to double count
        # against. The double-count argument is sound for project NPV and project IRR
        # against an after-tax WACC, where the shield is already inside the cost of debt,
        # and that pass keeps its unlevered basis a few lines below — this separates the
        # two uses of the row set rather than flipping the basis wholesale.
        #
        # The senior-fee rebuild (#737) is untouched: the fee is still derived from the
        # sized facility and still goes only into the reporting rows below, never into
        # the sizing pass. See _size_debt_on_levered_cfads on why that boundary is left
        # where it is.
        (
            debt_result,
            sizing_rows,
            fixed_point_iterations,
        ) = _size_debt_on_levered_cfads(
            cfg,
            build_annual_rows=build_annual_rows,
            forbid_toy_fallback=_forbid_toy_fallback,
        )
        # #1736: a post-maturity cash sweep reads the cash the equity waterfall holds,
        # so the sweep and the fee deferral share one basis with the waterfall.
        (
            debt_result,
            sizing_rows,
            fixed_point_iterations,
            _sweep_cash_passes,
        ) = _settle_sweep_on_waterfall_cash(
            cfg,
            build_annual_rows=build_annual_rows,
            forbid_toy_fallback=_forbid_toy_fallback,
            debt_result=debt_result,
            sizing_rows=sizing_rows,
            fixed_point_iterations=fixed_point_iterations,
        )
        senior_fee_lkr_series = _senior_fee_lkr_series(debt_result, sizing_rows)

        # The project pass keeps UNLEVERED tax, for the reason above, and carries the
        # senior fee exactly as it did before this change. So the two passes differ in
        # the tax basis and in nothing else, and project NPV/IRR stay on the basis the
        # WACC comparison requires.
        annual_rows = _validate_annual_rows_structure(
            build_annual_rows(cfg, senior_fee_lkr_series=senior_fee_lkr_series)
        )
        annual_rows_enriched = _enrich_annual_rows_with_debt(
            annual_rows, debt_result, config=cfg
        )

        # Publish both bases on the row, so a reader can see which CFADS carries which
        # claim instead of inferring it. `cfads_usd` stays the project basis every
        # existing consumer reads; `cfads_coverage_usd` is the levered-tax figure the
        # facility was sized on and the DSCR series divides (reading from the debt
        # engine's row->period map when populated so month_adverse mixed-sign rows
        # match `dscr_by_year` exactly).
        coverage_by_row: dict[int, float] = {}
        for mapping in debt_result.get("annual_row_debt_period_map") or []:
            if not isinstance(mapping, Mapping):
                continue
            row_idx = mapping.get("annual_row_index")
            cfads_val = mapping.get("cfads_usd")
            if type(row_idx) is int and cfads_val is not None:
                coverage_by_row[row_idx] = float(cfads_val)
        for row_idx, (project_row, sizing_row) in enumerate(
            zip(annual_rows_enriched, sizing_rows, strict=True)
        ):
            project_row["cfads_coverage_usd"] = coverage_by_row.get(
                row_idx, float(sizing_row.get("cfads_usd") or 0.0)
            )
        _stage_log(
            "Debt sized on levered-tax CFADS in %d fixed-point iteration(s)",
            fixed_point_iterations,
        )
        metrics.debt_time_sec = time.time() - phase_start
        _stage_log("Debt structured in %.3f sec", metrics.debt_time_sec)

        # WACC + discount rates resolved BEFORE the NPV so a build_up WACC (derived
        # from the sized debt) can drive the project/equity discounting instead of a
        # hardcoded rate. Without the drives_discount_rate flag the scenario's declared
        # returns.project_discount_rate is used and the WACC stays informational (#1429).
        phase_start = time.time()
        wacc_dict, project_discount, equity_discount = _resolve_wacc_and_discounts(
            cfg, debt_result
        )
        wacc_contract = _build_wacc_contract(wacc_dict)
        # Single source of truth for the discount basis: `drives_discount_rate`
        # is what made `project_discount` the build-up WACC instead of the
        # declared returns.project_discount_rate. Both the KPI surface and the
        # ScenarioResult contract below report from these same values so they
        # cannot disagree.
        wacc_cfg = cfg.get("wacc", {}) or {}
        wacc_drives = bool(wacc_dict) and bool(wacc_cfg.get("drives_discount_rate"))
        wacc_label_val = (
            str(wacc_dict.get("mode")) if (wacc_drives and wacc_dict) else "base"
        )
        metrics.wacc_time_sec = time.time() - phase_start
        _stage_log(
            "WACC resolved in %.3f sec: project discount %.3f%%",
            metrics.wacc_time_sec,
            project_discount * 100.0,
        )

        phase_start = time.time()
        # Prudential (downside) NPV: discount the same CFADS at the haircut WACC
        # (wacc_dict['wacc_prudential']) so the lender surface carries a conservative
        # valuation alongside the base NPV. The metrics consumer + WaccResult.prudential_npv
        # were de-decorated by PR #369 but never fed here, so project_npv_prudential was never
        # computed live and the CASPER payload published a prudential RATE with a None NPV.
        prudential_rate = wacc_dict.get("wacc_prudential") if wacc_dict else None
        kpis = calculate_scenario_kpis(
            config=cfg,
            annual_rows=annual_rows_enriched,
            debt_result=debt_result,
            discount_rate=project_discount,
            wacc_is_real=wacc_drives,
            wacc_label=wacc_label_val,
            prudential_rate=prudential_rate,
            defer_equity_irr=True,
        )
        # Populate the (frozen) WaccResult contract's prudential_npv from the freshly
        # computed metric so the CASPER payload no longer advertises a rate beside a None NPV.
        if wacc_contract is not None and kpis.get("project_npv_prudential") is not None:
            wacc_contract = replace(
                wacc_contract,
                prudential_npv=float(kpis["project_npv_prudential"]),
            )
        metrics.kpis_count = len(kpis)
        metrics.kpi_time_sec = time.time() - phase_start
        _stage_log(
            "KPIs calculated in %.3f sec: %d metrics", metrics.kpi_time_sec, len(kpis)
        )

        phase_start = time.time()
        equity_cfg: Mapping[str, Any] = cfg
        if equity_discount is not None:
            # wacc.drives_discount_rate: the WACC cost of equity is the equity discount
            # rate, written into the equity section the waterfall actually reads
            # (#2309 F1). A non-empty equity_distribution block shadows `equity`, so
            # writing only `equity.discount_rate` silently dropped the WACC rate when
            # that block carried other terms. An explicit
            # equity_distribution.discount_rate still takes precedence, as before.
            from finance.equity_distribution_v14_hydra import _named_equity_section

            equity_cfg = dict(cfg)
            active_name, active_section = _named_equity_section(cfg)
            if active_name.lower() == "equity_distribution":
                if not any(str(k).lower() == "discount_rate" for k in active_section):
                    target_key = next(
                        k for k in equity_cfg if str(k).lower() == "equity_distribution"
                    )
                    equity_block = dict(equity_cfg[target_key])
                    equity_block["discount_rate"] = equity_discount
                    equity_cfg[target_key] = equity_block
            else:
                equity_block = dict(equity_cfg.get("equity", {}) or {})
                equity_block["discount_rate"] = equity_discount
                equity_cfg["equity"] = equity_block
        # Two-pass interest tax shield (round-5 #5). The first build_annual_rows pass
        # computed CFADS with UNLEVERED tax (interest_expense=0) — correct for the DSCR
        # sizing and the project-IRR-vs-after-tax-WACC path (there the shield is captured in
        # the after-tax cost of debt inside the WACC, so adding it to CFADS would double
        # count). But the levered EQUITY waterfall must bear LEVERED tax: the SPV legally
        # deducts its actual debt interest and that tax saving accrues to equity. The prior
        # single-pass charged equity unlevered tax, understating equity cash and equity IRR,
        # and left tax.interest_deductibility decorative (toggling it changed nothing).
        # Rebuild an EQUITY-FACING cashflow with the real per-operating-year interest (the
        # enriched rows already carry interest_usd with the bridge folded into year 1; the
        # tax engine deducts it in LKR). Unlevered annual_rows_enriched stays the basis for
        # the project KPIs/DSCR/LLCR/PLCR above — the shield is confined to the equity path.
        # Capitalized debt IDC in the depreciable tax base (#36/#75) is the second
        # equity-only adjustment: IDC is interest incurred during construction — a
        # debt-financing artifact — so the extra depreciation it generates is a levered
        # (equity) shield, applied here alongside the interest shield, never to the
        # unlevered project/DSCR pass. Default-off -> byte-identical. total_idc is the
        # USD IDC; build_annual_rows translates it at year-0 FX (same basis as USD capex).
        equity_rows = _equity_facing_rows(
            cfg,
            annual_rows_enriched,
            debt_result,
            senior_fee_lkr_series,
            build_annual_rows=build_annual_rows,
        )

        # Lazy import: breaks the analytics<->finance module-load cycle. This
        # module is pulled in by the analytics package init, and the hydra module
        # imports back into analytics, so a cold finance-side import would hit a
        # partially-initialized module (ImportError). Imported at its one call site.
        from finance.equity_distribution_v14_hydra import (
            calculate_equity_distribution_from_pipeline,
        )

        equity_distribution = calculate_equity_distribution_from_pipeline(
            config=equity_cfg,
            annual_rows=equity_rows,
            debt_result=debt_result,
            kpis=kpis,
        )
        equity_performance = _update_kpis_with_equity_distribution(
            kpis, equity_distribution
        )
        metrics.equity_distribution_time_sec = time.time() - phase_start
        metrics.kpis_count = len(kpis)
        _stage_log(
            "Equity distribution %s in %.3f sec",
            equity_distribution.get("status", "unknown"),
            metrics.equity_distribution_time_sec,
        )

        # #2914: an uncomputed/failed project NPV arrives as None (disclosed in
        # kpis["kpi_statuses"]) and stays None on the contract rather than crashing
        # float(None) or fabricating 0.0.
        raw_project_npv = kpis.get("project_npv")
        project_npv = None if raw_project_npv is None else float(raw_project_npv)
        # #1494: an undefined project IRR arrives as None (kpis["project_irr_status"]
        # says why) and stays None on the contract; float(None) would raise, and a 0.0
        # here would read as a genuine break-even.
        raw_project_irr = kpis.get("project_irr", 0.0)
        project_irr = None if raw_project_irr is None else float(raw_project_irr)
        # `ScenarioResult.dscr_series` is typed `list[float]` and the D3B/D3C accepted
        # -origin protocols reject any entry that is not an exact finite float. Since
        # F-2 the engine publishes ONE positional series carrying `None` for every
        # period with no defined DSCR, so the undefined sentinels are dropped here.
        # The resulting values are byte-identical to the compacted series this contract
        # carried before F-2 — the compaction moved, the contract did not.
        dscr_series = _clean_public_dscr_series(debt_result.get("dscr_series") or [])
        min_dscr = float(debt_result.get("min_dscr", 0.0))
        max_debt_usd = float(kpis.get("max_debt_usd", 0.0))

        scenario_name = str(cfg.get("scenario_name", Path(config_path_label).stem))

        debt_profile = _build_tranche_debt_profile(cfg, debt_result)
        debt_covenants = _build_debt_covenant_snapshot(cfg, debt_result)

        from finance.bess_project_economics import resolve_bess_spv_cfads_fold_series
        from finance.cashflow_v14_params import _extract_project_life_years

        bess_spv_fold_summary: Optional[dict[str, Any]] = None
        if isinstance(cfg.get("bess_economics"), Mapping):
            fold_series = resolve_bess_spv_cfads_fold_series(
                cfg,
                project_years=_extract_project_life_years(cfg, log=False),
            )
            if fold_series is not None:
                bess_spv_fold_summary = {
                    "folded": True,
                    "technology": fold_series.technology,
                    "incremental_landed_capex_usd": (
                        fold_series.incremental_landed_capex_usd
                    ),
                    "incremental_landed_capex_lkr": (
                        fold_series.incremental_landed_capex_lkr
                    ),
                    "total_charging_cost_lkr": float(
                        math.fsum(fold_series.charging_cost_lkr)
                    ),
                    "total_warranty_draws_lkr": float(
                        math.fsum(fold_series.warranty_draw_lkr)
                    ),
                    "include_landed_capex_in_spv_capex": (
                        fold_series.spec.include_landed_capex_in_spv_capex
                    ),
                    "include_charging_cost_in_spv_opex": (
                        fold_series.spec.include_charging_cost_in_spv_opex
                    ),
                    "include_warranty_draws_in_spv_opex": (
                        fold_series.spec.include_warranty_draws_in_spv_opex
                    ),
                    "double_counting_excluded": list(
                        fold_series.double_counting_excluded
                    ),
                    "hold_union": list(HOLD_UNION),
                    "bankable": False,
                }

        scenario_meta: dict[str, Any] = {
            "equity_distribution_status": equity_distribution.get("status")
        }
        if bess_spv_fold_summary is not None:
            scenario_meta["bess_spv_cfads_fold"] = bess_spv_fold_summary

        scenario_result = ScenarioResult(
            scenario_name=scenario_name,
            config_path=config_path_label,
            project_npv=project_npv,
            project_irr=project_irr,
            dscr_series=dscr_series,
            min_dscr=min_dscr,
            max_debt_usd=max_debt_usd,
            wacc=wacc_contract,
            discount_rate_used=project_discount,
            wacc_label=wacc_label_val,
            wacc_is_real=wacc_drives,
            validation_mode=mode,
            config=cfg,
            annual_rows=annual_rows_enriched,
            debt_result=debt_result,
            kpis=kpis,
            debt_profile=debt_profile,
            debt_covenants=debt_covenants,
            equity_performance=equity_performance,
            metadata=scenario_meta,
            hold_union=HOLD_UNION,
            report_go=False,
        )

        # Populate the FX structured block / curve / risk profile on the ScenarioResult. The
        # integrator was previously never called from the live pipeline, so fx_block /
        # fx_curve / fx_risk_profile stayed None in production despite the contract fields and
        # docstrings claiming otherwise. It is additive (reporting only — no effect on
        # IRR/NPV/DSCR) and non-fatal: a malformed fx config must not fail the financed run.
        _fx_t0 = time.perf_counter()
        # #736: on failure the FX block is a log-only warning today, so a stale/fallback FX
        # assumption is invisible to a report reader. Capture the failure into the result (below)
        # so the report/user layer can surface it explicitly, not just the logs.
        fx_integration_warning: Optional[str] = None
        # #785: SILENT fallbacks (integration succeeds on stale/default FX data) are
        # collected here by the fx builders — distinct from the exception path below.
        fx_degraded_reasons: list[str] = []
        try:
            from analytics.fx.fx_integration import integrate_fx_into_scenario_result

            scenario_result = integrate_fx_into_scenario_result(
                scenario_result=scenario_result,
                config=cfg,
                debt_result=debt_result,
                annual_rows=annual_rows_enriched,
                degraded_out=fx_degraded_reasons,
            )
            metrics.fx_integration_succeeded = True
        except Exception as exc:  # pragma: no cover - defensive (reporting-only slice)
            logger.warning("FX integration failed (non-fatal, reporting-only): %s", exc)
            metrics.fx_integration_succeeded = False
            fx_integration_warning = (
                "FX integration failed: the report's FX curve and risk profile are "
                "unavailable, so any FX-sensitive figures rely on the scenario's static FX "
                f"assumption rather than a calibrated path. Cause: {exc}"
            )
        metrics.fx_integration_attempted = True
        metrics.fx_integration_time_sec = time.perf_counter() - _fx_t0

        _stage_log(
            "ScenarioResult assembled: project_irr=%s, min_dscr=%.2f, project_npv=%s",
            _format_irr_for_log(project_irr),
            min_dscr,
            "undefined" if project_npv is None else f"{project_npv:.0f}",
        )

        metrics.total_runtime_sec = time.time() - start_time

        result: dict[str, Any] = {
            "status": "success",
            "config_path": config_path_label,
            "validation_mode": mode,
            "hold_union": HOLD_UNION,
            "report_go": False,
            "scenario_result": asdict(scenario_result),
            "kpis": kpis,
            "annual_rows": annual_rows_enriched,
            "debt_result": debt_result,
            "equity_distribution": equity_distribution,
            "metrics": asdict(metrics) if enable_monitoring else {},
            # #736: FX-integration status, surfaced unconditionally (not gated on monitoring) so
            # the report layer can render an explicit warning when it failed. ``warning`` is None
            # on success -> the report banner is omitted (render-when-present, byte-identical).
            # #785: ``degraded``/``degraded_reasons`` disclose SILENT fallbacks — the
            # integration SUCCEEDED but one or more FX surfaces were built from
            # stale/default substitutions (empty on a clean run; additive keys).
            "fx_integration": {
                "attempted": metrics.fx_integration_attempted,
                "succeeded": metrics.fx_integration_succeeded,
                "warning": fx_integration_warning,
                "degraded": bool(fx_degraded_reasons),
                "degraded_reasons": list(fx_degraded_reasons),
            },
            "run_manifest": run_manifest,
            # #1768: what the AEP <-> capacity-factor reconciliation compared and found.
            "yield_reconciliation": yield_reconciliation,
        }
        if ann_binding is not None:
            from analytics.contracts.ann_c_pipeline import bind_synthetic_ann_result

            result["ann_c_synthetic_receipt"] = bind_synthetic_ann_result(
                cfg, ann_binding, result
            )
        if capex_price_basis_auto is not None:
            # Render-when-present: a run with no automatic escalation keeps its keys.
            result["capex_price_basis"] = capex_price_basis_auto

        # #1774: the standalone battery-project economics, for any scenario that declares
        # bess_economics.enabled: true. A separate cashflow for the battery as its own
        # project, at the scenario's own discount rate and life; it moves no scenario KPI.
        # Render-when-present: a scenario without the opt-in keeps its keys. Strict
        # pre-flight refuses a bad block before this point; on a run with validation off,
        # a bad block is listed with its reason and the scenario's own figures still return
        # (owner ruling 2026-11-16: write the figures, list the failure).
        if bess_spv_fold_summary is not None:
            result["bess_spv_cfads_fold"] = bess_spv_fold_summary

        from finance.bess_project_economics import (
            bess_economics_failure,
            bess_economics_result,
        )

        if isinstance(cfg.get("bess_economics"), Mapping):
            try:
                bess_economics = bess_economics_result(
                    cfg,
                    discount_rate=float(project_discount),
                    project_years=_extract_project_life_years(cfg, log=False),
                )
            except ValueError as exc:
                logger.warning("Battery-project economics not run: %s", exc)
                bess_economics = bess_economics_failure(str(exc))
            if bess_economics is not None:
                result["bess_project_economics"] = bess_economics

        # #1780: the EPC construction margin, for any scenario that declares an epc block.
        # A one-off construction deal, reported beside the scenario's own figures; it moves
        # no scenario KPI. Render-when-present, and the same failure rule as above: strict
        # pre-flight refuses a bad block; with validation off it is listed with its reason.
        from finance.epc_margin import epc_margin_failure, epc_margin_result

        if "epc" in cfg:
            try:
                epc_margin = epc_margin_result(cfg)
            except ValueError as exc:
                logger.warning("EPC construction margin not run: %s", exc)
                epc_margin = epc_margin_failure(str(exc))
            if epc_margin is not None:
                result["epc_margin"] = epc_margin

        if hydro_assessment is not None:
            result["hydro_assessment"] = hydro_assessment

        _stage_log(
            "Pipeline complete in %.3f sec: project_irr=%s, min_dscr=%.2f",
            metrics.total_runtime_sec,
            _format_irr_for_log(project_irr),
            min_dscr,
        )
        return result

    except Exception as exc:
        metrics.total_runtime_sec = time.time() - start_time
        logger.error(
            "Pipeline failed in %.3f sec: %s (%s)",
            metrics.total_runtime_sec,
            type(exc).__name__,
            str(exc),
        )

        if isinstance(exc, (PipelineConfigError, PipelineValidationError)):
            raise

        raise PipelineValidationError(f"Pipeline execution failed: {exc}") from exc


run_v14_pipeline = run_v14_pipeline_enhanced

__all__ = [
    "run_v14_pipeline_enhanced",
    "run_v14_pipeline",
    "PipelineMetrics",
    "PipelineValidationError",
    "PipelineConfigError",
    "ScenarioKindError",
    "ScenarioNotApplicableError",
    "require_operating_scenario",
]
