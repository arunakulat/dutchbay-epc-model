#!/usr/bin/env python
"""Equity Distribution Module - v14 production integration.

This module turns canonical v14 pipeline output into an equity distribution
waterfall. It is deliberately downstream of the v14 finance gateway:

    load_scenario_config -> validate_config_for_v14 -> run_v14_pipeline

The production path consumes the canonical payload shape:

    {config, annual_rows, debt_result, kpis}

and returns a JSON-safe equity distribution result. It does not run cashflow or
debt internals directly. IRR/NPV calculations are delegated through
finance.equity_v14, which in turn uses finance.irr as the singleton IRR/NPV
implementation.

GWTF Compliance:
    - Config-first thresholds and sweep rules.
    - Pydantic v2 validation via ConfigDict and field_validator.
    - Hydra CLI compatibility without argparse or Typer.
    - JSON-safe output and no print calls in library code.
    - No direct analytics-layer dependency on finance internals except through
      the main v14 pipeline integration point.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from analytics.loader.unique_keys import lookup_case_insensitive
from finance.cashflow_v14_tax import (
    declared_project_jurisdiction,
    resolve_direct_tax_from_pack,
)
from finance.cashflow_v14_utils import as_float as _strict_float
from finance.debt_v14 import (
    DEFAULT_TOP_UP_YEARS,
    DSRA_TARGET_BASIS,
    RELEASE_AFTER_FINAL_SERVICE,
    RELEASE_AS_REQUIREMENT_FALLS,
    RELEASE_RULES,
    equity_paid_upfront_fee_usd,
    resolve_dsra_funding_form,
    resolve_dsra_lc_fee_rate,
    resolve_dsra_reserve_terms,
    resolve_dsra_target_months,
    resolve_dsra_terms_basis,
)
from finance.equity_v14 import (
    calculate_cash_on_cash,
    calculate_equity_irr,
    calculate_equity_npv,
    calculate_moic,
    calculate_payback_period,
    count_cashflow_sign_changes,
    equity_irr_ranks_reliably,
)

logger = logging.getLogger(__name__)

# Floating-point tolerance for the distribution-lockup DSCR comparison. The debt sizer
# sculpts the floor year to the covenant target but lands it at ~target − 2e-16; a DSCR
# within this band of the covenant is treated as MEETING it (not a breach), so the lockup
# never fires on sub-ULP rounding at the sculpt floor. Far below any covenant margin that
# matters, so genuine sub-covenant years still lock.
_DSCR_LOCKUP_EPS = 1e-9

# #1736: the pipeline iterates the cash sweep and this waterfall's cash to within this
# many USD per period (``analytics.pipeline_v14_enhanced._CFADS_FIXED_POINT_TOL_USD``).
_SWEEP_CASH_TOL_USD = 0.01
# #1399: a reserve this close to its requirement counts as full. An even top-up over several
# years can leave a rounding remainder of about 1e-9 USD.
_RESERVE_FULL_TOL_USD = 0.01  # arch01: one cent, a rounding tolerance

# #1400 slice 2b: the longest build-up a major-maintenance reserve may declare.
MAX_MMRA_FUNDING_YEARS = 30
_MMRA_KEYS = frozenset({"events", "funding_years"})
_MMRA_EVENT_KEYS = frozenset({"operating_year", "amount_usd"})
# #1400 slice 2a: the distribution lock-up tests a lender term sheet can name. ``historical``
# is the year's own DSCR (the only test before #1400); ``forward`` is the coverage
# projected for the next twelve months, which on annual rows is the next row's DSCR.
LOCKUP_TESTS = ("historical", "forward")
DEFAULT_LOCKUP_TESTS: tuple[str, ...] = ("historical",)
DEFAULT_LOCKUP_CURE_PERIODS = 1
MAX_LOCKUP_CURE_PERIODS = 10


class EquityDistributionConfig(BaseModel):
    """Configuration for equity distribution calculations.

    The legacy fields remain available for older tests and standalone scenarios.
    Production pipeline integration uses the fields under
    ``equity_distribution`` or ``equity`` when present, otherwise it derives
    investment size from CAPEX and debt result.
    """

    model_config = ConfigDict(validate_default=True, validate_assignment=True)

    scenario_name: str = Field(default="default", min_length=1)
    enabled: bool = Field(default=True)

    min_dscr_threshold: float = Field(..., ge=0.0, le=5.0)
    # The project's own: the pipeline reads it from the scenario, and there is no default.
    min_reserve_months: float = Field(..., ge=0.0, le=24.0)
    # #920 DOM-1 / #1862: the scenario key that set min_reserve_months (either
    # <equity_section>.min_reserve_months or the declared DSRA months key it fell back to).
    # None when the config object is built directly rather than from a scenario.
    min_reserve_months_source: Optional[str] = Field(default=None)
    # #1399 Part B slice 1: the evidence basis of the reserve terms, read from the
    # scenario's evidence register. None when the config object is built directly.
    min_reserve_months_basis: Optional[str] = Field(default=None)
    # #1399 Part B slice 1b: how the reserve is held. ``letter_of_credit`` replaces the
    # cash reserve with a standby LC for the same amount, at ``dsra_lc_fee_rate`` a year.
    dsra_funding_form: str = Field(default="build_from_cfads")
    dsra_lc_fee_rate: float = Field(default=0.0, ge=0.0, le=0.2)
    # #1399 Part B: the years over which the cash reserve may be built or rebuilt, and when
    # cash above the requirement is released. The defaults top up from all cash after
    # service and release each year as the requirement falls.
    dsra_top_up_years: StrictInt = Field(default=DEFAULT_TOP_UP_YEARS, ge=1)
    dsra_release: str = Field(default=RELEASE_AS_REQUIREMENT_FALLS)

    # #1400 slice 2b: a major-maintenance reserve account. Each event is
    # (operating_year, amount_usd); the reserve builds evenly over the
    # ``mmra_funding_years`` before each event from cash after senior service and the
    # DSRA, and pays the event. Empty (the default) means no reserve and no spend.
    mmra_events: tuple[tuple[int, float], ...] = Field(default=())
    mmra_funding_years: int = Field(default=0, ge=0, le=MAX_MMRA_FUNDING_YEARS)
    # #1400 slice 2a: which DSCR tests lock distributions, and how many consecutive
    # passing years release a lock-up. The defaults reproduce the waterfall before #1400:
    # the year's own DSCR only, released by the first year that passes.
    lockup_tests: tuple[str, ...] = Field(default=DEFAULT_LOCKUP_TESTS)
    lockup_cure_periods: StrictInt = Field(
        default=DEFAULT_LOCKUP_CURE_PERIODS, ge=1, le=MAX_LOCKUP_CURE_PERIODS
    )

    distribution_sweep_pct: float = Field(default=100.0, ge=0.0, le=100.0)
    holdback_pct: float = Field(default=0.0, ge=0.0, le=100.0)

    # Withholding tax on non-resident interest. When wht_gross_up is True the SPV grosses
    # up the WHT (bears interest * rate on TOP of interest, as a real cash cost reducing
    # cash to equity); when False the lender bears it (no incremental SPV cost). The rate is
    # tax.wht_on_interest_to_nonresidents gated by tax.wht_on_interest_enabled. Default-off
    # (rate 0 / gross_up False) -> byte-identical.
    wht_gross_up: bool = Field(default=False)
    wht_on_interest_rate: float = Field(default=0.0, ge=0.0, le=1.0)

    # Dividend/distribution withholding tax (#81, #2960). When enabled, positive distributions
    # to the sponsor (including the terminal close-out release and gross terminal_value_usd) are
    # paid NET of this rate — the sponsor receives distribution * (1 - rate); the withheld amount
    # leaves the SPV to the tax authority (it is NOT retained). terminal_value_usd is recorded
    # gross and paired immediately with terminal_value_net_of_tax_usd on the next output field.
    # It bites equity cash only — project IRR/DSCR are upstream of the equity waterfall —
    # mirroring the SL 15% statutory dividend WHT. Rate is tax.wht_on_dividends gated by
    # tax.wht_on_dividends_enabled; default-off -> byte-identical.
    wht_on_dividends_enabled: bool = Field(default=False)
    wht_on_dividends_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    terminal_value_usd: float = Field(default=0.0, ge=0.0)
    # #2697: the rate the scenario states for its equity, and the key that states it (None
    # for a config object built directly). No rate means no equity NPV.
    discount_rate: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    discount_rate_source: Optional[str] = Field(default=None)

    equity_investment_usd: Optional[float] = Field(default=None, ge=0.0)
    allow_default_equity_investment: bool = Field(default=False)
    default_equity_investment_usd: float = Field(default=0.0, ge=0.0)

    success: bool = Field(default=True)

    @field_validator("dsra_release")
    @classmethod
    def validate_dsra_release(cls, v: str) -> str:
        """Refuse a release rule the waterfall does not model (#1399)."""
        if v not in RELEASE_RULES:
            raise ValueError(
                f"dsra_release must be one of {list(RELEASE_RULES)}, got {v!r} (#1399)"
            )
        return v

    @property
    def uses_dsra_reserve_terms(self) -> bool:
        """Whether the top-up or release terms differ from the defaults (#1399)."""
        return (self.dsra_top_up_years, self.dsra_release) != (
            DEFAULT_TOP_UP_YEARS,
            RELEASE_AS_REQUIREMENT_FALLS,
        )

    @field_validator("lockup_tests")
    @classmethod
    def validate_lockup_tests(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        """Refuse an empty, repeated or unknown lock-up test (#1400)."""
        if not v:
            raise ValueError("lockup_tests must name at least one test (#1400)")
        unknown = [test for test in v if test not in LOCKUP_TESTS]
        if unknown:
            raise ValueError(
                f"lockup_tests {unknown!r} are not modelled; use {list(LOCKUP_TESTS)} (#1400)"
            )
        if len(set(v)) != len(v):
            raise ValueError(f"lockup_tests repeats a test: {list(v)!r} (#1400)")
        return v

    @field_validator("min_dscr_threshold")
    @classmethod
    def validate_dscr_threshold(cls, v: float) -> float:
        """Validate DSCR threshold."""
        if not (0.0 <= v <= 5.0):
            raise ValueError(f"DSCR threshold must be 0.0-5.0, got {v}")
        return v

    @field_validator("discount_rate")
    @classmethod
    def validate_discount_rate(cls, v: Optional[float]) -> Optional[float]:
        """Validate discount rate as a decimal."""
        if v is not None and not (0.0 <= v <= 1.0):
            raise ValueError(f"discount_rate must be 0.0-1.0, got {v}")
        return v


def _lookup_case_insensitive(mapping: Mapping[str, Any], key: str) -> Any:
    """The value under ``key`` in any capitals; two spellings of it are refused."""
    return lookup_case_insensitive(mapping, key)


def _section_case_insensitive(
    mapping: Mapping[str, Any], key: str
) -> Optional[Mapping[str, Any]]:
    """Return a nested mapping section by exact or case-insensitive key."""
    value = _lookup_case_insensitive(mapping, key)
    return value if isinstance(value, Mapping) else None


def _as_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    """Convert a value to float without hiding invalid numeric text."""
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _extract_capex_usd(config: Mapping[str, Any]) -> Optional[float]:
    """Extract total CAPEX from canonical, compact, or legacy v14 schemas.

    CCCDIR: when ``capex.derive_from_breakdown`` is set, the equity base MUST use the same
    bottom-up resolver the debt engine and ``analytics.core.metrics`` use, or the equity
    CAPEX (and thus the derived equity investment) could silently diverge from the financed
    CAPEX (up to the 0.5% breakdown tolerance / QRA delta). Delegating here keeps a single
    source of truth — mirrors ``analytics.core.metrics._derive_capex_usd``. #738 extends
    the same delegation to any config declaring a ``taxes_indirect:`` block, so the equity
    investment is derived from the identical LEVY-INCLUSIVE gross the debt engine sizes
    on. The flat multi-section lookup below is unchanged for scenarios that do neither
    (levy-free flat configs), so they stay byte-identical.
    """
    from finance.capex_price_basis import refuse_unapplied_price_basis
    from finance.native_cost_inputs import normalize_native_capex

    config = normalize_native_capex(config)
    refuse_unapplied_price_basis(config, "the equity-distribution capex resolver")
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

    section_candidates: Sequence[tuple[str, Sequence[str]]] = (
        ("finance", ("capex_total_usd", "capex_usd")),
        ("capex", ("usd_total", "capex_total_usd", "total_capex_usd", "total_capex")),
        ("costs", ("capex_total_usd", "capex_usd", "total_capex_usd", "total_capex")),
        ("Project", ("capex_usd", "capex_total_usd", "total_capex_usd")),
    )
    for section_name, keys in section_candidates:
        section = _section_case_insensitive(config, section_name)
        if not section:
            continue
        for key in keys:
            value = _strict_float(
                _lookup_case_insensitive(section, key), key=f"{section_name}.{key}"
            )
            if value is not None:
                return value

    for key in ("capex_usd_total", "capex_total_usd", "total_capex_usd"):
        value = _strict_float(_lookup_case_insensitive(config, key), key=key)
        if value is not None:
            return value
    return None


def _extract_scenario_name(config: Mapping[str, Any]) -> str:
    """Extract scenario name from canonical locations."""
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
    project = _section_case_insensitive(config, "Project") or _section_case_insensitive(
        config, "project"
    )
    if project:
        value = _lookup_case_insensitive(project, "name")
        if value is not None:
            return str(value)
    return "default"


_EQUITY_SECTION_NAMES = ("equity_distribution", "Equity_Distribution", "equity")


def _extract_equity_section(config: Mapping[str, Any]) -> Dict[str, Any]:
    """Extract equity distribution configuration from supported sections."""
    return _named_equity_section(config)[1]


def _named_equity_section(config: Mapping[str, Any]) -> tuple[str, Dict[str, Any]]:
    """Return the equity section ``_extract_equity_section`` reads, with its name."""
    for section_name in _EQUITY_SECTION_NAMES:
        section = _section_case_insensitive(config, section_name)
        if section:
            return section_name, dict(section)
    return "", {}


def resolve_equity_discount_rate(
    config: Mapping[str, Any],
) -> tuple[Optional[float], str]:
    """Return the rate that discounts equity, and the scenario key that states it (#2697).

    The order is:

      1. ``<equity_section>.discount_rate``. The pipeline writes the cost of equity there
         when ``wacc.drives_discount_rate`` is set.
      2. ``returns.equity_discount_rate``.

    There is no rate in the code. A scenario that states neither gets ``None`` and
    ``"not_stated"``, and its equity NPV is not calculated.

    Raises:
        ValueError: If a stated rate is not a number from 0 to 1.
    """
    section_name, section = _named_equity_section(config)
    returns = _section_case_insensitive(config, "returns") or {}
    for path, raw in (
        (
            f"{section_name}.discount_rate",
            _lookup_case_insensitive(section, "discount_rate"),
        ),
        (
            "returns.equity_discount_rate",
            _lookup_case_insensitive(returns, "equity_discount_rate"),
        ),
    ):
        if raw is None:
            continue
        rate = None if isinstance(raw, bool) else _as_float(raw, None)
        if rate is None or not 0.0 <= rate <= 1.0:
            raise ValueError(
                f"{path} must be a number from 0 to 1, got {raw!r} (#2697)"
            )
        return rate, path
    return None, "not_stated"


def resolve_equity_min_reserve_months(config: Mapping[str, Any]) -> tuple[float, str]:
    """Resolve the equity waterfall's reserve target months with no code default (#1862, #1429 E01).

    Precedence:
      1. ``<equity_section>.min_reserve_months`` (case-insensitive key) when present.
      2. The debt layer's declared DSRA target months via :func:`resolve_dsra_target_months`.

    A present key in the equity section shadows the DSRA fallback, so a null, boolean,
    non-numeric, non-finite, or out-of-range (outside ``[0, 24]``) value is refused naming
    that key. Values from the DSRA fallback are likewise bounded to ``[0, 24]``.
    """
    equity_section_name, equity_section = _named_equity_section(config)
    if equity_section_name:
        for key, raw in equity_section.items():
            if str(key).lower() == "min_reserve_months":
                path = f"{equity_section_name}.{key}"
                if raw is None or isinstance(raw, bool):
                    raise ValueError(
                        f"{path} is required and must be a finite number in [0, 24], "
                        f"got {raw!r} (#1862, #1429 E01)."
                    )
                try:
                    numeric = float(raw)
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        f"{path} is required and must be a finite number in [0, 24], "
                        f"got {raw!r} (#1862, #1429 E01)."
                    ) from exc
                if not math.isfinite(numeric) or not (0.0 <= numeric <= 24.0):
                    raise ValueError(
                        f"{path} must be a finite number in [0, 24], "
                        f"got {raw!r} (#1862, #1429 E01)."
                    )
                return numeric, path

    months, source = resolve_dsra_target_months(config)
    if not math.isfinite(months) or not (0.0 <= months <= 24.0):
        raise ValueError(
            f"{source} must be a finite number in [0, 24] for the equity reserve, "
            f"got {months!r} (#1862, #1429 E01)."
        )
    return float(months), source


def resolve_equity_min_dscr_threshold(config: Mapping[str, Any]) -> tuple[float, str]:
    """Resolve the distribution-lockup DSCR threshold from YAML with no code default (#1429, E01).

    Precedence: ``<equity_section>.min_dscr_threshold`` -> ``constraints.min_dscr_covenant``.
    Refuses missing, null, boolean, non-finite, or out-of-range values naming the YAML path.
    """
    equity_section_name, equity_section = _named_equity_section(config)
    candidates: list[tuple[str, Any]] = []
    if equity_section_name:
        for key, val in equity_section.items():
            if str(key).lower() == "min_dscr_threshold":
                candidates.append((f"{equity_section_name}.{key}", val))
                break
    constraints_section = _section_case_insensitive(config, "constraints") or {}
    for key, val in constraints_section.items():
        if str(key).lower() == "min_dscr_covenant":
            candidates.append((f"constraints.{key}", val))
            break

    if not candidates:
        raise ValueError(
            "equity_distribution.min_dscr_threshold (or constraints.min_dscr_covenant) is "
            "required: the equity lock-up threshold has no code default (#1429, E01)."
        )

    path, raw = candidates[0]
    if raw is None or isinstance(raw, bool):
        raise ValueError(
            f"{path} is required and must be a finite number in [0.0, 5.0], got {raw!r} (#1429, E01)."
        )
    try:
        numeric = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{path} is required and must be a finite number in [0.0, 5.0], got {raw!r} (#1429, E01)."
        ) from exc
    if not math.isfinite(numeric) or not (0.0 <= numeric <= 5.0):
        raise ValueError(
            f"{path} must be a finite number in [0.0, 5.0], got {raw!r} (#1429, E01)."
        )
    return numeric, path


def _mmra_whole_number(raw: Any, path: str, low: int, high: int) -> int:
    message = (
        f"{path} must be a whole number from {low} to {high}, got {raw!r} (#1400)."
    )
    if raw is None or isinstance(raw, bool):
        raise ValueError(message)
    try:
        numeric = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(message) from exc
    if not math.isfinite(numeric) or numeric != int(numeric):
        raise ValueError(message)
    if not low <= int(numeric) <= high:
        raise ValueError(message)
    return int(numeric)


def resolve_mmra_terms(
    config: Mapping[str, Any],
) -> tuple[tuple[tuple[int, float], ...], int, str]:
    """Resolve the major-maintenance reserve from ``reserves.mmra`` (#1400 slice 2b).

    The block may sit at top-level ``reserves.mmra`` or under
    ``Financing_Terms.reserves.mmra`` (where the scenarios keep their other reserve
    terms); declaring it in both places is refused. Paths below are relative to it.

    ``reserves.mmra.events`` lists ``{operating_year, amount_usd}``: the operating year
    (1 is the first operating row) and the USD cost of a major-maintenance event.
    ``reserves.mmra.funding_years`` is how many years before each event the reserve
    builds, evenly, so it holds the full cost by the end of the year before the event.

    Returns ``((), 0, "not_declared")`` when ``reserves.mmra`` is absent: no reserve and
    no spend, as before #1400. A declared block that is malformed is refused, naming its
    YAML path; so are unknown keys, a repeated year and a non-positive amount.
    """
    found: list[tuple[str, Any]] = []
    for parent_key, prefix in (
        (None, "reserves"),
        ("Financing_Terms", "Financing_Terms.reserves"),
    ):
        parent: Optional[Mapping[str, Any]] = (
            config
            if parent_key is None
            else _section_case_insensitive(config, parent_key)
        )
        if parent is None:
            continue
        reserves = _section_case_insensitive(parent, "reserves")
        if reserves is None:
            raw_reserves = _lookup_case_insensitive(parent, "reserves")
            if raw_reserves is not None:
                raise ValueError(
                    f"{prefix} must be a mapping, got {raw_reserves!r} (#1400)."
                )
            continue
        for key, val in reserves.items():
            if str(key).lower() == "mmra":
                found.append((f"{prefix}.mmra", val))
    if not found:
        return (), 0, "not_declared"
    if len(found) > 1:
        raise ValueError(
            "the major-maintenance reserve is declared under both reserves.mmra and "
            "Financing_Terms.reserves.mmra; declare it once (#1400)."
        )
    block_path, block = found[0]
    if not isinstance(block, Mapping):
        raise ValueError(f"{block_path} must be a mapping, got {block!r} (#1400).")
    unknown = sorted(str(key) for key in block if str(key) not in _MMRA_KEYS)
    if unknown:
        raise ValueError(
            f"{block_path} has keys {unknown} that are not modelled; use "
            f"{sorted(_MMRA_KEYS)} (#1400)."
        )
    funding_years = _mmra_whole_number(
        block.get("funding_years"),
        f"{block_path}.funding_years",
        1,
        MAX_MMRA_FUNDING_YEARS,
    )
    raw_events = block.get("events")
    if (
        isinstance(raw_events, (str, bytes))
        or not isinstance(raw_events, Sequence)
        or not raw_events
    ):
        raise ValueError(
            f"{block_path}.events must be a non-empty list, got {raw_events!r} (#1400)."
        )
    events: list[tuple[int, float]] = []
    for position, item in enumerate(raw_events):
        path = f"{block_path}.events[{position}]"
        if not isinstance(item, Mapping):
            raise ValueError(f"{path} must be a mapping, got {item!r} (#1400).")
        extra = sorted(str(key) for key in item if str(key) not in _MMRA_EVENT_KEYS)
        if extra:
            raise ValueError(
                f"{path} has keys {extra} that are not modelled; use "
                f"{sorted(_MMRA_EVENT_KEYS)} (#1400)."
            )
        year = _mmra_whole_number(
            item.get("operating_year"), f"{path}.operating_year", 1, 100
        )
        raw_amount = item.get("amount_usd")
        try:
            amount = (
                float(raw_amount)
                if raw_amount is not None and not isinstance(raw_amount, bool)
                else math.nan
            )
        except (TypeError, ValueError):
            amount = math.nan
        if not math.isfinite(amount) or amount <= 0.0:
            raise ValueError(
                f"{path}.amount_usd must be a finite number above 0, "
                f"got {raw_amount!r} (#1400)."
            )
        events.append((year, amount))
    years = [year for year, _ in events]
    if len(set(years)) != len(years):
        raise ValueError(
            f"{block_path}.events repeats an operating year: {years} (#1400)."
        )
    return tuple(sorted(events)), funding_years, "declared"


def _mmra_target_balance(
    events: Sequence[tuple[int, float]], funding_years: int, operating_year: int
) -> float:
    """The reserve balance an MMRA should hold at the end of ``operating_year``.

    Each later event contributes its cost times the share of its build-up elapsed: one
    ``funding_years``-th in the first build year, the whole cost by the end of the year
    before the event. Events in or before this year contribute nothing.
    """
    target = 0.0
    for event_year, amount in events:
        years_before = event_year - operating_year
        if years_before <= 0:
            continue
        share = (funding_years - years_before + 1) / funding_years
        target += amount * min(1.0, max(0.0, share))
    return target


def resolve_equity_lockup_terms(
    config: Mapping[str, Any],
) -> tuple[tuple[str, ...], int, str]:
    """Resolve the lock-up tests and cure periods from the equity section (#1400 slice 2a).

    ``<equity_section>.lockup_tests`` is a list drawn from ``historical`` and ``forward``;
    ``<equity_section>.lockup_cure_periods`` is a whole number of consecutive passing
    years, 1 to 10. Both are optional: when neither is declared the waterfall keeps its
    behaviour before #1400 (historical test only, released by the first passing year) and
    the source is ``not_declared``. A declared value that is malformed is refused, naming
    its YAML path.
    """
    section_name, section = _named_equity_section(config)
    raw_tests: Any = None
    tests_path = f"{section_name or 'equity_distribution'}.lockup_tests"
    raw_cure: Any = None
    cure_path = f"{section_name or 'equity_distribution'}.lockup_cure_periods"
    tests_declared = cure_declared = False
    for key, val in section.items():
        lowered = str(key).lower()
        if lowered == "lockup_tests":
            raw_tests, tests_path, tests_declared = val, f"{section_name}.{key}", True
        elif lowered == "lockup_cure_periods":
            raw_cure, cure_path, cure_declared = val, f"{section_name}.{key}", True

    if tests_declared and raw_tests is None:
        raise ValueError(f"{tests_path} is declared but empty (#1400).")
    if cure_declared and raw_cure is None:
        raise ValueError(f"{cure_path} is declared but empty (#1400).")

    tests: tuple[str, ...] = DEFAULT_LOCKUP_TESTS
    if raw_tests is not None:
        if isinstance(raw_tests, str) or not isinstance(raw_tests, Sequence):
            raise ValueError(
                f"{tests_path} must be a list drawn from {list(LOCKUP_TESTS)}, "
                f"got {raw_tests!r} (#1400)."
            )
        items = list(raw_tests)
        if not items or not all(isinstance(item, str) for item in items):
            raise ValueError(
                f"{tests_path} must be a non-empty list of test names drawn from "
                f"{list(LOCKUP_TESTS)}, got {raw_tests!r} (#1400)."
            )
        normalised = tuple(item.strip().lower() for item in items)
        unknown = [item for item in normalised if item not in LOCKUP_TESTS]
        if unknown:
            raise ValueError(
                f"{tests_path} names {unknown!r}, which are not modelled; use "
                f"{list(LOCKUP_TESTS)} (#1400)."
            )
        if len(set(normalised)) != len(normalised):
            raise ValueError(f"{tests_path} repeats a test: {items!r} (#1400).")
        tests = normalised

    cure = DEFAULT_LOCKUP_CURE_PERIODS
    if raw_cure is not None:
        if isinstance(raw_cure, bool):
            raise ValueError(
                f"{cure_path} must be a whole number from 1 to "
                f"{MAX_LOCKUP_CURE_PERIODS}, got {raw_cure!r} (#1400)."
            )
        try:
            numeric = float(raw_cure)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"{cure_path} must be a whole number from 1 to "
                f"{MAX_LOCKUP_CURE_PERIODS}, got {raw_cure!r} (#1400)."
            ) from exc
        if (
            not math.isfinite(numeric)
            or numeric != int(numeric)
            or not (1 <= int(numeric) <= MAX_LOCKUP_CURE_PERIODS)
        ):
            raise ValueError(
                f"{cure_path} must be a whole number from 1 to "
                f"{MAX_LOCKUP_CURE_PERIODS}, got {raw_cure!r} (#1400)."
            )
        cure = int(numeric)

    declared = tests_declared or cure_declared
    return tests, cure, ("declared" if declared else "not_declared")


def _normalise_percent(
    value: Any, default: float, *, field_name: str = "percentage"
) -> float:
    """Validate an explicit percentage-point input in ``[0.0, 100.0]``."""
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError(
            f"{field_name} must be a number in [0, 100], got bool {value!r}"
        )
    numeric = _as_float(value, None)
    if numeric is None or not math.isfinite(numeric) or not 0.0 <= numeric <= 100.0:
        raise ValueError(
            f"{field_name} must be a finite percentage in [0.0, 100.0] "
            f"(percentage points, e.g. 1.0 for 1% or 100.0 for 100%); got {value!r}"
        )
    return float(numeric)


def _strict_bool_or_default(value: Any, default: bool, *, field_name: str) -> bool:
    """Require an explicit Python ``bool`` when present; return ``default`` when ``None``."""
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} must be a strict boolean, got {value!r}")
    return value


def _stated_amount(value: Any, key: str) -> Optional[float]:
    """Return a stated USD amount of 0 or more, or ``None`` when it is not stated.

    Text such as ``"60,000,000"``, a boolean and ``.nan`` are refused and named: read as
    absent, a stated investment was replaced by the derived one (#3061).
    """
    amount = _strict_float(value, key=key)
    if amount is not None and amount < 0.0:
        raise ValueError(f"{key} must be 0 or more, got {value!r}")
    return amount


def _stated_wht_rate(tax_section: Mapping[str, Any], key: str) -> float:
    """Return a withholding rate the caller found stated, a decimal from 0 to 1."""
    raw = _lookup_case_insensitive(tax_section, key)
    rate = _strict_float(raw, key=f"tax.{key}")
    if rate is None or not 0.0 <= rate <= 1.0:
        raise ValueError(f"tax.{key} must be a decimal from 0 to 1, got {raw!r}")
    return rate


def _build_distribution_config(config: Mapping[str, Any]) -> EquityDistributionConfig:
    """Build a validated EquityDistributionConfig from a scenario mapping."""
    equity_section_name, equity_section = _named_equity_section(config)
    scenario_name = str(
        equity_section.get("scenario_name")
        or equity_section.get("name")
        or _extract_scenario_name(config)
    )

    # Non-resident interest WHT (same derivation as finance.cashflow_v14_tax.build_tax_profile,
    # CCCDIR: one rule for the rate). Rate applies only when wht_on_interest_enabled; the SPV
    # bears it as a cash cost only when wht_gross_up. Both default off -> byte-identical.
    tax_section = _section_case_insensitive(config, "tax") or {}
    wht_enabled = _strict_bool_or_default(
        _lookup_case_insensitive(tax_section, "wht_on_interest_enabled"),
        False,
        field_name="tax.wht_on_interest_enabled",
    )
    div_wht_enabled = _strict_bool_or_default(
        _lookup_case_insensitive(tax_section, "wht_on_dividends_enabled"),
        False,
        field_name="tax.wht_on_dividends_enabled",
    )
    resolved_tax = (
        resolve_direct_tax_from_pack(config)
        if (wht_enabled or div_wht_enabled)
        and declared_project_jurisdiction(config) is not None
        else None
    )

    if resolved_tax is not None:
        if resolved_tax.wht_on_interest_by_year is not None and wht_enabled:
            raise ValueError(
                "equity_distribution does not yet support time-varying "
                "wht_on_interest_to_nonresidents across operating periods (#1841)"
            )
        wht_rate = resolved_tax.wht_on_interest_to_nonresidents if wht_enabled else 0.0
    else:
        # FIN-12 (#482): fail loud on an ENABLED-but-rate-ABSENT inconsistency. With the rate key
        # missing the gated idiom below silently resolves to 0.0, so the equity waterfall would
        # under-charge WHT and OVERSTATE equity_irr/npv (the public-API footgun — a raw config can
        # enable WHT without supplying the rate). An explicit 0.0 rate is legitimate (no charge);
        # only an absent key while enabled is the bug.
        if wht_enabled and (
            _lookup_case_insensitive(tax_section, "wht_on_interest_to_nonresidents")
            is None
        ):
            raise ValueError(
                "tax.wht_on_interest_enabled is true but tax.wht_on_interest_to_nonresidents "
                "(the rate) is absent — interest WHT would silently resolve to 0 and the equity "
                "waterfall would under-charge. Declare the rate (e.g. 0.10) or disable the flag."
            )
        wht_rate = (
            _stated_wht_rate(tax_section, "wht_on_interest_to_nonresidents")
            if wht_enabled
            else 0.0
        )
    wht_gross_up = _strict_bool_or_default(
        _lookup_case_insensitive(tax_section, "wht_gross_up"),
        False,
        field_name="tax.wht_gross_up",
    )

    # Dividend WHT (#81): same gated-rate idiom as interest WHT above. Default-off.
    if resolved_tax is not None and resolved_tax.wht_on_dividends is not None:
        div_wht_rate = resolved_tax.wht_on_dividends if div_wht_enabled else 0.0
    else:
        # FIN-12 (#482): symmetric guard — enabled dividend WHT must declare its rate.
        if div_wht_enabled and (
            _lookup_case_insensitive(tax_section, "wht_on_dividends") is None
        ):
            raise ValueError(
                "tax.wht_on_dividends_enabled is true but tax.wht_on_dividends (the rate) is "
                "absent — dividend WHT would silently resolve to 0 and the equity waterfall "
                "would under-charge the sponsor. Declare the rate (e.g. 0.15) or disable the flag."
            )
        div_wht_rate = (
            _stated_wht_rate(tax_section, "wht_on_dividends")
            if div_wht_enabled
            else 0.0
        )

    # A2b/#33 & #1429 E01: the distribution-lockup DSCR covenant is the scenario's AUTHORED
    # covenant, with no code default:
    #   <equity_section>.min_dscr_threshold -> constraints.min_dscr_covenant
    # so the lockup tests distributions against the value the debt sizer / covenant report
    # actually use (1.30) instead of an unauthored 1.25 that matches no stated covenant.
    # Paired with the FP-tolerant lockup comparison (_DSCR_LOCKUP_EPS), this is KPI-neutral
    # for every real scenario: their dual-DSCR sculpt holds the floor AT the covenant, which
    # MEETS (does not breach) the 1.30 lockup, so zero years lock and equity_irr/npv are
    # byte-identical. The reconcile only bites where a year's DSCR is MATERIALLY below the
    # covenant — a genuine breach (e.g. the synthetic edge_extreme_stress fixture), which is
    # exactly when a lender lockup SHOULD trap distributions. (Finding #33 assumed the orphan
    # 1.25-vs-1.30 gap was inert; it is real but only engages on genuine sub-covenant years —
    # and naively raising it WITHOUT the FP tolerance would have spuriously locked the sculpt
    # floor on sub-ULP rounding, a fake +27bps equity re-baseline.)
    enabled = _strict_bool_or_default(
        equity_section.get("enabled"),
        True,
        field_name=f"{equity_section_name}.enabled",
    )
    lockup_threshold_value = (
        resolve_equity_min_dscr_threshold(config)[0] if enabled else 0.0
    )

    if enabled:
        reserve_months, reserve_months_source = resolve_equity_min_reserve_months(
            config
        )
    else:
        reserve_months, reserve_months_source = 0.0, "disabled"

    discount_rate, discount_rate_source = resolve_equity_discount_rate(config)
    mmra_events, mmra_funding_years, _ = resolve_mmra_terms(config)
    lockup_tests, lockup_cure_periods, _ = resolve_equity_lockup_terms(config)
    dsra_top_up_years, dsra_release, _ = resolve_dsra_reserve_terms(config)

    equity_investment_usd: Optional[float] = None
    for key in (
        "equity_investment_usd",
        "equity_contribution_usd",
        "initial_equity_usd",
    ):
        equity_investment_usd = _stated_amount(
            equity_section.get(key), f"{equity_section_name}.{key}"
        )
        if equity_investment_usd is not None:
            break

    # The financed schedule (build_equity_distribution_schedule) consumes only the fields
    # parsed below. (The former priority-waterfall fields — target_equity_irr_pct,
    # equity_stake_pct, reserve_fund_pct, priority_senior/mezzanine_usd,
    # annual_distributable_cash_usd — were consumed only by the retired legacy
    # EquityDistributionEngine and have been removed from the config.)
    return EquityDistributionConfig(
        scenario_name=scenario_name,
        enabled=enabled,
        min_dscr_threshold=lockup_threshold_value,
        lockup_tests=lockup_tests,
        lockup_cure_periods=lockup_cure_periods,
        min_reserve_months=reserve_months,
        min_reserve_months_source=reserve_months_source,
        min_reserve_months_basis=resolve_dsra_terms_basis(config)[0],
        mmra_events=mmra_events,
        mmra_funding_years=mmra_funding_years,
        dsra_funding_form=resolve_dsra_funding_form(config)[0],
        dsra_lc_fee_rate=resolve_dsra_lc_fee_rate(config)[0],
        dsra_top_up_years=dsra_top_up_years,
        dsra_release=dsra_release,
        distribution_sweep_pct=_normalise_percent(
            equity_section.get("distribution_sweep_pct"),
            100.0,
            field_name=f"{equity_section_name}.distribution_sweep_pct",
        ),
        holdback_pct=_normalise_percent(
            equity_section.get("holdback_pct"),
            0.0,
            field_name=f"{equity_section_name}.holdback_pct",
        ),
        wht_gross_up=wht_gross_up,
        wht_on_interest_rate=wht_rate,
        wht_on_dividends_enabled=div_wht_enabled,
        wht_on_dividends_rate=div_wht_rate,
        terminal_value_usd=_strict_float(
            equity_section.get("terminal_value_usd"),
            0.0,
            key=f"{equity_section_name}.terminal_value_usd",
        )
        or 0.0,
        discount_rate=discount_rate,
        discount_rate_source=discount_rate_source,
        equity_investment_usd=equity_investment_usd,
        allow_default_equity_investment=_strict_bool_or_default(
            equity_section.get("allow_default_equity_investment"),
            False,
            field_name=f"{equity_section_name}.allow_default_equity_investment",
        ),
        default_equity_investment_usd=_stated_amount(
            equity_section.get("default_equity_investment_usd"),
            f"{equity_section_name}.default_equity_investment_usd",
        )
        or 0.0,
    )


def _derive_equity_investment_usd(
    *,
    config: Mapping[str, Any],
    debt_result: Mapping[str, Any],
    distribution_config: EquityDistributionConfig,
) -> tuple[Optional[float], str]:
    """Derive the initial equity investment and status metadata."""
    # When the DSRA is funded at financial close (Financing_Terms.dsra.fund_at_close), the
    # reserve is an additional EQUITY use at t0 (prudent-lender structure), so it raises the
    # initial equity drawn. This applies SYMMETRICALLY whether equity is given explicitly or
    # derived (previously only the derived path added it, asymmetrically boosting the equity
    # IRR of an explicit-equity + fund_at_close scenario). Default-off -> dsra 0 (unchanged).
    funding = debt_result.get("funding") or {}
    dsra = (
        float(_as_float(funding.get("initial_dsra_usd"), 0.0) or 0.0)
        if bool(funding.get("fund_at_close"))
        else 0.0
    )
    # #1629: an upfront fee paid in cash by the shareholders is another t0 equity use. It
    # is spent, not reserved, so it never returns to equity. 0 unless declared.
    fee = equity_paid_upfront_fee_usd(debt_result)
    added = ("_plus_dsra" if dsra > 0.0 else "") + (
        "_plus_upfront_fee" if fee > 0.0 else ""
    )

    if distribution_config.equity_investment_usd is not None:
        equity = float(distribution_config.equity_investment_usd) + dsra + fee
        return equity, f"explicit{added}"

    capex_usd = _extract_capex_usd(config)
    raw_debt_total: Any = None
    for debt_key in ("debt_total", "max_debt_usd", "final_debt_usd"):
        if debt_result.get(debt_key) is not None:
            raw_debt_total = debt_result.get(debt_key)
            break
    debt_total = _as_float(raw_debt_total)

    if capex_usd is not None and debt_total is not None:
        base = max(0.0, float(capex_usd) - float(debt_total))
        return base + dsra + fee, f"capex_less_debt{added}"

    if distribution_config.allow_default_equity_investment:
        return float(distribution_config.default_equity_investment_usd), "defaulted"

    return None, "failed"


def _extract_cf_pre_debt(row: Mapping[str, Any]) -> float:
    """Extract CFADS/pre-debt cash in USD from an annual row."""
    for key in ("cf_pre_debt", "cfads_usd", "cash_available_for_debt_service_usd"):
        value = _as_float(row.get(key))
        if value is not None:
            return value

    cfads_lkr = _as_float(
        row.get("cfads_final_lkr") or row.get("cfads_lkr") or row.get("cfads")
    )
    fx_rate = _as_float(row.get("fx_rate") or row.get("start_lkr_per_usd"))
    if cfads_lkr is not None and fx_rate is not None and fx_rate != 0.0:
        return cfads_lkr / fx_rate
    return 0.0


def _extract_debt_service(
    row: Mapping[str, Any],
    debt_service_series: Sequence[Any],
    index: int,
) -> float:
    """Extract annual debt service from row or aligned debt_result series."""
    # Use presence, not truthiness: a legitimate 0.0 (post-debt years) must NOT
    # fall through to the positional series (which is period-indexed and would
    # mis-attribute an earlier year's service).
    raw = row.get("debt_service_total")
    if raw is None:
        raw = row.get("total_service")
    row_value = _as_float(raw)
    if row_value is not None:
        return row_value
    if index < len(debt_service_series):
        value = _as_float(debt_service_series[index])
        if value is not None:
            return value
    return 0.0


def _extract_dscr(
    row: Mapping[str, Any], cf_pre_debt: float, debt_service: float
) -> Optional[float]:
    """Extract or compute DSCR for an annual row."""
    row_dscr = _as_float(row.get("dscr"))
    if row_dscr is not None and row_dscr > 0.0:
        return row_dscr
    if debt_service > 0.0:
        return cf_pre_debt / debt_service
    return None


def _refinance_coverage_for_row(
    index: int,
    row_period_map: Sequence[Any],
    coverage_by_period: Mapping[int, float],
) -> Optional[float]:
    """The refinanced tranche's coverage in the debt period this annual row maps to (#1779).

    ``None`` when the row maps to no debt period or the tranche is not serviced in it.
    """
    if not coverage_by_period or index >= len(row_period_map):
        return None
    entry = row_period_map[index]
    if not isinstance(entry, Mapping):
        return None
    period = _as_float(entry.get("debt_period"))
    if period is None:
        return None
    return coverage_by_period.get(int(period))


def build_equity_distribution_schedule(
    *,
    annual_rows: Sequence[Mapping[str, Any]],
    debt_result: Mapping[str, Any],
    distribution_config: EquityDistributionConfig,
) -> List[Dict[str, Any]]:
    """Build annual equity distributions from debt-enriched annual rows."""
    debt_service_series = list(debt_result.get("debt_service_total") or [])
    debt_outstanding_series = list(debt_result.get("debt_outstanding") or [])
    row_period_map = list(debt_result.get("annual_row_debt_period_map") or [])
    # When the DSRA is funded at close it is already full at t0, so the operating top-up
    # only has to REBUILD it after a drawdown rather than fund it from year-1 cash.
    # Default-off -> seed 0 (the reserve is built from operating cash, as before).
    _funding = debt_result.get("funding") or {}
    reserve_balance = (
        float(_as_float(_funding.get("initial_dsra_usd"), 0.0) or 0.0)
        if bool(_funding.get("fund_at_close"))
        else 0.0
    )
    schedule: List[Dict[str, Any]] = []
    # #1399 Part B slice 1b: with a letter-of-credit DSRA no cash reserve is built. The LC
    # amount is the reserve requirement; a shortfall draws it after any cash reserve, and
    # the draw is reimbursed, with the LC fee, ahead of the balloon and equity.
    uses_lc = distribution_config.dsra_funding_form == "letter_of_credit"
    lc_rate = distribution_config.dsra_lc_fee_rate if uses_lc else 0.0
    lc_drawn_balance = 0.0
    if uses_lc and debt_result.get("balloon_treatment") == "cash_sweep":
        # The cash-sweep balloon is sized from this waterfall's cash on one basis
        # (#1736, `cash_available_for_balloon_usd`), which does not carry the LC fee and
        # reimbursement yet. Refuse rather than sweep cash the LC has a prior claim on.
        raise ValueError(
            "reserves.dsra.funding_form 'letter_of_credit' is not supported with "
            "balloon_treatment 'cash_sweep' yet (#1399 Part B, #1736); use amortize, "
            "refinance or bullet, or fund the DSRA in cash"
        )

    # #1399 Part B: the top-up period and release rule of a cash reserve.
    uses_reserve_terms = distribution_config.uses_dsra_reserve_terms
    if uses_reserve_terms and uses_lc:
        raise ValueError(
            "dsra.top_up_years and dsra.release apply to a cash reserve, not to "
            "funding_form 'letter_of_credit' (#1399)"
        )
    if uses_reserve_terms and debt_result.get("balloon_treatment") == "cash_sweep":
        # The sweep is sized on this waterfall's cash (#1736), and its cash basis has not
        # been checked against a reserve that builds slowly or is held longer.
        raise ValueError(
            "dsra.top_up_years and dsra.release are not supported with "
            "balloon_treatment 'cash_sweep' yet (#1399)"
        )
    last_serviced_index = max(
        (
            position
            for position, item in enumerate(annual_rows)
            if _extract_debt_service(item, debt_service_series, position) > 0.0
        ),
        default=-1,
    )

    sweep = distribution_config.distribution_sweep_pct / 100.0
    holdback = distribution_config.holdback_pct / 100.0
    # Dividend WHT (#81): positive distributions are paid net of this rate; 0.0 when disabled.
    div_wht_rate = (
        distribution_config.wht_on_dividends_rate
        if distribution_config.wht_on_dividends_enabled
        else 0.0
    )

    # Cash that is retained rather than distributed must not be DESTROYED — it belongs to
    # the sponsor and is released to equity, not lost (which would understate equity IRR):
    #  * locked_cash_balance: cash trapped during a covenant lockup, released once the
    #    covenant cures (the next unlocked year);
    #  * retained_balance: per-year holdback + un-swept cash, released at project end.
    locked_cash_balance = 0.0
    retained_balance = 0.0
    # Senior-fee arrears (#1539, owner ruling 2026-11-15). On a cash sweep the debt engine
    # defers the part of the senior fee its cash cannot pay and publishes the balance
    # carried at the end of each period (row `senior_fee_deferred_usd`). In the pipeline
    # that cash is this waterfall's own (#1736, `waterfall_sweep_cash`), so the engine
    # defers only what this waterfall cannot pay either, and nothing below is settled.
    # The settlement stays for a caller whose debt_result was swept on another basis
    # (the sizing-basis CFADS, by default): it pays that balance, as a senior claim,
    # before any cash reaches equity: no distribution, lockup trap or retention while
    # arrears are owed and cash is held. `engine_arrears` is the engine's carried balance (carried
    # forward on rows the balloon path does not govern); `arrears_settled` is what this
    # waterfall has paid against it so far. The engine still pays arrears first from its
    # own later cash; if it pays arrears this waterfall already settled, the difference is
    # handed back to equity cash, so no fee is ever paid twice.
    engine_arrears = 0.0
    arrears_settled = 0.0
    # #1736: on a cash sweep the engine's post-maturity sweep reads the cash this
    # waterfall holds (see `waterfall_sweep_cash`), the cash the SPV holds for the
    # sponsor included. So the waterfall funds that sweep from the SPV-held cash before
    # it asks the sponsor for any. Other treatments keep their cash call.
    is_cash_sweep = debt_result.get("balloon_treatment") == "cash_sweep"
    funds_sweep_from_spv_cash = debt_result.get("balloon_treatment") in (
        "cash_sweep",
        # #1779: a refinanced tranche's service is met from cash the SPV holds for the
        # sponsor (cash a lock-up trapped, then retentions) before any new sponsor call,
        # so cash trapped while the tranche's coverage was below the covenant meets it.
        "refinance",
    )
    # #1779: the refinanced balloon tranche's published coverage per debt period. Balloon
    # service stays outside the scheduled DSCR (#1396), so the lock-up tests it separately:
    # a year whose tranche coverage is below the lock-up threshold traps its distribution.
    refinance_coverage_by_period: Dict[int, float] = {}
    for item in (debt_result.get("refinance") or {}).get("coverage_by_period") or ():
        if isinstance(item, Mapping):
            period_value = _as_float(item.get("period"))
            coverage_value = _as_float(item.get("coverage"))
            if period_value is not None and coverage_value is not None:
                refinance_coverage_by_period[int(period_value)] = coverage_value

    # #1400 slice 2b: the major-maintenance reserve. Off (no rows, no spend) unless the
    # scenario declares events.
    mmra_events = tuple(distribution_config.mmra_events)
    uses_mmra = bool(mmra_events)
    if uses_mmra:
        if distribution_config.mmra_funding_years < 1:
            raise ValueError(
                "reserves.mmra declares events but no funding_years (#1400)."
            )
        last_event_year = max(year for year, _ in mmra_events)
        if last_event_year > len(annual_rows):
            raise ValueError(
                f"reserves.mmra event in operating year {last_event_year} is beyond the "
                f"{len(annual_rows)} operating years modelled (#1400)."
            )
        if debt_result.get("balloon_treatment") == "cash_sweep":
            # The sweep's cash basis (#1736) does not yet rank the MMRA, so refuse
            # rather than sweep cash the reserve holds.
            raise ValueError(
                "reserves.mmra is not supported with balloon_treatment cash_sweep yet "
                "(#1400)."
            )
    mmra_spend_by_year: Dict[int, float] = dict(mmra_events)
    mmra_balance = 0.0
    # #1400 slice 2a: the lock-up tests and cure. ``uses_lockup_terms`` is False for the
    # defaults, which reproduce the waterfall before #1400 and publish no new row fields.
    lockup_tests = tuple(distribution_config.lockup_tests)
    lockup_cure_periods = int(distribution_config.lockup_cure_periods)
    uses_lockup_terms = (
        lockup_tests != DEFAULT_LOCKUP_TESTS
        or lockup_cure_periods != DEFAULT_LOCKUP_CURE_PERIODS
    )
    tests_historical = "historical" in lockup_tests
    # The forward test at a year is the coverage projected for the next twelve months:
    # the next row's DSCR, when that row has scheduled service. With no next serviced
    # year there is nothing to test, and the forward test passes.
    forward_dscrs: List[Optional[float]] = [None] * len(annual_rows)
    if "forward" in lockup_tests:
        for index in range(len(annual_rows) - 1):
            next_row = annual_rows[index + 1]
            next_service = _extract_debt_service(
                next_row, debt_service_series, index + 1
            )
            if next_service > 0.0:
                forward_dscrs[index] = _extract_dscr(
                    next_row, _extract_cf_pre_debt(next_row), next_service
                )
    in_lockup = False
    cure_passes = 0

    for index, row in enumerate(annual_rows):
        year_value = row.get("year", index + 1)
        year = int(float(year_value)) if year_value is not None else index + 1

        cf_pre_debt = _extract_cf_pre_debt(row)
        debt_service = _extract_debt_service(row, debt_service_series, index)
        # Grossed-up non-resident interest WHT is a real cash cost senior to equity (the SPV
        # tops it up alongside interest). It reduces cash to equity but is NOT scheduled debt
        # service, so — like the balloon resolution — it stays out of the DSCR (the row's own
        # cf_after_debt, used for covenant reporting, is untouched upstream).
        # FIN-12 (#482): the gross-up needs per-year interest_usd (an enricher-only key the
        # equity pass adds, not present on a raw row). If wht_gross_up is on but the row lacks
        # it, the cost would silently be 0 and equity_irr/npv would be overstated — fail loud
        # rather than under-charge. (Dormant when wht_gross_up is off, as all committed
        # scenarios have it; an explicit 0.0 interest_usd is fine, only an absent key raises.)
        if distribution_config.wht_gross_up and row.get("interest_usd") is None:
            raise ValueError(
                f"Equity distribution: wht_gross_up is enabled but annual row {year} lacks "
                "interest_usd (the per-year non-resident interest the SPV grosses up). The "
                "WHT cash cost would silently be 0 — supply interest_usd on the rows (the "
                "levered equity pass enriches it) or disable wht_gross_up."
            )
        interest_usd = _as_float(row.get("interest_usd"), 0.0) or 0.0
        # #1505: interest paid on the balloon after maturity goes to the same lenders,
        # so it bears the same WHT. It is the interest PAID (cash), whatever basis the
        # tax pass deducts it on; absent on a row without a post-maturity balloon.
        interest_usd += _as_float(row.get("balloon_interest_paid_usd"), 0.0) or 0.0
        wht_cost = (
            interest_usd * distribution_config.wht_on_interest_rate
            if distribution_config.wht_gross_up
            else 0.0
        )
        # P2-F3-01 (#1398): a debt-service shortfall is CARRIED, never clamped away. When
        # CFADS cannot meet scheduled service (plus any grossed-up interest WHT), the gap
        # must be met by cash that exists somewhere, so it is funded in a fixed, disclosed
        # order: (1) a DSRA draw, which is what the reserve is for; (2) cash the SPV already
        # holds for the sponsor (lockup-trapped cash, then retained holdback/un-swept cash);
        # (3) a sponsor cure, a negative equity cash flow in that year, the same cash-call
        # treatment a balloon shortfall already gets. Previously the gap was clamped to
        # zero, so a DSCR<1 year cost equity nothing. cf_after_debt_usd is published signed
        # (negative in a shortfall year); every step of the cure is a row field. A year that
        # covers its service is untouched, so no committed scenario with DSCR>=1 moves.
        cf_after_debt = cf_pre_debt - debt_service - wht_cost
        # #1736: every dollar the SPV has this year for a claim senior to equity after
        # scheduled service: the year's cash and the cash it holds (the reserve, cash a
        # lockup trapped, and retentions), at the start of the year.
        cash_available_for_balloon = (
            cf_after_debt + reserve_balance + locked_cash_balance + retained_balance
        )
        shortfall = max(0.0, -cf_after_debt)
        dsra_draw = min(shortfall, reserve_balance)
        reserve_balance -= dsra_draw
        uncovered = shortfall - dsra_draw
        # The reserve requirement for this year's service: held as cash, or as an LC.
        reserve_requirement = debt_service * (
            float(distribution_config.min_reserve_months) / 12.0
        )
        lc_amount = reserve_requirement if uses_lc else 0.0
        lc_draw = min(uncovered, max(0.0, lc_amount - lc_drawn_balance))
        lc_drawn_balance += lc_draw
        uncovered -= lc_draw
        locked_applied = min(uncovered, locked_cash_balance)
        locked_cash_balance -= locked_applied
        uncovered -= locked_applied
        retained_applied = min(uncovered, retained_balance)
        retained_balance -= retained_applied
        sponsor_cure = uncovered - retained_applied
        spv_cash_applied = locked_applied + retained_applied
        if shortfall > 0.0:
            logger.warning(
                "Equity distribution year %s: debt-service shortfall of USD %.2f "
                "(CFADS %.2f < service %.2f + interest WHT %.2f) funded by DSRA draw "
                "%.2f, SPV-held cash %.2f and sponsor cure %.2f.",
                year,
                shortfall,
                cf_pre_debt,
                debt_service,
                wht_cost,
                dsra_draw,
                spv_cash_applied,
                sponsor_cure,
            )
        # Cash left for the reserve top-up and equity after the shortfall is funded.
        cash_after_service = max(0.0, cf_after_debt)
        dscr = _extract_dscr(row, cf_pre_debt, debt_service)

        # Reserve: top up toward the requirement; RELEASE the excess back to equity as the
        # requirement falls (debt amortizes) — the reserve cash is the sponsor's, not lost.
        reserve_required = 0.0 if uses_lc else reserve_requirement
        if reserve_required >= reserve_balance:
            # #1399: a top-up period caps the year's top-up at an even share of the
            # requirement. With the default of one year the cap is the requirement itself.
            reserve_funded = min(
                cash_after_service,
                reserve_required - reserve_balance,
                reserve_required / distribution_config.dsra_top_up_years,
            )
            reserve_balance += reserve_funded
            reserve_released = 0.0
        elif (
            distribution_config.dsra_release == RELEASE_AFTER_FINAL_SERVICE
            and index <= last_serviced_index
        ):
            # #1399: cash above the requirement stays in the reserve until the scheduled
            # debt service is finished.
            reserve_funded = reserve_released = 0.0
        else:
            reserve_funded = 0.0
            reserve_released = reserve_balance - reserve_required
            reserve_balance = reserve_required

        cash_after_reserve = (
            max(0.0, cash_after_service - reserve_funded) + reserve_released
        )
        # LC fee on the LC amount, then reimbursement of earlier draws, from this year's
        # cash. A fee the cash cannot pay becomes a sponsor cash call below, as a balloon
        # shortfall does; an unreimbursed draw is carried to later years.
        lc_fee = lc_amount * lc_rate
        cash_after_reserve -= lc_fee
        lc_reimbursed = min(lc_drawn_balance, max(0.0, cash_after_reserve))
        lc_drawn_balance -= lc_reimbursed
        cash_after_reserve -= lc_reimbursed
        if lc_drawn_balance > 0.0:
            # The draw is senior to equity: cash the SPV holds for the sponsor (cash a
            # lock-up trapped, then retentions) reimburses it before any of that cash
            # can be released to equity.
            from_locked = min(lc_drawn_balance, locked_cash_balance)
            locked_cash_balance -= from_locked
            from_retained = min(lc_drawn_balance - from_locked, retained_balance)
            retained_balance -= from_retained
            lc_drawn_balance -= from_locked + from_retained
            lc_reimbursed += from_locked + from_retained
            spv_cash_applied += from_locked + from_retained

        # Balloon repayment (cash_sweep / refinance / bullet) is senior to equity
        # but is NOT scheduled senior debt service, so it never enters the DSCR.
        # cash_sweep is bounded by available cash; refinance/bullet may exceed it,
        # in which case the shortfall is a sponsor cash call (negative equity CF).
        balloon_resolution = _as_float(row.get("balloon_resolution"), 0.0) or 0.0
        cash_for_equity = cash_after_reserve - balloon_resolution
        if cash_for_equity < 0.0 and funds_sweep_from_spv_cash:
            # #1736: the sweep counted the SPV-held cash, so it pays the sweep before
            # any sponsor cash call: lockup-trapped cash first, then retentions. #1779:
            # a refinanced tranche's service is met the same way before a sponsor call.
            sweep_from_locked = min(-cash_for_equity, locked_cash_balance)
            locked_cash_balance -= sweep_from_locked
            cash_for_equity += sweep_from_locked
            sweep_from_retained = min(-cash_for_equity, retained_balance)
            retained_balance -= sweep_from_retained
            cash_for_equity += sweep_from_retained
            spv_cash_applied += sweep_from_locked + sweep_from_retained
            if is_cash_sweep and -_SWEEP_CASH_TOL_USD <= cash_for_equity < 0.0:
                # The pipeline settles the sweep on this cash to within the tolerance,
                # so a shortfall below it is that rounding, not a sponsor cash call.
                cash_for_equity = 0.0

        # #1539: settle senior-fee arrears ahead of equity. They rank behind scheduled
        # service, the reserve top-up and the engine's balloon sweep (each already sized),
        # and ahead of every distribution, lockup trap and retention. They are paid from
        # this year's cash left for equity, then from cash the SPV already holds for the
        # sponsor (lockup-trapped, then retained). They never cause a cash call: what this
        # cash cannot pay stays owed.
        row_arrears = _as_float(row.get("senior_fee_deferred_usd"))
        if row_arrears is not None:
            engine_arrears = max(0.0, row_arrears)
        arrears_settled_now = 0.0
        if arrears_settled > engine_arrears:
            # The engine has since paid arrears this waterfall already settled: return
            # the double-counted amount to this year's cash.
            arrears_settled_now = engine_arrears - arrears_settled
            cash_for_equity -= arrears_settled_now
            arrears_settled = engine_arrears
        owed = engine_arrears - arrears_settled
        if owed > 0.0:
            from_cash = min(owed, max(0.0, cash_for_equity))
            cash_for_equity -= from_cash
            owed -= from_cash
            from_locked = min(owed, locked_cash_balance)
            locked_cash_balance -= from_locked
            owed -= from_locked
            from_retained = min(owed, retained_balance)
            retained_balance -= from_retained
            paid_now = from_cash + from_locked + from_retained
            arrears_settled += paid_now
            arrears_settled_now += paid_now
        arrears_owed = engine_arrears - arrears_settled

        # #1400 slice 2b: the major-maintenance reserve ranks after senior service, the
        # DSRA, the balloon and senior-fee arrears, and ahead of every distribution, lock-up
        # trap and retention. An event is paid from the reserve, then from this year's
        # cash, then from cash trapped by a lock-up and retentions; what those cannot pay
        # is a sponsor cash call. The reserve then moves to its target for the end of the
        # year: it is topped up from cash left for equity, then trapped and retained cash
        # (never by a cash call), and any excess is released to this year's cash.
        mmra_spend = mmra_from_reserve = mmra_from_cash = 0.0
        mmra_from_spv_cash = mmra_contribution = mmra_release = 0.0
        if uses_mmra:
            operating_year = index + 1
            mmra_spend = mmra_spend_by_year.get(operating_year, 0.0)
            mmra_from_reserve = min(mmra_spend, mmra_balance)
            mmra_balance -= mmra_from_reserve
            mmra_from_cash = mmra_spend - mmra_from_reserve
            # Only the part of the event this year's cash cannot pay is the MMRA's
            # shortfall. A deficit already here (a bullet balloon's cash call, say) is not
            # the MMRA's to fund, so declaring a reserve must not change how it is met.
            mmra_shortfall = max(0.0, mmra_from_cash - max(0.0, cash_for_equity))
            cash_for_equity -= mmra_from_cash
            # Cash the SPV holds for the sponsor (lock-up trapped, then retained) ranks
            # below the reserve too: it meets that shortfall, and nothing more, before
            # any sponsor cash call.
            if mmra_shortfall > 0.0:
                from_locked = min(mmra_shortfall, locked_cash_balance)
                locked_cash_balance -= from_locked
                from_retained = min(mmra_shortfall - from_locked, retained_balance)
                retained_balance -= from_retained
                mmra_from_spv_cash = from_locked + from_retained
                cash_for_equity += mmra_from_spv_cash
            target = _mmra_target_balance(
                mmra_events, distribution_config.mmra_funding_years, operating_year
            )
            if target > mmra_balance:
                need = target - mmra_balance
                from_cash = min(max(0.0, cash_for_equity), need)
                cash_for_equity -= from_cash
                # ... and it tops the reserve up before any of it can be released.
                from_locked = min(need - from_cash, locked_cash_balance)
                locked_cash_balance -= from_locked
                from_retained = min(need - from_cash - from_locked, retained_balance)
                retained_balance -= from_retained
                mmra_contribution = from_cash + from_locked + from_retained
                mmra_balance += mmra_contribution
            else:
                mmra_release = mmra_balance - target
                mmra_balance = target
                cash_for_equity += mmra_release

        # FP-tolerant lockup: a DSCR that MEETS the covenant to machine precision is not a
        # breach. The dual-DSCR sculpt lands the floor year at the covenant target but in
        # floating point that is ~1.2999999999999998, so a strict `dscr < 1.30` would lock
        # the floor year on sub-ULP noise (re-baselining KPIs on rounding — the exact
        # boundary-flip anti-pattern). Subtracting _DSCR_LOCKUP_EPS locks only when DSCR is
        # MATERIALLY below the covenant (a real breach), keeping sculpted-to-floor scenarios
        # byte-identical while still trapping genuine sub-covenant years (stress cases).
        scheduled_locked = bool(
            tests_historical
            and dscr is not None
            and distribution_config.min_dscr_threshold > 0.0
            and dscr < distribution_config.min_dscr_threshold - _DSCR_LOCKUP_EPS
        )
        # #1779: the refinanced tranche is tested against the same lock-up threshold, with
        # the same tolerance, in each year it is serviced. Cash it traps is released by the
        # same cure as any trapped cash: the next year that is not locked.
        refinance_coverage = _refinance_coverage_for_row(
            index, row_period_map, refinance_coverage_by_period
        )
        refinance_locked = bool(
            refinance_coverage is not None
            and distribution_config.min_dscr_threshold > 0.0
            and refinance_coverage
            < distribution_config.min_dscr_threshold - _DSCR_LOCKUP_EPS
        )
        forward_dscr = forward_dscrs[index]
        forward_locked = bool(
            forward_dscr is not None
            and distribution_config.min_dscr_threshold > 0.0
            and forward_dscr < distribution_config.min_dscr_threshold - _DSCR_LOCKUP_EPS
        )
        breached = scheduled_locked or refinance_locked or forward_locked
        # #1400: a breach starts (or restarts) a lock-up; it ends after
        # ``lockup_cure_periods`` consecutive years that pass every test. With the default
        # of one, the first passing year releases it, as before #1400.
        cure_pending = False
        if breached:
            in_lockup = True
            cure_passes = 0
        elif in_lockup:
            cure_passes += 1
            if cure_passes >= lockup_cure_periods:
                in_lockup = False
                cure_passes = 0
            else:
                cure_pending = True
        covenant_locked = breached or cure_pending

        # Dividend WHT applies only to positive distributions actually paid to the sponsor
        # (the two non-distributing branches below are a lockup or a cash call -> no WHT).
        dividend_wht = 0.0
        if covenant_locked:
            # No positive distribution while locked; the trapped cash is carried (not lost)
            # and released once the covenant cures. A balloon shortfall is still a cash call.
            equity_distribution = min(0.0, cash_for_equity)
            trapped = max(0.0, cash_for_equity)
            locked_cash_balance += trapped
            retained_cash = trapped
        elif cash_for_equity < 0.0:
            equity_distribution = (
                cash_for_equity  # sponsor cash call to fund the balloon
            )
            retained_cash = 0.0
        else:
            # Unlocked: release any lockup-trapped cash now that the covenant has cured.
            available = cash_for_equity + locked_cash_balance
            locked_cash_balance = 0.0
            gross_distribution = available * sweep
            holdback_amount = gross_distribution * holdback
            # Pre-WHT distribution to the sponsor; the WHT is withheld from this and remitted
            # to the tax authority (it leaves the SPV, so it is NOT part of retained cash).
            distribution_pre_wht = max(0.0, gross_distribution - holdback_amount)
            dividend_wht = distribution_pre_wht * div_wht_rate
            equity_distribution = distribution_pre_wht - dividend_wht
            # Un-swept + held-back cash is retained in the SPV and released at project end —
            # measured against the PRE-WHT distribution (the WHT is paid out, not retained).
            retained_cash = available - distribution_pre_wht
            retained_balance += retained_cash

        # The sponsor cure is new equity paid IN this year, on top of whatever the branch
        # above decided about distributions (a cured year is usually also covenant-locked).
        equity_distribution -= sponsor_cure

        # debt_outstanding_series is period-indexed (construction + bridge + operating);
        # resolve via annual_row_debt_period_map when present so operating rows read
        # their own period rather than three periods earlier (#1506).
        outstanding_idx = index
        if index < len(row_period_map) and isinstance(row_period_map[index], Mapping):
            mapped_period = row_period_map[index].get("debt_period")
            if mapped_period is not None:
                outstanding_idx = int(mapped_period)
        debt_outstanding = (
            _as_float(debt_outstanding_series[outstanding_idx])
            if 0 <= outstanding_idx < len(debt_outstanding_series)
            else None
        )

        mmra_fields: Dict[str, Any] = (
            {
                "mmra_spend_usd": mmra_spend,
                "mmra_spend_from_reserve_usd": mmra_from_reserve,
                "mmra_spend_from_cash_usd": mmra_from_cash,
                "mmra_spend_from_spv_cash_usd": mmra_from_spv_cash,
                "mmra_contribution_usd": mmra_contribution,
                "mmra_release_usd": mmra_release,
                "mmra_balance_usd": mmra_balance,
            }
            if uses_mmra
            else {}
        )
        lc_fields: Dict[str, Any] = (
            {
                "dsra_lc_amount_usd": lc_amount,
                "dsra_lc_fee_usd": lc_fee,
                "dsra_lc_draw_usd": lc_draw,
                "dsra_lc_reimbursed_usd": lc_reimbursed,
                "dsra_lc_drawn_balance_usd": lc_drawn_balance,
            }
            if uses_lc
            else {}
        )
        reserve_term_fields: Dict[str, Any] = (
            {
                "reserve_released_usd": reserve_released,
                "reserve_below_requirement_usd": max(
                    0.0, reserve_required - reserve_balance
                ),
            }
            if uses_reserve_terms
            else {}
        )
        lockup_fields: Dict[str, Any] = (
            {
                "forward_dscr": forward_dscr,
                "lockup_historical_breach": scheduled_locked,
                "lockup_forward_breach": forward_locked,
                "lockup_cure_pending": cure_pending,
            }
            if uses_lockup_terms
            else {}
        )
        schedule.append(
            {
                **mmra_fields,
                **lc_fields,
                **reserve_term_fields,
                **lockup_fields,
                "year": year,
                "cf_pre_debt_usd": cf_pre_debt,
                "debt_service_usd": debt_service,
                "wht_on_interest_usd": wht_cost,
                "wht_on_dividends_usd": dividend_wht,
                "cf_after_debt_usd": cf_after_debt,
                "debt_service_shortfall_usd": shortfall,
                "dsra_draw_usd": dsra_draw,
                "spv_cash_applied_usd": spv_cash_applied,
                "sponsor_cure_usd": sponsor_cure,
                "balloon_resolution_usd": balloon_resolution,
                "cash_available_for_balloon_usd": cash_available_for_balloon,
                "senior_fee_arrears_settled_usd": arrears_settled_now,
                "senior_fee_arrears_usd": arrears_owed,
                "dscr": dscr,
                "refinance_coverage": refinance_coverage,
                "refinance_tranche_locked": refinance_locked,
                "covenant_locked": covenant_locked,
                "reserve_required_usd": reserve_required,
                "reserve_funded_usd": reserve_funded,
                "reserve_balance_usd": reserve_balance,
                "retained_cash_usd": retained_cash,
                "equity_distribution_usd": equity_distribution,
                "terminal_release_usd": 0.0,
                "terminal_value_usd": 0.0,
                "terminal_value_net_of_tax_usd": 0.0,
                "terminal_value_wht_usd": 0.0,
                "debt_outstanding_usd": debt_outstanding,
            }
        )

    # Terminal release: at project end the DSRA is no longer needed and any cash still held
    # in the SPV (un-swept retentions, holdbacks, cash trapped by a terminal lockup) belongs
    # to the sponsor — release it all into the final distribution so it is not destroyed.
    # This is a discrete close-out event folded into the final period's distribution; the
    # per-row retained_cash_usd remains the within-year flow and is left untouched.
    if schedule:
        residual = reserve_balance + retained_balance + locked_cash_balance
        if uses_mmra and mmra_balance > 0.0:
            # Funding for an event that never fell due is the sponsor's cash.
            residual += mmra_balance
            schedule[-1]["mmra_release_usd"] += mmra_balance
            schedule[-1]["mmra_balance_usd"] = 0.0
        # Slice 1b: an LC draw still unreimbursed at the horizon is repaid from the cash
        # released here first; what that cash cannot repay is a final sponsor cash call.
        if uses_lc and lc_drawn_balance > 0.0:
            last = schedule[-1]
            from_residual = min(lc_drawn_balance, max(0.0, residual))
            residual -= from_residual
            cash_call = lc_drawn_balance - from_residual
            last["dsra_lc_reimbursed_usd"] += lc_drawn_balance
            last["dsra_lc_drawn_balance_usd"] = 0.0
            last["equity_distribution_usd"] -= cash_call
            lc_drawn_balance = 0.0
        # #1539: arrears still owed at the horizon are paid from the cash released here
        # before any of it reaches the sponsor; what it cannot pay is reported unpaid.
        last = schedule[-1]
        owed = engine_arrears - arrears_settled
        terminal_settled = min(max(0.0, owed), max(0.0, residual))
        if terminal_settled > 0.0:
            residual -= terminal_settled
            arrears_settled += terminal_settled
            last["senior_fee_arrears_settled_usd"] = (
                _as_float(last.get("senior_fee_arrears_settled_usd"), 0.0) or 0.0
            ) + terminal_settled
            last["senior_fee_arrears_usd"] = engine_arrears - arrears_settled
            last["reserve_balance_usd"] = 0.0
        unpaid = engine_arrears - arrears_settled
        if unpaid > 1e-9:
            logger.warning(
                "Equity distribution: senior fee of USD %.2f deferred by the cash sweep "
                "is still unpaid at the horizon. It is charged to no one, so it raises "
                "project NPV, equity NPV and PLCR against paying it (#1539).",
                unpaid,
            )
        if residual > 1e-9:
            last = schedule[-1]
            prior_dist = _as_float(last.get("equity_distribution_usd"), 0.0) or 0.0
            # The terminal release is cash distributed to the sponsor -> it bears dividend
            # WHT too; the sponsor receives the residual net (0.0 rate -> byte-identical).
            terminal_wht = residual * div_wht_rate
            net_residual = residual - terminal_wht
            last["equity_distribution_usd"] = prior_dist + net_residual
            last["terminal_release_usd"] = residual
            last["wht_on_dividends_usd"] = (
                _as_float(last.get("wht_on_dividends_usd"), 0.0) or 0.0
            ) + terminal_wht
            last["reserve_balance_usd"] = 0.0

    # #2960 (Owner ruling 2026-12-27): terminal_value_usd is a gross distribution subject to
    # div_wht_rate when dividend WHT is enabled, with terminal_value_net_of_tax_usd emitted
    # explicitly on the immediately following output field.
    if distribution_config.terminal_value_usd > 0.0 and schedule:
        last = schedule[-1]
        tv_gross = float(distribution_config.terminal_value_usd)
        tv_wht = tv_gross * div_wht_rate
        tv_net = tv_gross - tv_wht
        prior_dist = _as_float(last.get("equity_distribution_usd"), 0.0) or 0.0
        last["terminal_value_usd"] = tv_gross
        last["terminal_value_net_of_tax_usd"] = tv_net
        last["terminal_value_wht_usd"] = tv_wht
        last["wht_on_dividends_usd"] = (
            _as_float(last.get("wht_on_dividends_usd"), 0.0) or 0.0
        ) + tv_wht
        last["equity_distribution_usd"] = prior_dist + tv_net

    return schedule


def waterfall_sweep_cash(
    *,
    config: Mapping[str, Any],
    annual_rows: Sequence[Mapping[str, Any]],
    debt_result: Mapping[str, Any],
) -> Optional[List[Optional[float]]]:
    """The cash this waterfall holds for a cash sweep, PERIOD-indexed, before the fee.

    Owner ruling on #1736 (2026-11-15): one cash basis decides both the post-maturity
    sweep and the senior-fee deferral, and the debt engine and this waterfall agree on
    it. The basis is the cash the SPV actually has, which is this waterfall's: the
    year's cash after scheduled service and interest WHT, on the equity-facing rows
    (the tax the SPV pays, every deduction taken), plus the cash it holds at the start
    of the year (the reserve, cash a lockup trapped, and retentions). The rows are net
    of the senior fee the engine paid, so that fee is added back: the engine pays the
    fee first from this cash, then the balloon.

    Returns ``None`` unless ``debt_result`` is a ``cash_sweep`` whose balloon path
    governs a period. Otherwise a list on the debt timeline with a figure for each
    governed period that maps to an annual row and ``None`` elsewhere, which the
    engine reads as "keep the sizing-basis CFADS" (``plan_debt(sweep_cash_usd=...)``).
    The pipeline iterates the two to a fixed point.
    """
    if debt_result.get("balloon_treatment") != "cash_sweep":
        return None
    # A cash sweep's carried-fee series is None exactly where its path does not govern.
    deferred = list(debt_result.get("senior_fee_deferred_usd") or [])
    governed = [period for period, value in enumerate(deferred) if value is not None]
    if not governed or not annual_rows:
        return None
    schedule = build_equity_distribution_schedule(
        annual_rows=annual_rows,
        debt_result=debt_result,
        distribution_config=_build_distribution_config(config),
    )
    row_of_period: Dict[int, int] = {}
    for mapping in debt_result.get("annual_row_debt_period_map") or []:
        try:
            row_of_period[int(mapping["debt_period"])] = int(
                mapping["annual_row_index"]
            )
        except (KeyError, TypeError, ValueError):
            continue
    fee_paid = list(debt_result.get("senior_fee_usd") or [])
    sweep_cash: List[Optional[float]] = [None] * len(deferred)
    for period in governed:
        row_index = row_of_period.get(period)
        if row_index is None or not 0 <= row_index < len(schedule):
            continue
        fee = _as_float(fee_paid[period], 0.0) if period < len(fee_paid) else 0.0
        sweep_cash[period] = float(
            schedule[row_index]["cash_available_for_balloon_usd"]
        ) + float(fee or 0.0)
    return sweep_cash


def calculate_equity_distribution_from_pipeline(
    *,
    config: Mapping[str, Any],
    annual_rows: Sequence[Mapping[str, Any]],
    debt_result: Mapping[str, Any],
    kpis: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Calculate equity distribution from canonical v14 pipeline payload."""
    del kpis

    distribution_config = _build_distribution_config(config)
    if not distribution_config.enabled:
        return {
            "success": True,
            "status": "disabled",
            "scenario_name": distribution_config.scenario_name,
            "equity_summary": {},
            "annual_distributions": [],
            "metadata": {"computed_from": "canonical_v14_pipeline"},
        }

    if not annual_rows:
        return {
            "success": False,
            "status": "failed",
            "scenario_name": distribution_config.scenario_name,
            "error": "annual_rows is empty; cannot compute equity distributions",
            "equity_summary": {},
            "annual_distributions": [],
            "metadata": {"computed_from": "canonical_v14_pipeline"},
        }

    equity_investment, investment_source = _derive_equity_investment_usd(
        config=config,
        debt_result=debt_result,
        distribution_config=distribution_config,
    )
    if equity_investment is None or equity_investment <= 0.0:
        return {
            "success": False,
            "status": "failed",
            "scenario_name": distribution_config.scenario_name,
            "error": "equity investment could not be derived from config and debt_result",
            "equity_summary": {},
            "annual_distributions": [],
            "metadata": {
                "computed_from": "canonical_v14_pipeline",
                "equity_investment_source": investment_source,
            },
        }

    annual_distributions = build_equity_distribution_schedule(
        annual_rows=annual_rows,
        debt_result=debt_result,
        distribution_config=distribution_config,
    )

    distribution_values = [
        float(row["equity_distribution_usd"]) for row in annual_distributions
    ]

    # Match the PROJECT IRR/NPV convention (finance.irr / analytics.core.metrics): capex AND
    # equity are committed at FINANCIAL CLOSE (construction start), and operating cash is
    # discounted AFTER the build. annual_rows are operating years only (no construction zeros),
    # so prepend construction_years zeros to the equity return vector — otherwise the equity
    # timeline LEADS the project timeline by construction_years, crediting the first operating
    # distribution at t=1 instead of t=construction_years+1 (round-3 re-audit fix). Sourced
    # from the same debt_result['construction_years'] metrics.py uses, so the two IRRs of one
    # project share a single timeline.
    construction_years = int(debt_result.get("construction_years", 0) or 0)
    if construction_years == 0:
        # Mirror analytics.core.metrics' project-IRR sourcing: when debt_result omits the
        # key (partial/stubbed callers of this public API), fall back to the config so the
        # equity timeline matches what the project IRR would use for the same project.
        construction_years = int(
            _as_float(_lookup_case_insensitive(config, "construction_years"), 0.0)
            or 0.0
        )
    cashflows = (
        [-float(equity_investment)] + [0.0] * construction_years + distribution_values
    )

    equity_irr = calculate_equity_irr(cashflows)
    # #2697: a scenario that states no equity rate has no equity NPV.
    equity_npv = (
        None
        if distribution_config.discount_rate is None
        else calculate_equity_npv(
            cashflows, discount_rate=distribution_config.discount_rate
        )
    )
    # #1456 (owner decision 2026-11-01: rank on NPV, caveat the IRR): when equity is
    # called back after distributions (e.g. a refinanced tail serviced from equity), the
    # series changes sign more than once and the IRR can rank alternatives backwards.
    # The IRR is still reported; the count and the flag below are its caveat.
    # The flag is the helper's own predicate, so the summary and any direct caller agree:
    # it is False both for more than one sign change and for none (no IRR exists, #1522).
    # The warning is about multiple roots, so it fires only for more than one.
    sign_changes = count_cashflow_sign_changes(cashflows)
    irr_ranks_reliably = equity_irr_ranks_reliably(cashflows)
    if sign_changes > 1:
        logger.warning(
            "Equity cashflows for %r change sign %d times; equity IRR (%s) may have "
            "several roots or be dominated by late equity calls, and can rank options "
            "in the opposite order to equity NPV. Rank on equity_npv (#1456).",
            distribution_config.scenario_name,
            sign_changes,
            "undefined" if equity_irr is None else f"{equity_irr:.4%}",
        )
    total_distributed = float(sum(distribution_values))
    equity_multiple = (
        total_distributed / float(equity_investment) if equity_investment > 0 else None
    )
    moic = calculate_moic(
        cumulative_distributions=total_distributed,
        current_nav=0.0,
        total_invested=float(equity_investment),
    )
    # Payback is measured from FINANCIAL CLOSE, matching the equity IRR/NPV above: the
    # construction_years zeros precede the operating distributions so the cumulative-recovery
    # crossing lands at the true year-from-close (was operating-year-only, understating
    # payback by construction_years and disagreeing with the lagged IRR it sits beside).
    # cash_on_cash / MOIC / equity_multiple are ratios (timeline-invariant) and stay on
    # distribution_values.
    payback = calculate_payback_period(
        [0.0] * construction_years + distribution_values, float(equity_investment)
    )
    cash_on_cash = calculate_cash_on_cash(distribution_values, float(equity_investment))
    average_cash_on_cash = (
        float(sum(cash_on_cash) / len(cash_on_cash)) if cash_on_cash else 0.0
    )

    covenant_locked_years = sum(
        1 for row in annual_distributions if bool(row.get("covenant_locked"))
    )
    # #1400 slice 2b: published only when the scenario declares a reserve.
    mmra_summary: Dict[str, Any] = (
        {
            "mmra_funding_years": distribution_config.mmra_funding_years,
            "total_mmra_spend_usd": float(
                sum(row["mmra_spend_usd"] for row in annual_distributions)
            ),
            "total_mmra_spend_from_cash_usd": float(
                sum(row["mmra_spend_from_cash_usd"] for row in annual_distributions)
            ),
            "total_mmra_contribution_usd": float(
                sum(row["mmra_contribution_usd"] for row in annual_distributions)
            ),
        }
        if distribution_config.mmra_events
        else {}
    )
    # #1400 slice 2a: the lock-up terms are published only when the scenario declares
    # terms other than the defaults, so a default run's summary is unchanged.
    lockup_summary: Dict[str, Any] = (
        {
            "lockup_tests": list(distribution_config.lockup_tests),
            "lockup_cure_periods": distribution_config.lockup_cure_periods,
            "lockup_cure_pending_years": sum(
                1 for row in annual_distributions if row.get("lockup_cure_pending")
            ),
        }
        if (
            tuple(distribution_config.lockup_tests) != DEFAULT_LOCKUP_TESTS
            or distribution_config.lockup_cure_periods != DEFAULT_LOCKUP_CURE_PERIODS
        )
        else {}
    )
    # P2-F3-01 (#1398): disclose every debt-service shortfall and how it was funded.
    debt_service_shortfall_years = sum(
        1
        for row in annual_distributions
        if float(row.get("debt_service_shortfall_usd") or 0.0) > 0.0
    )
    status = "defaulted" if investment_source == "defaulted" else "computed"

    return {
        "success": True,
        "status": status,
        "scenario_name": distribution_config.scenario_name,
        "equity_cashflows_usd": cashflows,
        "annual_distributions": annual_distributions,
        "equity_summary": {
            "equity_investment_usd": float(equity_investment),
            "equity_investment_source": investment_source,
            "total_equity_distributed_usd": total_distributed,
            "total_wht_on_dividends_usd": float(
                sum(row["wht_on_dividends_usd"] for row in annual_distributions)
            ),
            "terminal_value_usd": float(
                sum(row["terminal_value_usd"] for row in annual_distributions)
            ),
            "terminal_value_net_of_tax_usd": float(
                sum(
                    row["terminal_value_net_of_tax_usd"] for row in annual_distributions
                )
            ),
            "terminal_value_wht_usd": float(
                sum(row["terminal_value_wht_usd"] for row in annual_distributions)
            ),
            "equity_irr": equity_irr,
            "equity_irr_pct": equity_irr * 100.0 if equity_irr is not None else None,
            "equity_npv": equity_npv,
            "equity_cashflow_sign_changes": sign_changes,
            "equity_irr_ranks_reliably": irr_ranks_reliably,
            "equity_multiple": equity_multiple,
            "moic": moic,
            "payback_period_years": payback,
            "annual_cash_on_cash": cash_on_cash,
            "average_cash_on_cash": average_cash_on_cash,
            "covenant_locked_years": covenant_locked_years,
            **mmra_summary,
            **lockup_summary,
            "debt_service_shortfall_years": debt_service_shortfall_years,
            "total_debt_service_shortfall_usd": float(
                sum(row["debt_service_shortfall_usd"] for row in annual_distributions)
            ),
            "total_dsra_draw_usd": float(
                sum(row["dsra_draw_usd"] for row in annual_distributions)
            ),
            "total_spv_cash_applied_usd": float(
                sum(row["spv_cash_applied_usd"] for row in annual_distributions)
            ),
            "total_sponsor_cure_usd": float(
                sum(row["sponsor_cure_usd"] for row in annual_distributions)
            ),
            # #1539: senior-fee arrears this waterfall settled ahead of equity, and any
            # still unpaid at the horizon (charged to no one).
            "total_senior_fee_arrears_settled_usd": float(
                sum(
                    row["senior_fee_arrears_settled_usd"]
                    for row in annual_distributions
                )
            ),
            "senior_fee_unpaid_at_horizon_usd": float(
                annual_distributions[-1]["senior_fee_arrears_usd"]
                if annual_distributions
                else 0.0
            ),
            "min_dscr_threshold": distribution_config.min_dscr_threshold,
            "min_reserve_months": distribution_config.min_reserve_months,
            # #920 DOM-1: these months size the reserve this waterfall builds from
            # operating cash, so their provenance is published here, beside them.
            "min_reserve_months_source": (
                distribution_config.min_reserve_months_source or "set_on_config_object"
            ),
            "min_reserve_months_basis": (
                distribution_config.min_reserve_months_basis or DSRA_TARGET_BASIS
            ),
            # #1399: published only when the terms differ from the defaults, so a default
            # run's summary is unchanged.
            **(
                {
                    "dsra_top_up_years": distribution_config.dsra_top_up_years,
                    "dsra_release": distribution_config.dsra_release,
                    "dsra_below_requirement_years": sum(
                        1
                        for row in annual_distributions
                        if row["reserve_below_requirement_usd"] > _RESERVE_FULL_TOL_USD
                    ),
                }
                if distribution_config.uses_dsra_reserve_terms
                else {}
            ),
            **(
                {
                    "dsra_funding_form": "letter_of_credit",
                    "dsra_lc_fee_rate": distribution_config.dsra_lc_fee_rate,
                    "total_dsra_lc_fee_usd": float(
                        sum(row["dsra_lc_fee_usd"] for row in annual_distributions)
                    ),
                    "total_dsra_lc_draw_usd": float(
                        sum(row["dsra_lc_draw_usd"] for row in annual_distributions)
                    ),
                    "total_dsra_lc_reimbursed_usd": float(
                        sum(
                            row["dsra_lc_reimbursed_usd"]
                            for row in annual_distributions
                        )
                    ),
                }
                if distribution_config.dsra_funding_form == "letter_of_credit"
                else {}
            ),
        },
        "metadata": {
            "computed_from": "canonical_v14_pipeline",
            "kpi_status": status,
            "distribution_sweep_pct": distribution_config.distribution_sweep_pct,
            "holdback_pct": distribution_config.holdback_pct,
            "discount_rate": distribution_config.discount_rate,
            "discount_rate_source": (
                distribution_config.discount_rate_source or "set_on_config_object"
            ),
        },
    }


__all__ = [
    "EquityDistributionConfig",
    "build_equity_distribution_schedule",
    "calculate_equity_distribution_from_pipeline",
    "LOCKUP_TESTS",
    "resolve_equity_discount_rate",
    "resolve_equity_lockup_terms",
    "resolve_equity_min_dscr_threshold",
    "resolve_mmra_terms",
    "resolve_equity_min_reserve_months",
    "waterfall_sweep_cash",
]
