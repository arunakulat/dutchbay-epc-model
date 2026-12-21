"""Default-off multi-currency cashflow, hedging, and native debt-tranche ledger (#2632).

Provides an exact-rational (``fractions.Fraction``) multi-currency ledger contract
translating inflation-indexed tariffs, operating/capital currency legs, operating
FX hedges (forwards, cross-currency swaps, collars — exiting above CFADS), and
per-tranche native debt service into the canonical project numéraire (``LKR`` by
default per ``docs/CURRENCY_NUMERAIRE_DECISION.md``) and reporting currency.

Governance boundaries:
- Default-off and outside ``run_v14_pipeline``; zero effect on committed scenarios.
- Preserves the active HOLD union, F-5 non-reliance notice, and structural-only
  status for unauthenticated debt terms (``#1110`` / ``F5-02`` and ``#2295`` T7).
- Tracks ``F5-01`` and ``F5-02`` tranches separately with non-negative native
  amounts; cross-tranche netting is refused.
- Enforces triangular zero-arbitrage consistency on supplied cross-currency quotes.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

MULTI_CURRENCY_LEDGER_SCHEMA_ID = "dutchbay.multi_currency_ledger.v1"
_DEFAULTS_PATH = (
    Path(__file__).resolve().parents[1]
    / "config"
    / "fx"
    / "multi_currency_ledger_defaults.yaml"
)
_ISO4217_RE = re.compile(r"^[A-Z]{3}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_INT_KEY_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)$")

_ZERO = Fraction(0)
_ONE = Fraction(1)
_MAX_TOL_BOUND: float = 1e-4  # arch01: sanity ceiling on conservation/cross tolerances

_REQUIRED_DEFAULT_KEYS = frozenset(
    {
        "numeraire_currency",
        "reporting_currency",
        "bps_per_unit",
        "conservation_tolerance_numeraire",
        "conservation_tolerance_rel",
        "cross_rate_tolerance_rel",
        "allow_non_lkr_numeraire_sandbox",
        "f5_02_native_tranche_terms_admitted",
        "f5_01_f5_02_netted",
        "forbid_f5_01_f5_02_netting",
        "t7_2295_structural_only",
        "release_authorized",
    }
)

LegCategory = Literal["revenue", "opex", "capex", "tax"]
HedgeType = Literal["forward", "cross_currency_swap", "collar"]
HedgeDirection = Literal["buy_underlying", "sell_underlying"]
TrancheRole = Literal["senior_debt", "subordinated_debt", "working_capital"]
EvidenceStatus = Literal["structural_unauthenticated", "authenticated_term_sheet"]
TrancheFamily = Literal["standard", "F5-01", "F5-02"]


class MultiCurrencyLedgerError(ValueError):
    """Raised when multi-currency ledger inputs, FX consistency, or seals fail."""


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML loader rejecting duplicate or unhashable mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            exists = key in out
        except TypeError as exc:
            raise MultiCurrencyLedgerError(
                f"unhashable YAML key in multi-currency defaults: {key!r}"
            ) from exc
        if exists:
            raise MultiCurrencyLedgerError(
                f"duplicate YAML key in multi-currency defaults: {key!r}"
            )
        out[key] = loader.construct_object(value_node, deep=deep)
    return out


_UniqueSafeLoader.add_constructor("tag:yaml.org,2002:map", _construct_unique_mapping)


@lru_cache(maxsize=1)
def _load_defaults() -> dict[str, Any]:
    raw_text = _DEFAULTS_PATH.read_text(encoding="utf-8")
    loader = _UniqueSafeLoader(raw_text)
    try:
        raw = loader.get_single_data()
    finally:
        loader.dispose()
    if not isinstance(raw, Mapping) or not isinstance(raw.get("defaults"), Mapping):
        raise MultiCurrencyLedgerError(
            f"invalid multi-currency ledger defaults file: {_DEFAULTS_PATH}"
        )
    defaults = dict(raw["defaults"])
    keys = set(defaults)
    if keys != _REQUIRED_DEFAULT_KEYS:
        missing = sorted(_REQUIRED_DEFAULT_KEYS - keys)
        unknown = sorted(keys - _REQUIRED_DEFAULT_KEYS)
        raise MultiCurrencyLedgerError(
            f"multi-currency defaults keys mismatch (missing={missing}, unknown={unknown})"
        )
    _validate_iso4217(str(defaults["numeraire_currency"]), "numeraire_currency")
    _validate_iso4217(str(defaults["reporting_currency"]), "reporting_currency")
    if (
        not _is_finite_real(defaults["bps_per_unit"])
        or float(defaults["bps_per_unit"]) <= 0.0
    ):
        raise MultiCurrencyLedgerError("bps_per_unit must be finite and positive")
    for tol_key in (
        "conservation_tolerance_numeraire",
        "conservation_tolerance_rel",
        "cross_rate_tolerance_rel",
    ):
        tol_val = defaults[tol_key]
        if not _is_finite_real(tol_val) or not 0.0 < float(tol_val) < _MAX_TOL_BOUND:
            raise MultiCurrencyLedgerError(
                f"{tol_key} must be finite in (0, {_MAX_TOL_BOUND}); got {tol_val!r}"
            )
    for false_key in (
        "allow_non_lkr_numeraire_sandbox",
        "f5_02_native_tranche_terms_admitted",
        "f5_01_f5_02_netted",
        "release_authorized",
    ):
        if defaults[false_key] is not False:
            raise MultiCurrencyLedgerError(f"defaults.{false_key} must be False")
    for true_key in ("forbid_f5_01_f5_02_netting", "t7_2295_structural_only"):
        if defaults[true_key] is not True:
            raise MultiCurrencyLedgerError(f"defaults.{true_key} must be True")
    return defaults


def _scale_tol(abs_tol: float, rel_tol: float, *values: float) -> float:
    scale = max(1.0, *(abs(v) for v in values))
    return max(abs_tol, rel_tol * scale)


def _validate_str_period_map(
    value: Any, label: str, *, require_non_negative: bool = False
) -> dict[str, float]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a mapping of integer-string -> float")
    out: dict[str, float] = {}
    for raw_k, raw_v in value.items():
        if not isinstance(raw_k, str) or not _INT_KEY_RE.fullmatch(raw_k):
            raise ValueError(
                f"{label} keys must be canonical decimal integer strings; got {raw_k!r}"
            )
        if not _is_finite_real(raw_v):
            raise ValueError(f"{label}[{raw_k!r}] must be a finite non-boolean number")
        num = float(raw_v)
        if require_non_negative and num < 0.0:
            raise ValueError(f"{label}[{raw_k!r}] must be non-negative")
        out[raw_k] = num
    return out


def _is_finite_real(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _to_fraction(value: Any, label: str) -> Fraction:
    if isinstance(value, bool):
        raise MultiCurrencyLedgerError(f"{label} must not be a boolean")
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise MultiCurrencyLedgerError(f"{label} must be finite")
        return Fraction(str(value))
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise MultiCurrencyLedgerError(f"{label} must be finite")
        return Fraction(value)
    raise MultiCurrencyLedgerError(
        f"{label} must be a finite non-boolean numeric value"
    )


def _validate_iso4217(value: str, label: str = "currency_code") -> str:
    if not isinstance(value, str) or not _ISO4217_RE.fullmatch(value):
        raise ValueError(f"{label} must be a 3-letter uppercase ASCII ISO-4217 code")
    return value


def _validate_period_map(value: Any, label: str) -> dict[int, float]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a mapping of int period -> float")
    out: dict[int, float] = {}
    for raw_k, raw_v in value.items():
        if type(raw_k) is not int:
            raise ValueError(f"{label} keys must be strict ints; got {raw_k!r}")
        if not _is_finite_real(raw_v):
            raise ValueError(f"{label}[{raw_k}] must be a finite non-boolean number")
        out[raw_k] = float(raw_v)
    return out


def _normalize_tree(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _normalize_tree(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return tuple(_normalize_tree(item) for item in value)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_normalize_tree(item) for item in value]
    return value


def _canonical_json_sha256(payload: Mapping[str, Any]) -> str:
    try:
        raw = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise MultiCurrencyLedgerError(
            f"ledger payload cannot be serialized as strict canonical JSON: {exc}"
        ) from exc
    return hashlib.sha256(raw).hexdigest()


def _ledger_digest(payload: Mapping[str, Any]) -> str:
    return _canonical_json_sha256(
        {k: v for k, v in payload.items() if k != "ledger_sha256"}
    )


def _check_unique_ids(items: Sequence[str], label: str) -> None:
    seen: set[str] = set()
    for item in items:
        key = item.casefold()
        if key in seen:
            raise MultiCurrencyLedgerError(
                f"duplicate or case-colliding {label}: {item!r}"
            )
        seen.add(key)


class TransactionFXQuote(BaseModel):
    """Spot FX quote expressing ``numeraire_currency`` per 1 unit of ``quote_currency``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    period: StrictInt
    quote_currency: StrictStr
    numeraire_currency: StrictStr
    numeraire_per_quote: float

    @field_validator("quote_currency", "numeraire_currency")
    @classmethod
    def _check_ccy(cls, value: str) -> str:
        return _validate_iso4217(value)

    @field_validator("numeraire_per_quote", mode="before")
    @classmethod
    def _check_rate(cls, value: Any) -> float:
        if not _is_finite_real(value):
            raise ValueError("numeraire_per_quote must be a finite non-boolean number")
        return float(value)

    @model_validator(mode="after")
    def _check_invariants(self) -> TransactionFXQuote:
        if self.numeraire_per_quote <= 0.0:
            raise ValueError("numeraire_per_quote must be positive")
        if (
            self.quote_currency == self.numeraire_currency
            and _to_fraction(self.numeraire_per_quote, "numeraire_per_quote") != _ONE
        ):
            raise ValueError(
                "identity FX quote (quote_currency == numeraire_currency) must equal 1.0"
            )
        return self


class CrossFXQuote(BaseModel):
    """Cross-currency quote checked for triangular zero-arbitrage parity."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    period: StrictInt
    base_currency: StrictStr
    quote_currency: StrictStr
    quote_per_base: float

    @field_validator("base_currency", "quote_currency")
    @classmethod
    def _check_ccy(cls, value: str) -> str:
        return _validate_iso4217(value)

    @field_validator("quote_per_base", mode="before")
    @classmethod
    def _check_rate(cls, value: Any) -> float:
        if not _is_finite_real(value):
            raise ValueError("quote_per_base must be a finite non-boolean number")
        return float(value)

    @model_validator(mode="after")
    def _check_positive(self) -> CrossFXQuote:
        if self.quote_per_base <= 0.0:
            raise ValueError("quote_per_base must be positive")
        if (
            self.base_currency == self.quote_currency
            and _to_fraction(self.quote_per_base, "quote_per_base") != _ONE
        ):
            raise ValueError("identity cross FX quote must equal 1.0")
        return self


class InflationIndexedTariffSpec(BaseModel):
    """Tariff revenue specification with configurable CPI pass-through share."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tariff_id: StrictStr = Field(min_length=1)
    billing_currency: StrictStr
    base_tariff_per_mwh: float
    base_period: StrictInt
    cpi_index_by_period: dict[StrictInt, float]
    base_cpi_index: float
    pass_through_share: float
    generation_mwh_by_period: dict[StrictInt, float]

    @field_validator("billing_currency")
    @classmethod
    def _check_ccy(cls, value: str) -> str:
        return _validate_iso4217(value, "billing_currency")

    @field_validator(
        "base_tariff_per_mwh", "base_cpi_index", "pass_through_share", mode="before"
    )
    @classmethod
    def _check_scalar(cls, value: Any) -> float:
        if not _is_finite_real(value):
            raise ValueError("tariff numeric field must be finite and non-boolean")
        return float(value)

    @field_validator("cpi_index_by_period", "generation_mwh_by_period", mode="before")
    @classmethod
    def _check_maps(cls, value: Any) -> dict[int, float]:
        return _validate_period_map(value, "tariff period map")

    @model_validator(mode="after")
    def _check_bounds(self) -> InflationIndexedTariffSpec:
        if not self.tariff_id.strip():
            raise ValueError("tariff_id must be non-blank")
        if self.base_tariff_per_mwh < 0.0:
            raise ValueError("base_tariff_per_mwh must be non-negative")
        if self.base_cpi_index <= 0.0:
            raise ValueError("base_cpi_index must be positive")
        if not 0.0 <= self.pass_through_share <= 1.0:
            raise ValueError("pass_through_share must be in [0, 1]")
        for period, cpi in self.cpi_index_by_period.items():
            if cpi <= 0.0:
                raise ValueError(f"cpi_index_by_period[{period}] must be positive")
        for period, gen in self.generation_mwh_by_period.items():
            if gen < 0.0:
                raise ValueError(
                    f"generation_mwh_by_period[{period}] must be non-negative"
                )
        if self.base_period in self.cpi_index_by_period and _to_fraction(
            self.cpi_index_by_period[self.base_period],
            f"cpi_index_by_period[{self.base_period}]",
        ) != _to_fraction(self.base_cpi_index, "base_cpi_index"):
            raise ValueError(
                f"cpi_index_by_period[{self.base_period}] must equal base_cpi_index"
            )
        return self


class CurrencyLeg(BaseModel):
    """Non-negative native-currency cashflow leg categorized for CFADS separation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    leg_id: StrictStr = Field(min_length=1)
    category: LegCategory
    currency_code: StrictStr
    native_amounts_by_period: dict[StrictInt, float]
    description: StrictStr = ""

    @field_validator("currency_code")
    @classmethod
    def _check_ccy(cls, value: str) -> str:
        return _validate_iso4217(value)

    @field_validator("native_amounts_by_period", mode="before")
    @classmethod
    def _check_map(cls, value: Any) -> dict[int, float]:
        return _validate_period_map(value, "native_amounts_by_period")

    @model_validator(mode="after")
    def _check_bounds(self) -> CurrencyLeg:
        if not self.leg_id.strip():
            raise ValueError("leg_id must be non-blank")
        for period, amt in self.native_amounts_by_period.items():
            if amt < 0.0:
                raise ValueError(
                    f"native_amounts_by_period[{period}] must be non-negative"
                )
        return self


class HedgeInstrumentSpec(BaseModel):
    """Operating FX hedge exiting above CFADS (forward, cross-currency swap, or collar).

    For ``forward``, ``strike_numeraire_per_underlying`` is the ex-points reference
    (spot-anchor) strike so the locked forward rate equals ``strike + forward_points``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    hedge_id: StrictStr = Field(min_length=1)
    instrument_type: HedgeType
    direction: HedgeDirection = "buy_underlying"
    underlying_currency: StrictStr
    settlement_currency: StrictStr
    notional_by_period: dict[StrictInt, float]
    strike_numeraire_per_underlying: float | None = None
    forward_points_numeraire_per_underlying: float = 0.0
    swap_fixed_pay_rate_annual: float = 0.0
    swap_fixed_receive_rate_annual: float = 0.0
    swap_fee_bps_annual: float = 0.0
    principal_exchange_by_period: dict[StrictInt, float] = Field(default_factory=dict)
    collar_floor_numeraire_per_underlying: float | None = None
    collar_cap_numeraire_per_underlying: float | None = None
    collar_premium_numeraire_per_underlying: float = 0.0

    @field_validator("underlying_currency", "settlement_currency")
    @classmethod
    def _check_ccy(cls, value: str) -> str:
        return _validate_iso4217(value)

    @field_validator(
        "strike_numeraire_per_underlying",
        "forward_points_numeraire_per_underlying",
        "swap_fixed_pay_rate_annual",
        "swap_fixed_receive_rate_annual",
        "swap_fee_bps_annual",
        "collar_floor_numeraire_per_underlying",
        "collar_cap_numeraire_per_underlying",
        "collar_premium_numeraire_per_underlying",
        mode="before",
    )
    @classmethod
    def _check_opt_float(cls, value: Any) -> float | None:
        if value is None:
            return None
        if not _is_finite_real(value):
            raise ValueError("hedge numeric field must be finite and non-boolean")
        return float(value)

    @field_validator(
        "notional_by_period", "principal_exchange_by_period", mode="before"
    )
    @classmethod
    def _check_maps(cls, value: Any) -> dict[int, float]:
        return _validate_period_map(value, "hedge period map")

    @model_validator(mode="after")
    def _check_instrument(self) -> HedgeInstrumentSpec:
        if not self.hedge_id.strip():
            raise ValueError("hedge_id must be non-blank")
        for period, notional in self.notional_by_period.items():
            if notional < 0.0:
                raise ValueError(f"notional_by_period[{period}] must be non-negative")
        for period, principal in self.principal_exchange_by_period.items():
            if principal < 0.0:
                raise ValueError(
                    f"principal_exchange_by_period[{period}] must be non-negative"
                )
        if self.instrument_type == "forward":
            if (
                self.strike_numeraire_per_underlying is None
                or self.strike_numeraire_per_underlying <= 0.0
            ):
                raise ValueError("forward requires strike_numeraire_per_underlying > 0")
            locked = (
                self.strike_numeraire_per_underlying
                + self.forward_points_numeraire_per_underlying
            )
            if locked <= 0.0:
                raise ValueError("forward locked rate (strike + points) must be > 0")
        elif self.instrument_type == "cross_currency_swap":
            if (
                self.strike_numeraire_per_underlying is None
                or self.strike_numeraire_per_underlying <= 0.0
            ):
                raise ValueError(
                    "cross_currency_swap requires strike_numeraire_per_underlying > 0"
                )
            if (
                self.swap_fixed_pay_rate_annual < 0.0
                or self.swap_fixed_receive_rate_annual < 0.0
                or self.swap_fee_bps_annual < 0.0
            ):
                raise ValueError(
                    "cross_currency_swap rates and fee bps must be non-negative"
                )
        elif self.instrument_type == "collar":
            floor = self.collar_floor_numeraire_per_underlying
            cap = self.collar_cap_numeraire_per_underlying
            if floor is None or cap is None or floor <= 0.0 or floor > cap:
                raise ValueError(
                    "collar requires 0 < collar_floor_numeraire_per_underlying "
                    "<= collar_cap_numeraire_per_underlying"
                )
            if self.collar_premium_numeraire_per_underlying < 0.0:
                raise ValueError(
                    "collar_premium_numeraire_per_underlying must be non-negative"
                )
        return self


class NativeDebtTrancheSpec(BaseModel):
    """Per-tranche native-currency repayment schedule with HOLD-1110/T7 guardrails."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tranche_id: StrictStr = Field(min_length=1)
    tranche_role: TrancheRole
    denomination_currency: StrictStr
    principal_repayment_native_by_period: dict[StrictInt, float]
    interest_native_by_period: dict[StrictInt, float]
    fees_native_by_period: dict[StrictInt, float] = Field(default_factory=dict)
    term_sheet_evidence_status: EvidenceStatus = "structural_unauthenticated"
    tranche_family: TrancheFamily = "standard"
    authenticated_evidence_sha256: StrictStr | None = None

    @field_validator("denomination_currency")
    @classmethod
    def _check_ccy(cls, value: str) -> str:
        return _validate_iso4217(value, "denomination_currency")

    @field_validator(
        "principal_repayment_native_by_period",
        "interest_native_by_period",
        "fees_native_by_period",
        mode="before",
    )
    @classmethod
    def _check_maps(cls, value: Any) -> dict[int, float]:
        return _validate_period_map(value, "tranche period map")

    @field_validator("authenticated_evidence_sha256")
    @classmethod
    def _check_sha(cls, value: str | None) -> str | None:
        if value is not None and not _HEX64_RE.fullmatch(value):
            raise ValueError(
                "authenticated_evidence_sha256 must be 64 lowercase hex characters"
            )
        return value

    @model_validator(mode="after")
    def _check_non_negative(self) -> NativeDebtTrancheSpec:
        if not self.tranche_id.strip():
            raise ValueError("tranche_id must be non-blank")
        for label, mapping in (
            ("principal", self.principal_repayment_native_by_period),
            ("interest", self.interest_native_by_period),
            ("fees", self.fees_native_by_period),
        ):
            for period, amt in mapping.items():
                if amt < 0.0:
                    raise ValueError(
                        f"tranche {label}[{period}] must be non-negative (no netting)"
                    )
        return self


class MultiCurrencyLedgerSpec(BaseModel):
    """Complete input contract for evaluating a multi-currency ledger."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    numeraire_currency: StrictStr | None = None
    reporting_currency: StrictStr | None = None
    allow_non_lkr_numeraire_sandbox: StrictBool = False
    allow_authenticated_admission: StrictBool = False
    periods: tuple[StrictInt, ...] = Field(min_length=1)
    fx_quotes: tuple[TransactionFXQuote, ...] = ()
    cross_fx_quotes: tuple[CrossFXQuote, ...] = ()
    tariffs: tuple[InflationIndexedTariffSpec, ...] = ()
    currency_legs: tuple[CurrencyLeg, ...] = ()
    hedges: tuple[HedgeInstrumentSpec, ...] = ()
    debt_tranches: tuple[NativeDebtTrancheSpec, ...] = ()

    @field_validator("numeraire_currency", "reporting_currency")
    @classmethod
    def _check_opt_ccy(cls, value: str | None) -> str | None:
        if value is not None:
            return _validate_iso4217(value)
        return None


class MultiCurrencyPeriodRow(BaseModel):
    """Per-period exact-reconciled multi-currency cashflow snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    period: StrictInt
    revenue_numeraire: float
    opex_numeraire: float
    tax_numeraire: float
    capex_numeraire: float
    gross_hedge_payoff_numeraire: float
    explicit_hedge_cost_numeraire: float
    net_hedge_impact_numeraire: float
    cfads_pre_hedge_numeraire: float
    cfads_numeraire: float
    debt_service_numeraire: float
    net_cash_after_debt_service_numeraire: float
    cfads_reporting: float
    debt_service_reporting: float
    capex_reporting: float
    explicit_hedge_cost_reporting: float
    conservation_residual_numeraire: float

    @field_validator(
        "revenue_numeraire",
        "opex_numeraire",
        "tax_numeraire",
        "capex_numeraire",
        "gross_hedge_payoff_numeraire",
        "explicit_hedge_cost_numeraire",
        "net_hedge_impact_numeraire",
        "cfads_pre_hedge_numeraire",
        "cfads_numeraire",
        "debt_service_numeraire",
        "net_cash_after_debt_service_numeraire",
        "cfads_reporting",
        "debt_service_reporting",
        "capex_reporting",
        "explicit_hedge_cost_reporting",
        "conservation_residual_numeraire",
        mode="before",
    )
    @classmethod
    def _check_finite_row_val(cls, value: Any) -> float:
        if not _is_finite_real(value):
            raise ValueError("period row numeric field must be finite and non-boolean")
        return float(value)

    @model_validator(mode="after")
    def _check_non_negative_row_fields(self) -> MultiCurrencyPeriodRow:
        for field_name in (
            "revenue_numeraire",
            "opex_numeraire",
            "tax_numeraire",
            "capex_numeraire",
            "explicit_hedge_cost_numeraire",
            "debt_service_numeraire",
            "capex_reporting",
            "explicit_hedge_cost_reporting",
            "debt_service_reporting",
            "conservation_residual_numeraire",
        ):
            if getattr(self, field_name) < 0.0:
                raise ValueError(f"{field_name} must be non-negative")
        return self


class TranslatedTrancheSchedule(BaseModel):
    """Un-netted per-tranche native and numéraire repayment schedule.

    Period maps are keyed by canonical decimal integer strings (e.g. ``"1"``)
    so JSON serialization and ``ledger_sha256`` verification round-trip losslessly.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    tranche_id: StrictStr
    tranche_role: TrancheRole
    tranche_family: TrancheFamily
    denomination_currency: StrictStr
    term_sheet_evidence_status: EvidenceStatus
    principal_native_by_period: dict[StrictStr, float]
    interest_native_by_period: dict[StrictStr, float]
    fees_native_by_period: dict[StrictStr, float]
    debt_service_numeraire_by_period: dict[StrictStr, float]
    total_debt_service_native: float
    total_debt_service_numeraire: float

    @field_validator("denomination_currency")
    @classmethod
    def _check_ccy(cls, value: str) -> str:
        return _validate_iso4217(value, "denomination_currency")

    @field_validator(
        "principal_native_by_period",
        "interest_native_by_period",
        "fees_native_by_period",
        "debt_service_numeraire_by_period",
        mode="before",
    )
    @classmethod
    def _check_nonneg_str_map(cls, value: Any) -> dict[str, float]:
        return _validate_str_period_map(
            value, "tranche schedule period map", require_non_negative=True
        )

    @field_validator(
        "total_debt_service_native",
        "total_debt_service_numeraire",
        mode="before",
    )
    @classmethod
    def _check_nonneg_total(cls, value: Any) -> float:
        if not _is_finite_real(value):
            raise ValueError("tranche total must be a finite non-boolean number")
        num = float(value)
        if num < 0.0:
            raise ValueError("tranche total must be non-negative")
        return num

    @model_validator(mode="after")
    def _check_tranche_id(self) -> TranslatedTrancheSchedule:
        if not self.tranche_id.strip():
            raise ValueError("tranche_id must be non-blank")
        return self


class MultiCurrencyLedgerResult(BaseModel):
    """Tamper-evident multi-currency ledger result preserving active HOLD gates."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.multi_currency_ledger.v1"] = (
        "dutchbay.multi_currency_ledger.v1"
    )
    numeraire_currency: StrictStr
    reporting_currency: StrictStr
    lkr_primary_compliant: StrictBool
    periods: tuple[StrictInt, ...]
    period_rows: tuple[MultiCurrencyPeriodRow, ...]
    tranche_schedules: tuple[TranslatedTrancheSchedule, ...]
    total_revenue_numeraire: float
    total_opex_numeraire: float
    total_tax_numeraire: float
    total_capex_numeraire: float
    total_gross_hedge_payoff_numeraire: float
    total_explicit_hedge_cost_numeraire: float
    total_net_hedge_impact_numeraire: float
    total_cfads_pre_hedge_numeraire: float
    total_cfads_numeraire: float
    total_debt_service_numeraire: float
    total_cfads_reporting: float
    total_debt_service_reporting: float
    total_capex_reporting: float
    max_conservation_residual_numeraire: float
    ledger_sha256: StrictStr
    hold_union: tuple[StrictStr, ...] = HOLD_UNION
    non_reliance_notice: StrictStr = F5_NON_RELIANCE_NOTICE
    f5_02_native_tranche_terms_admitted: Literal[False] = False
    f5_01_f5_02_netted: Literal[False] = False
    t7_2295_structural_only: Literal[True] = True
    release_authorized: Literal[False] = False

    @field_validator("numeraire_currency", "reporting_currency")
    @classmethod
    def _check_ccy(cls, value: str) -> str:
        return _validate_iso4217(value)

    @field_validator("ledger_sha256")
    @classmethod
    def _check_sha(cls, value: str) -> str:
        if not _HEX64_RE.fullmatch(value):
            raise ValueError("ledger_sha256 must be 64 lowercase hex characters")
        return value

    @field_validator(
        "total_revenue_numeraire",
        "total_opex_numeraire",
        "total_tax_numeraire",
        "total_capex_numeraire",
        "total_gross_hedge_payoff_numeraire",
        "total_explicit_hedge_cost_numeraire",
        "total_net_hedge_impact_numeraire",
        "total_cfads_pre_hedge_numeraire",
        "total_cfads_numeraire",
        "total_debt_service_numeraire",
        "total_cfads_reporting",
        "total_debt_service_reporting",
        "total_capex_reporting",
        "max_conservation_residual_numeraire",
        mode="before",
    )
    @classmethod
    def _check_finite_totals(cls, value: Any) -> float:
        if not _is_finite_real(value):
            raise ValueError("ledger total field must be finite and non-boolean")
        return float(value)

    @model_validator(mode="after")
    def _check_nonneg_max_residual(self) -> MultiCurrencyLedgerResult:
        if self.max_conservation_residual_numeraire < 0.0:
            raise ValueError("max_conservation_residual_numeraire must be non-negative")
        return self


def _build_fx_table(
    spec: MultiCurrencyLedgerSpec,
    *,
    numeraire: str,
    period_set: set[int],
    cross_tol_rel: Fraction,
) -> dict[tuple[int, str], Fraction]:
    fx_table: dict[tuple[int, str], Fraction] = {
        (period, numeraire): _ONE for period in period_set
    }
    seen_quotes: set[tuple[int, str]] = set()
    for quote in spec.fx_quotes:
        if quote.period not in period_set:
            raise MultiCurrencyLedgerError(
                f"FX quote period {quote.period} outside declared periods"
            )
        if quote.numeraire_currency != numeraire:
            raise MultiCurrencyLedgerError(
                f"FX quote numeraire {quote.numeraire_currency!r} != {numeraire!r}"
            )
        key = (quote.period, quote.quote_currency)
        if key in seen_quotes:
            raise MultiCurrencyLedgerError(
                f"duplicate FX quote for period={quote.period}, currency={quote.quote_currency}"
            )
        seen_quotes.add(key)
        fx_table[key] = _to_fraction(
            quote.numeraire_per_quote,
            f"fx_quote[{quote.period},{quote.quote_currency}]",
        )

    seen_cross: set[tuple[int, str, str]] = set()
    for cross in spec.cross_fx_quotes:
        if cross.period not in period_set:
            raise MultiCurrencyLedgerError(
                f"cross FX quote period {cross.period} outside declared periods"
            )
        pair_key = (cross.period, cross.base_currency, cross.quote_currency)
        if pair_key in seen_cross:
            raise MultiCurrencyLedgerError(
                f"duplicate cross FX quote for period={cross.period}, "
                f"{cross.base_currency}/{cross.quote_currency}"
            )
        inv_key = (cross.period, cross.quote_currency, cross.base_currency)
        if inv_key in seen_cross:
            raise MultiCurrencyLedgerError(
                f"conflicting inverse cross FX quote for period={cross.period}, "
                f"{cross.base_currency}/{cross.quote_currency}"
            )
        seen_cross.add(pair_key)
        base_key = (cross.period, cross.base_currency)
        quote_key = (cross.period, cross.quote_currency)
        if base_key not in fx_table or quote_key not in fx_table:
            raise MultiCurrencyLedgerError(
                f"cross FX quote {cross.base_currency}/{cross.quote_currency} at "
                f"period {cross.period} lacks numeraire leg quote(s)"
            )
        implied = fx_table[base_key] / fx_table[quote_key]
        supplied = _to_fraction(
            cross.quote_per_base,
            f"cross_fx_quote[{cross.period},{cross.base_currency}/{cross.quote_currency}]",
        )
        rel_diff = abs(supplied - implied) / implied
        if rel_diff > cross_tol_rel:
            raise MultiCurrencyLedgerError(
                f"triangular FX arbitrage inconsistency for "
                f"{cross.base_currency}/{cross.quote_currency} at period {cross.period}: "
                f"supplied={float(supplied):.10g}, implied={float(implied):.10g}"
            )
    return fx_table


def _lookup_fx(
    fx_table: Mapping[tuple[int, str], Fraction],
    period: int,
    currency: str,
    context: str,
) -> Fraction:
    key = (period, currency)
    if key not in fx_table:
        raise MultiCurrencyLedgerError(
            f"missing FX quote for {currency} at period {period} ({context})"
        )
    return fx_table[key]


def _check_periods_in_scope(
    mapping: Mapping[int, float], period_set: set[int], label: str
) -> None:
    extra = sorted(set(mapping) - period_set)
    if extra:
        raise MultiCurrencyLedgerError(
            f"{label} contains period(s) outside declared periods: {extra}"
        )


def _evaluate_hedge_period(
    hedge: HedgeInstrumentSpec,
    *,
    period: int,
    fx_table: Mapping[tuple[int, str], Fraction],
    bps_per_unit: Fraction,
) -> tuple[Fraction, Fraction]:
    notional_raw = hedge.notional_by_period.get(period, 0.0)
    principal_raw = hedge.principal_exchange_by_period.get(period, 0.0)
    if notional_raw == 0.0 and principal_raw == 0.0:
        return _ZERO, _ZERO
    notional = _to_fraction(notional_raw, f"hedge[{hedge.hedge_id}].notional[{period}]")
    spot = _lookup_fx(
        fx_table, period, hedge.underlying_currency, f"hedge:{hedge.hedge_id}"
    )
    settle_fx = _lookup_fx(
        fx_table, period, hedge.settlement_currency, f"hedge_settle:{hedge.hedge_id}"
    )

    gross = _ZERO
    explicit_cost = _ZERO
    if hedge.instrument_type == "forward":
        strike = _to_fraction(
            hedge.strike_numeraire_per_underlying, f"hedge[{hedge.hedge_id}].strike"
        )
        points = _to_fraction(
            hedge.forward_points_numeraire_per_underlying,
            f"hedge[{hedge.hedge_id}].forward_points",
        )
        if hedge.direction == "buy_underlying":
            if points >= _ZERO:
                gross = notional * (spot - strike)
                explicit_cost = notional * points
            else:
                # Forward discount benefit folds into gross payoff so explicit_cost >= 0.
                gross = notional * (spot - (strike + points))
                explicit_cost = _ZERO
        else:
            if points < _ZERO:
                gross = notional * (strike - spot)
                explicit_cost = notional * (-points)
            else:
                # Forward premium earned folds into gross payoff so explicit_cost >= 0.
                gross = notional * ((strike + points) - spot)
                explicit_cost = _ZERO
    elif hedge.instrument_type == "cross_currency_swap":
        x0 = _to_fraction(
            hedge.strike_numeraire_per_underlying, f"hedge[{hedge.hedge_id}].strike"
        )
        pay_rate = _to_fraction(
            hedge.swap_fixed_pay_rate_annual, f"hedge[{hedge.hedge_id}].pay_rate"
        )
        recv_rate = _to_fraction(
            hedge.swap_fixed_receive_rate_annual, f"hedge[{hedge.hedge_id}].recv_rate"
        )
        fee_bps = _to_fraction(
            hedge.swap_fee_bps_annual, f"hedge[{hedge.hedge_id}].fee_bps"
        )
        principal = _to_fraction(
            principal_raw, f"hedge[{hedge.hedge_id}].principal[{period}]"
        )
        if hedge.direction == "buy_underlying":
            # Pays numeraire fixed leg, receives foreign fixed leg & principal.
            recv_leg = notional * recv_rate * spot
            pay_leg = notional * x0 * pay_rate
            principal_settle = principal * (spot - x0)
        else:
            # Pays foreign fixed leg & principal, receives numeraire fixed leg.
            recv_leg = notional * x0 * recv_rate
            pay_leg = notional * pay_rate * spot
            principal_settle = principal * (x0 - spot)
        gross = (recv_leg - pay_leg) + principal_settle
        explicit_cost = notional * x0 * (fee_bps / bps_per_unit)
    else:
        floor = _to_fraction(
            hedge.collar_floor_numeraire_per_underlying,
            f"hedge[{hedge.hedge_id}].collar_floor",
        )
        cap = _to_fraction(
            hedge.collar_cap_numeraire_per_underlying,
            f"hedge[{hedge.hedge_id}].collar_cap",
        )
        premium = _to_fraction(
            hedge.collar_premium_numeraire_per_underlying,
            f"hedge[{hedge.hedge_id}].collar_premium",
        )
        upper_excess = spot - cap if spot > cap else _ZERO
        lower_excess = floor - spot if floor > spot else _ZERO
        if hedge.direction == "buy_underlying":
            gross = notional * (upper_excess - lower_excess)
        else:
            gross = notional * (lower_excess - upper_excess)
        explicit_cost = notional * premium

    # Confirm exact settlement-currency round-trip conservation.
    gross_settle = gross / settle_fx
    cost_settle = explicit_cost / settle_fx
    if gross_settle * settle_fx != gross or cost_settle * settle_fx != explicit_cost:
        raise MultiCurrencyLedgerError(
            f"hedge[{hedge.hedge_id}] settlement round-trip conservation failed"
        )
    return gross, explicit_cost


def evaluate_multi_currency_ledger(
    spec: MultiCurrencyLedgerSpec,
) -> MultiCurrencyLedgerResult:
    """Evaluate a multi-currency ledger in exact rational arithmetic."""
    if not isinstance(spec, MultiCurrencyLedgerSpec):
        raise MultiCurrencyLedgerError("spec must be a MultiCurrencyLedgerSpec")
    defaults = _load_defaults()
    default_numeraire = str(defaults["numeraire_currency"])
    default_reporting = str(defaults["reporting_currency"])
    bps_per_unit = _to_fraction(defaults["bps_per_unit"], "bps_per_unit")
    tol_numeraire = _to_fraction(
        defaults["conservation_tolerance_numeraire"], "conservation_tolerance_numeraire"
    )
    cross_tol_rel = _to_fraction(
        defaults["cross_rate_tolerance_rel"], "cross_rate_tolerance_rel"
    )

    numeraire = (
        spec.numeraire_currency
        if spec.numeraire_currency is not None
        else default_numeraire
    )
    reporting = (
        spec.reporting_currency
        if spec.reporting_currency is not None
        else default_reporting
    )
    lkr_compliant = numeraire == default_numeraire
    if not lkr_compliant and not spec.allow_non_lkr_numeraire_sandbox:
        raise MultiCurrencyLedgerError(
            f"numeraire_currency must be {default_numeraire!r} per "
            "docs/CURRENCY_NUMERAIRE_DECISION.md unless "
            "allow_non_lkr_numeraire_sandbox=True"
        )

    if len(spec.periods) != len(set(spec.periods)):
        raise MultiCurrencyLedgerError("periods must be unique")
    periods = tuple(sorted(spec.periods))
    period_set = set(periods)

    _check_unique_ids([t.tariff_id for t in spec.tariffs], "tariff_id")
    _check_unique_ids([leg.leg_id for leg in spec.currency_legs], "leg_id")
    _check_unique_ids([h.hedge_id for h in spec.hedges], "hedge_id")
    _check_unique_ids([tr.tranche_id for tr in spec.debt_tranches], "tranche_id")

    for tariff in spec.tariffs:
        _check_periods_in_scope(
            tariff.generation_mwh_by_period,
            period_set,
            f"tariff[{tariff.tariff_id}].generation_mwh_by_period",
        )
    for leg in spec.currency_legs:
        _check_periods_in_scope(
            leg.native_amounts_by_period, period_set, f"leg[{leg.leg_id}]"
        )
    for hedge in spec.hedges:
        _check_periods_in_scope(
            hedge.notional_by_period, period_set, f"hedge[{hedge.hedge_id}].notional"
        )
        _check_periods_in_scope(
            hedge.principal_exchange_by_period,
            period_set,
            f"hedge[{hedge.hedge_id}].principal",
        )
    for tranche in spec.debt_tranches:
        if tranche.term_sheet_evidence_status == "authenticated_term_sheet":
            if tranche.tranche_family == "F5-02":
                raise MultiCurrencyLedgerError(
                    f"tranche {tranche.tranche_id!r} (F5-02) cannot claim "
                    "authenticated_term_sheet status while #1110 and #2295 T7 HOLDs remain active"
                )
            if (
                not spec.allow_authenticated_admission
                or tranche.authenticated_evidence_sha256 is None
            ):
                raise MultiCurrencyLedgerError(
                    f"tranche {tranche.tranche_id!r} requires "
                    "allow_authenticated_admission=True and authenticated_evidence_sha256"
                )
        _check_periods_in_scope(
            tranche.principal_repayment_native_by_period,
            period_set,
            f"tranche[{tranche.tranche_id}].principal",
        )
        _check_periods_in_scope(
            tranche.interest_native_by_period,
            period_set,
            f"tranche[{tranche.tranche_id}].interest",
        )
        _check_periods_in_scope(
            tranche.fees_native_by_period,
            period_set,
            f"tranche[{tranche.tranche_id}].fees",
        )

    fx_table = _build_fx_table(
        spec,
        numeraire=numeraire,
        period_set=period_set,
        cross_tol_rel=cross_tol_rel,
    )

    rev_by_p: dict[int, Fraction] = {p: _ZERO for p in periods}
    opex_by_p: dict[int, Fraction] = {p: _ZERO for p in periods}
    tax_by_p: dict[int, Fraction] = {p: _ZERO for p in periods}
    capex_by_p: dict[int, Fraction] = {p: _ZERO for p in periods}
    gross_hedge_by_p: dict[int, Fraction] = {p: _ZERO for p in periods}
    cost_hedge_by_p: dict[int, Fraction] = {p: _ZERO for p in periods}
    ds_by_p: dict[int, Fraction] = {p: _ZERO for p in periods}

    for tariff in spec.tariffs:
        base_tariff = _to_fraction(
            tariff.base_tariff_per_mwh, f"tariff[{tariff.tariff_id}].base_tariff"
        )
        base_cpi = _to_fraction(
            tariff.base_cpi_index, f"tariff[{tariff.tariff_id}].base_cpi"
        )
        pass_through = _to_fraction(
            tariff.pass_through_share, f"tariff[{tariff.tariff_id}].pass_through"
        )
        for period, gen_raw in tariff.generation_mwh_by_period.items():
            if period not in tariff.cpi_index_by_period:
                raise MultiCurrencyLedgerError(
                    f"tariff[{tariff.tariff_id}] missing CPI index for period {period}"
                )
            cpi_t = _to_fraction(
                tariff.cpi_index_by_period[period],
                f"tariff[{tariff.tariff_id}].cpi[{period}]",
            )
            index_ratio = _ONE + pass_through * ((cpi_t / base_cpi) - _ONE)
            if index_ratio <= _ZERO:
                raise MultiCurrencyLedgerError(
                    f"tariff[{tariff.tariff_id}] index ratio <= 0 at period {period}"
                )
            gen_t = _to_fraction(
                gen_raw, f"tariff[{tariff.tariff_id}].generation[{period}]"
            )
            native_rev = gen_t * base_tariff * index_ratio
            rate = _lookup_fx(
                fx_table, period, tariff.billing_currency, f"tariff:{tariff.tariff_id}"
            )
            rev_by_p[period] += native_rev * rate

    buckets: dict[str, dict[int, Fraction]] = {
        "revenue": rev_by_p,
        "opex": opex_by_p,
        "tax": tax_by_p,
        "capex": capex_by_p,
    }
    for leg in spec.currency_legs:
        target_bucket = buckets[leg.category]
        for period, amt_raw in leg.native_amounts_by_period.items():
            amt = _to_fraction(amt_raw, f"leg[{leg.leg_id}][{period}]")
            rate = _lookup_fx(fx_table, period, leg.currency_code, f"leg:{leg.leg_id}")
            target_bucket[period] += amt * rate

    for hedge in spec.hedges:
        for period in periods:
            gross, cost = _evaluate_hedge_period(
                hedge, period=period, fx_table=fx_table, bps_per_unit=bps_per_unit
            )
            gross_hedge_by_p[period] += gross
            cost_hedge_by_p[period] += cost

    tranche_schedules: list[TranslatedTrancheSchedule] = []
    for tranche in spec.debt_tranches:
        p_nat_map: dict[str, float] = {}
        i_nat_map: dict[str, float] = {}
        f_nat_map: dict[str, float] = {}
        ds_num_map: dict[str, float] = {}
        tot_native = _ZERO
        tot_num = _ZERO
        for period in periods:
            p_nat = _to_fraction(
                tranche.principal_repayment_native_by_period.get(period, 0.0),
                f"tranche[{tranche.tranche_id}].principal[{period}]",
            )
            i_nat = _to_fraction(
                tranche.interest_native_by_period.get(period, 0.0),
                f"tranche[{tranche.tranche_id}].interest[{period}]",
            )
            f_nat = _to_fraction(
                tranche.fees_native_by_period.get(period, 0.0),
                f"tranche[{tranche.tranche_id}].fees[{period}]",
            )
            period_native = p_nat + i_nat + f_nat
            rate = _lookup_fx(
                fx_table,
                period,
                tranche.denomination_currency,
                f"tranche:{tranche.tranche_id}",
            )
            period_num = period_native * rate
            ds_by_p[period] += period_num
            tot_native += period_native
            tot_num += period_num
            p_key = str(period)
            p_nat_map[p_key] = float(p_nat)
            i_nat_map[p_key] = float(i_nat)
            f_nat_map[p_key] = float(f_nat)
            ds_num_map[p_key] = float(period_num)
        tranche_schedules.append(
            TranslatedTrancheSchedule(
                tranche_id=tranche.tranche_id,
                tranche_role=tranche.tranche_role,
                tranche_family=tranche.tranche_family,
                denomination_currency=tranche.denomination_currency,
                term_sheet_evidence_status=tranche.term_sheet_evidence_status,
                principal_native_by_period=p_nat_map,
                interest_native_by_period=i_nat_map,
                fees_native_by_period=f_nat_map,
                debt_service_numeraire_by_period=ds_num_map,
                total_debt_service_native=float(tot_native),
                total_debt_service_numeraire=float(tot_num),
            )
        )

    period_rows: list[MultiCurrencyPeriodRow] = []
    tot_rev = tot_opex = tot_tax = tot_capex = _ZERO
    tot_gross_h = tot_cost_h = tot_net_h = _ZERO
    tot_cfads_pre = tot_cfads = tot_ds = _ZERO
    tot_cfads_rep = tot_ds_rep = tot_capex_rep = _ZERO
    max_residual = _ZERO

    for period in periods:
        rev = rev_by_p[period]
        opex = opex_by_p[period]
        tax = tax_by_p[period]
        capex = capex_by_p[period]
        gross_h = gross_hedge_by_p[period]
        cost_h = cost_hedge_by_p[period]
        net_h = gross_h - cost_h
        cfads_pre = rev - opex - tax
        cfads = cfads_pre + net_h
        ds = ds_by_p[period]
        after_ds = cfads - ds

        residual = abs(cfads - (rev - opex - tax + gross_h - cost_h))
        rep_fx = _lookup_fx(fx_table, period, reporting, "reporting_currency")
        cfads_rep = cfads / rep_fx
        ds_rep = ds / rep_fx
        capex_rep = capex / rep_fx
        cost_h_rep = cost_h / rep_fx
        rep_residual = (
            abs(cfads_rep * rep_fx - cfads)
            + abs(ds_rep * rep_fx - ds)
            + abs(capex_rep * rep_fx - capex)
        )
        total_res = residual + rep_residual
        if total_res > max_residual:
            max_residual = total_res
        if total_res > tol_numeraire:
            raise MultiCurrencyLedgerError(
                f"conservation residual {float(total_res)} exceeds tolerance at period {period}"
            )

        tot_rev += rev
        tot_opex += opex
        tot_tax += tax
        tot_capex += capex
        tot_gross_h += gross_h
        tot_cost_h += cost_h
        tot_net_h += net_h
        tot_cfads_pre += cfads_pre
        tot_cfads += cfads
        tot_ds += ds
        tot_cfads_rep += cfads_rep
        tot_ds_rep += ds_rep
        tot_capex_rep += capex_rep

        period_rows.append(
            MultiCurrencyPeriodRow(
                period=period,
                revenue_numeraire=float(rev),
                opex_numeraire=float(opex),
                tax_numeraire=float(tax),
                capex_numeraire=float(capex),
                gross_hedge_payoff_numeraire=float(gross_h),
                explicit_hedge_cost_numeraire=float(cost_h),
                net_hedge_impact_numeraire=float(net_h),
                cfads_pre_hedge_numeraire=float(cfads_pre),
                cfads_numeraire=float(cfads),
                debt_service_numeraire=float(ds),
                net_cash_after_debt_service_numeraire=float(after_ds),
                cfads_reporting=float(cfads_rep),
                debt_service_reporting=float(ds_rep),
                capex_reporting=float(capex_rep),
                explicit_hedge_cost_reporting=float(cost_h_rep),
                conservation_residual_numeraire=float(total_res),
            )
        )

    unsigned: dict[str, Any] = {
        "schema_id": MULTI_CURRENCY_LEDGER_SCHEMA_ID,
        "numeraire_currency": numeraire,
        "reporting_currency": reporting,
        "lkr_primary_compliant": lkr_compliant,
        "periods": list(periods),
        "period_rows": [row.model_dump(mode="json") for row in period_rows],
        "tranche_schedules": [ts.model_dump(mode="json") for ts in tranche_schedules],
        "total_revenue_numeraire": float(tot_rev),
        "total_opex_numeraire": float(tot_opex),
        "total_tax_numeraire": float(tot_tax),
        "total_capex_numeraire": float(tot_capex),
        "total_gross_hedge_payoff_numeraire": float(tot_gross_h),
        "total_explicit_hedge_cost_numeraire": float(tot_cost_h),
        "total_net_hedge_impact_numeraire": float(tot_net_h),
        "total_cfads_pre_hedge_numeraire": float(tot_cfads_pre),
        "total_cfads_numeraire": float(tot_cfads),
        "total_debt_service_numeraire": float(tot_ds),
        "total_cfads_reporting": float(tot_cfads_rep),
        "total_debt_service_reporting": float(tot_ds_rep),
        "total_capex_reporting": float(tot_capex_rep),
        "max_conservation_residual_numeraire": float(max_residual),
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "f5_02_native_tranche_terms_admitted": False,
        "f5_01_f5_02_netted": False,
        "t7_2295_structural_only": True,
        "release_authorized": False,
    }
    digest = _ledger_digest(unsigned)
    return MultiCurrencyLedgerResult(**unsigned, ledger_sha256=digest)


def verify_multi_currency_ledger(
    ledger_or_mapping: MultiCurrencyLedgerResult | Mapping[str, Any],
    *,
    allow_non_lkr_numeraire_sandbox: bool = False,
) -> MultiCurrencyLedgerResult:
    """Verify ledger schema, HOLD union, authority flags, rollups, conservation, and SHA-256."""
    raw = (
        ledger_or_mapping.model_dump(mode="json")
        if isinstance(ledger_or_mapping, MultiCurrencyLedgerResult)
        else ledger_or_mapping
    )
    if not isinstance(raw, Mapping):
        raise MultiCurrencyLedgerError(
            "ledger must be a mapping or MultiCurrencyLedgerResult"
        )
    try:
        ledger = MultiCurrencyLedgerResult.model_validate(_normalize_tree(raw))
    except ValidationError as exc:
        raise MultiCurrencyLedgerError(f"invalid multi-currency ledger: {exc}") from exc
    if ledger.hold_union != HOLD_UNION:
        raise MultiCurrencyLedgerError(
            "ledger hold_union does not match canonical HOLD_UNION"
        )
    if ledger.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
        raise MultiCurrencyLedgerError(
            "ledger non_reliance_notice does not match canonical F5_NON_RELIANCE_NOTICE"
        )
    if (
        ledger.f5_02_native_tranche_terms_admitted is not False
        or ledger.f5_01_f5_02_netted is not False
        or ledger.t7_2295_structural_only is not True
        or ledger.release_authorized is not False
    ):
        raise MultiCurrencyLedgerError("ledger governance flags violated")
    defaults = _load_defaults()
    canonical_numeraire = str(defaults["numeraire_currency"])
    expected_compliant = ledger.numeraire_currency == canonical_numeraire
    if ledger.lkr_primary_compliant != expected_compliant:
        raise MultiCurrencyLedgerError(
            "ledger lkr_primary_compliant does not match numeraire_currency"
        )
    if not expected_compliant and not allow_non_lkr_numeraire_sandbox:
        raise MultiCurrencyLedgerError(
            f"ledger numeraire_currency must equal {canonical_numeraire!r} unless "
            "allow_non_lkr_numeraire_sandbox=True"
        )

    if not ledger.periods or sorted(set(ledger.periods)) != list(ledger.periods):
        raise MultiCurrencyLedgerError(
            "ledger periods must be non-empty and strictly increasing"
        )
    if [row.period for row in ledger.period_rows] != list(ledger.periods):
        raise MultiCurrencyLedgerError(
            "ledger period_rows must match declared periods in order"
        )

    abs_tol = float(defaults["conservation_tolerance_numeraire"])
    rel_tol = float(defaults["conservation_tolerance_rel"])
    expected_period_keys = {str(p) for p in ledger.periods}

    _check_unique_ids([ts.tranche_id for ts in ledger.tranche_schedules], "tranche_id")
    for ts in ledger.tranche_schedules:
        if (
            ts.tranche_family == "F5-02"
            and ts.term_sheet_evidence_status == "authenticated_term_sheet"
        ):
            raise MultiCurrencyLedgerError(
                f"tranche {ts.tranche_id!r} (F5-02) cannot carry "
                "authenticated_term_sheet status under #1110 / #2295 T7 HOLD"
            )
        for map_label, pmap in (
            ("principal_native_by_period", ts.principal_native_by_period),
            ("interest_native_by_period", ts.interest_native_by_period),
            ("fees_native_by_period", ts.fees_native_by_period),
            ("debt_service_numeraire_by_period", ts.debt_service_numeraire_by_period),
        ):
            if set(pmap) != expected_period_keys:
                raise MultiCurrencyLedgerError(
                    f"tranche {ts.tranche_id!r} {map_label} keys do not match periods"
                )
        native_terms = [
            ts.principal_native_by_period[k]
            + ts.interest_native_by_period[k]
            + ts.fees_native_by_period[k]
            for k in expected_period_keys
        ]
        sum_native = sum(native_terms)
        if abs(ts.total_debt_service_native - sum_native) > _scale_tol(
            abs_tol, rel_tol, ts.total_debt_service_native, sum_native, *native_terms
        ):
            raise MultiCurrencyLedgerError(
                f"tranche {ts.tranche_id!r} total_debt_service_native mismatch"
            )
        num_terms = [
            ts.debt_service_numeraire_by_period[k] for k in expected_period_keys
        ]
        sum_num = sum(num_terms)
        if abs(ts.total_debt_service_numeraire - sum_num) > _scale_tol(
            abs_tol, rel_tol, ts.total_debt_service_numeraire, sum_num, *num_terms
        ):
            raise MultiCurrencyLedgerError(
                f"tranche {ts.tranche_id!r} total_debt_service_numeraire mismatch"
            )

    max_row_res = 0.0
    for row in ledger.period_rows:
        if row.conservation_residual_numeraire > abs_tol:
            raise MultiCurrencyLedgerError(
                f"period {row.period} conservation_residual_numeraire exceeds tolerance"
            )
        max_row_res = max(max_row_res, row.conservation_residual_numeraire)
        p_key = str(row.period)
        tranche_ds_terms = [
            ts.debt_service_numeraire_by_period[p_key]
            for ts in ledger.tranche_schedules
        ]
        tranche_ds_sum = sum(tranche_ds_terms)
        if abs(row.debt_service_numeraire - tranche_ds_sum) > _scale_tol(
            abs_tol,
            rel_tol,
            row.debt_service_numeraire,
            tranche_ds_sum,
            *tranche_ds_terms,
        ):
            raise MultiCurrencyLedgerError(
                f"period {row.period} debt_service_numeraire disagrees with tranche schedules"
            )
        if (
            abs(
                row.cfads_pre_hedge_numeraire
                - (row.revenue_numeraire - row.opex_numeraire - row.tax_numeraire)
            )
            > _scale_tol(
                abs_tol,
                rel_tol,
                row.cfads_pre_hedge_numeraire,
                row.revenue_numeraire,
                row.opex_numeraire,
                row.tax_numeraire,
            )
            or abs(
                row.net_hedge_impact_numeraire
                - (row.gross_hedge_payoff_numeraire - row.explicit_hedge_cost_numeraire)
            )
            > _scale_tol(
                abs_tol,
                rel_tol,
                row.net_hedge_impact_numeraire,
                row.gross_hedge_payoff_numeraire,
                row.explicit_hedge_cost_numeraire,
            )
            or abs(
                row.cfads_numeraire
                - (row.cfads_pre_hedge_numeraire + row.net_hedge_impact_numeraire)
            )
            > _scale_tol(
                abs_tol,
                rel_tol,
                row.cfads_numeraire,
                row.cfads_pre_hedge_numeraire,
                row.net_hedge_impact_numeraire,
            )
            or abs(
                row.net_cash_after_debt_service_numeraire
                - (row.cfads_numeraire - row.debt_service_numeraire)
            )
            > _scale_tol(
                abs_tol,
                rel_tol,
                row.net_cash_after_debt_service_numeraire,
                row.cfads_numeraire,
                row.debt_service_numeraire,
            )
        ):
            raise MultiCurrencyLedgerError(
                f"period {row.period} additive cashflow identity violated"
            )

    if (
        ledger.max_conservation_residual_numeraire > abs_tol
        or ledger.max_conservation_residual_numeraire != max_row_res
    ):
        raise MultiCurrencyLedgerError(
            "ledger max_conservation_residual_numeraire invalid or exceeds tolerance"
        )

    for total_field, row_field in (
        ("total_revenue_numeraire", "revenue_numeraire"),
        ("total_opex_numeraire", "opex_numeraire"),
        ("total_tax_numeraire", "tax_numeraire"),
        ("total_capex_numeraire", "capex_numeraire"),
        ("total_gross_hedge_payoff_numeraire", "gross_hedge_payoff_numeraire"),
        ("total_explicit_hedge_cost_numeraire", "explicit_hedge_cost_numeraire"),
        ("total_net_hedge_impact_numeraire", "net_hedge_impact_numeraire"),
        ("total_cfads_pre_hedge_numeraire", "cfads_pre_hedge_numeraire"),
        ("total_cfads_numeraire", "cfads_numeraire"),
        ("total_debt_service_numeraire", "debt_service_numeraire"),
        ("total_cfads_reporting", "cfads_reporting"),
        ("total_debt_service_reporting", "debt_service_reporting"),
        ("total_capex_reporting", "capex_reporting"),
    ):
        recorded = getattr(ledger, total_field)
        terms = [getattr(row, row_field) for row in ledger.period_rows]
        recomputed = sum(terms)
        if abs(recorded - recomputed) > _scale_tol(
            abs_tol, rel_tol, recorded, recomputed, *terms
        ):
            raise MultiCurrencyLedgerError(
                f"ledger {total_field} ({recorded}) disagrees with period_rows sum ({recomputed})"
            )

    expected_sha = _ledger_digest(ledger.model_dump(mode="json"))
    if not hmac.compare_digest(ledger.ledger_sha256, expected_sha):
        raise MultiCurrencyLedgerError("ledger_sha256 mismatch")
    return ledger


def evaluate_multi_currency_ledger_from_config(
    ledger_cfg: Mapping[str, Any],
) -> MultiCurrencyLedgerResult:
    """Parse a mapping/YAML ``multi_currency_ledger`` block and evaluate strictly."""
    if not isinstance(ledger_cfg, Mapping):
        raise MultiCurrencyLedgerError("multi_currency_ledger config must be a mapping")
    normalized = _normalize_tree(ledger_cfg)
    if "enabled" in normalized:
        enabled = normalized.pop("enabled")
        if enabled is not True:
            raise MultiCurrencyLedgerError(
                "multi_currency_ledger.enabled must be True to evaluate"
            )
    try:
        spec = MultiCurrencyLedgerSpec.model_validate(normalized)
    except ValidationError as exc:
        raise MultiCurrencyLedgerError(
            f"invalid multi_currency_ledger spec: {exc}"
        ) from exc
    result = evaluate_multi_currency_ledger(spec)
    return verify_multi_currency_ledger(
        result,
        allow_non_lkr_numeraire_sandbox=spec.allow_non_lkr_numeraire_sandbox,
    )


__all__ = [
    "MULTI_CURRENCY_LEDGER_SCHEMA_ID",
    "CrossFXQuote",
    "CurrencyLeg",
    "HedgeInstrumentSpec",
    "InflationIndexedTariffSpec",
    "MultiCurrencyLedgerError",
    "MultiCurrencyLedgerResult",
    "MultiCurrencyLedgerSpec",
    "MultiCurrencyPeriodRow",
    "NativeDebtTrancheSpec",
    "TransactionFXQuote",
    "TranslatedTrancheSchedule",
    "evaluate_multi_currency_ledger",
    "evaluate_multi_currency_ledger_from_config",
    "verify_multi_currency_ledger",
]
