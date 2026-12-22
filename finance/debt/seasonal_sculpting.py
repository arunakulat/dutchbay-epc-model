"""Default-off semi-annual / quarterly debt sculpting and seasonal CFADS engine (#2651).

Provides a standalone, FAST/DFI-compliant debt-sculpting solver that maps annual
CFADS onto annual, semi-annual, or quarterly repayment periods using explicit
seasonal weights and sizes the maximum sculpted debt capacity in closed form:

    D_0 = sum_{t=1}^{N} (CFADS_t / target_dscr) / (1 + r_p)^t

with ``r_p = annual_interest_rate_pct / (percent_divisor * periods_per_year)``.
By construction, closing debt balance at maturity reconciles to zero within
``balance_closure_tolerance``, and any intra-year trough where
``target_debt_service < interest_payment`` fails closed with
:class:`SeasonalSculptingError` rather than silently introducing negative
amortisation.

Default-off and KPI-neutral: importing or calling this module never mutates
canonical v14 debt sizing, cashflow, IRR, DSCR, or NPV outputs, and both
``finance_eligible`` and ``release_authorized`` remain locked to ``False``.
Callers gating pipeline integration must check ``spec.enabled`` before invoking
:func:`solve_seasonal_sculpted_debt`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, StrictInt, field_validator, model_validator

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = (
    REPO_ROOT / "config" / "finance" / "seasonal_sculpting_defaults.yaml"
)
SCHEMA_ID: Literal["dutchbay.debt.seasonal_sculpting.v1"] = (
    "dutchbay.debt.seasonal_sculpting.v1"
)
DEFAULTS_SCHEMA_ID: Literal["dutchbay.debt.seasonal_sculpting_defaults.v1"] = (
    "dutchbay.debt.seasonal_sculpting_defaults.v1"
)
_MAX_YAML_BYTES = 65_536  # arch01: technical 64 KiB YAML safety cap

DebtServiceFrequency = Literal["annual", "semi_annual", "quarterly"]
CurrencyCode = Literal["LKR", "USD"]
_VALID_FREQUENCIES: tuple[DebtServiceFrequency, ...] = (
    "annual",
    "semi_annual",
    "quarterly",
)
_VALID_CURRENCIES = frozenset({"LKR", "USD"})


class SeasonalSculptingError(ValueError):
    """Raised when sculpted debt sizing violates physical or closure invariants."""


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
        raise SeasonalSculptingError(f"{label} must not be a symlink: {target}")
    if not target.is_file():
        raise SeasonalSculptingError(
            f"{label} must be an existing regular file: {target}"
        )
    size = target.stat().st_size
    if size > _MAX_YAML_BYTES:
        raise SeasonalSculptingError(
            f"{label} exceeds {_MAX_YAML_BYTES} byte limit ({size} bytes): {target}"
        )
    try:
        raw_text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise SeasonalSculptingError(f"{label} is not valid UTF-8: {target}") from exc
    try:
        data = yaml.load(raw_text, Loader=_UniqueSafeLoader)  # nosec B506
    except yaml.YAMLError as exc:
        raise SeasonalSculptingError(f"{label} contains invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise SeasonalSculptingError(f"{label} must be a YAML mapping: {target}")
    return data


class SeasonalSculptingDefaults(BaseModel):
    """Config-first numeric defaults and tolerances for seasonal debt sculpting."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.debt.seasonal_sculpting_defaults.v1"] = (
        DEFAULTS_SCHEMA_ID
    )
    default_frequency: DebtServiceFrequency
    periods_per_year: dict[DebtServiceFrequency, StrictInt]
    default_uniform_weights: dict[DebtServiceFrequency, tuple[float, ...]]
    weight_sum_tolerance: float
    balance_closure_tolerance: float
    neg_amort_rel_tolerance: float
    default_dsra_months: StrictInt
    min_dsra_months: StrictInt
    max_dsra_months: StrictInt
    min_tenor_years: StrictInt
    max_tenor_years: StrictInt
    min_target_dscr: float
    max_interest_rate_pct: float
    months_per_year: StrictInt
    percent_divisor: float

    @model_validator(mode="after")
    def _validate_defaults(self) -> SeasonalSculptingDefaults:
        if set(self.periods_per_year) != set(_VALID_FREQUENCIES):
            raise ValueError("periods_per_year must define all frequencies")
        if set(self.default_uniform_weights) != set(_VALID_FREQUENCIES):
            raise ValueError("default_uniform_weights must define all frequencies")
        if self.min_tenor_years < 1 or self.max_tenor_years < self.min_tenor_years:
            raise ValueError("invalid tenor bounds in defaults YAML")
        if (
            self.min_dsra_months < 0
            or self.max_dsra_months < self.min_dsra_months
            or not (
                self.min_dsra_months <= self.default_dsra_months <= self.max_dsra_months
            )
        ):
            raise ValueError("invalid DSRA months bounds in defaults YAML")
        if self.months_per_year <= 0 or self.percent_divisor <= 0.0:
            raise ValueError("months_per_year and percent_divisor must be positive")
        for freq in _VALID_FREQUENCIES:
            ppy = self.periods_per_year[freq]
            weights = self.default_uniform_weights[freq]
            if ppy <= 0 or len(weights) != ppy:
                raise ValueError(
                    f"default_uniform_weights[{freq!r}] length must equal {ppy}"
                )
            if any(w <= 0.0 for w in weights):
                raise ValueError(
                    f"default_uniform_weights[{freq!r}] entries must be positive"
                )
            if abs(math.fsum(weights) - 1.0) > self.weight_sum_tolerance:
                raise ValueError(f"default_uniform_weights[{freq!r}] must sum to 1.0")
        return self


def load_seasonal_sculpting_defaults(
    config_path: Path = DEFAULT_CONFIG_PATH,
) -> SeasonalSculptingDefaults:
    """Load and validate config-first defaults from YAML."""
    raw = _read_yaml_mapping(config_path, label="seasonal sculpting defaults config")
    try:
        return SeasonalSculptingDefaults.model_validate(raw)
    except ValueError as exc:
        raise SeasonalSculptingError(str(exc)) from exc


_DEFAULT_CONFIG = load_seasonal_sculpting_defaults()


class SeasonalSculptingSpec(BaseModel):
    """Typed, immutable specification for opt-in seasonal debt sculpting."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    debt_service_frequency: DebtServiceFrequency = _DEFAULT_CONFIG.default_frequency
    seasonal_cfads_weights: tuple[float, ...] | None = None
    target_dscr: float
    annual_interest_rate_pct: float
    tenor_years: StrictInt
    dsra_months: StrictInt = _DEFAULT_CONFIG.default_dsra_months
    currency: CurrencyCode = "USD"
    finance_eligible: Literal[False] = False

    @field_validator("enabled", mode="before")
    @classmethod
    def _validate_enabled(cls, value: Any) -> bool:
        return _check_strict_bool(value, field_name="enabled")

    @field_validator("finance_eligible", mode="before")
    @classmethod
    def _validate_finance_eligible(cls, value: Any) -> Literal[False]:
        return _check_locked_false(value, field_name="finance_eligible")

    @field_validator("debt_service_frequency", mode="before")
    @classmethod
    def _validate_frequency(cls, value: Any) -> DebtServiceFrequency:
        if type(value) is not str or value not in _VALID_FREQUENCIES:
            raise ValueError(
                f"debt_service_frequency must be one of {list(_VALID_FREQUENCIES)}, "
                f"got {value!r}"
            )
        return value  # type: ignore[return-value]

    @field_validator("currency", mode="before")
    @classmethod
    def _validate_currency(cls, value: Any) -> CurrencyCode:
        if type(value) is not str or value not in _VALID_CURRENCIES:
            raise ValueError(
                f"currency must be one of {sorted(_VALID_CURRENCIES)}, got {value!r}"
            )
        return value  # type: ignore[return-value]

    @field_validator("target_dscr", mode="before")
    @classmethod
    def _validate_target_dscr(cls, value: Any) -> float:
        dscr = _check_finite_float(value, field_name="target_dscr", positive=True)
        if dscr < _DEFAULT_CONFIG.min_target_dscr:
            raise ValueError(
                f"target_dscr must be >= {_DEFAULT_CONFIG.min_target_dscr}, got {value!r}"
            )
        return dscr

    @field_validator("annual_interest_rate_pct", mode="before")
    @classmethod
    def _validate_rate(cls, value: Any) -> float:
        rate = _check_finite_float(
            value, field_name="annual_interest_rate_pct", positive=False
        )
        if rate > _DEFAULT_CONFIG.max_interest_rate_pct:
            raise ValueError(
                "annual_interest_rate_pct must be <= "
                f"{_DEFAULT_CONFIG.max_interest_rate_pct}, got {value!r}"
            )
        return rate

    @field_validator("seasonal_cfads_weights", mode="before")
    @classmethod
    def _validate_weights_container(cls, value: Any) -> tuple[float, ...] | None:
        if value is None:
            return None
        if isinstance(value, (str, bytes, bytearray, Mapping)) or not isinstance(
            value, Sequence
        ):
            raise ValueError(
                "seasonal_cfads_weights must be a list or tuple of numbers"
            )
        return tuple(
            _check_finite_float(
                item, field_name="seasonal_cfads_weights[]", positive=True
            )
            for item in value
        )

    @model_validator(mode="after")
    def _validate_invariants(self) -> SeasonalSculptingSpec:
        if not (
            _DEFAULT_CONFIG.min_tenor_years
            <= self.tenor_years
            <= _DEFAULT_CONFIG.max_tenor_years
        ):
            raise ValueError(
                f"tenor_years must be in [{_DEFAULT_CONFIG.min_tenor_years}, "
                f"{_DEFAULT_CONFIG.max_tenor_years}], got {self.tenor_years}"
            )
        if not (
            _DEFAULT_CONFIG.min_dsra_months
            <= self.dsra_months
            <= _DEFAULT_CONFIG.max_dsra_months
        ):
            raise ValueError(
                f"dsra_months must be in [{_DEFAULT_CONFIG.min_dsra_months}, "
                f"{_DEFAULT_CONFIG.max_dsra_months}], got {self.dsra_months}"
            )
        ppy = _DEFAULT_CONFIG.periods_per_year[self.debt_service_frequency]
        if self.seasonal_cfads_weights is not None:
            if len(self.seasonal_cfads_weights) != ppy:
                raise ValueError(
                    f"seasonal_cfads_weights length ({len(self.seasonal_cfads_weights)}) "
                    f"must equal periods_per_year ({ppy}) for "
                    f"{self.debt_service_frequency!r}"
                )
            weight_sum = math.fsum(self.seasonal_cfads_weights)
            if abs(weight_sum - 1.0) > _DEFAULT_CONFIG.weight_sum_tolerance:
                raise ValueError(
                    f"seasonal_cfads_weights must sum to 1.0 within "
                    f"{_DEFAULT_CONFIG.weight_sum_tolerance}; got {weight_sum:.12f}"
                )
        return self


class SculptedPeriodRow(BaseModel):
    """Single periodic cashflow and debt-service row in a sculpted schedule."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    period_index: StrictInt
    operating_year: StrictInt
    sub_period: StrictInt
    period_cfads: float
    target_debt_service: float
    opening_balance: float
    interest_payment: float
    principal_repayment: float
    closing_balance: float
    period_dscr: float
    required_dsra_balance: float


class SeasonalSculptingResult(BaseModel):
    """Closed-form output of :func:`solve_seasonal_sculpted_debt`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.debt.seasonal_sculpting.v1"] = SCHEMA_ID
    debt_service_frequency: DebtServiceFrequency
    periods_per_year: StrictInt
    currency: CurrencyCode
    sculpted_debt_capacity: float
    total_interest: float
    total_principal: float
    total_debt_service: float
    min_period_dscr: float
    llcr: float
    peak_dsra_requirement: float
    rows: tuple[SculptedPeriodRow, ...]
    annual_rollup_parity_delta: float
    finance_eligible: Literal[False] = False
    release_authorized: Literal[False] = False


def solve_seasonal_sculpted_debt(
    annual_cfads: Sequence[float],
    spec: SeasonalSculptingSpec,
    *,
    defaults: SeasonalSculptingDefaults | None = None,
) -> SeasonalSculptingResult:
    """Solve closed-form sculpted debt capacity and periodic amortisation schedule.

    Args:
        annual_cfads: Strictly positive finite annual CFADS values with length
            at least ``spec.tenor_years``.
        spec: Validated :class:`SeasonalSculptingSpec`. Callers gating pipeline
            integration must check ``spec.enabled`` before invoking this solver.
        defaults: Optional pre-loaded :class:`SeasonalSculptingDefaults`.

    Returns:
        Immutable :class:`SeasonalSculptingResult` with exact period schedule,
        forward-looking DSRA balances, LLCR, and annual CFADS rollup check.

    Raises:
        SeasonalSculptingError: On invalid inputs, negative amortisation,
            annual rollup mismatch, or non-zero maturity balance residual.
    """
    if not isinstance(spec, SeasonalSculptingSpec):
        raise SeasonalSculptingError(
            f"spec must be a SeasonalSculptingSpec, got {type(spec).__name__}"
        )
    if isinstance(annual_cfads, (str, bytes, bytearray, Mapping)) or not isinstance(
        annual_cfads, Sequence
    ):
        raise SeasonalSculptingError(
            "annual_cfads must be a sequence of positive finite numbers"
        )
    cfg = defaults if defaults is not None else _DEFAULT_CONFIG
    if not isinstance(cfg, SeasonalSculptingDefaults):
        raise SeasonalSculptingError(
            f"defaults must be SeasonalSculptingDefaults, got {type(cfg).__name__}"
        )
    if len(annual_cfads) < spec.tenor_years:
        raise SeasonalSculptingError(
            f"annual_cfads length ({len(annual_cfads)}) is shorter than "
            f"tenor_years ({spec.tenor_years})"
        )
    validated_annual = [
        _check_finite_float(val, field_name=f"annual_cfads[{idx}]", positive=True)
        for idx, val in enumerate(annual_cfads)
    ]
    used_annual = validated_annual[: spec.tenor_years]

    ppy = cfg.periods_per_year[spec.debt_service_frequency]
    weights = (
        spec.seasonal_cfads_weights
        if spec.seasonal_cfads_weights is not None
        else cfg.default_uniform_weights[spec.debt_service_frequency]
    )
    if len(weights) != ppy:
        raise SeasonalSculptingError(
            f"weights length ({len(weights)}) must match periods_per_year ({ppy})"
        )
    periodic_rate = spec.annual_interest_rate_pct / (cfg.percent_divisor * ppy)

    period_meta: list[tuple[int, int, int, float, float]] = []
    rollup_deltas: list[float] = []
    period_idx = 0
    for year_idx, ann_val in enumerate(used_annual, start=1):
        sub_cfads: list[float] = []
        for sub_idx, weight in enumerate(weights, start=1):
            period_idx += 1
            p_cfads = ann_val * weight
            p_target_ds = p_cfads / spec.target_dscr
            sub_cfads.append(p_cfads)
            period_meta.append((period_idx, year_idx, sub_idx, p_cfads, p_target_ds))
        rollup_deltas.append(abs(math.fsum(sub_cfads) - ann_val))

    max_rollup_delta = max(rollup_deltas)
    rollup_limit = cfg.balance_closure_tolerance * max(1.0, max(used_annual))
    if max_rollup_delta > rollup_limit:
        raise SeasonalSculptingError(
            f"annual CFADS rollup mismatch ({max_rollup_delta:.8f}) exceeds "
            f"tolerance ({rollup_limit:.8f})"
        )

    discount_base = 1.0 + periodic_rate
    if periodic_rate == 0.0:
        debt_capacity = math.fsum(item[4] for item in period_meta)
        pv_cfads = math.fsum(item[3] for item in period_meta)
    else:
        debt_capacity = math.fsum(
            item[4] / (discount_base ** item[0]) for item in period_meta
        )
        pv_cfads = math.fsum(
            item[3] / (discount_base ** item[0]) for item in period_meta
        )

    target_services = [item[4] for item in period_meta]
    months_per_period = cfg.months_per_year / ppy
    lookahead_periods = spec.dsra_months / months_per_period

    dsra_balances: list[float] = []
    for i in range(len(target_services)):
        remaining = lookahead_periods
        dsra_terms: list[float] = []
        j = i + 1
        while remaining > 0.0 and j < len(target_services):
            fraction = min(1.0, remaining)
            dsra_terms.append(fraction * target_services[j])
            remaining -= fraction
            j += 1
        dsra_balances.append(math.fsum(dsra_terms))

    rows: list[SculptedPeriodRow] = []
    balance = debt_capacity
    interests: list[float] = []
    principals: list[float] = []
    dscrs: list[float] = []
    for i, (p_num, yr_num, sub_num, p_cfads, p_target_ds) in enumerate(period_meta):
        opening = balance
        interest = opening * periodic_rate if periodic_rate > 0.0 else 0.0
        neg_amort_tol = cfg.neg_amort_rel_tolerance * max(1.0, opening)
        raw_principal = p_target_ds - interest
        if raw_principal < -neg_amort_tol:
            raise SeasonalSculptingError(
                f"negative amortisation in period {p_num} (year {yr_num}, "
                f"sub-period {sub_num}): target_debt_service ({p_target_ds:.6f}) "
                f"< interest_payment ({interest:.6f})"
            )
        principal = 0.0 if raw_principal < 0.0 else raw_principal
        closing = opening - principal
        period_dscr = p_cfads / p_target_ds
        interests.append(interest)
        principals.append(principal)
        dscrs.append(period_dscr)
        rows.append(
            SculptedPeriodRow(
                period_index=p_num,
                operating_year=yr_num,
                sub_period=sub_num,
                period_cfads=p_cfads,
                target_debt_service=p_target_ds,
                opening_balance=opening,
                interest_payment=interest,
                principal_repayment=principal,
                closing_balance=closing,
                period_dscr=period_dscr,
                required_dsra_balance=dsra_balances[i],
            )
        )
        balance = closing

    closure_limit = cfg.balance_closure_tolerance * max(1.0, debt_capacity)
    if abs(balance) > closure_limit:
        raise SeasonalSculptingError(
            f"maturity closing balance ({balance:.8f}) exceeds tolerance "
            f"({closure_limit:.8f})"
        )

    total_interest = math.fsum(interests)
    total_principal = math.fsum(principals)
    total_service = math.fsum(target_services)
    llcr = pv_cfads / debt_capacity
    peak_dsra = max(dsra_balances, default=0.0)

    return SeasonalSculptingResult(
        debt_service_frequency=spec.debt_service_frequency,
        periods_per_year=ppy,
        currency=spec.currency,
        sculpted_debt_capacity=debt_capacity,
        total_interest=total_interest,
        total_principal=total_principal,
        total_debt_service=total_service,
        min_period_dscr=min(dscrs),
        llcr=llcr,
        peak_dsra_requirement=peak_dsra,
        rows=tuple(rows),
        annual_rollup_parity_delta=max_rollup_delta,
    )


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "DEFAULTS_SCHEMA_ID",
    "SCHEMA_ID",
    "CurrencyCode",
    "DebtServiceFrequency",
    "SculptedPeriodRow",
    "SeasonalSculptingDefaults",
    "SeasonalSculptingError",
    "SeasonalSculptingResult",
    "SeasonalSculptingSpec",
    "load_seasonal_sculpting_defaults",
    "solve_seasonal_sculpted_debt",
]
