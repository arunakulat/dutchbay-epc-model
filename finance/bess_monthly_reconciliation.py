"""Monthly BESS physical-to-commercial reconciliation and quarterly CFADS rollups (#2876).

Bridges annual :mod:`finance.bess_revenue` contracts to 12 calendar months and 4 quarters
while enforcing exact annual cashflow conservation (``< 1e-6 LKR``):

- **Availability capacity charge** (and synthetic annual settlements) accrue by calendar
  day weights (``"time_accrued"``).
- **Night-peak energy revenue** (``energy_tariff`` or the night-peak leg of
  ``capacity_charge_plus_night_peak``) splits by seasonal ``monthly_dispatch_weights``
  when supplied (``"computed_seasonal"``), or calendar day weights otherwise.
- **Standby auxiliary & converter idle-loss cost** allocates by day weights (or explicit
  ``monthly_standby_hours`` when supplied).
- **Mid-life augmentation capex** lands in the exact declared ``augmentation_month``
  rather than smearing across all 12 months.
- **Availability liquidated damages (LDs)** trigger only in months where declared
  availability falls below ``availability_guarantee_pct``.

No lender or covenant reliance is granted; every pack carries ``HOLD_UNION`` and
``lender_reliance_granted=False``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence, Tuple

import numpy as np
import yaml
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from analytics.run_identity import HOLD_UNION

from .bess_revenue import (
    _capacity_charge_annual_lkr,
    _night_peak_annual_lkr,
    availability_ld_deduction_fraction,
    bess_augmentation_capex_lkr_for_year,
    bess_revenue_lkr_for_year,
    bess_rte_for_year,
    bess_standby_cost_lkr_for_year,
    mdsc_soh_for_year,
)
from .tariff_indexation import OmIndexation

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULTS_PATH = (
    _REPO_ROOT / "config" / "bess_revenue" / "monthly_reconciliation_defaults.yaml"
)
_ZERO = 0.0  # arch01: mathematical zero boundary
_ONE = 1.0  # arch01: multiplicative identity / normalized weight sum
_REL_CONSERVATION_TOL = 1e-9  # arch01: IEEE-754 relative conservation scaling factor


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(
                f"Duplicate YAML key in BESS monthly reconciliation defaults: {key!r}"
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


@dataclass(frozen=True)
class _ReconciliationDefaults:
    months_per_year: int
    quarters_per_year: int
    months_per_quarter: int
    days_per_year: int
    days_in_calendar_month: Tuple[int, ...]
    default_augmentation_month: int
    weight_sum_tolerance: float
    conservation_tolerance_lkr: float
    energy_balance_tolerance_mwh: float
    pct_scale: float
    kw_per_mw: float
    kwh_per_mwh: float
    default_availability_guarantee_pct: float
    default_ld_penalty_multiplier: float


def _load_defaults(path: Path = _DEFAULTS_PATH) -> _ReconciliationDefaults:
    raw = yaml.load(
        path.read_text(encoding="utf-8"), Loader=_UniqueSafeLoader
    )  # nosec B506
    if not isinstance(raw, Mapping):
        raise ValueError("BESS monthly reconciliation defaults YAML must be a mapping")
    if raw.get("schema_id") != "dutchbay.bess.monthly_reconciliation_defaults.v1":
        raise ValueError(
            f"Unsupported BESS monthly reconciliation schema_id: {raw.get('schema_id')!r}"
        )
    days = tuple(int(v) for v in raw["days_in_calendar_month"])
    return _ReconciliationDefaults(
        months_per_year=int(raw["months_per_year"]),
        quarters_per_year=int(raw["quarters_per_year"]),
        months_per_quarter=int(raw["months_per_quarter"]),
        days_per_year=int(raw["days_per_year"]),
        days_in_calendar_month=days,
        default_augmentation_month=int(raw["default_augmentation_month"]),
        weight_sum_tolerance=float(raw["weight_sum_tolerance"]),
        conservation_tolerance_lkr=float(raw["conservation_tolerance_lkr"]),
        energy_balance_tolerance_mwh=float(raw["energy_balance_tolerance_mwh"]),
        pct_scale=float(raw["pct_scale"]),
        kw_per_mw=float(raw["kw_per_mw"]),
        kwh_per_mwh=float(raw["kwh_per_mwh"]),
        default_availability_guarantee_pct=float(
            raw["default_availability_guarantee_pct"]
        ),
        default_ld_penalty_multiplier=float(raw["default_ld_penalty_multiplier"]),
    )


_DEFAULTS = _load_defaults()
_DAY_WEIGHTS: Tuple[float, ...] = tuple(
    d / float(_DEFAULTS.days_per_year) for d in _DEFAULTS.days_in_calendar_month
)
_STD_HOURS_PER_YEAR: float = float(_DEFAULTS.days_per_year) * (
    24.0  # arch01: hours in a calendar day
)


def _split_conserved(value: float, weights: Sequence[float]) -> List[float]:
    parts = [value * w for w in weights]
    pos_indices = [i for i, w in enumerate(weights) if w > _ZERO]
    if not pos_indices:
        return [_ZERO] * len(weights)
    last = pos_indices[-1]
    parts[last] = _ZERO
    parts[last] = value - math.fsum(parts)
    return parts


def _require_real_number(value: Any, field_name: str) -> float:
    """Validate that ``value`` is a finite real scalar (rejecting booleans)."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"{field_name} must be a finite real number; got {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field_name} must be a finite real number; got {value!r}")
    return result


def _validate_twelve_weights(
    weights: Sequence[float], field_name: str
) -> Tuple[float, ...]:
    if len(weights) != _DEFAULTS.months_per_year:
        raise ValueError(
            f"{field_name} must have length {_DEFAULTS.months_per_year}; "
            f"got {len(weights)}"
        )
    out: list[float] = []
    for idx, raw_val in enumerate(weights):
        val = _require_real_number(raw_val, f"{field_name}[{idx}]")
        if val < _ZERO:
            raise ValueError(
                f"{field_name}[{idx}] must be finite and non-negative; got {raw_val!r}"
            )
        out.append(val)
    total = math.fsum(out)
    if abs(total - _ONE) > _DEFAULTS.weight_sum_tolerance:
        raise ValueError(
            f"{field_name} must sum to 1.0 (tolerance {_DEFAULTS.weight_sum_tolerance}); "
            f"got {total!r}"
        )
    return tuple(out)


def _validate_twelve_non_negative(
    values: Sequence[float], field_name: str
) -> Tuple[float, ...]:
    if len(values) != _DEFAULTS.months_per_year:
        raise ValueError(
            f"{field_name} must have length {_DEFAULTS.months_per_year}; "
            f"got {len(values)}"
        )
    out: list[float] = []
    for idx, raw_val in enumerate(values):
        val = _require_real_number(raw_val, f"{field_name}[{idx}]")
        if val < _ZERO:
            raise ValueError(
                f"{field_name}[{idx}] must be finite and non-negative; got {raw_val!r}"
            )
        out.append(val)
    return tuple(out)


def _spec_has_aug_event_in_year(spec: Mapping[str, Any], year_index: int) -> bool:
    """Return True when ``spec`` declares an augmentation event in ``year_index``."""
    return any(
        int(event["year"]) - 1 == year_index
        for event in spec.get("augmentation_events") or []
    )


def _soh_excluding_events_from(
    spec: Mapping[str, Any],
    target_year_index: int,
    cutoff_year_index: int,
) -> float:
    """Evaluate SoH at ``target_year_index`` ignoring events at or after cutoff."""
    events = spec.get("augmentation_events") or []
    filtered_events = [
        event for event in events if int(event["year"]) - 1 < cutoff_year_index
    ]
    tmp_spec = dict(spec)
    if len(filtered_events) != len(events):
        tmp_spec["augmentation_events"] = filtered_events
    return mdsc_soh_for_year(tmp_spec, target_year_index)


def _monthly_soh_trajectory_for_spec(
    spec: Mapping[str, Any],
    year_index: int,
    aug_month: int,
) -> List[Tuple[float, float]]:
    """Return 12 continuous ``(soh_start, soh_end)`` pairs for one BESS spec."""
    mpy = _DEFAULTS.months_per_year
    if not _spec_has_aug_event_in_year(spec, year_index):
        soh_start_y = mdsc_soh_for_year(dict(spec), year_index)
        soh_end_y = _soh_excluding_events_from(spec, year_index + 1, year_index + 1)
        return [
            (
                soh_start_y + (soh_end_y - soh_start_y) * (idx / float(mpy)),
                soh_start_y + (soh_end_y - soh_start_y) * ((idx + 1) / float(mpy)),
            )
            for idx in range(mpy)
        ]

    # Augmentation year: pre-aug months fade continuously from the pre-aug trajectory;
    # aug_month steps to restored SoH; post-aug months fade continuously toward next year.
    soh_pre_aug_start = _soh_excluding_events_from(spec, year_index, year_index)
    soh_pre_aug_next = _soh_excluding_events_from(spec, year_index + 1, year_index)
    soh_restored = mdsc_soh_for_year(dict(spec), year_index)
    soh_post_aug_next = _soh_excluding_events_from(spec, year_index + 1, year_index + 1)
    aug_idx = aug_month - 1
    soh_at_aug = soh_pre_aug_start + (soh_pre_aug_next - soh_pre_aug_start) * (
        aug_idx / float(mpy)
    )
    post_months = mpy - aug_month
    pairs: List[Tuple[float, float]] = []
    for idx in range(mpy):
        if idx < aug_idx:
            s_m = soh_pre_aug_start + (soh_pre_aug_next - soh_pre_aug_start) * (
                idx / float(mpy)
            )
            e_m = soh_pre_aug_start + (soh_pre_aug_next - soh_pre_aug_start) * (
                (idx + 1) / float(mpy)
            )
        elif idx == aug_idx:
            s_m = soh_at_aug
            e_m = soh_restored
        else:
            j = idx - (aug_idx + 1)
            s_m = soh_restored + (soh_post_aug_next - soh_restored) * (
                j / float(post_months)
            )
            e_m = soh_restored + (soh_post_aug_next - soh_restored) * (
                (j + 1) / float(post_months)
            )
        pairs.append((s_m, e_m))
    return pairs


def _validate_twelve_pct(values: Sequence[float], field_name: str) -> Tuple[float, ...]:
    checked = _validate_twelve_non_negative(values, field_name)
    for idx, val in enumerate(checked):
        if val > _DEFAULTS.pct_scale:
            raise ValueError(
                f"{field_name}[{idx}] must be within [0, {_DEFAULTS.pct_scale}]; "
                f"got {val!r}"
            )
    return checked


class MonthlyBessPhysicalRecord(BaseModel):
    """Physical energy, cycle, SoH, and efficiency record for one calendar month."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    year_index: int
    month: int
    days_in_month: int
    charge_mwh: float
    discharge_mwh: float
    standby_aux_mwh: float
    curtailed_mwh: float
    efc_month: float
    soh_start: float
    soh_end: float
    effective_rte: float
    is_augmentation_month: bool = False

    @field_validator("year_index")
    @classmethod
    def _check_year_index(cls, value: int) -> int:
        if isinstance(value, (bool, np.bool_)) or value < 0:
            raise ValueError(
                f"year_index must be a non-negative integer; got {value!r}"
            )
        return value

    @field_validator("month")
    @classmethod
    def _check_month(cls, value: int) -> int:
        if isinstance(value, (bool, np.bool_)) or not (
            1 <= value <= _DEFAULTS.months_per_year
        ):
            raise ValueError(
                f"month must be within 1..{_DEFAULTS.months_per_year}; got {value!r}"
            )
        return value

    @field_validator(
        "charge_mwh",
        "discharge_mwh",
        "standby_aux_mwh",
        "curtailed_mwh",
        "efc_month",
    )
    @classmethod
    def _check_non_negative_finite(cls, value: float, info: Any) -> float:
        if not math.isfinite(value) or value < _ZERO:
            raise ValueError(
                f"{info.field_name} must be finite and non-negative; got {value!r}"
            )
        return float(value)

    @field_validator("soh_start", "soh_end", "effective_rte")
    @classmethod
    def _check_unit_bound(cls, value: float, info: Any) -> float:
        if not math.isfinite(value) or not (_ZERO <= value <= _ONE):
            raise ValueError(
                f"{info.field_name} must be finite and within [0, 1]; got {value!r}"
            )
        return float(value)

    @model_validator(mode="after")
    def _check_physical_balance(self) -> MonthlyBessPhysicalRecord:
        max_discharge = self.charge_mwh * self.effective_rte
        if self.discharge_mwh > max_discharge + _DEFAULTS.energy_balance_tolerance_mwh:
            raise ValueError(
                f"discharge_mwh ({self.discharge_mwh}) exceeds charge_mwh * "
                f"effective_rte ({max_discharge}) beyond tolerance"
            )
        if (
            not self.is_augmentation_month
            and self.soh_end > self.soh_start + _DEFAULTS.weight_sum_tolerance
        ):
            raise ValueError(
                f"soh_end ({self.soh_end}) exceeds soh_start ({self.soh_start}) "
                "outside an augmentation month"
            )
        return self


class MonthlyBessCommercialRecord(BaseModel):
    """Commercial cashflow line items (LKR) for one calendar month."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    year_index: int
    month: int
    capacity_charge_lkr: float
    night_peak_revenue_lkr: float
    availability_ld_lkr: float
    total_bess_revenue_lkr: float
    standby_cost_lkr: float
    bess_om_lkr: float
    augmentation_capex_lkr: float
    net_bess_cfads_lkr: float
    calculation_basis: Literal["computed_seasonal", "time_accrued"]

    @model_validator(mode="after")
    def _check_commercial_invariants(self) -> MonthlyBessCommercialRecord:
        if (
            isinstance(self.year_index, (bool, np.bool_))
            or not isinstance(self.year_index, int)
            or self.year_index < 0
        ):
            raise ValueError(
                f"year_index must be a non-negative integer; got {self.year_index!r}"
            )
        if (
            isinstance(self.month, (bool, np.bool_))
            or not isinstance(self.month, int)
            or not (1 <= self.month <= _DEFAULTS.months_per_year)
        ):
            raise ValueError(
                f"month must be an integer within 1..{_DEFAULTS.months_per_year}; "
                f"got {self.month!r}"
            )
        for field_name in (
            "capacity_charge_lkr",
            "night_peak_revenue_lkr",
            "availability_ld_lkr",
            "total_bess_revenue_lkr",
            "standby_cost_lkr",
            "bess_om_lkr",
            "augmentation_capex_lkr",
            "net_bess_cfads_lkr",
        ):
            val = getattr(self, field_name)
            if not math.isfinite(val):
                raise ValueError(f"{field_name} must be finite; got {val!r}")
        for field_name in (
            "availability_ld_lkr",
            "standby_cost_lkr",
            "bess_om_lkr",
            "augmentation_capex_lkr",
        ):
            val = getattr(self, field_name)
            if val < _ZERO:
                raise ValueError(f"{field_name} must be non-negative; got {val!r}")
        if (
            self.availability_ld_lkr
            > self.total_bess_revenue_lkr + _DEFAULTS.conservation_tolerance_lkr
        ):
            raise ValueError(
                f"availability_ld_lkr ({self.availability_ld_lkr}) exceeds "
                f"total_bess_revenue_lkr ({self.total_bess_revenue_lkr}) beyond tolerance"
            )
        return self


class QuarterlyBessCfadsSummary(BaseModel):
    """Quarterly rollup of physical metrics, commercial cashflows, and trough month."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    year_index: int
    quarter: int
    months: Tuple[int, int, int]
    charge_mwh: float
    discharge_mwh: float
    standby_aux_mwh: float
    curtailed_mwh: float
    efc_quarter: float
    capacity_charge_lkr: float
    night_peak_revenue_lkr: float
    availability_ld_lkr: float
    total_bess_revenue_lkr: float
    standby_cost_lkr: float
    bess_om_lkr: float
    augmentation_capex_lkr: float
    net_bess_cfads_lkr: float
    min_monthly_net_cfads_lkr: float


class AnnualBessReconciliationPack(BaseModel):
    """Reconciled 12-month + 4-quarter BESS pack verified against annual engine totals."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_id: Literal["dutchbay.bess.monthly_reconciliation.v1"] = (
        "dutchbay.bess.monthly_reconciliation.v1"
    )
    year_index: int
    augmentation_month: int
    monthly_dispatch_weights: Tuple[float, ...]
    physical: Tuple[MonthlyBessPhysicalRecord, ...]
    commercial: Tuple[MonthlyBessCommercialRecord, ...]
    quarterly: Tuple[QuarterlyBessCfadsSummary, ...]
    annual_bess_revenue_lkr: float
    annual_availability_ld_lkr: float
    annual_standby_cost_lkr: float
    annual_bess_om_lkr: float
    annual_augmentation_capex_lkr: float
    annual_net_bess_cfads_lkr: float
    revenue_conservation_err_lkr: float
    standby_conservation_err_lkr: float
    augmentation_conservation_err_lkr: float
    net_cfads_conservation_err_lkr: float
    surviving_holds: Tuple[str, ...] = HOLD_UNION
    lender_reliance_granted: Literal[False] = False


def reconcile_bess_year_monthly(
    bess_specs: Optional[List[Dict[str, Any]]],
    year_index: int,
    fx_rate_lkr_per_usd: float,
    *,
    monthly_dispatch_weights: Optional[Sequence[float]] = None,
    monthly_availability_pct: Optional[Sequence[float]] = None,
    monthly_bess_om_lkr: Optional[Sequence[float]] = None,
    monthly_standby_hours: Optional[Sequence[float]] = None,
    monthly_curtailed_mwh: Optional[Sequence[float]] = None,
    augmentation_month: Optional[int] = None,
    availability_guarantee_pct: Optional[float] = None,
    ld_penalty_multiplier: Optional[float] = None,
    scenario_tariff_lkr_per_kwh: float = _ZERO,
    om_indexation: Optional[OmIndexation] = None,
) -> AnnualBessReconciliationPack:
    """Build and verify a 12-month / 4-quarter BESS reconciliation pack for one year."""
    if (
        isinstance(year_index, (bool, np.bool_))
        or not isinstance(year_index, (int, np.integer))
        or int(year_index) < 0
    ):
        raise ValueError(
            f"year_index must be a non-negative integer; got {year_index!r}"
        )
    year_index_int = int(year_index)
    fx_val = _require_real_number(fx_rate_lkr_per_usd, "fx_rate_lkr_per_usd")
    if fx_val <= _ZERO:
        raise ValueError(
            f"fx_rate_lkr_per_usd must be finite and positive; got {fx_rate_lkr_per_usd!r}"
        )
    tariff_val = _require_real_number(
        scenario_tariff_lkr_per_kwh, "scenario_tariff_lkr_per_kwh"
    )
    if tariff_val < _ZERO:
        raise ValueError(
            "scenario_tariff_lkr_per_kwh must be finite and non-negative; "
            f"got {scenario_tariff_lkr_per_kwh!r}"
        )

    aug_month_raw = (
        _DEFAULTS.default_augmentation_month
        if augmentation_month is None
        else augmentation_month
    )
    if (
        isinstance(aug_month_raw, (bool, np.bool_))
        or not isinstance(aug_month_raw, (int, np.integer))
        or not (1 <= int(aug_month_raw) <= _DEFAULTS.months_per_year)
    ):
        raise ValueError(
            f"augmentation_month must be an integer in 1..{_DEFAULTS.months_per_year}; "
            f"got {aug_month_raw!r}"
        )
    aug_month = int(aug_month_raw)

    if monthly_dispatch_weights is not None:
        dispatch_w = _validate_twelve_weights(
            monthly_dispatch_weights, "monthly_dispatch_weights"
        )
        basis: Literal["computed_seasonal", "time_accrued"] = "computed_seasonal"
    else:
        dispatch_w = _DAY_WEIGHTS
        basis = "time_accrued"

    if monthly_availability_pct is not None:
        avail_pct = _validate_twelve_pct(
            monthly_availability_pct, "monthly_availability_pct"
        )
    else:
        avail_pct = None

    om_monthly = (
        _validate_twelve_non_negative(monthly_bess_om_lkr, "monthly_bess_om_lkr")
        if monthly_bess_om_lkr is not None
        else (_ZERO,) * _DEFAULTS.months_per_year
    )
    curtailed_monthly = (
        _validate_twelve_non_negative(monthly_curtailed_mwh, "monthly_curtailed_mwh")
        if monthly_curtailed_mwh is not None
        else (_ZERO,) * _DEFAULTS.months_per_year
    )

    if availability_guarantee_pct is None:
        guarantee_pct = _DEFAULTS.default_availability_guarantee_pct
    else:
        guarantee_pct = _require_real_number(
            availability_guarantee_pct, "availability_guarantee_pct"
        )
    if not (_ZERO < guarantee_pct <= _DEFAULTS.pct_scale):
        raise ValueError(
            f"availability_guarantee_pct must be within (0, {_DEFAULTS.pct_scale}]; "
            f"got {availability_guarantee_pct!r}"
        )

    if ld_penalty_multiplier is None:
        ld_mult = _DEFAULTS.default_ld_penalty_multiplier
    else:
        ld_mult = _require_real_number(ld_penalty_multiplier, "ld_penalty_multiplier")
    if ld_mult < _ZERO:
        raise ValueError(
            f"ld_penalty_multiplier must be finite and non-negative; got {ld_penalty_multiplier!r}"
        )

    # Canonical annual totals from finance.bess_revenue (single source of truth).
    annual_rev_ref = bess_revenue_lkr_for_year(
        bess_specs, year_index_int, om_indexation=om_indexation
    )
    annual_standby_ref = bess_standby_cost_lkr_for_year(
        bess_specs, year_index_int, scenario_tariff_lkr_per_kwh=tariff_val
    )
    annual_aug_ref = bess_augmentation_capex_lkr_for_year(
        bess_specs, year_index_int, fx_val
    )

    if monthly_standby_hours is not None:
        sb_hours = _validate_twelve_non_negative(
            monthly_standby_hours, "monthly_standby_hours"
        )
        sb_total_h = math.fsum(sb_hours)
        if sb_total_h <= _ZERO:
            if annual_standby_ref > _ZERO:
                raise ValueError(
                    "monthly_standby_hours sums to 0.0 while annual standby cost is "
                    f"positive ({annual_standby_ref:.2f} LKR); supply non-zero standby hours."
                )
            standby_w: Tuple[float, ...] = (_ZERO,) * _DEFAULTS.months_per_year
        else:
            standby_w = tuple(h / sb_total_h for h in sb_hours)
    else:
        standby_w = _DAY_WEIGHTS

    mpy = _DEFAULTS.months_per_year
    cap_annual_total = _ZERO
    np_annual_total = _ZERO
    annual_charge_total = _ZERO
    annual_discharge_total = _ZERO
    annual_standby_mwh_total = _ZERO
    annual_efc_total = _ZERO
    soh_start_num = [_ZERO] * mpy
    soh_end_num = [_ZERO] * mpy
    soh_weight_den = _ZERO
    rte_weight_num = _ZERO
    rte_weight_den = _ZERO
    has_aug_event = annual_aug_ref > _ZERO

    for spec in bess_specs or []:
        power_mw = float(spec.get("power_mw", _ZERO))
        energy_mwh = float(spec.get("energy_mwh", _ZERO))
        # Standby physical energy applies every operating year (matching cost helper).
        standby_kw = float(spec.get("standby_load_kw", _ZERO)) + (
            float(spec.get("converter_idle_loss_pct", _ZERO))
            * power_mw
            * _DEFAULTS.kw_per_mw
        )
        sb_hours_yr = float(spec.get("standby_hours_per_year", _STD_HOURS_PER_YEAR))
        if standby_kw > _ZERO and sb_hours_yr > _ZERO:
            annual_standby_mwh_total += (
                standby_kw * sb_hours_yr
            ) / _DEFAULTS.kwh_per_mwh

        if _spec_has_aug_event_in_year(spec, year_index_int):
            has_aug_event = True
        soh_y = mdsc_soh_for_year(spec, year_index_int)
        spec_soh_pairs = _monthly_soh_trajectory_for_spec(
            spec, year_index_int, aug_month
        )
        weight_e = energy_mwh if energy_mwh > _ZERO else _ONE
        for idx in range(mpy):
            soh_start_num[idx] += spec_soh_pairs[idx][0] * weight_e
            soh_end_num[idx] += spec_soh_pairs[idx][1] * weight_e
        soh_weight_den += weight_e

        contract_years = spec.get("contract_years")
        if contract_years is not None and year_index_int >= int(contract_years):
            continue

        if "synthetic_annual_settlement_lkr" in spec:
            cap_annual_total += float(
                spec["synthetic_annual_settlement_lkr"][year_index_int]
            )
            continue

        escalable = float(spec.get("escalable_om_lkr_per_kwh", _ZERO))
        uplift = (
            escalable * (om_indexation.index(year_index_int) - _ONE)
            if om_indexation is not None and escalable > _ZERO
            else _ZERO
        )
        model = spec["model"]
        if avail_pct is not None and model in (
            "capacity_charge",
            "energy_tariff",
            "capacity_charge_plus_night_peak",
        ):
            static_avail = float(spec.get("availability_factor", _ONE))
            if static_avail < _ONE:
                raise ValueError(
                    "monthly_availability_pct cannot be combined with static "
                    f"availability_factor={static_avail!r} < 1.0 on BESS model "
                    f"{model!r}; set availability_factor=1.0 to avoid double-charging "
                    "availability loss."
                )
        if model == "capacity_charge":
            cap_annual_total += _capacity_charge_annual_lkr(spec) * soh_y
        elif model == "energy_tariff":
            np_annual_total += (
                _night_peak_annual_lkr(
                    spec,
                    year_index=year_index_int,
                    tariff_uplift_lkr_per_kwh=uplift,
                    include_dod=False,
                )
                * soh_y
            )
            eff_rte = bess_rte_for_year(spec, year_index_int)
            cyc_yr = float(spec.get("cycles_per_year", _ZERO))
            avail_f = float(spec.get("availability_factor", _ONE))
            dis_mwh = energy_mwh * cyc_yr * soh_y * avail_f * eff_rte
            chg_mwh = dis_mwh / eff_rte if eff_rte > _ZERO else _ZERO
            annual_discharge_total += dis_mwh
            annual_charge_total += chg_mwh
            annual_efc_total += cyc_yr * avail_f
            rte_weight_num += eff_rte * chg_mwh
            rte_weight_den += chg_mwh
        elif model == "capacity_charge_plus_night_peak":
            cap_annual_total += _capacity_charge_annual_lkr(spec) * soh_y
            np_annual_total += (
                _night_peak_annual_lkr(
                    spec,
                    year_index=year_index_int,
                    tariff_uplift_lkr_per_kwh=uplift,
                    include_dod=True,
                )
                * soh_y
            )
            eff_rte = bess_rte_for_year(spec, year_index_int)
            dod = float(spec.get("depth_of_discharge", _ONE))
            cyc_yr = float(spec.get("cycles_per_year", _ZERO)) * dod
            avail_f = float(spec.get("availability_factor", _ONE))
            dis_mwh = energy_mwh * cyc_yr * soh_y * avail_f * eff_rte
            chg_mwh = dis_mwh / eff_rte if eff_rte > _ZERO else _ZERO
            annual_discharge_total += dis_mwh
            annual_charge_total += chg_mwh
            annual_efc_total += cyc_yr * avail_f
            rte_weight_num += eff_rte * chg_mwh
            rte_weight_den += chg_mwh
        elif model == "held":
            continue
        else:  # pragma: no cover - defensive guard against future models
            raise ValueError(f"Unsupported BESS revenue model: {model!r}")

    cap_monthly = _split_conserved(cap_annual_total, _DAY_WEIGHTS)
    np_monthly = _split_conserved(np_annual_total, dispatch_w)
    standby_monthly = _split_conserved(annual_standby_ref, standby_w)
    aug_monthly = [
        annual_aug_ref if (m + 1) == aug_month else _ZERO for m in range(mpy)
    ]

    charge_monthly = _split_conserved(annual_charge_total, dispatch_w)
    discharge_monthly = _split_conserved(annual_discharge_total, dispatch_w)
    standby_mwh_monthly = _split_conserved(annual_standby_mwh_total, standby_w)
    efc_monthly = _split_conserved(annual_efc_total, dispatch_w)

    eff_rte_year = (
        min(_ONE, max(_ZERO, rte_weight_num / rte_weight_den))
        if rte_weight_den > _ZERO
        else _ZERO
    )

    physical_records: list[MonthlyBessPhysicalRecord] = []
    commercial_records: list[MonthlyBessCommercialRecord] = []

    for idx in range(mpy):
        month_num = idx + 1
        is_aug = has_aug_event and (month_num == aug_month)
        if soh_weight_den > _ZERO:
            raw_s = min(_ONE, max(_ZERO, soh_start_num[idx] / soh_weight_den))
            raw_e = min(_ONE, max(_ZERO, soh_end_num[idx] / soh_weight_den))
        else:
            raw_s = _ONE
            raw_e = _ONE
        m_soh_start = physical_records[-1].soh_end if idx > 0 else raw_s
        m_soh_end = raw_e

        physical_records.append(
            MonthlyBessPhysicalRecord(
                year_index=year_index_int,
                month=month_num,
                days_in_month=_DEFAULTS.days_in_calendar_month[idx],
                charge_mwh=charge_monthly[idx],
                discharge_mwh=discharge_monthly[idx],
                standby_aux_mwh=standby_mwh_monthly[idx],
                curtailed_mwh=curtailed_monthly[idx],
                efc_month=efc_monthly[idx],
                soh_start=m_soh_start,
                soh_end=m_soh_end,
                effective_rte=eff_rte_year,
                is_augmentation_month=is_aug,
            )
        )

        tot_rev = cap_monthly[idx] + np_monthly[idx]
        if avail_pct is not None and avail_pct[idx] < guarantee_pct:
            ld_frac = availability_ld_deduction_fraction(
                avail_pct[idx],
                guarantee_pct=guarantee_pct,
                penalty_multiplier=ld_mult,
            )
            ld_lkr = tot_rev * ld_frac
        else:
            ld_lkr = _ZERO
        net_cfads = (
            tot_rev - ld_lkr - standby_monthly[idx] - om_monthly[idx] - aug_monthly[idx]
        )
        commercial_records.append(
            MonthlyBessCommercialRecord(
                year_index=year_index_int,
                month=month_num,
                capacity_charge_lkr=cap_monthly[idx],
                night_peak_revenue_lkr=np_monthly[idx],
                availability_ld_lkr=ld_lkr,
                total_bess_revenue_lkr=tot_rev,
                standby_cost_lkr=standby_monthly[idx],
                bess_om_lkr=om_monthly[idx],
                augmentation_capex_lkr=aug_monthly[idx],
                net_bess_cfads_lkr=net_cfads,
                calculation_basis=basis,
            )
        )

    quarterly_records: list[QuarterlyBessCfadsSummary] = []
    mpq = _DEFAULTS.months_per_quarter
    for q in range(_DEFAULTS.quarters_per_year):
        s_idx = q * mpq
        e_idx = s_idx + mpq
        p_slice = physical_records[s_idx:e_idx]
        c_slice = commercial_records[s_idx:e_idx]
        quarterly_records.append(
            QuarterlyBessCfadsSummary(
                year_index=year_index_int,
                quarter=q + 1,
                months=(s_idx + 1, s_idx + 2, s_idx + 3),
                charge_mwh=math.fsum(r.charge_mwh for r in p_slice),
                discharge_mwh=math.fsum(r.discharge_mwh for r in p_slice),
                standby_aux_mwh=math.fsum(r.standby_aux_mwh for r in p_slice),
                curtailed_mwh=math.fsum(r.curtailed_mwh for r in p_slice),
                efc_quarter=math.fsum(r.efc_month for r in p_slice),
                capacity_charge_lkr=math.fsum(r.capacity_charge_lkr for r in c_slice),
                night_peak_revenue_lkr=math.fsum(
                    r.night_peak_revenue_lkr for r in c_slice
                ),
                availability_ld_lkr=math.fsum(r.availability_ld_lkr for r in c_slice),
                total_bess_revenue_lkr=math.fsum(
                    r.total_bess_revenue_lkr for r in c_slice
                ),
                standby_cost_lkr=math.fsum(r.standby_cost_lkr for r in c_slice),
                bess_om_lkr=math.fsum(r.bess_om_lkr for r in c_slice),
                augmentation_capex_lkr=math.fsum(
                    r.augmentation_capex_lkr for r in c_slice
                ),
                net_bess_cfads_lkr=math.fsum(r.net_bess_cfads_lkr for r in c_slice),
                min_monthly_net_cfads_lkr=min(r.net_bess_cfads_lkr for r in c_slice),
            )
        )

    sum_rev = math.fsum(r.total_bess_revenue_lkr for r in commercial_records)
    sum_ld = math.fsum(r.availability_ld_lkr for r in commercial_records)
    sum_standby = math.fsum(r.standby_cost_lkr for r in commercial_records)
    sum_om = math.fsum(r.bess_om_lkr for r in commercial_records)
    sum_aug = math.fsum(r.augmentation_capex_lkr for r in commercial_records)
    sum_net = math.fsum(r.net_bess_cfads_lkr for r in commercial_records)
    expected_net = (
        annual_rev_ref - sum_ld - annual_standby_ref - sum_om - annual_aug_ref
    )

    rev_err = abs(sum_rev - annual_rev_ref)
    standby_err = abs(sum_standby - annual_standby_ref)
    aug_err = abs(sum_aug - annual_aug_ref)
    net_err = abs(sum_net - expected_net)

    base_tol = _DEFAULTS.conservation_tolerance_lkr
    for label, err, ref in (
        ("revenue", rev_err, annual_rev_ref),
        ("standby", standby_err, annual_standby_ref),
        ("augmentation", aug_err, annual_aug_ref),
        ("net_cfads", net_err, expected_net),
    ):
        tol = max(base_tol, _REL_CONSERVATION_TOL * abs(ref))
        if err >= tol:
            raise ValueError(
                f"Year {year_index_int}: monthly-to-annual BESS {label} conservation "
                f"error {err:.3e} LKR exceeds tolerance {tol:.3e} LKR"
            )

    return AnnualBessReconciliationPack(
        year_index=year_index_int,
        augmentation_month=aug_month,
        monthly_dispatch_weights=dispatch_w,
        physical=tuple(physical_records),
        commercial=tuple(commercial_records),
        quarterly=tuple(quarterly_records),
        annual_bess_revenue_lkr=annual_rev_ref,
        annual_availability_ld_lkr=sum_ld,
        annual_standby_cost_lkr=annual_standby_ref,
        annual_bess_om_lkr=sum_om,
        annual_augmentation_capex_lkr=annual_aug_ref,
        annual_net_bess_cfads_lkr=expected_net,
        revenue_conservation_err_lkr=rev_err,
        standby_conservation_err_lkr=standby_err,
        augmentation_conservation_err_lkr=aug_err,
        net_cfads_conservation_err_lkr=net_err,
    )


__all__ = [
    "AnnualBessReconciliationPack",
    "MonthlyBessCommercialRecord",
    "MonthlyBessPhysicalRecord",
    "QuarterlyBessCfadsSummary",
    "reconcile_bess_year_monthly",
]
