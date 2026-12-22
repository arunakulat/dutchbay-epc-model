"""Default-off multi-currency FX hedging and cross-currency swap cost schedule (#2652).

Evaluates periodic USD debt service translated into LKR under four explicit
instrument modes: ``unhedged``, ``forward``, ``cross_currency_swap``, and
``collar``. Periods beyond ``spec.hedge_tenor_years`` automatically revert to
an unhedged residual tail (``effective_hedge_ratio = 0.0``, zero spread fee).

Sign convention:
    ``net_fx_hedge_delta_lkr = total_translated_debt_service_lkr - unhedged_baseline_lkr``
    Negative values represent net hedge savings relative to spot depreciation;
    positive values represent net hedge cost.

Default-off and KPI-neutral: importing or calling this module never mutates
canonical v14 debt sizing, cashflow, IRR, DSCR, or NPV outputs.
``authenticated_lender_commitment``, ``finance_eligible``, and
``release_authorized`` remain strictly locked to ``False``. Callers gating
pipeline integration must check ``spec.enabled`` before invoking the evaluator.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, StrictInt, field_validator, model_validator

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "fx" / "hedging_schedule_defaults.yaml"
SCHEMA_ID: Literal["dutchbay.fx.hedging_schedule.v1"] = (
    "dutchbay.fx.hedging_schedule.v1"
)
DEFAULTS_SCHEMA_ID: Literal["dutchbay.fx.hedging_schedule_defaults.v1"] = (
    "dutchbay.fx.hedging_schedule_defaults.v1"
)
_MAX_YAML_BYTES = 65_536  # arch01: technical 64 KiB YAML safety cap

FxHedgeInstrument = Literal["unhedged", "forward", "cross_currency_swap", "collar"]
_VALID_INSTRUMENTS: tuple[FxHedgeInstrument, ...] = (
    "unhedged",
    "forward",
    "cross_currency_swap",
    "collar",
)


class FxHedgingScheduleError(ValueError):
    """Raised when FX hedging schedule evaluation fails validation or closure."""


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.nodes.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"duplicate key: {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def _check_finite_float(
    value: Any, *, field_name: str, positive: bool = False
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            f"{field_name} must be a finite number (bool/string rejected), got {value!r}"
        )
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{field_name} overflows float range: {value!r}") from exc
    if not math.isfinite(number):
        raise ValueError(f"{field_name} must be finite, got {value!r}")
    if positive and number <= 0.0:
        raise ValueError(f"{field_name} must be strictly positive, got {value!r}")
    if not positive and number < 0.0:
        raise ValueError(f"{field_name} must be non-negative, got {value!r}")
    return 0.0 if number == 0.0 else number


def _check_strict_bool(value: Any, *, field_name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field_name} must be a strict bool, got {value!r}")
    return value


def _check_locked_false(value: Any, *, field_name: str) -> Literal[False]:
    flag = _check_strict_bool(value, field_name=field_name)
    if flag is not False:
        raise ValueError(f"{field_name} must remain strictly False")
    return False


def _read_yaml_mapping(path: Path, *, label: str) -> dict[str, Any]:
    target = Path(path)
    if target.is_symlink():
        raise FxHedgingScheduleError(f"{label} must not be a symlink: {target}")
    if not target.is_file():
        raise FxHedgingScheduleError(
            f"{label} must be an existing regular file: {target}"
        )
    size = target.stat().st_size
    if size > _MAX_YAML_BYTES:
        raise FxHedgingScheduleError(
            f"{label} exceeds {_MAX_YAML_BYTES} byte limit ({size} bytes): {target}"
        )
    try:
        raw_text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise FxHedgingScheduleError(f"{label} is not valid UTF-8: {target}") from exc
    try:
        data = yaml.load(raw_text, Loader=_UniqueSafeLoader)  # nosec B506
    except yaml.YAMLError as exc:
        raise FxHedgingScheduleError(f"{label} contains invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise FxHedgingScheduleError(f"{label} must be a YAML mapping: {target}")
    return data


class FxHedgingScheduleDefaults(BaseModel):
    """Config-first defaults and bounds for FX hedging schedule evaluation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.fx.hedging_schedule_defaults.v1"] = DEFAULTS_SCHEMA_ID
    default_instrument: FxHedgeInstrument
    default_hedge_ratio: float
    min_hedge_ratio: float
    max_hedge_ratio: float
    min_spread_bps: float
    max_spread_bps: float
    bps_divisor: float
    min_tenor_years: StrictInt
    max_tenor_years: StrictInt
    closure_tolerance: float

    @model_validator(mode="after")
    def _validate_defaults(self) -> FxHedgingScheduleDefaults:
        if self.min_hedge_ratio < 0.0 or self.max_hedge_ratio > 1.0:
            raise ValueError("hedge ratio bounds must lie inside [0.0, 1.0]")
        if not (
            self.min_hedge_ratio <= self.default_hedge_ratio <= self.max_hedge_ratio
        ):
            raise ValueError("default_hedge_ratio outside configured bounds")
        if self.min_spread_bps < 0.0 or self.max_spread_bps < self.min_spread_bps:
            raise ValueError("invalid spread_bps bounds in defaults YAML")
        if self.bps_divisor <= 0.0 or self.closure_tolerance <= 0.0:
            raise ValueError("bps_divisor and closure_tolerance must be positive")
        if self.min_tenor_years < 1 or self.max_tenor_years < self.min_tenor_years:
            raise ValueError("invalid tenor bounds in defaults YAML")
        return self


def load_fx_hedging_defaults(
    config_path: Path = DEFAULT_CONFIG_PATH,
) -> FxHedgingScheduleDefaults:
    """Load and validate config-first FX hedging defaults from YAML."""
    raw = _read_yaml_mapping(config_path, label="FX hedging defaults config")
    try:
        return FxHedgingScheduleDefaults.model_validate(raw)
    except ValueError as exc:
        raise FxHedgingScheduleError(str(exc)) from exc


_DEFAULT_CONFIG = load_fx_hedging_defaults()


class FxHedgingScheduleSpec(BaseModel):
    """Typed, immutable specification for an optional FX hedging schedule."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    instrument: FxHedgeInstrument = _DEFAULT_CONFIG.default_instrument
    hedge_ratio: float = _DEFAULT_CONFIG.default_hedge_ratio
    hedge_tenor_years: StrictInt
    spread_bps: float = 0.0
    locked_fx_rate_lkr_per_usd: float | None = None
    collar_floor_lkr_per_usd: float | None = None
    collar_cap_lkr_per_usd: float | None = None
    authenticated_lender_commitment: Literal[False] = False
    finance_eligible: Literal[False] = False
    release_authorized: Literal[False] = False

    @field_validator("enabled", mode="before")
    @classmethod
    def _validate_enabled(cls, value: Any) -> bool:
        return _check_strict_bool(value, field_name="enabled")

    @field_validator(
        "authenticated_lender_commitment",
        "finance_eligible",
        "release_authorized",
        mode="before",
    )
    @classmethod
    def _validate_locked_false(cls, value: Any, info: Any) -> Literal[False]:
        return _check_locked_false(value, field_name=str(info.field_name))

    @field_validator("instrument", mode="before")
    @classmethod
    def _validate_instrument(cls, value: Any) -> FxHedgeInstrument:
        if type(value) is not str or value not in _VALID_INSTRUMENTS:
            raise ValueError(
                f"instrument must be one of {list(_VALID_INSTRUMENTS)}, got {value!r}"
            )
        return value  # type: ignore[return-value]

    @field_validator("hedge_ratio", mode="before")
    @classmethod
    def _validate_hedge_ratio(cls, value: Any) -> float:
        ratio = _check_finite_float(value, field_name="hedge_ratio", positive=False)
        if not (
            _DEFAULT_CONFIG.min_hedge_ratio <= ratio <= _DEFAULT_CONFIG.max_hedge_ratio
        ):
            raise ValueError(
                f"hedge_ratio must be in [{_DEFAULT_CONFIG.min_hedge_ratio}, "
                f"{_DEFAULT_CONFIG.max_hedge_ratio}], got {value!r}"
            )
        return ratio

    @field_validator("spread_bps", mode="before")
    @classmethod
    def _validate_spread_bps(cls, value: Any) -> float:
        spread = _check_finite_float(value, field_name="spread_bps", positive=False)
        if not (
            _DEFAULT_CONFIG.min_spread_bps <= spread <= _DEFAULT_CONFIG.max_spread_bps
        ):
            raise ValueError(
                f"spread_bps must be in [{_DEFAULT_CONFIG.min_spread_bps}, "
                f"{_DEFAULT_CONFIG.max_spread_bps}], got {value!r}"
            )
        return spread

    @field_validator(
        "locked_fx_rate_lkr_per_usd",
        "collar_floor_lkr_per_usd",
        "collar_cap_lkr_per_usd",
        mode="before",
    )
    @classmethod
    def _validate_optional_fx(cls, value: Any, info: Any) -> float | None:
        if value is None:
            return None
        return _check_finite_float(
            value, field_name=str(info.field_name), positive=True
        )

    @model_validator(mode="after")
    def _validate_invariants(self) -> FxHedgingScheduleSpec:
        if not (
            _DEFAULT_CONFIG.min_tenor_years
            <= self.hedge_tenor_years
            <= _DEFAULT_CONFIG.max_tenor_years
        ):
            raise ValueError(
                f"hedge_tenor_years must be in [{_DEFAULT_CONFIG.min_tenor_years}, "
                f"{_DEFAULT_CONFIG.max_tenor_years}], got {self.hedge_tenor_years}"
            )
        if self.instrument == "unhedged":
            if self.hedge_ratio != 0.0:
                raise ValueError("unhedged instrument requires hedge_ratio == 0.0")
            if (
                self.locked_fx_rate_lkr_per_usd is not None
                or self.collar_floor_lkr_per_usd is not None
                or self.collar_cap_lkr_per_usd is not None
            ):
                raise ValueError(
                    "unhedged instrument forbids locked_fx_rate_lkr_per_usd, "
                    "collar_floor_lkr_per_usd, and collar_cap_lkr_per_usd"
                )
        elif self.instrument in ("forward", "cross_currency_swap"):
            if self.hedge_ratio <= 0.0:
                raise ValueError(
                    f"{self.instrument} instrument requires hedge_ratio > 0.0"
                )
            if self.locked_fx_rate_lkr_per_usd is None:
                raise ValueError(
                    f"{self.instrument} instrument requires locked_fx_rate_lkr_per_usd"
                )
            if (
                self.collar_floor_lkr_per_usd is not None
                or self.collar_cap_lkr_per_usd is not None
            ):
                raise ValueError(f"{self.instrument} instrument forbids collar bounds")
        else:
            if self.hedge_ratio <= 0.0:
                raise ValueError("collar instrument requires hedge_ratio > 0.0")
            if self.locked_fx_rate_lkr_per_usd is not None:
                raise ValueError("collar instrument forbids locked_fx_rate_lkr_per_usd")
            if (
                self.collar_floor_lkr_per_usd is None
                or self.collar_cap_lkr_per_usd is None
            ):
                raise ValueError(
                    "collar instrument requires both collar_floor_lkr_per_usd "
                    "and collar_cap_lkr_per_usd"
                )
            if self.collar_floor_lkr_per_usd >= self.collar_cap_lkr_per_usd:
                raise ValueError(
                    "collar_floor_lkr_per_usd must be strictly less than "
                    "collar_cap_lkr_per_usd"
                )
        return self


class FxHedgingPeriodRow(BaseModel):
    """One periodic hedged/unhedged USD debt-service translation row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    year_index: StrictInt
    debt_service_usd: float
    spot_fx_lkr_per_usd: float
    effective_hedge_ratio: float
    hedged_usd: float
    unhedged_usd: float
    effective_hedged_fx_lkr_per_usd: float
    hedged_cost_lkr: float
    unhedged_cost_lkr: float
    hedge_spread_fee_lkr: float
    total_translated_debt_service_lkr: float
    unhedged_baseline_lkr: float
    net_fx_hedge_delta_lkr: float


class FxHedgingScheduleResult(BaseModel):
    """Aggregated result of :func:`evaluate_fx_hedging_schedule`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.fx.hedging_schedule.v1"] = SCHEMA_ID
    instrument: FxHedgeInstrument
    hedge_ratio: float
    hedge_tenor_years: StrictInt
    total_debt_service_usd: float
    total_unhedged_baseline_lkr: float
    total_hedged_debt_service_lkr: float
    total_hedge_spread_fee_lkr: float
    total_net_fx_hedge_delta_lkr: float
    unhedged_tail_usd: float
    rows: tuple[FxHedgingPeriodRow, ...]
    authenticated_lender_commitment: Literal[False] = False
    finance_eligible: Literal[False] = False
    release_authorized: Literal[False] = False


def evaluate_fx_hedging_schedule(
    debt_service_usd: Sequence[float],
    spot_fx_lkr_per_usd: Sequence[float],
    spec: FxHedgingScheduleSpec,
    *,
    defaults: FxHedgingScheduleDefaults | None = None,
) -> FxHedgingScheduleResult:
    """Evaluate hedged vs. unhedged LKR translation of periodic USD debt service.

    Args:
        debt_service_usd: Non-negative finite USD debt-service values by period.
        spot_fx_lkr_per_usd: Strictly positive finite spot FX rates (LKR/USD)
            aligned one-to-one with ``debt_service_usd``.
        spec: Validated :class:`FxHedgingScheduleSpec`. Callers gating pipeline
            integration must check ``spec.enabled`` before invoking this helper.
        defaults: Optional pre-loaded :class:`FxHedgingScheduleDefaults`.

    Returns:
        Immutable :class:`FxHedgingScheduleResult` with period rows and totals.

    Raises:
        FxHedgingScheduleError: On invalid inputs, length mismatch, or closure
            residual breach.
    """
    if not isinstance(spec, FxHedgingScheduleSpec):
        raise FxHedgingScheduleError(
            f"spec must be a FxHedgingScheduleSpec, got {type(spec).__name__}"
        )
    if isinstance(debt_service_usd, (str, bytes, bytearray, Mapping)) or not isinstance(
        debt_service_usd, Sequence
    ):
        raise FxHedgingScheduleError("debt_service_usd must be a sequence of numbers")
    if isinstance(
        spot_fx_lkr_per_usd, (str, bytes, bytearray, Mapping)
    ) or not isinstance(spot_fx_lkr_per_usd, Sequence):
        raise FxHedgingScheduleError(
            "spot_fx_lkr_per_usd must be a sequence of positive numbers"
        )
    cfg = defaults if defaults is not None else _DEFAULT_CONFIG
    if not isinstance(cfg, FxHedgingScheduleDefaults):
        raise FxHedgingScheduleError(
            f"defaults must be FxHedgingScheduleDefaults, got {type(cfg).__name__}"
        )
    if not debt_service_usd:
        raise FxHedgingScheduleError("debt_service_usd must be non-empty")
    if len(debt_service_usd) != len(spot_fx_lkr_per_usd):
        raise FxHedgingScheduleError(
            f"debt_service_usd length ({len(debt_service_usd)}) must equal "
            f"spot_fx_lkr_per_usd length ({len(spot_fx_lkr_per_usd)})"
        )

    ds_values = [
        _check_finite_float(val, field_name=f"debt_service_usd[{idx}]", positive=False)
        for idx, val in enumerate(debt_service_usd)
    ]
    fx_values = [
        _check_finite_float(
            val, field_name=f"spot_fx_lkr_per_usd[{idx}]", positive=True
        )
        for idx, val in enumerate(spot_fx_lkr_per_usd)
    ]

    spread_rate = spec.spread_bps / cfg.bps_divisor
    rows: list[FxHedgingPeriodRow] = []
    for year_idx, (ds_usd, spot_fx) in enumerate(
        zip(ds_values, fx_values, strict=True), start=1
    ):
        active = spec.instrument != "unhedged" and year_idx <= spec.hedge_tenor_years
        eff_ratio = spec.hedge_ratio if active else 0.0
        hedged_usd = ds_usd * eff_ratio
        unhedged_usd = ds_usd - hedged_usd

        if not active:
            eff_hedged_fx = spot_fx
            spread_fee_lkr = 0.0
        elif spec.instrument in ("forward", "cross_currency_swap"):
            assert spec.locked_fx_rate_lkr_per_usd is not None
            eff_hedged_fx = spec.locked_fx_rate_lkr_per_usd
            spread_fee_lkr = hedged_usd * eff_hedged_fx * spread_rate
        else:
            assert (
                spec.collar_floor_lkr_per_usd is not None
                and spec.collar_cap_lkr_per_usd is not None
            )
            eff_hedged_fx = min(
                max(spot_fx, spec.collar_floor_lkr_per_usd),
                spec.collar_cap_lkr_per_usd,
            )
            spread_fee_lkr = hedged_usd * eff_hedged_fx * spread_rate

        hedged_cost_lkr = hedged_usd * eff_hedged_fx
        unhedged_cost_lkr = unhedged_usd * spot_fx
        total_lkr = math.fsum((hedged_cost_lkr, unhedged_cost_lkr, spread_fee_lkr))
        baseline_lkr = ds_usd * spot_fx
        delta_lkr = total_lkr - baseline_lkr
        rows.append(
            FxHedgingPeriodRow(
                year_index=year_idx,
                debt_service_usd=ds_usd,
                spot_fx_lkr_per_usd=spot_fx,
                effective_hedge_ratio=eff_ratio,
                hedged_usd=hedged_usd,
                unhedged_usd=unhedged_usd,
                effective_hedged_fx_lkr_per_usd=eff_hedged_fx,
                hedged_cost_lkr=hedged_cost_lkr,
                unhedged_cost_lkr=unhedged_cost_lkr,
                hedge_spread_fee_lkr=spread_fee_lkr,
                total_translated_debt_service_lkr=total_lkr,
                unhedged_baseline_lkr=baseline_lkr,
                net_fx_hedge_delta_lkr=delta_lkr,
            )
        )

    total_ds_usd = math.fsum(r.debt_service_usd for r in rows)
    total_baseline_lkr = math.fsum(r.unhedged_baseline_lkr for r in rows)
    total_hedged_lkr = math.fsum(r.total_translated_debt_service_lkr for r in rows)
    total_fee_lkr = math.fsum(r.hedge_spread_fee_lkr for r in rows)
    total_delta_lkr = math.fsum(r.net_fx_hedge_delta_lkr for r in rows)
    tail_usd = math.fsum(r.unhedged_usd for r in rows)

    tol = cfg.closure_tolerance * max(1.0, total_baseline_lkr)
    if abs((total_hedged_lkr - total_baseline_lkr) - total_delta_lkr) > tol:
        raise FxHedgingScheduleError("FX hedging schedule delta closure mismatch")

    return FxHedgingScheduleResult(
        instrument=spec.instrument,
        hedge_ratio=spec.hedge_ratio,
        hedge_tenor_years=spec.hedge_tenor_years,
        total_debt_service_usd=total_ds_usd,
        total_unhedged_baseline_lkr=total_baseline_lkr,
        total_hedged_debt_service_lkr=total_hedged_lkr,
        total_hedge_spread_fee_lkr=total_fee_lkr,
        total_net_fx_hedge_delta_lkr=total_delta_lkr,
        unhedged_tail_usd=tail_usd,
        rows=tuple(rows),
    )


def evaluate_facility_fx_hedging(
    facility: Any,
    spot_fx_lkr_per_usd: Sequence[float],
    hedge_spec: FxHedgingScheduleSpec,
    *,
    defaults: FxHedgingScheduleDefaults | None = None,
) -> FxHedgingScheduleResult:
    """Bridge a USD-denominated ``finance.debt_v14.FacilityInputSpec`` schedule into FX hedging."""
    from finance.debt_v14 import FacilityInputSpec as RuntimeFacilityInputSpec

    if not isinstance(facility, RuntimeFacilityInputSpec):
        raise FxHedgingScheduleError(
            f"facility must be a FacilityInputSpec, got {type(facility).__name__}"
        )
    if facility.denomination_currency != "USD" or facility.repayment_currency != "USD":
        raise FxHedgingScheduleError(
            f"facility {facility.facility_id!r} must be USD/USD to hedge USD debt "
            f"service into LKR (got {facility.denomination_currency}/"
            f"{facility.repayment_currency})"
        )
    if not facility.committed_schedule:
        raise FxHedgingScheduleError(
            f"facility {facility.facility_id!r} has an empty committed_schedule"
        )
    debt_service_usd = [
        math.fsum((row.principal_repayment, row.interest_payment, row.fee_payment))
        for row in facility.committed_schedule
    ]
    return evaluate_fx_hedging_schedule(
        debt_service_usd, spot_fx_lkr_per_usd, hedge_spec, defaults=defaults
    )


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "DEFAULTS_SCHEMA_ID",
    "SCHEMA_ID",
    "FxHedgeInstrument",
    "FxHedgingPeriodRow",
    "FxHedgingScheduleDefaults",
    "FxHedgingScheduleError",
    "FxHedgingScheduleResult",
    "FxHedgingScheduleSpec",
    "evaluate_facility_fx_hedging",
    "evaluate_fx_hedging_schedule",
    "load_fx_hedging_defaults",
]
