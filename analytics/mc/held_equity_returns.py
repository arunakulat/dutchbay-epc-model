"""Opt-in model-basis held-financing sponsor cash flows and equity returns (#2141).

Normal Monte Carlo and override runs re-size debt on each trial's cash flows.
When a sponsor commits to the base financial-close debt schedule, trial equity
returns under operating or FX stress must be evaluated against the base
model-USD-equivalent debt obligations rather than a trial-resized loan.

Scope and limits:
- Holds base model-USD-equivalent scheduled debt service, scheduled interest,
  senior fees, IDC capitalization, initial DSRA, equity distribution rules, and
  deterministic balloon treatment (``amortize``, ``bullet``, or ``refinance``)
  across an ordered cohort of bound model evaluations.
- Rejects conditional ``cash_sweep`` balloon/deferral paths, unsupported
  calendars (quarterly sculpting, partial first-year grid availability,
  non-January COD alignment, subannual receivables lags, malformed row years,
  or base/trial calendar/bridge mismatches), financing cash mismatches,
  incomplete/unordered cohorts, and non-finite inputs.
- Strictly separates held-financing equity IRR/NPV from committed-financing
  DSCR (:func:`analytics.mc.fixed_debt_coverage.committed_interest_fixed_debt_min_dscr`)
  and from the pipeline's trial-resized equity IRR/NPV disclosures.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from analytics.evaluation_v14 import (
    evaluated_scenario_config,
    merge_evaluation_overrides,
    resolved_trial_config,
)
from analytics.mc.fixed_debt_coverage import (
    committed_base_dscr_tolerance,
    committed_interest_fixed_debt_min_dscr,
    fixed_debt_coverage_by_row,
    freeze_committed_model_schedule,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.run_manifest import config_sha256

_SUPPORTED_BRIDGE_TREATMENTS = (
    "historical_fold",
    "equity_cfads_match",
    "construction_capitalized",
)
_SUPPORTED_BALLOON_TREATMENTS = ("amortize", "bullet", "refinance", "cash_sweep")
_BALLOON_TOL_USD = 1e-6
_CASH_TOL_ABS_USD = 1e-4
_CASH_TOL_REL = 1e-9
_IRR_TOL = 1e-9
_DSCR_TOL_EXTRA = 1e-12


def _finite_number(value: Any, label: str) -> float:
    """Return ``value`` as a finite float or raise ValueError."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number, got {value!r}")
    try:
        numeric = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} overflows float representation: {value!r}") from exc
    if not math.isfinite(numeric):
        raise ValueError(f"{label} must be finite, got {value!r}")
    return numeric


def _nonneg_number(value: Any, label: str, *, allow_none: bool = False) -> float:
    """Return ``value`` as a non-negative finite float."""
    if value is None and allow_none:
        return 0.0
    numeric = _finite_number(value, label)
    if numeric < 0.0:
        raise ValueError(f"{label} must be non-negative, got {numeric!r}")
    return numeric


def _exact_int(
    value: Any,
    label: str,
    *,
    minimum: int = 0,
    allow_none: bool = False,
) -> int | None:
    """Return ``value`` as a whole integer without silent float truncation."""
    if value is None and allow_none:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{label} must be an integer, got boolean {value!r}")
    if isinstance(value, int):
        if value < minimum:
            raise ValueError(f"{label} must be >= {minimum}, got {value}")
        return value
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ValueError(f"{label} must be a whole integer, got {value!r}")
        parsed = int(value)
        if parsed < minimum:
            raise ValueError(f"{label} must be >= {minimum}, got {parsed}")
        return parsed
    raise ValueError(f"{label} must be an integer, got {value!r}")


def _finite_vector(
    raw: Any, label: str, *, expected_len: int | None = None
) -> tuple[float, ...]:
    """Validate a sequence of finite non-negative numbers."""
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise ValueError(f"{label} must be a sequence")
    if expected_len is not None and len(raw) != expected_len:
        raise ValueError(
            f"{label} length {len(raw)} does not match expected {expected_len}"
        )
    return tuple(
        _nonneg_number(item, f"{label}[{idx}]") for idx, item in enumerate(raw)
    )


def _section_ci(config: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    """Return a nested mapping section by case-insensitive key, or empty dict."""
    target = key.lower()
    for candidate_key, candidate_val in config.items():
        if str(candidate_key).lower() == target:
            if not isinstance(candidate_val, Mapping):
                raise ValueError(f"config section {candidate_key!r} must be a mapping")
            return candidate_val
    return {}


def _resolve_cod_year(config: Mapping[str, Any]) -> int | None:
    """Return declared integer ``project.cod_year`` if present, else None."""
    project = _section_ci(config, "project")
    raw = project.get("cod_year")
    if raw is None:
        return None
    return _exact_int(raw, "project.cod_year", minimum=1900)


def _resolve_construction_years(
    config: Mapping[str, Any], debt_result: Mapping[str, Any]
) -> int:
    """Resolve non-negative integer construction years and require agreement."""
    debt_raw = debt_result.get("construction_years")
    debt_constr = _exact_int(
        debt_raw, "debt_result.construction_years", minimum=0, allow_none=True
    )
    debt_periods = _exact_int(
        debt_result.get("construction_periods"),
        "debt_result.construction_periods",
        minimum=0,
        allow_none=True,
    )
    timeline = _section_ci(config, "timeline")
    cfg_raw = timeline.get("construction_years")
    if cfg_raw is None:
        cfg_raw = config.get("construction_years")
    cfg_constr = _exact_int(cfg_raw, "construction_years", minimum=0, allow_none=True)
    values = [v for v in (debt_constr, debt_periods, cfg_constr) if v is not None]
    if not values:
        return 0
    if len(set(values)) != 1:
        raise ValueError(
            "construction_years mismatch across config and debt_result: "
            f"debt={debt_constr}, periods={debt_periods}, config={cfg_constr}"
        )
    return values[0]


def _validate_calendar_and_bridge(
    *,
    evaluated_config: Mapping[str, Any],
    full_result: Mapping[str, Any],
    role: str,
) -> tuple[int, int, str, bool, int | None]:
    """Reject unsupported calendars and return (operating_years, construction_years, bridge_treatment, has_bridge, cod_year)."""
    from finance.monthly_cascade_v14 import resolve_monthly_spec
    from finance.quarterly_sculpting_v14 import is_quarterly_sculpting_enabled

    if is_quarterly_sculpting_enabled(evaluated_config):
        raise ValueError(
            f"{role}: unsupported calendar — quarterly sculpting is not supported for held-financing returns"
        )
    debt = full_result.get("debt_result")
    if not isinstance(debt, Mapping):
        raise ValueError(f"{role}: missing debt_result mapping")
    if debt.get("quarterly_sculpting") is not None:
        raise ValueError(
            f"{role}: unsupported calendar — quarterly_sculpting payload is present"
        )

    project = _section_ci(evaluated_config, "project")
    cod_year = _resolve_cod_year(evaluated_config)
    cod_month = project.get("cod_month", 1)  # arch01: only a 1 January start
    if (
        cod_month is not None
        and _exact_int(cod_month, f"{role}.project.cod_month", minimum=1) != 1
    ):
        raise ValueError(
            f"{role}: unsupported calendar — non-January project.cod_month={cod_month!r} is not supported"
        )
    cod_day = project.get("cod_day", 1)  # arch01: only a 1 January start
    if (
        cod_day is not None
        and _exact_int(cod_day, f"{role}.project.cod_day", minimum=1) != 1
    ):
        raise ValueError(
            f"{role}: unsupported calendar — non-first-of-month project.cod_day={cod_day!r} is not supported"
        )
    partial_months = _nonneg_number(
        project.get("first_year_grid_unavailable_months", 0.0),
        f"{role}.project.first_year_grid_unavailable_months",
        allow_none=True,
    )
    if partial_months != 0.0:
        raise ValueError(
            f"{role}: unsupported calendar — partial operating first year "
            f"(first_year_grid_unavailable_months={partial_months}) is not supported"
        )

    monthly_spec = resolve_monthly_spec(evaluated_config)
    if monthly_spec is not None:
        if monthly_spec.cod_month is not None and monthly_spec.cod_month != 1:
            raise ValueError(
                f"{role}: unsupported calendar — monthly cod_month={monthly_spec.cod_month} is not supported"
            )
        if monthly_spec.receivable_days != 0:
            raise ValueError(
                f"{role}: unsupported calendar — monthly receivable_days={monthly_spec.receivable_days} is not supported"
            )

    rows = full_result.get("annual_rows")
    if isinstance(rows, (str, bytes)) or not isinstance(rows, Sequence) or not rows:
        raise ValueError(f"{role}: missing non-empty annual_rows sequence")
    years: list[int] = []
    treatments: set[str] = set()
    for idx, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise ValueError(f"{role}: annual_rows[{idx}] must be a mapping")
        year = _exact_int(row.get("year"), f"{role}.annual_rows[{idx}].year", minimum=1)
        assert year is not None
        years.append(year)
        _finite_number(row.get("fx_rate"), f"{role}.annual_rows[{idx}].fx_rate")
        if float(row["fx_rate"]) <= 0.0:
            raise ValueError(f"{role}.annual_rows[{idx}].fx_rate must be positive")
        treatment = row.get("bridge_period_treatment")
        if (
            not isinstance(treatment, str)
            or treatment not in _SUPPORTED_BRIDGE_TREATMENTS
        ):
            raise ValueError(
                f"{role}: unsupported bridge_period_treatment {treatment!r} at annual_rows[{idx}]"
            )
        treatments.add(treatment)

    if years != list(range(1, len(rows) + 1)):
        raise ValueError(
            f"{role}: unsupported operating calendar — expected contiguous years 1..{len(rows)}, got {years}"
        )
    if len(treatments) != 1:
        raise ValueError(
            f"{role}: inconsistent bridge_period_treatment across annual_rows: {sorted(treatments)}"
        )
    bridge_treatment = next(iter(treatments))

    construction_years = _resolve_construction_years(evaluated_config, debt)
    bridge_period = _exact_int(
        debt.get("bridge_debt_period"),
        f"{role}.debt_result.bridge_debt_period",
        minimum=0,
        allow_none=True,
    )
    has_bridge = bridge_period is not None
    if has_bridge and bridge_period != construction_years:
        raise ValueError(
            f"{role}: bridge_debt_period={bridge_period} disagrees with construction_years={construction_years}"
        )

    timeline = _section_ci(evaluated_config, "timeline")
    if timeline.get("project_life_years") is not None:
        life_years = _exact_int(
            timeline.get("project_life_years"),
            f"{role}.timeline.project_life_years",
            minimum=1,
        )
        if life_years != len(rows):
            raise ValueError(
                f"{role}: unsupported calendar mismatch — timeline.project_life_years={life_years} "
                f"differs from annual_rows length {len(rows)}"
            )

    return len(rows), construction_years, bridge_treatment, has_bridge, cod_year


def _validate_equity_distribution_summary(
    ed: Any,
    *,
    role: str,
    expected_cashflow_len: int | None = None,
) -> tuple[
    Mapping[str, Any], Mapping[str, Any], Mapping[str, Any], float, float | None, float
]:
    """Validate a computed ``equity_distribution`` mapping strictly."""
    if not isinstance(ed, Mapping):
        raise ValueError(f"{role}: missing equity_distribution mapping")
    if ed.get("success") is not True or ed.get("status") != "computed":
        raise ValueError(
            f"{role}: equity_distribution must have success=True and status='computed', "
            f"got success={ed.get('success')!r}, status={ed.get('status')!r}"
        )
    summary = ed.get("equity_summary")
    metadata = ed.get("metadata")
    annual_dists = ed.get("annual_distributions")
    cashflows = ed.get("equity_cashflows_usd")
    if not isinstance(summary, Mapping) or not isinstance(metadata, Mapping):
        raise ValueError(
            f"{role}: equity_distribution missing equity_summary or metadata"
        )
    if (
        isinstance(annual_dists, (str, bytes))
        or not isinstance(annual_dists, Sequence)
        or not annual_dists
    ):
        raise ValueError(
            f"{role}: equity_distribution missing non-empty annual_distributions"
        )
    if isinstance(cashflows, (str, bytes)) or not isinstance(cashflows, Sequence):
        raise ValueError(f"{role}: equity_distribution missing equity_cashflows_usd")
    if expected_cashflow_len is not None and len(cashflows) != expected_cashflow_len:
        raise ValueError(
            f"{role}: equity_cashflows_usd length {len(cashflows)} disagrees with expected {expected_cashflow_len}"
        )
    for idx, cf in enumerate(cashflows):
        _finite_number(cf, f"{role}.equity_cashflows_usd[{idx}]")

    eq_inv = _finite_number(
        summary.get("equity_investment_usd"), f"{role}.equity_investment_usd"
    )
    if eq_inv <= 0.0:
        raise ValueError(
            f"{role}: equity_investment_usd must be positive, got {eq_inv!r}"
        )
    eq_irr_raw = summary.get("equity_irr")
    eq_irr = (
        None if eq_irr_raw is None else _finite_number(eq_irr_raw, f"{role}.equity_irr")
    )
    if metadata.get("discount_rate") is None:
        raise ValueError(
            f"{role}: the scenario states no equity rate, so there is no equity NPV to "
            "hold. State returns.equity_discount_rate (#2697)."
        )
    eq_npv = _finite_number(summary.get("equity_npv"), f"{role}.equity_npv")
    _finite_number(metadata.get("discount_rate"), f"{role}.metadata.discount_rate")
    return summary, metadata, ed, eq_inv, eq_irr, eq_npv


def _is_toy_fallback(payload: Mapping[str, Any]) -> bool:
    """Return True if an evaluation payload came from a toy fallback path."""
    if bool(payload.get("toy_fallback")) or bool(payload.get("_toy_fallback")):
        return True
    for subkey in ("kpis", "equity_distribution", "debt_result"):
        sub = payload.get(subkey)
        if isinstance(sub, Mapping) and (
            bool(sub.get("toy_fallback")) or bool(sub.get("_toy_fallback"))
        ):
            return True
    return False


def _inject_equity_discount_rate(
    config: Mapping[str, Any],
    discount_rate: float,
) -> dict[str, Any]:
    """Return a shallow-copied config dict forcing the held equity discount rate."""
    out = dict(config)
    for section_name in ("equity_distribution", "Equity_Distribution", "equity"):
        for existing_key, existing_val in list(out.items()):
            if (
                str(existing_key).lower() == section_name.lower()
                and isinstance(existing_val, Mapping)
                and existing_val
            ):
                updated = dict(existing_val)
                updated["discount_rate"] = float(discount_rate)
                out[existing_key] = updated
                return out
    out["equity"] = {"discount_rate": float(discount_rate)}
    return out


def _build_senior_fee_lkr_series(
    model_schedule: Any,
    annual_rows: Sequence[Mapping[str, Any]],
) -> list[float] | None:
    """Compute held base USD senior fees translated at each operating row's FX rate."""
    fees_usd = [float(op.fee_paid_usd) for op in model_schedule.operating_rows]
    if not any(fee > 0.0 for fee in fees_usd):
        return None
    return [
        float(op.fee_paid_usd) * float(row["fx_rate"])
        for op, row in zip(model_schedule.operating_rows, annual_rows, strict=True)
    ]


def _cash_tol(scale: float) -> float:
    """Numeric reconciliation tolerance anchored to USD scale."""
    return max(_CASH_TOL_ABS_USD, _CASH_TOL_REL * max(1.0, abs(scale)))


def _assert_cash_conservation(
    *,
    annual_distributions: Sequence[Mapping[str, Any]],
    cashflows: Sequence[float],
    equity_investment_usd: float,
    construction_years: int,
    initial_dsra_usd: float,
    terminal_value_usd: float,
    role: str,
) -> float:
    """Verify full-horizon signed sponsor cash conservation; return absolute gap USD."""
    sum_cf_pre_debt = sum(
        _finite_number(
            r.get("cf_pre_debt_usd"),
            f"{role}.annual_distributions[{idx}].cf_pre_debt_usd",
        )
        for idx, r in enumerate(annual_distributions)
    )
    sum_debt_svc = sum(
        _nonneg_number(
            r.get("debt_service_usd"),
            f"{role}.annual_distributions[{idx}].debt_service_usd",
        )
        for idx, r in enumerate(annual_distributions)
    )
    sum_wht_int = sum(
        _nonneg_number(
            r.get("wht_on_interest_usd"),
            f"{role}.annual_distributions[{idx}].wht_on_interest_usd",
        )
        for idx, r in enumerate(annual_distributions)
    )
    sum_balloon = sum(
        _nonneg_number(
            r.get("balloon_resolution_usd"),
            f"{role}.annual_distributions[{idx}].balloon_resolution_usd",
        )
        for idx, r in enumerate(annual_distributions)
    )
    sum_wht_div = sum(
        _nonneg_number(
            r.get("wht_on_dividends_usd"),
            f"{role}.annual_distributions[{idx}].wht_on_dividends_usd",
        )
        for idx, r in enumerate(annual_distributions)
    )
    sum_arrears = sum(
        _nonneg_number(
            r.get("senior_fee_arrears_settled_usd"),
            f"{role}.annual_distributions[{idx}].senior_fee_arrears_settled_usd",
        )
        for idx, r in enumerate(annual_distributions)
    )
    sum_dist = sum(
        _finite_number(
            r.get("equity_distribution_usd"),
            f"{role}.annual_distributions[{idx}].equity_distribution_usd",
        )
        for idx, r in enumerate(annual_distributions)
    )
    unpaid_arrears = _nonneg_number(
        annual_distributions[-1].get("senior_fee_arrears_usd", 0.0),
        f"{role}.final.senior_fee_arrears_usd",
    )
    if unpaid_arrears > _BALLOON_TOL_USD:
        raise ValueError(
            f"{role}: financing cash mismatch — unpaid senior fee arrears at horizon ({unpaid_arrears:.6f} USD)"
        )

    expected_dist_total = (
        sum_cf_pre_debt
        + initial_dsra_usd
        + terminal_value_usd
        - sum_debt_svc
        - sum_wht_int
        - sum_balloon
        - sum_wht_div
        - sum_arrears
    )
    waterfall_gap = abs(expected_dist_total - sum_dist)
    scale = (
        abs(sum_cf_pre_debt)
        + abs(sum_debt_svc)
        + abs(sum_balloon)
        + abs(sum_dist)
        + initial_dsra_usd
        + terminal_value_usd
        + equity_investment_usd
    )
    tol = _cash_tol(scale)
    if waterfall_gap > tol:
        raise ValueError(
            f"{role}: signed sponsor cash conservation mismatch in waterfall "
            f"(gap={waterfall_gap:.6f} USD > tol={tol:.6f} USD)"
        )

    expected_len = 1 + construction_years + len(annual_distributions)
    if len(cashflows) != expected_len:
        raise ValueError(
            f"{role}: sponsor cashflow vector length {len(cashflows)} != expected {expected_len}"
        )
    if abs(float(cashflows[0]) + equity_investment_usd) > tol:
        raise ValueError(
            f"{role}: t=0 sponsor cashflow {cashflows[0]} != -equity_investment_usd {-equity_investment_usd}"
        )
    if any(abs(float(cashflows[1 + idx])) > tol for idx in range(construction_years)):
        raise ValueError(f"{role}: construction-period sponsor cashflow must be zero")
    for idx, row in enumerate(annual_distributions):
        cf_val = float(cashflows[1 + construction_years + idx])
        row_dist = float(row["equity_distribution_usd"])
        if abs(cf_val - row_dist) > tol:
            raise ValueError(
                f"{role}: sponsor cashflow[{1 + construction_years + idx}] ({cf_val}) "
                f"differs from annual distribution ({row_dist})"
            )
    net_signed_gap = abs(
        sum(float(x) for x in cashflows) - (expected_dist_total - equity_investment_usd)
    )
    if net_signed_gap > tol:
        raise ValueError(
            f"{role}: total signed sponsor cash flow conservation mismatch "
            f"(gap={net_signed_gap:.6f} USD > tol={tol:.6f} USD)"
        )
    return max(waterfall_gap, net_signed_gap)


@dataclass(frozen=True)
class BoundModelEvaluation:
    """Single bound pipeline evaluation belonging to an ordered model cohort.

    Attributes:
        trial_identity: Unique non-empty identifier within the cohort.
        overrides: Exact overrides mapping supplied to
            :func:`analytics.evaluation_v14.evaluate_with_overrides`.
        full_result: Full evaluation dictionary bound to ``base_config`` and
            ``overrides`` via ``run_manifest.config_sha256``.
        index: Optional explicit 0-based position verified against cohort order.
    """

    trial_identity: str
    overrides: Mapping[str, Any] | None
    full_result: Mapping[str, Any]
    index: int | None = None

    def __post_init__(self) -> None:
        """Validate bound evaluation metadata on construction."""
        if (
            not isinstance(self.trial_identity, str)
            or not self.trial_identity
            or self.trial_identity != self.trial_identity.strip()
        ):
            raise ValueError(
                f"trial_identity must be a non-empty stripped string, got {self.trial_identity!r}"
            )
        if self.overrides is not None and not isinstance(self.overrides, Mapping):
            raise ValueError("overrides must be a mapping or None")
        if not isinstance(self.full_result, Mapping):
            raise ValueError("full_result must be a mapping")
        if self.index is not None:
            _exact_int(self.index, "BoundModelEvaluation.index", minimum=0)


@dataclass(frozen=True)
class HeldFinancingSchedule:
    """Frozen base model-USD-equivalent financing and equity terms for held-debt returns.

    Attributes:
        base_config_sha256: SHA-256 of the resolved base configuration.
        scenario_name: Scenario identifier resolved by the equity distribution config.
        operating_years: Number of contiguous operating years ``1..N``.
        construction_years: Number of construction periods prior to operating year 1.
        debt_periods: Length of period-indexed base debt vectors.
        bridge_period_treatment: Base bridge-period accounting treatment.
        has_bridge_period: Whether base debt includes a bridge period.
        cod_year: Optional calendar COD year declared in ``project.cod_year``.
        balloon_treatment: Deterministic base balloon treatment (``amortize``,
            ``bullet``, ``refinance``, or inactive ``cash_sweep`` with zero balloon).
        debt_total_usd: Total base senior principal at COD (before or per ``debt_total``).
        total_idc_usd: Base capitalized interest during construction (USD).
        interest_deductibility: Base ``tax.interest_deductibility`` switch.
        capitalize_idc_in_depreciable_base: Base ``tax.capitalize_idc_in_depreciable_base``.
        balloon_interest_tax_basis: Base ``tax.balloon_interest_tax_basis``.
        capex_usd: Base CAPEX used by the equity investment resolver (USD).
        equity_investment_usd: Base initial sponsor equity commitment (USD).
        equity_investment_source: Canonical source classification for equity investment.
        explicit_equity_investment_usd: Configured explicit equity investment if any.
        initial_dsra_usd: Initial DSRA funded at close (0.0 unless ``fund_at_close``).
        fund_at_close: Whether DSRA is funded at financial close.
        discount_rate: Held equity hurdle discount rate resolved from base config/WACC.
        min_dscr_threshold: Equity distribution lock-up DSCR threshold.
        min_reserve_months: Equity DSRA target months.
        distribution_sweep_pct: Percentage of available cash distributed when unlocked.
        holdback_pct: Additional percentage held back from swept distributions.
        wht_gross_up: Whether non-resident interest WHT gross-up applies.
        wht_on_interest_rate: Effective WHT rate applied to scheduled/balloon interest.
        wht_on_dividends_enabled: Whether dividend WHT applies to distributions.
        wht_on_dividends_rate: Dividend WHT rate when enabled.
        terminal_value_usd: Explicit terminal equity inflow at horizon end (USD).
        debt_service_total_usd: Period-indexed scheduled debt service vector (USD).
        interest_total_usd: Period-indexed scheduled interest vector (USD).
        senior_fee_usd: Period-indexed senior credit-support fee vector (USD).
        balloon_resolution_usd: Period-indexed deterministic balloon repayment vector (USD).
        balloon_interest_usd: Period-indexed accrued balloon interest vector (USD).
        balloon_interest_paid_usd: Period-indexed cash balloon interest vector (USD).
        base_committed_min_dscr: Base committed fixed-debt minimum DSCR.
        base_equity_cashflows_usd: Verified base signed sponsor cash flow vector (USD).
        base_equity_irr: Base canonical equity IRR (decimal) or None.
        base_equity_npv_usd: Base canonical equity NPV (USD).
        model_schedule: Frozen ``ModelFinancingSchedule`` from ``finance.debt_v14``.
    """

    base_config_sha256: str
    scenario_name: str
    operating_years: int
    construction_years: int
    debt_periods: int
    bridge_period_treatment: str
    has_bridge_period: bool
    cod_year: int | None
    balloon_treatment: str
    debt_total_usd: float
    total_idc_usd: float
    interest_deductibility: bool
    capitalize_idc_in_depreciable_base: bool
    balloon_interest_tax_basis: str
    capex_usd: float
    equity_investment_usd: float
    equity_investment_source: str
    explicit_equity_investment_usd: float | None
    initial_dsra_usd: float
    fund_at_close: bool
    discount_rate: float
    min_dscr_threshold: float
    min_reserve_months: float
    distribution_sweep_pct: float
    holdback_pct: float
    wht_gross_up: bool
    wht_on_interest_rate: float
    wht_on_dividends_enabled: bool
    wht_on_dividends_rate: float
    terminal_value_usd: float
    debt_service_total_usd: tuple[float, ...]
    interest_total_usd: tuple[float, ...]
    senior_fee_usd: tuple[float, ...]
    balloon_resolution_usd: tuple[float, ...]
    balloon_interest_usd: tuple[float, ...]
    balloon_interest_paid_usd: tuple[float, ...]
    base_committed_min_dscr: float
    base_equity_cashflows_usd: tuple[float, ...]
    base_equity_irr: float | None
    base_equity_npv_usd: float
    model_schedule: Any
    _held_debt_template: dict[str, Any]
    _base_evaluated_config: dict[str, Any]
    _base_overrides: dict[str, Any] | None = None

    def held_debt_dict(self) -> dict[str, Any]:
        """Return a fresh copy of the frozen held debt dictionary."""
        return copy.deepcopy(self._held_debt_template)


@dataclass(frozen=True)
class HeldEquityTrialResult:
    """Held-financing equity return result for a single bound model trial.

    Attributes:
        trial_identity: Bound trial identifier from the input cohort.
        index: Zero-based cohort index.
        config_sha256: SHA-256 of the trial's bound resolved configuration.
        committed_fixed_debt_min_dscr: Committed-interest fixed-debt minimum
            covenant DSCR (strictly separate from held equity IRR/NPV).
        held_equity_investment_usd: Sponsor initial equity commitment (USD).
        held_sponsor_cashflows_usd: Signed sponsor cash flows from financial close
            (``[-equity] + [0]*construction_years + distributions``).
        held_equity_irr: Canonical equity IRR on held financing from ``finance.irr``.
        held_equity_irr_pct: ``held_equity_irr * 100.0`` when defined, else None.
        held_equity_npv_usd: Canonical equity NPV on held financing from ``finance.irr``.
        held_discount_rate: Equity discount rate applied to held sponsor cash flows.
        held_total_distributed_usd: Sum of operating-period equity cash flows (USD).
        held_net_cash_flow_usd: Net lifetime signed sponsor cash flow (USD).
        held_cash_conservation_gap_usd: Absolute horizon cash conservation residual (USD).
        held_covenant_locked_years: Count of years locked under distribution covenant.
        held_shortfall_years: Count of years with debt-service/WHT shortfall.
        held_sponsor_cure_total_usd: Cumulative sponsor cash calls for shortfalls (USD).
        held_sign_changes: Number of sign changes in ``held_sponsor_cashflows_usd``.
        held_irr_ranks_reliably: Canonical reliability flag for IRR ranking.
        trial_resized_equity_irr: Trial pipeline's own re-sized equity IRR disclosure.
        trial_resized_equity_npv_usd: Trial pipeline's own re-sized equity NPV disclosure.
        trial_resized_debt_total_usd: Trial pipeline's own re-sized debt total (USD).
        annual_distributions: Per-year held-financing waterfall schedule rows.
        notice: Non-reliance disclosure inherited from :mod:`analytics.run_identity`.
    """

    trial_identity: str
    index: int
    config_sha256: str
    committed_fixed_debt_min_dscr: float
    held_equity_investment_usd: float
    held_sponsor_cashflows_usd: tuple[float, ...]
    held_equity_irr: float | None
    held_equity_irr_pct: float | None
    held_equity_npv_usd: float
    held_discount_rate: float
    held_total_distributed_usd: float
    held_net_cash_flow_usd: float
    held_cash_conservation_gap_usd: float
    held_covenant_locked_years: int
    held_shortfall_years: int
    held_sponsor_cure_total_usd: float
    held_sign_changes: int
    held_irr_ranks_reliably: bool
    trial_resized_equity_irr: float | None
    trial_resized_equity_npv_usd: float
    trial_resized_debt_total_usd: float
    annual_distributions: tuple[dict[str, Any], ...]
    notice: str = F5_NON_RELIANCE_NOTICE


@dataclass(frozen=True)
class HeldEquityCohortResult:
    """Aggregated held-financing equity return result for an ordered complete cohort.

    Attributes:
        base_financing: Frozen base financing schedule shared across all trials.
        trial_identities: Ordered tuple of cohort trial identities.
        trials: Ordered tuple of :class:`HeldEquityTrialResult`.
        min_committed_dscr: Minimum committed-financing DSCR across the cohort.
        min_held_equity_irr: Minimum defined held-financing equity IRR across trials, or None.
        max_held_equity_irr: Maximum defined held-financing equity IRR across trials, or None.
        min_held_equity_npv_usd: Minimum held-financing equity NPV across trials (USD).
        max_held_equity_npv_usd: Maximum held-financing equity NPV across trials (USD).
        undefined_irr_trial_identities: Ordered identities whose held IRR is undefined.
        notice: Non-reliance disclosure inherited from :mod:`analytics.run_identity`.
    """

    base_financing: HeldFinancingSchedule
    trial_identities: tuple[str, ...]
    trials: tuple[HeldEquityTrialResult, ...]
    min_committed_dscr: float
    min_held_equity_irr: float | None
    max_held_equity_irr: float | None
    min_held_equity_npv_usd: float
    max_held_equity_npv_usd: float
    undefined_irr_trial_identities: tuple[str, ...]
    notice: str = F5_NON_RELIANCE_NOTICE


def _validate_base_debt_consistency(
    *,
    base_debt: Mapping[str, Any],
    base_rows: Sequence[Mapping[str, Any]],
    model_schedule: Any,
    operating_years: int,
    debt_periods: int,
) -> tuple[float, float, float, bool, str]:
    """Validate finite, non-negative, internally reconciled base debt and funding cash."""
    debt_total = _finite_number(
        base_debt.get("debt_total"), "base.debt_result.debt_total"
    )
    if debt_total <= 0.0:
        raise ValueError(
            f"base.debt_result.debt_total must be positive for held-financing returns, got {debt_total!r}"
        )
    total_idc = _nonneg_number(
        base_debt.get("total_idc", 0.0), "base.debt_result.total_idc", allow_none=True
    )

    principals = base_debt.get("principal_by_tranche")
    if isinstance(principals, Mapping) and principals:
        tranche_sum = 0.0
        for key, raw_p in principals.items():
            tranche_sum += _nonneg_number(
                raw_p, f"base.debt_result.principal_by_tranche[{key!r}]"
            )
        if abs(tranche_sum - (debt_total + total_idc)) > _cash_tol(
            debt_total + total_idc
        ):
            raise ValueError(
                "base financing cash mismatch: sum(principal_by_tranche) "
                f"({tranche_sum:.4f}) differs from debt_total + total_idc ({debt_total + total_idc:.4f})"
            )

    balloon_treatment = base_debt.get("balloon_treatment")
    if (
        not isinstance(balloon_treatment, str)
        or balloon_treatment not in _SUPPORTED_BALLOON_TREATMENTS
    ):
        raise ValueError(f"unsupported base balloon_treatment: {balloon_treatment!r}")

    balloon_remaining = _nonneg_number(
        base_debt.get("balloon_remaining", 0.0),
        "base.debt_result.balloon_remaining",
        allow_none=True,
    )
    balloon_residual = _nonneg_number(
        base_debt.get("balloon_residual", 0.0),
        "base.debt_result.balloon_residual",
        allow_none=True,
    )
    deferred_residual = _nonneg_number(
        base_debt.get("senior_fee_deferred_residual", 0.0),
        "base.debt_result.senior_fee_deferred_residual",
        allow_none=True,
    )
    if balloon_residual > _BALLOON_TOL_USD:
        raise ValueError(
            f"unsupported conditional/unresolved balloon residual ({balloon_residual:.6f} USD)"
        )
    if deferred_residual > _BALLOON_TOL_USD:
        raise ValueError(
            f"unsupported deferred senior fee residual ({deferred_residual:.6f} USD)"
        )

    balloon_res_vec = _finite_vector(
        base_debt.get("balloon_resolution"),
        "base.debt_result.balloon_resolution",
        expected_len=debt_periods,
    )
    balloon_int_vec = _finite_vector(
        base_debt.get("balloon_interest"),
        "base.debt_result.balloon_interest",
        expected_len=debt_periods,
    )
    balloon_paid_vec = _finite_vector(
        base_debt.get("balloon_interest_paid"),
        "base.debt_result.balloon_interest_paid",
        expected_len=debt_periods,
    )
    raw_deferred = base_debt.get("senior_fee_deferred_usd")
    if (
        isinstance(raw_deferred, (str, bytes))
        or not isinstance(raw_deferred, Sequence)
        or len(raw_deferred) != debt_periods
    ):
        raise ValueError(
            "base.debt_result.senior_fee_deferred_usd missing or incomplete"
        )
    deferred_values: list[float | None] = [
        (
            None
            if item is None
            else _nonneg_number(item, f"base.senior_fee_deferred_usd[{idx}]")
        )
        for idx, item in enumerate(raw_deferred)
    ]
    if any(val is not None and val > _BALLOON_TOL_USD for val in deferred_values):
        raise ValueError(
            "unsupported conditional/deferred senior fee balance in base debt schedule"
        )

    has_active_balloon = (
        balloon_remaining > _BALLOON_TOL_USD
        or any(x > _BALLOON_TOL_USD for x in balloon_res_vec)
        or any(x > _BALLOON_TOL_USD for x in balloon_int_vec)
        or any(x > _BALLOON_TOL_USD for x in balloon_paid_vec)
        or any(
            op.balloon_payment_usd > _BALLOON_TOL_USD
            for op in model_schedule.operating_rows
        )
        or any(
            op.balloon_interest_accrued_usd > _BALLOON_TOL_USD
            for op in model_schedule.operating_rows
        )
    )
    if balloon_treatment == "cash_sweep" and (
        has_active_balloon or any(val is not None for val in deferred_values)
    ):
        raise ValueError(
            "conditional balloon cash (balloon_treatment='cash_sweep' with active balloon or sweep/deferral) "
            "cannot be held fixed across operating trials"
        )

    for idx, (accrued, paid) in enumerate(
        zip(balloon_int_vec, balloon_paid_vec, strict=True)
    ):
        if abs(accrued - paid) > _BALLOON_TOL_USD:
            raise ValueError(
                f"unsettled accrued balloon interest at period {idx}: accrued={accrued}, paid={paid}"
            )

    if len(model_schedule.operating_rows) != operating_years:
        raise ValueError(
            f"model schedule operating rows ({len(model_schedule.operating_rows)}) "
            f"differ from annual_rows ({operating_years})"
        )

    if balloon_treatment == "refinance" and has_active_balloon:
        refi = base_debt.get("refinance")
        if not isinstance(refi, Mapping):
            raise ValueError(
                "base refinance balloon missing refinance disclosure mapping"
            )
        cov_list = refi.get("coverage_by_period")
        if isinstance(cov_list, (str, bytes)) or not isinstance(cov_list, Sequence):
            raise ValueError("base refinance disclosure missing coverage_by_period")
        cov_by_period: dict[int, float] = {}
        for item in cov_list:
            if not isinstance(item, Mapping):
                raise ValueError("invalid refinance coverage_by_period entry")
            p = _exact_int(
                item.get("period"), "refinance.coverage_by_period.period", minimum=0
            )
            c = _finite_number(
                item.get("coverage"), "refinance.coverage_by_period.coverage"
            )
            assert p is not None
            if p in cov_by_period:
                raise ValueError(f"duplicate refinance coverage period {p}")
            cov_by_period[p] = c
        expected_refi_periods = {
            op.debt_period
            for op in model_schedule.operating_rows
            if op.balloon_payment_usd > _BALLOON_TOL_USD
        }
        if not expected_refi_periods.issubset(cov_by_period):
            raise ValueError(
                "base refinance coverage_by_period does not cover all refinanced balloon periods"
            )

    funding = base_debt.get("funding") or {}
    if not isinstance(funding, Mapping):
        raise ValueError("base.debt_result.funding must be a mapping when present")
    raw_fac = funding.get("fund_at_close", False)
    if type(raw_fac) is not bool:
        raise ValueError(
            f"base.debt_result.funding.fund_at_close must be bool, got {raw_fac!r}"
        )
    fund_at_close = raw_fac
    raw_dsra = _nonneg_number(
        funding.get("initial_dsra_usd", 0.0),
        "base.debt_result.funding.initial_dsra_usd",
        allow_none=True,
    )
    initial_dsra_usd = raw_dsra if fund_at_close else 0.0
    if not fund_at_close and raw_dsra > _BALLOON_TOL_USD:
        raise ValueError(
            f"base funding cash mismatch: fund_at_close is False but initial_dsra_usd={raw_dsra}"
        )

    sau = funding.get("sources_and_uses")
    if sau is not None:
        if not isinstance(sau, Mapping):
            raise ValueError(
                "base.debt_result.funding.sources_and_uses must be a mapping"
            )
        if sau.get("balanced") is False:
            raise ValueError(
                "base financing cash mismatch: funding.sources_and_uses is unbalanced"
            )
        uses_total = _finite_number(
            sau.get("uses_total_usd"), "funding.sources_and_uses.uses_total_usd"
        )
        sources_total = _finite_number(
            sau.get("sources_total_usd"), "funding.sources_and_uses.sources_total_usd"
        )
        if abs(uses_total - sources_total) > 0.05:
            raise ValueError(
                f"base financing cash mismatch: uses_total_usd ({uses_total}) != sources_total_usd ({sources_total})"
            )

    coverage_pairs = fixed_debt_coverage_by_row(base_debt, base_debt)
    if not coverage_pairs:
        raise ValueError(
            "base financing schedule has no valid positive covenant debt coverage"
        )

    return debt_total, total_idc, initial_dsra_usd, fund_at_close, balloon_treatment


def _recompute_equity_waterfall(
    *,
    evaluated_config: Mapping[str, Any],
    trial_annual_rows: Sequence[Mapping[str, Any]],
    trial_debt_result: Mapping[str, Any],
    held_debt_dict: Mapping[str, Any],
    model_schedule: Any,
    interest_deductibility: bool,
    capitalize_idc: bool,
    total_idc_usd: float,
    discount_rate: float,
    balloon_treatment: str,
    operating_adjustments: Sequence[Any],
    role: str,
) -> tuple[dict[str, Any], float, dict[str, Any]]:
    """Compute held-financing equity rows and canonical equity distribution."""
    from analytics.pipeline_v14_enhanced import _enrich_annual_rows_with_debt
    from finance.cashflow_v14 import (
        _resolve_balloon_tax_basis,
        _resolve_covenant_tax_section,
        build_annual_rows,
        covenant_interest_from_model_schedule,
        reconstruct_covenant_cfads,
    )
    from finance.equity_distribution_v14_hydra import (
        calculate_equity_distribution_from_pipeline,
    )
    from finance.irr import irr as canonical_irr
    from finance.irr import npv as canonical_npv

    covenant_inputs = covenant_interest_from_model_schedule(
        model_schedule,
        evaluated_config,
        trial_annual_rows,
        require_bridge_treatment=True,
    )
    rebuilt_covenant = reconstruct_covenant_cfads(
        dict(evaluated_config),
        trial_annual_rows,
        trial_debt_result,
        covenant_inputs,
        operating_adjustments=operating_adjustments,
    )

    fee_lkr_series = _build_senior_fee_lkr_series(model_schedule, trial_annual_rows)
    tax_sec = _resolve_covenant_tax_section(evaluated_config)
    balloon_basis = _resolve_balloon_tax_basis(tax_sec)

    if interest_deductibility or capitalize_idc:
        interest_expense = (
            [c.deductible_lkr for c in covenant_inputs]
            if interest_deductibility
            else None
        )
        interest_paid = (
            [c.paid_lkr for c in covenant_inputs]
            if (interest_deductibility and balloon_basis != "paid")
            else None
        )
        extra_dep_usd = total_idc_usd if capitalize_idc else None
        raw_equity_rows = build_annual_rows(
            dict(evaluated_config),
            interest_expense_series=interest_expense,
            extra_depreciable_usd=extra_dep_usd,
            senior_fee_lkr_series=fee_lkr_series,
            interest_paid_series=interest_paid,
            operating_adjustments=operating_adjustments,
        )
    else:
        raw_equity_rows = build_annual_rows(
            dict(evaluated_config),
            senior_fee_lkr_series=fee_lkr_series,
            operating_adjustments=operating_adjustments,
        )

    effective_debt = copy.deepcopy(dict(held_debt_dict))
    # Never copy trial_debt_result["cfads_bridge_usd"]: it uses the trial's
    # re-sized interest tax shield, omits operating_adjustments, and fails if
    # Year-1 CFADS is negative. Removing any carried value lets
    # _enrich_annual_rows_with_debt compute held-basis 0.5 * Year-1 CFADS only
    # when positive (> 0.0) without padding negative Year-1 cash flows.
    effective_debt.pop("cfads_bridge_usd", None)

    if balloon_treatment == "refinance" and isinstance(
        effective_debt.get("refinance"), Mapping
    ):
        refi_copy = dict(effective_debt["refinance"])
        cfads_by_year = {
            row.operating_year: float(row.covenant_cfads_usd)
            for row in rebuilt_covenant
        }
        coverage_by_period: list[dict[str, float | int]] = []
        for op in model_schedule.operating_rows:
            if op.balloon_payment_usd > _BALLOON_TOL_USD:
                cov = (
                    cfads_by_year[op.operating_year] - op.fee_paid_usd
                ) / op.balloon_payment_usd
                if not math.isfinite(cov):
                    raise ValueError(
                        f"{role}: non-finite refinance coverage at period {op.debt_period}"
                    )
                coverage_by_period.append({"period": op.debt_period, "coverage": cov})
        if coverage_by_period:
            refi_copy["coverage_by_period"] = coverage_by_period
            effective_debt["refinance"] = refi_copy

    raw_equity_rows_any: list[dict[str, Any]] = [dict(row) for row in raw_equity_rows]
    enriched_rows = _enrich_annual_rows_with_debt(
        raw_equity_rows_any,
        effective_debt,
        config=evaluated_config,
    )
    eq_cfg = _inject_equity_discount_rate(evaluated_config, discount_rate)
    ed_result = calculate_equity_distribution_from_pipeline(
        config=eq_cfg,
        annual_rows=enriched_rows,
        debt_result=effective_debt,
    )
    summary, metadata, _, eq_inv, eq_irr, eq_npv = (
        _validate_equity_distribution_summary(ed_result, role=role)
    )
    cashflows = [float(x) for x in ed_result["equity_cashflows_usd"]]

    direct_irr = canonical_irr(cashflows)
    direct_npv = float(canonical_npv(discount_rate, cashflows))
    if not math.isfinite(direct_npv):
        raise ValueError(f"{role}: non-finite NPV from finance.irr.npv")
    if (direct_irr is None) != (eq_irr is None) or (
        direct_irr is not None
        and eq_irr is not None
        and abs(direct_irr - eq_irr) > _IRR_TOL
    ):
        raise ValueError(
            f"{role}: equity IRR mismatch vs finance.irr.irr: waterfall={eq_irr}, direct={direct_irr}"
        )
    if abs(direct_npv - eq_npv) > _cash_tol(max(abs(direct_npv), eq_inv)):
        raise ValueError(
            f"{role}: equity NPV mismatch vs finance.irr.npv: waterfall={eq_npv}, direct={direct_npv}"
        )
    resolved_rate = _finite_number(
        metadata.get("discount_rate"), f"{role}.metadata.discount_rate"
    )
    if abs(resolved_rate - discount_rate) > _IRR_TOL:
        raise ValueError(
            f"{role}: discount rate mismatch ({resolved_rate} != {discount_rate})"
        )

    dscr_min = committed_interest_fixed_debt_min_dscr(
        model_schedule,
        effective_debt,
        {
            "annual_rows": list(trial_annual_rows),
            "debt_result": dict(trial_debt_result),
        },
        dict(evaluated_config),
        operating_adjustments=operating_adjustments,
    )
    if not math.isfinite(dscr_min):
        raise ValueError(f"{role}: non-finite committed fixed-debt min DSCR")

    return ed_result, float(dscr_min), {"cfads_rebuilt": rebuilt_covenant}


def freeze_held_model_financing(
    *,
    base_config: Mapping[str, Any],
    base_overrides: Mapping[str, Any] | None = None,
    base_evaluation: Mapping[str, Any],
) -> HeldFinancingSchedule:
    """Freeze and audit base model-USD-equivalent financing and equity terms.

    Validates strict binding against ``base_config`` + ``base_overrides``,
    rejects unsupported calendars, rejects conditional ``cash_sweep`` balloon
    cash, checks debt/funding/equity cash conservation, and verifies exact base
    equity waterfall parity before returning an immutable
    :class:`HeldFinancingSchedule`.

    Args:
        base_config: Unmutated base scenario configuration mapping.
        base_overrides: Overrides mapping used when evaluating ``base_evaluation``,
            or ``None``.
        base_evaluation: Full pipeline payload returned by
            :func:`analytics.evaluation_v14.evaluate_with_overrides`.

    Returns:
        Frozen :class:`HeldFinancingSchedule`.

    Raises:
        ValueError: If binding, calendar, balloon treatment, finiteness,
            funding balance, or base equity reconciliation fails.
    """
    from finance.cashflow_v14 import (
        _resolve_balloon_tax_basis,
        _resolve_covenant_tax_section,
    )
    from finance.equity_distribution_v14_hydra import (
        _build_distribution_config,
    )
    from finance.equity_distribution_v14_hydra import (
        _extract_capex_usd as extract_equity_capex_usd,
    )

    if not isinstance(base_config, Mapping):
        raise ValueError("base_config must be a mapping")
    if not isinstance(base_evaluation, Mapping):
        raise ValueError("base_evaluation must be a mapping")
    if _is_toy_fallback(base_evaluation):
        raise ValueError("toy fallback evaluations cannot supply held model financing")

    base_evaluated_cfg = resolved_trial_config(
        base_config, base_overrides, base_evaluation
    )
    base_sha = config_sha256(base_evaluated_cfg)

    operating_years, construction_years, bridge_treatment, has_bridge, cod_year = (
        _validate_calendar_and_bridge(
            evaluated_config=base_evaluated_cfg,
            full_result=base_evaluation,
            role="base",
        )
    )

    base_rows = base_evaluation["annual_rows"]
    base_debt = base_evaluation["debt_result"]
    model_schedule = freeze_committed_model_schedule(base_evaluation)

    debt_service_total = _finite_vector(
        base_debt.get("debt_service_total"), "base.debt_service_total"
    )
    debt_periods = len(debt_service_total)
    interest_total = _finite_vector(
        base_debt.get("interest_total"),
        "base.interest_total",
        expected_len=debt_periods,
    )
    senior_fee_usd = _finite_vector(
        base_debt.get("senior_fee_usd"),
        "base.senior_fee_usd",
        expected_len=debt_periods,
    )
    balloon_resolution = _finite_vector(
        base_debt.get("balloon_resolution"),
        "base.balloon_resolution",
        expected_len=debt_periods,
    )
    balloon_interest = _finite_vector(
        base_debt.get("balloon_interest"),
        "base.balloon_interest",
        expected_len=debt_periods,
    )
    balloon_interest_paid = _finite_vector(
        base_debt.get("balloon_interest_paid"),
        "base.balloon_interest_paid",
        expected_len=debt_periods,
    )

    debt_total, total_idc, initial_dsra, fund_at_close, balloon_treatment = (
        _validate_base_debt_consistency(
            base_debt=base_debt,
            base_rows=base_rows,
            model_schedule=model_schedule,
            operating_years=operating_years,
            debt_periods=debt_periods,
        )
    )

    expected_cf_len = 1 + construction_years + operating_years
    base_summary, base_meta, base_ed, base_eq_inv, base_irr, base_npv = (
        _validate_equity_distribution_summary(
            base_evaluation.get("equity_distribution"),
            role="base",
            expected_cashflow_len=expected_cf_len,
        )
    )
    base_discount_rate = _finite_number(
        base_meta.get("discount_rate"), "base.equity.discount_rate"
    )
    dist_cfg = _build_distribution_config(
        _inject_equity_discount_rate(base_evaluated_cfg, base_discount_rate)
    )
    if not dist_cfg.enabled:
        raise ValueError("base equity distribution config must be enabled")
    if dist_cfg.mmra_events:
        # #1400 slice 2b: the held schedule does not yet carry the major-maintenance
        # reserve's contributions and spend, so refuse rather than misstate them.
        raise ValueError(
            "held-financing equity returns do not support a major-maintenance reserve "
            "(reserves.mmra) yet (#1400)"
        )
    if dist_cfg.dsra_funding_form == "letter_of_credit":
        # #1399 slice 1b: the held-financing cash-conservation check does not yet carry
        # the LC's draws, reimbursements and fee, so refuse rather than misstate them.
        raise ValueError(
            "held-financing equity returns do not support a letter-of-credit DSRA yet "
            "(#1399 Part B); use 'build_from_cfads' or 'cash_at_close' for this run"
        )
    if dist_cfg.uses_dsra_reserve_terms:
        # #1399: the held schedule keeps only the reserve months, so refuse rather than
        # replay the waterfall without these terms.
        raise ValueError(
            "held-financing equity returns do not support dsra.top_up_years or "
            "dsra.release other than the defaults yet (#1399)"
        )
    if (
        tuple(dist_cfg.lockup_tests) != ("historical",)
        or int(dist_cfg.lockup_cure_periods) != 1
    ):
        # #1400 slice 2a: the held schedule does not yet carry the forward test or a
        # multi-year cure, so refuse rather than replay the waterfall without them.
        raise ValueError(
            "held-financing equity returns do not support lock-up terms other than the "
            "historical test with a one-year cure yet (#1400); got lockup_tests="
            f"{list(dist_cfg.lockup_tests)}, lockup_cure_periods="
            f"{dist_cfg.lockup_cure_periods}"
        )

    capex_raw = extract_equity_capex_usd(base_evaluated_cfg)
    if capex_raw is None:
        raise ValueError("base CAPEX could not be resolved for equity investment")
    capex_usd = _finite_number(capex_raw, "base.capex_usd")
    if capex_usd <= 0.0:
        raise ValueError(f"base CAPEX must be positive, got {capex_usd!r}")
    if dist_cfg.equity_investment_usd is None and capex_usd <= debt_total:
        raise ValueError(
            f"base financing cash mismatch: CAPEX ({capex_usd}) does not exceed debt_total ({debt_total})"
        )

    tax_sec = _resolve_covenant_tax_section(base_evaluated_cfg)
    raw_int_deduct = tax_sec.get("interest_deductibility", True)
    if type(raw_int_deduct) is not bool:
        raise ValueError(
            f"base tax.interest_deductibility must be bool, got {raw_int_deduct!r}"
        )
    interest_deduct = raw_int_deduct
    raw_cap_idc = tax_sec.get("capitalize_idc_in_depreciable_base", False)
    if type(raw_cap_idc) is not bool:
        raise ValueError(
            f"base tax.capitalize_idc_in_depreciable_base must be bool, got {raw_cap_idc!r}"
        )
    capitalize_idc = raw_cap_idc
    balloon_tax_basis = _resolve_balloon_tax_basis(tax_sec)

    held_debt_template = copy.deepcopy(dict(base_debt))
    recomputed_ed, base_dscr_min, _ = _recompute_equity_waterfall(
        evaluated_config=base_evaluated_cfg,
        trial_annual_rows=base_rows,
        trial_debt_result=base_debt,
        held_debt_dict=held_debt_template,
        model_schedule=model_schedule,
        interest_deductibility=interest_deduct,
        capitalize_idc=capitalize_idc,
        total_idc_usd=total_idc,
        discount_rate=base_discount_rate,
        balloon_treatment=balloon_treatment,
        operating_adjustments=(),
        role="base_reconcile",
    )

    recomputed_cashflows = tuple(
        float(x) for x in recomputed_ed["equity_cashflows_usd"]
    )
    base_cashflows = tuple(float(x) for x in base_ed["equity_cashflows_usd"])
    recomputed_inv = float(recomputed_ed["equity_summary"]["equity_investment_usd"])
    recomputed_irr = recomputed_ed["equity_summary"]["equity_irr"]
    recomputed_npv = float(recomputed_ed["equity_summary"]["equity_npv"])

    base_scale = max(base_eq_inv, debt_total, abs(base_npv))
    tol = _cash_tol(base_scale)
    if abs(recomputed_inv - base_eq_inv) > tol:
        raise ValueError(
            "base financing cash mismatch: base equity_investment_usd "
            f"({base_eq_inv:.4f}) disagrees with recomputed held schedule ({recomputed_inv:.4f})"
        )
    max_cf_diff = max(
        abs(a - b) for a, b in zip(recomputed_cashflows, base_cashflows, strict=True)
    )
    if max_cf_diff > tol:
        raise ValueError(
            "base financing cash mismatch: base equity_cashflows_usd disagrees with recomputed "
            f"held schedule (max diff={max_cf_diff:.6f} USD > tol={tol:.6f} USD)"
        )
    if (recomputed_irr is None) != (base_irr is None) or (
        recomputed_irr is not None
        and base_irr is not None
        and abs(recomputed_irr - base_irr) > _IRR_TOL
    ):
        raise ValueError(
            f"base financing cash mismatch: base equity_irr ({base_irr}) disagrees with recomputed ({recomputed_irr})"
        )
    if abs(recomputed_npv - base_npv) > tol:
        raise ValueError(
            f"base financing cash mismatch: base equity_npv ({base_npv}) disagrees with recomputed ({recomputed_npv})"
        )

    _assert_cash_conservation(
        annual_distributions=base_ed["annual_distributions"],
        cashflows=base_cashflows,
        equity_investment_usd=base_eq_inv,
        construction_years=construction_years,
        initial_dsra_usd=initial_dsra,
        terminal_value_usd=float(dist_cfg.terminal_value_usd),
        role="base",
    )

    published_min_dscr = base_debt.get("min_dscr")
    if published_min_dscr is not None:
        pub_dscr = _finite_number(published_min_dscr, "base.debt_result.min_dscr")
        dscr_tol = (
            committed_base_dscr_tolerance(base_debt, base_evaluated_cfg)
            + _DSCR_TOL_EXTRA
        )
        if abs(base_dscr_min - pub_dscr) > dscr_tol:
            raise ValueError(
                f"base financing mismatch: committed fixed-debt min DSCR ({base_dscr_min:.8f}) "
                f"differs from base debt_result.min_dscr ({pub_dscr:.8f}) beyond tolerance ({dscr_tol:.8f})"
            )

    return HeldFinancingSchedule(
        base_config_sha256=base_sha,
        scenario_name=dist_cfg.scenario_name,
        operating_years=operating_years,
        construction_years=construction_years,
        debt_periods=debt_periods,
        bridge_period_treatment=bridge_treatment,
        has_bridge_period=has_bridge,
        cod_year=cod_year,
        balloon_treatment=balloon_treatment,
        debt_total_usd=debt_total,
        total_idc_usd=total_idc,
        interest_deductibility=interest_deduct,
        capitalize_idc_in_depreciable_base=capitalize_idc,
        balloon_interest_tax_basis=balloon_tax_basis,
        capex_usd=capex_usd,
        equity_investment_usd=base_eq_inv,
        equity_investment_source=str(base_summary.get("equity_investment_source", "")),
        explicit_equity_investment_usd=dist_cfg.equity_investment_usd,
        initial_dsra_usd=initial_dsra,
        fund_at_close=fund_at_close,
        discount_rate=base_discount_rate,
        min_dscr_threshold=float(dist_cfg.min_dscr_threshold),
        min_reserve_months=float(dist_cfg.min_reserve_months),
        distribution_sweep_pct=float(dist_cfg.distribution_sweep_pct),
        holdback_pct=float(dist_cfg.holdback_pct),
        wht_gross_up=(
            dist_cfg.wht_gross_up
            if type(dist_cfg.wht_gross_up) is bool
            else (_ for _ in ()).throw(
                ValueError(
                    f"dist_cfg.wht_gross_up must be bool, got {dist_cfg.wht_gross_up!r}"
                )
            )
        ),
        wht_on_interest_rate=float(dist_cfg.wht_on_interest_rate),
        wht_on_dividends_enabled=(
            dist_cfg.wht_on_dividends_enabled
            if type(dist_cfg.wht_on_dividends_enabled) is bool
            else (_ for _ in ()).throw(
                ValueError(
                    f"dist_cfg.wht_on_dividends_enabled must be bool, got {dist_cfg.wht_on_dividends_enabled!r}"
                )
            )
        ),
        wht_on_dividends_rate=float(dist_cfg.wht_on_dividends_rate),
        terminal_value_usd=float(dist_cfg.terminal_value_usd),
        debt_service_total_usd=debt_service_total,
        interest_total_usd=interest_total,
        senior_fee_usd=senior_fee_usd,
        balloon_resolution_usd=balloon_resolution,
        balloon_interest_usd=balloon_interest,
        balloon_interest_paid_usd=balloon_interest_paid,
        base_committed_min_dscr=float(base_dscr_min),
        base_equity_cashflows_usd=base_cashflows,
        base_equity_irr=base_irr,
        base_equity_npv_usd=base_npv,
        model_schedule=model_schedule,
        _held_debt_template=held_debt_template,
        _base_evaluated_config=copy.deepcopy(base_evaluated_cfg),
        _base_overrides=(
            copy.deepcopy(dict(base_overrides)) if base_overrides is not None else None
        ),
    )


def _assert_trial_matches_held_terms(
    *,
    held: HeldFinancingSchedule,
    trial_evaluated_cfg: Mapping[str, Any],
    trial_full: Mapping[str, Any],
    role: str,
) -> float:
    """Validate trial calendar, bridge, tax debt-shield, equity terms, and return trial CAPEX."""
    from analytics.pipeline_v14_enhanced import _resolve_wacc_and_discounts
    from finance.cashflow_v14 import (
        _resolve_balloon_tax_basis,
        _resolve_covenant_tax_section,
    )
    from finance.equity_distribution_v14_hydra import (
        _build_distribution_config,
    )
    from finance.equity_distribution_v14_hydra import (
        _extract_capex_usd as extract_equity_capex_usd,
    )
    from finance.equity_distribution_v14_hydra import (
        _named_equity_section,
    )

    op_years, constr_years, bridge_treatment, has_bridge, cod_year = (
        _validate_calendar_and_bridge(
            evaluated_config=trial_evaluated_cfg,
            full_result=trial_full,
            role=role,
        )
    )
    if op_years != held.operating_years:
        raise ValueError(
            f"{role}: unsupported calendar mismatch — operating_years={op_years} != held {held.operating_years}"
        )
    if constr_years != held.construction_years:
        raise ValueError(
            f"{role}: unsupported calendar mismatch — construction_years={constr_years} != held {held.construction_years}"
        )
    if bridge_treatment != held.bridge_period_treatment:
        raise ValueError(
            f"{role}: bridge_period_treatment={bridge_treatment!r} differs from held {held.bridge_period_treatment!r}"
        )
    if has_bridge != held.has_bridge_period:
        raise ValueError(
            f"{role}: bridge period presence ({has_bridge}) differs from held ({held.has_bridge_period})"
        )
    if cod_year != held.cod_year:
        raise ValueError(
            f"{role}: unsupported calendar mismatch — project.cod_year={cod_year!r} differs from held {held.cod_year!r}"
        )

    tax_sec = _resolve_covenant_tax_section(trial_evaluated_cfg)
    trial_int_deduct = tax_sec.get("interest_deductibility", True)
    if type(trial_int_deduct) is not bool:
        raise ValueError(
            f"{role}: trial tax.interest_deductibility must be bool, got {trial_int_deduct!r}"
        )
    if trial_int_deduct != held.interest_deductibility:
        raise ValueError(
            f"{role}: trial tax.interest_deductibility differs from held base financing"
        )
    trial_cap_idc = tax_sec.get("capitalize_idc_in_depreciable_base", False)
    if type(trial_cap_idc) is not bool:
        raise ValueError(
            f"{role}: trial tax.capitalize_idc_in_depreciable_base must be bool, got {trial_cap_idc!r}"
        )
    if trial_cap_idc != held.capitalize_idc_in_depreciable_base:
        raise ValueError(
            f"{role}: trial tax.capitalize_idc_in_depreciable_base differs from held base financing"
        )
    if _resolve_balloon_tax_basis(tax_sec) != held.balloon_interest_tax_basis:
        raise ValueError(
            f"{role}: trial tax.balloon_interest_tax_basis differs from held base financing"
        )

    eq_sec_name, eq_sec = _named_equity_section(trial_evaluated_cfg)
    # wacc.drives_discount_rate sets the equity discount whichever equity section the
    # waterfall reads (#2309 F1), unless equity_distribution declares its own
    # discount_rate, which takes precedence (mirrors analytics/pipeline_v14_enhanced.py).
    explicit_ed_discount = (
        bool(eq_sec_name)
        and eq_sec_name.lower() == "equity_distribution"
        and any(str(k).lower() == "discount_rate" for k in eq_sec)
    )
    wacc_sec = _section_ci(trial_evaluated_cfg, "wacc")
    wacc_equity_discount: float | None = None
    from finance.wacc_v14 import wacc_drives_discount_rate

    if not explicit_ed_discount and wacc_drives_discount_rate(wacc_sec):
        for wacc_num_key in (
            "cost_of_equity",
            "target_equity_return",
            "discount_rate",
            "risk_free_rate",
            "risk_free",
            "market_risk_premium",
            "market_premium",
            "asset_beta",
            "beta",
        ):
            if wacc_sec.get(wacc_num_key) is not None:
                _finite_number(wacc_sec[wacc_num_key], f"{role}.wacc.{wacc_num_key}")
        trial_debt_mapping = trial_full.get("debt_result")
        _, _, wacc_equity_discount = _resolve_wacc_and_discounts(
            trial_evaluated_cfg,
            trial_debt_mapping if isinstance(trial_debt_mapping, Mapping) else {},
        )

    if wacc_equity_discount is not None:
        if abs(float(wacc_equity_discount) - held.discount_rate) > _IRR_TOL:
            raise ValueError(
                f"{role}: trial active WACC cost of equity ({wacc_equity_discount}) "
                f"differs from held ({held.discount_rate})"
            )
    else:
        if (
            eq_sec_name
            and "discount_rate" in eq_sec
            and eq_sec["discount_rate"] is not None
        ):
            explicit_disc = _finite_number(
                eq_sec["discount_rate"], f"{role}.{eq_sec_name}.discount_rate"
            )
            if abs(explicit_disc - held.discount_rate) > _IRR_TOL:
                raise ValueError(
                    f"{role}: trial {eq_sec_name}.discount_rate ({explicit_disc}) "
                    f"differs from held ({held.discount_rate})"
                )
        raw_dist_cfg = _build_distribution_config(trial_evaluated_cfg)
        if (
            raw_dist_cfg.discount_rate is None
            or abs(raw_dist_cfg.discount_rate - held.discount_rate) > _IRR_TOL
        ):
            raise ValueError(
                f"{role}: trial equity discount_rate ({raw_dist_cfg.discount_rate}) "
                f"differs from held ({held.discount_rate})"
            )

    trial_dist_cfg = _build_distribution_config(
        _inject_equity_discount_rate(trial_evaluated_cfg, held.discount_rate)
    )
    if not trial_dist_cfg.enabled:
        raise ValueError(f"{role}: trial equity distribution config is disabled")
    if trial_dist_cfg.mmra_events:
        # #1400 slice 2b: the held base refuses a major-maintenance reserve, so a trial
        # that adds one would change the cash basis the held financing was frozen on.
        raise ValueError(
            f"{role}: held-financing equity returns do not support a major-maintenance "
            "reserve (reserves.mmra) yet (#1400)"
        )
    if trial_dist_cfg.dsra_funding_form == "letter_of_credit":
        # #1399 slice 1b: the held base refuses a letter-of-credit DSRA, so a trial that
        # switches to one (at any fee, 0% included) would replace the cash reserve the
        # held financing was frozen on with LC draws and fees the held replay omits.
        raise ValueError(
            f"{role}: held-financing equity returns do not support a letter-of-credit "
            "DSRA yet (#1399 Part B); the trial declares dsra.funding_form "
            f"letter_of_credit (lc_fee_pct {trial_dist_cfg.dsra_lc_fee_rate})"
        )
    if trial_dist_cfg.uses_dsra_reserve_terms:
        raise ValueError(
            f"{role}: held-financing equity returns do not support dsra.top_up_years or "
            "dsra.release other than the defaults yet (#1399)"
        )
    if (
        tuple(trial_dist_cfg.lockup_tests) != ("historical",)
        or int(trial_dist_cfg.lockup_cure_periods) != 1
    ):
        # #1400 slice 2a: the held base refuses non-default lock-up terms, so a trial
        # that sets them would be evaluated on terms the held schedule does not model.
        raise ValueError(
            f"{role}: held-financing equity returns support only the default "
            "historical lock-up test with a one-year cure yet (#1400); got lockup_tests="
            f"{list(trial_dist_cfg.lockup_tests)}, lockup_cure_periods="
            f"{trial_dist_cfg.lockup_cure_periods}"
        )
    checks = (
        (
            "min_dscr_threshold",
            trial_dist_cfg.min_dscr_threshold,
            held.min_dscr_threshold,
        ),
        (
            "min_reserve_months",
            trial_dist_cfg.min_reserve_months,
            held.min_reserve_months,
        ),
        (
            "distribution_sweep_pct",
            trial_dist_cfg.distribution_sweep_pct,
            held.distribution_sweep_pct,
        ),
        ("holdback_pct", trial_dist_cfg.holdback_pct, held.holdback_pct),
        (
            "wht_on_interest_rate",
            trial_dist_cfg.wht_on_interest_rate,
            held.wht_on_interest_rate,
        ),
        (
            "wht_on_dividends_rate",
            trial_dist_cfg.wht_on_dividends_rate,
            held.wht_on_dividends_rate,
        ),
        (
            "terminal_value_usd",
            trial_dist_cfg.terminal_value_usd,
            held.terminal_value_usd,
        ),
    )
    for field_name, trial_val, held_val in checks:
        if abs(float(trial_val) - float(held_val)) > _IRR_TOL:
            raise ValueError(
                f"{role}: trial equity term {field_name}={trial_val} differs from held {held_val}"
            )
    if bool(trial_dist_cfg.wht_gross_up) != held.wht_gross_up:
        raise ValueError(f"{role}: trial wht_gross_up differs from held base financing")
    if bool(trial_dist_cfg.wht_on_dividends_enabled) != held.wht_on_dividends_enabled:
        raise ValueError(
            f"{role}: trial wht_on_dividends_enabled differs from held base financing"
        )
    if (trial_dist_cfg.equity_investment_usd is None) != (
        held.explicit_equity_investment_usd is None
    ):
        raise ValueError(
            f"{role}: trial equity investment mode differs from held base financing"
        )
    if (
        trial_dist_cfg.equity_investment_usd is not None
        and held.explicit_equity_investment_usd is not None
        and abs(
            trial_dist_cfg.equity_investment_usd - held.explicit_equity_investment_usd
        )
        > _CASH_TOL_ABS_USD
    ):
        raise ValueError(
            f"{role}: trial explicit equity_investment_usd ({trial_dist_cfg.equity_investment_usd}) "
            f"differs from held ({held.explicit_equity_investment_usd})"
        )

    trial_capex_raw = extract_equity_capex_usd(trial_evaluated_cfg)
    if trial_capex_raw is None:
        raise ValueError(f"{role}: trial CAPEX could not be resolved")
    trial_capex = _finite_number(trial_capex_raw, f"{role}.capex_usd")
    if held.explicit_equity_investment_usd is not None:
        if abs(trial_capex - held.capex_usd) > _cash_tol(held.capex_usd):
            raise ValueError(
                f"{role}: financing cash mismatch — trial CAPEX ({trial_capex}) changed while explicit equity is held"
            )
    elif trial_capex <= held.debt_total_usd:
        raise ValueError(
            f"{role}: financing cash mismatch — trial CAPEX ({trial_capex}) does not exceed held model debt ({held.debt_total_usd})"
        )
    return trial_capex


def evaluate_held_equity_trial(
    *,
    base_config: Mapping[str, Any],
    held_financing: HeldFinancingSchedule,
    trial: BoundModelEvaluation,
    index: int = 0,
    operating_adjustments: Sequence[Any] = (),
    base_overrides: Mapping[str, Any] | None = None,
) -> HeldEquityTrialResult:
    """Evaluate one bound trial on held base model financing.

    Args:
        base_config: Base scenario configuration passed when the cohort was built.
        held_financing: Frozen base financing returned by
            :func:`freeze_held_model_financing`.
        trial: Single :class:`BoundModelEvaluation` whose ``full_result`` binds
            to ``base_config`` + ``trial.overrides``.
        index: Zero-based trial position inside the cohort.
        operating_adjustments: Optional operating cash adjustments forwarded to
            cashflow reconstruction and committed fixed-debt coverage.
        base_overrides: Optional overrides used when ``held_financing`` was frozen;
            defaults to the overrides recorded on ``held_financing``.

    Returns:
        :class:`HeldEquityTrialResult` with held equity IRR/NPV strictly separate
        from committed-financing DSCR and trial-resized equity returns.

    Raises:
        ValueError: If binding, index alignment, calendar, financing cash
            consistency, or numeric finiteness fails.
    """
    if not isinstance(base_config, Mapping):
        raise ValueError("base_config must be a mapping")
    if not isinstance(held_financing, HeldFinancingSchedule):
        raise ValueError("held_financing must be a HeldFinancingSchedule")
    if not isinstance(trial, BoundModelEvaluation):
        raise ValueError("trial must be a BoundModelEvaluation")
    _exact_int(index, "index", minimum=0)
    if trial.index is not None and trial.index != index:
        raise ValueError(
            f"trial {trial.trial_identity!r} declares index={trial.index} at cohort position {index}"
        )
    if _is_toy_fallback(trial.full_result):
        raise ValueError(
            f"trial {trial.trial_identity!r}: toy fallback evaluations are not allowed"
        )

    effective_base_overrides = (
        held_financing._base_overrides if base_overrides is None else base_overrides
    )
    resolved_base_cfg = evaluated_scenario_config(
        merge_evaluation_overrides(base_config, effective_base_overrides)
    )
    if config_sha256(resolved_base_cfg) != held_financing.base_config_sha256:
        raise ValueError("base_config does not match held_financing.base_config_sha256")

    role = f"trial[{trial.trial_identity}]"
    trial_evaluated_cfg = resolved_trial_config(
        base_config, trial.overrides, trial.full_result
    )
    trial_sha = config_sha256(trial_evaluated_cfg)

    _assert_trial_matches_held_terms(
        held=held_financing,
        trial_evaluated_cfg=trial_evaluated_cfg,
        trial_full=trial.full_result,
        role=role,
    )

    trial_debt = trial.full_result["debt_result"]
    trial_rows = trial.full_result["annual_rows"]
    trial_resized_debt_total = _nonneg_number(
        trial_debt.get("debt_total", 0.0),
        f"{role}.trial_resized.debt_total",
    )

    expected_cf_len = (
        1 + held_financing.construction_years + held_financing.operating_years
    )
    _, trial_meta, _, _, trial_resized_irr, trial_resized_npv = (
        _validate_equity_distribution_summary(
            trial.full_result.get("equity_distribution"),
            role=f"{role}.trial_resized",
            expected_cashflow_len=expected_cf_len,
        )
    )
    trial_meta_discount = float(trial_meta["discount_rate"])
    if abs(trial_meta_discount - held_financing.discount_rate) > _IRR_TOL:
        raise ValueError(
            f"{role}: trial equity_distribution.metadata.discount_rate ({trial_meta_discount}) "
            f"differs from held ({held_financing.discount_rate})"
        )

    held_ed, committed_min_dscr, _ = _recompute_equity_waterfall(
        evaluated_config=trial_evaluated_cfg,
        trial_annual_rows=trial_rows,
        trial_debt_result=trial_debt,
        held_debt_dict=held_financing.held_debt_dict(),
        model_schedule=held_financing.model_schedule,
        interest_deductibility=held_financing.interest_deductibility,
        capitalize_idc=held_financing.capitalize_idc_in_depreciable_base,
        total_idc_usd=held_financing.total_idc_usd,
        discount_rate=held_financing.discount_rate,
        balloon_treatment=held_financing.balloon_treatment,
        operating_adjustments=operating_adjustments,
        role=role,
    )

    summary = held_ed["equity_summary"]
    annual_distributions = tuple(
        copy.deepcopy(dict(row)) for row in held_ed["annual_distributions"]
    )
    cashflows = tuple(float(x) for x in held_ed["equity_cashflows_usd"])
    eq_inv = float(summary["equity_investment_usd"])

    conservation_gap = _assert_cash_conservation(
        annual_distributions=annual_distributions,
        cashflows=cashflows,
        equity_investment_usd=eq_inv,
        construction_years=held_financing.construction_years,
        initial_dsra_usd=held_financing.initial_dsra_usd,
        terminal_value_usd=held_financing.terminal_value_usd,
        role=role,
    )

    irr_val = summary["equity_irr"]
    npv_val = float(summary["equity_npv"])
    total_distributed = float(summary["total_equity_distributed_usd"])

    return HeldEquityTrialResult(
        trial_identity=trial.trial_identity,
        index=index,
        config_sha256=trial_sha,
        committed_fixed_debt_min_dscr=committed_min_dscr,
        held_equity_investment_usd=eq_inv,
        held_sponsor_cashflows_usd=cashflows,
        held_equity_irr=None if irr_val is None else float(irr_val),
        held_equity_irr_pct=None if irr_val is None else float(irr_val) * 100.0,
        held_equity_npv_usd=npv_val,
        held_discount_rate=held_financing.discount_rate,
        held_total_distributed_usd=total_distributed,
        held_net_cash_flow_usd=float(sum(cashflows)),
        held_cash_conservation_gap_usd=conservation_gap,
        held_covenant_locked_years=int(summary["covenant_locked_years"]),
        held_shortfall_years=int(summary["debt_service_shortfall_years"]),
        held_sponsor_cure_total_usd=float(summary["total_sponsor_cure_usd"]),
        held_sign_changes=int(summary["equity_cashflow_sign_changes"]),
        held_irr_ranks_reliably=bool(summary["equity_irr_ranks_reliably"]),
        trial_resized_equity_irr=trial_resized_irr,
        trial_resized_equity_npv_usd=trial_resized_npv,
        trial_resized_debt_total_usd=trial_resized_debt_total,
        annual_distributions=annual_distributions,
    )


def evaluate_held_equity_cohort(
    *,
    base_config: Mapping[str, Any],
    base_overrides: Mapping[str, Any] | None = None,
    base_evaluation: Mapping[str, Any],
    evaluations: Sequence[BoundModelEvaluation],
    expected_trial_identities: Sequence[str] | None = None,
    operating_adjustments: Sequence[Any] = (),
) -> HeldEquityCohortResult:
    """Evaluate one complete ordered cohort of bound trials on held base model financing.

    Args:
        base_config: Unmutated base scenario configuration mapping.
        base_overrides: Base evaluation overrides mapping, or ``None``.
        base_evaluation: Full pipeline payload for the base scenario.
        evaluations: Non-empty ordered sequence of :class:`BoundModelEvaluation`.
        expected_trial_identities: Optional authoritative ordered sequence of
            cohort trial identities; when provided, exact membership and ordering
            are enforced.
        operating_adjustments: Optional operating cash adjustments forwarded to
            each trial evaluation.

    Returns:
        :class:`HeldEquityCohortResult`.

    Raises:
        ValueError: If the cohort is empty, incomplete, duplicated, unordered,
            unbound, or violates financing/calendar/finiteness invariants.
    """
    if (
        isinstance(evaluations, (str, bytes))
        or not isinstance(evaluations, Sequence)
        or not evaluations
    ):
        raise ValueError(
            "evaluations must be a non-empty ordered sequence of BoundModelEvaluation"
        )

    seen_ids: set[str] = set()
    observed_ids: list[str] = []
    for pos, entry in enumerate(evaluations):
        if not isinstance(entry, BoundModelEvaluation):
            raise ValueError(f"evaluations[{pos}] must be a BoundModelEvaluation")
        if entry.trial_identity in seen_ids:
            raise ValueError(
                f"duplicate cohort trial_identity: {entry.trial_identity!r}"
            )
        if entry.index is not None and entry.index != pos:
            raise ValueError(
                f"unordered cohort entry {entry.trial_identity!r}: index={entry.index} at position {pos}"
            )
        seen_ids.add(entry.trial_identity)
        observed_ids.append(entry.trial_identity)

    if expected_trial_identities is not None:
        if (
            isinstance(expected_trial_identities, (str, bytes))
            or not isinstance(expected_trial_identities, Sequence)
            or not expected_trial_identities
        ):
            raise ValueError(
                "expected_trial_identities must be a non-empty sequence of identifiers"
            )
        expected_list = list(expected_trial_identities)
        if any(
            not isinstance(x, str) or not x or x != x.strip() for x in expected_list
        ):
            raise ValueError(
                "expected_trial_identities must contain non-empty stripped strings"
            )
        if len(set(expected_list)) != len(expected_list):
            raise ValueError("expected_trial_identities contains duplicate entries")
        missing = [x for x in expected_list if x not in seen_ids]
        extra = [x for x in observed_ids if x not in set(expected_list)]
        if missing or extra:
            raise ValueError(
                f"incomplete or mismatched cohort coverage: missing={missing}, unexpected={extra}"
            )
        if observed_ids != expected_list:
            raise ValueError(
                "cohort order mismatch: evaluations order differs from expected_trial_identities"
            )

    held = freeze_held_model_financing(
        base_config=base_config,
        base_overrides=base_overrides,
        base_evaluation=base_evaluation,
    )

    trial_results = tuple(
        evaluate_held_equity_trial(
            base_config=base_config,
            held_financing=held,
            trial=entry,
            index=pos,
            operating_adjustments=operating_adjustments,
            base_overrides=base_overrides,
        )
        for pos, entry in enumerate(evaluations)
    )

    defined_irrs = [
        t.held_equity_irr for t in trial_results if t.held_equity_irr is not None
    ]
    undefined_ids = tuple(
        t.trial_identity for t in trial_results if t.held_equity_irr is None
    )

    return HeldEquityCohortResult(
        base_financing=held,
        trial_identities=tuple(observed_ids),
        trials=trial_results,
        min_committed_dscr=min(t.committed_fixed_debt_min_dscr for t in trial_results),
        min_held_equity_irr=min(defined_irrs) if defined_irrs else None,
        max_held_equity_irr=max(defined_irrs) if defined_irrs else None,
        min_held_equity_npv_usd=min(t.held_equity_npv_usd for t in trial_results),
        max_held_equity_npv_usd=max(t.held_equity_npv_usd for t in trial_results),
        undefined_irr_trial_identities=undefined_ids,
    )


__all__ = [
    "BoundModelEvaluation",
    "HeldEquityCohortResult",
    "HeldEquityTrialResult",
    "HeldFinancingSchedule",
    "evaluate_held_equity_cohort",
    "evaluate_held_equity_trial",
    "freeze_held_model_financing",
]
