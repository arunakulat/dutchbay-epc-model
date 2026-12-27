"""Default-off payment-support record and advisory exposure schema (#2295 T4, #1399).

Provides strict, immutable Pydantic v2 input and reconciliation models for an optional
``Financing_Terms.payment_support`` block carrying instrument kind, coverage months,
annual and upfront fee percentages, currency, issuer role, evidence tier, and source
reference.

Default-off and KPI-neutral: when ``Financing_Terms.payment_support`` is omitted,
:func:`extract_payment_support_block` and :func:`parse_payment_support_block` return
``None`` and no canonical debt sizing, tax, cashflow, DSCR, IRR, or NPV output is
altered. Even when present, ``authenticated_lender_commitment`` and ``finance_eligible``
remain locked strictly to ``False``: typed scenario metadata never self-certifies as an
authenticated lender commitment and does not enter engine cashflows.

Because payment-support cashflows are not admitted into the debt or waterfall engine
until authenticated term-sheet terms are separately wired, :func:`parse_payment_support_block`
refuses ``enabled: true`` (and refuses non-default support terms that omit ``enabled: false``)
with an actionable error (#2295 T4, #1399).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

PaymentSupportInstrumentKind = Literal[
    "none",
    "standby_lc",
    "receivables_facility",
    "sovereign_guarantee",
    "escrow_account",
]
PaymentSupportCurrency = Literal["USD", "LKR", "EUR", "JPY", "GBP", "OTHER"]
PaymentSupportIssuerRole = Literal[
    "lender_required_borrower_funded",
    "offtaker_provided_seller_favour",
]

VALID_PAYMENT_SUPPORT_INSTRUMENTS: frozenset[str] = frozenset(
    {
        "none",
        "standby_lc",
        "receivables_facility",
        "sovereign_guarantee",
        "escrow_account",
    }
)
VALID_PAYMENT_SUPPORT_CURRENCIES: frozenset[str] = frozenset(
    {"USD", "LKR", "EUR", "JPY", "GBP", "OTHER"}
)
VALID_PAYMENT_SUPPORT_ISSUER_ROLES: frozenset[str] = frozenset(
    {
        "lender_required_borrower_funded",
        "offtaker_provided_seller_favour",
    }
)
UNAUTHENTICATED_DEFAULT_TIERS: frozenset[str] = frozenset({"assumption", "placeholder"})
_EVIDENCE_REGISTER_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "evidence_register.yaml"
)


@lru_cache(maxsize=1)
def load_payment_support_evidence_tiers() -> tuple[str, ...]:
    """Load canonical assumption evidence tiers from ``config/evidence_register.yaml``."""
    if not _EVIDENCE_REGISTER_PATH.is_file():
        raise ValueError(
            f"canonical evidence taxonomy missing at {_EVIDENCE_REGISTER_PATH}"
        )
    raw = yaml.safe_load(_EVIDENCE_REGISTER_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("config/evidence_register.yaml must parse to a mapping")
    tiers = raw.get("evidence_tiers")
    if (
        not isinstance(tiers, list)
        or not tiers
        or any(type(item) is not str or not item.strip() for item in tiers)
    ):
        raise ValueError(
            "config/evidence_register.yaml must declare a non-empty string list 'evidence_tiers'"
        )
    return tuple(item.strip() for item in tiers)


def _to_plain(value: Any) -> Any:
    """Recursively convert generic mappings/sequences (e.g. OmegaConf) to plain containers."""
    if isinstance(value, Mapping):
        return {k: _to_plain(v) for k, v in value.items()}
    if isinstance(value, (str, bytes, bytearray)):
        return value
    if isinstance(value, Sequence):
        return [_to_plain(v) for v in value]
    return value


def _is_boolean_scalar(value: Any) -> bool:
    """Return True for Python ``bool`` and NumPy ``bool`` / ``bool_`` scalars."""
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _check_strict_bool(value: Any, *, field_name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field_name} must be a strict bool, got {value!r}")
    return value


def _check_non_negative_finite_float(
    value: Any, *, field_name: str, check_pct_upper: bool = False
) -> float:
    if _is_boolean_scalar(value) or not isinstance(value, (int, float)):
        raise ValueError(
            f"{field_name} must be a finite number (bool/string rejected), got {value!r}"
        )
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{field_name} overflows float range: {value!r}") from exc
    if not math.isfinite(number):
        raise ValueError(f"{field_name} must be finite, got {value!r}")
    if number < 0.0:
        raise ValueError(f"{field_name} must be non-negative, got {value!r}")
    if check_pct_upper and number > 100.0:
        raise ValueError(f"{field_name} must lie in [0.0, 100.0], got {value!r}")
    return 0.0 if number == 0.0 else number


def _check_optional_source_reference(value: Any) -> str | None:
    if value is None:
        return None
    if type(value) is not str:
        raise ValueError(
            f"source_reference must be a string or None, got {type(value).__name__}"
        )
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("source_reference must not be blank when provided")
    if len(cleaned) > 500:
        raise ValueError("source_reference exceeds maximum length of 500 characters")
    return cleaned


class PaymentSupportInput(BaseModel):
    """Typed, immutable record/advisory ``Financing_Terms.payment_support`` input (#2295 T4).

    Distinguishes lender-required borrower-funded debt-service/payment support
    (``lender_required_borrower_funded``) from offtaker-provided seller-favour PPA
    payment security (``offtaker_provided_seller_favour``) per #1399.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    instrument_kind: PaymentSupportInstrumentKind = "none"
    coverage_months: float | None = None
    annual_fee_pct: float | None = None
    upfront_fee_pct: float | None = None
    currency: PaymentSupportCurrency = "USD"
    issuer_role: PaymentSupportIssuerRole = "lender_required_borrower_funded"
    evidence_tier: str = "assumption"
    source_reference: str | None = None
    authenticated_lender_commitment: Literal[False] = False
    finance_eligible: Literal[False] = False

    @field_validator("enabled", mode="before")
    @classmethod
    def _validate_enabled(cls, value: Any) -> bool:
        return _check_strict_bool(value, field_name="enabled")

    @field_validator(
        "authenticated_lender_commitment", "finance_eligible", mode="before"
    )
    @classmethod
    def _validate_locked_false(cls, value: Any, info: Any) -> Literal[False]:
        flag = _check_strict_bool(value, field_name=str(info.field_name))
        if flag is not False:
            raise ValueError(f"{info.field_name} must remain False")
        return False

    @field_validator("instrument_kind", mode="before")
    @classmethod
    def _validate_instrument_kind(cls, value: Any) -> PaymentSupportInstrumentKind:
        if type(value) is not str or value not in VALID_PAYMENT_SUPPORT_INSTRUMENTS:
            raise ValueError(
                f"instrument_kind must be one of {sorted(VALID_PAYMENT_SUPPORT_INSTRUMENTS)}, "
                f"got {value!r}"
            )
        return value  # type: ignore[return-value]

    @field_validator("coverage_months", mode="before")
    @classmethod
    def _validate_coverage_months(cls, value: Any) -> float | None:
        if value is None:
            return None
        return _check_non_negative_finite_float(
            value, field_name="coverage_months", check_pct_upper=False
        )

    @field_validator("annual_fee_pct", "upfront_fee_pct", mode="before")
    @classmethod
    def _validate_fee_pct(cls, value: Any, info: Any) -> float | None:
        if value is None:
            return None
        return _check_non_negative_finite_float(
            value, field_name=str(info.field_name), check_pct_upper=True
        )

    @field_validator("currency", mode="before")
    @classmethod
    def _validate_currency(cls, value: Any) -> PaymentSupportCurrency:
        if type(value) is not str or value not in VALID_PAYMENT_SUPPORT_CURRENCIES:
            raise ValueError(
                f"currency must be one of {sorted(VALID_PAYMENT_SUPPORT_CURRENCIES)}, "
                f"got {value!r}"
            )
        return value  # type: ignore[return-value]

    @field_validator("issuer_role", mode="before")
    @classmethod
    def _validate_issuer_role(cls, value: Any) -> PaymentSupportIssuerRole:
        if type(value) is not str or value not in VALID_PAYMENT_SUPPORT_ISSUER_ROLES:
            raise ValueError(
                f"issuer_role must be one of {sorted(VALID_PAYMENT_SUPPORT_ISSUER_ROLES)}, "
                f"got {value!r}"
            )
        return value  # type: ignore[return-value]

    @field_validator("evidence_tier", mode="before")
    @classmethod
    def _validate_evidence_tier(cls, value: Any) -> str:
        allowed = load_payment_support_evidence_tiers()
        if type(value) is not str or value not in allowed:
            raise ValueError(
                f"evidence_tier must be one of {list(allowed)} "
                f"(config/evidence_register.yaml), got {value!r}"
            )
        return value

    @field_validator("source_reference", mode="before")
    @classmethod
    def _validate_source_reference(cls, value: Any) -> str | None:
        return _check_optional_source_reference(value)

    @model_validator(mode="after")
    def _validate_invariants(self) -> PaymentSupportInput:
        if (
            self.evidence_tier not in UNAUTHENTICATED_DEFAULT_TIERS
            and self.source_reference is None
        ):
            raise ValueError(
                f"evidence_tier={self.evidence_tier!r} requires an explicit "
                "non-empty source_reference"
            )
        return self


class PaymentSupportExposureSummary(BaseModel):
    """Closed-form advisory payment-support exposure and fee summary (#2295 T4, #1399)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    instrument_kind: PaymentSupportInstrumentKind
    issuer_role: PaymentSupportIssuerRole
    currency: PaymentSupportCurrency
    evidence_tier: str
    source_reference: str | None = None
    coverage_months: float
    annual_debt_service_usd: float
    coverage_size_usd: float
    annual_fee_pct: float
    upfront_fee_pct: float
    annual_fee_usd: float
    upfront_fee_usd: float
    used_by_model: Literal[False] = False
    authenticated_lender_commitment: Literal[False] = False
    finance_eligible: Literal[False] = False

    @field_validator(
        "used_by_model",
        "authenticated_lender_commitment",
        "finance_eligible",
        mode="before",
    )
    @classmethod
    def _validate_summary_locked_false(cls, value: Any, info: Any) -> Literal[False]:
        flag = _check_strict_bool(value, field_name=str(info.field_name))
        if flag is not False:
            raise ValueError(f"{info.field_name} must remain False")
        return False


def reconcile_payment_support_exposure(
    spec: PaymentSupportInput,
    annual_debt_service_usd: float,
) -> PaymentSupportExposureSummary:
    """Compute closed-form advisory LC/facility coverage size and fees in USD.

    Formulae:
        - ``coverage_size_usd = (coverage_months / 12.0) * annual_debt_service_usd``
        - ``annual_fee_usd = coverage_size_usd * (annual_fee_pct / 100.0)``
        - ``upfront_fee_usd = coverage_size_usd * (upfront_fee_pct / 100.0)``

    Args:
        spec: Validated :class:`PaymentSupportInput` record.
        annual_debt_service_usd: Non-negative finite annual debt service reference in USD.

    Returns:
        Immutable :class:`PaymentSupportExposureSummary` with non-reliance flags locked False.

    Raises:
        ValueError: If ``spec`` is not a :class:`PaymentSupportInput`, if
            ``annual_debt_service_usd`` is boolean/non-finite/negative, if non-empty
            support terms omit ``coverage_months``, or if arithmetic overflows.
    """
    if not isinstance(spec, PaymentSupportInput):
        raise ValueError(
            f"spec must be a PaymentSupportInput, got {type(spec).__name__}"
        )
    ds_usd = _check_non_negative_finite_float(
        annual_debt_service_usd,
        field_name="annual_debt_service_usd",
        check_pct_upper=False,
    )
    if spec.coverage_months is None:
        if (
            spec.instrument_kind != "none"
            or spec.annual_fee_pct is not None
            or spec.upfront_fee_pct is not None
        ):
            raise ValueError(
                "coverage_months must be specified to reconcile non-empty "
                "payment_support exposure"
            )
        effective_months = 0.0
    else:
        effective_months = spec.coverage_months

    effective_annual_pct = 0.0 if spec.annual_fee_pct is None else spec.annual_fee_pct
    effective_upfront_pct = (
        0.0 if spec.upfront_fee_pct is None else spec.upfront_fee_pct
    )

    coverage_size_usd = (
        effective_months / 12.0  # arch01: calendar months per year unit conversion
    ) * ds_usd
    annual_fee_usd = coverage_size_usd * (
        effective_annual_pct / 100.0  # arch01: percentage to decimal unit conversion
    )
    upfront_fee_usd = coverage_size_usd * (
        effective_upfront_pct / 100.0  # arch01: percentage to decimal unit conversion
    )
    if not (
        math.isfinite(coverage_size_usd)
        and math.isfinite(annual_fee_usd)
        and math.isfinite(upfront_fee_usd)
    ):
        raise ValueError(
            "payment_support exposure calculation overflowed finite float range"
        )

    return PaymentSupportExposureSummary(
        instrument_kind=spec.instrument_kind,
        issuer_role=spec.issuer_role,
        currency=spec.currency,
        evidence_tier=spec.evidence_tier,
        source_reference=spec.source_reference,
        coverage_months=effective_months,
        annual_debt_service_usd=ds_usd,
        coverage_size_usd=0.0 if coverage_size_usd == 0.0 else coverage_size_usd,
        annual_fee_pct=effective_annual_pct,
        upfront_fee_pct=effective_upfront_pct,
        annual_fee_usd=0.0 if annual_fee_usd == 0.0 else annual_fee_usd,
        upfront_fee_usd=0.0 if upfront_fee_usd == 0.0 else upfront_fee_usd,
    )


def extract_payment_support_block(
    scenario_config: Mapping[str, Any],
) -> PaymentSupportInput | None:
    """Extract optional ``Financing_Terms.payment_support`` block from a scenario mapping.

    Returns ``None`` when ``Financing_Terms`` or its ``payment_support`` key is omitted so
    existing scenarios remain byte-identical and KPI-neutral. Raises ``ValueError`` when
    present but malformed (including explicit ``payment_support: null``).
    """
    if not isinstance(scenario_config, Mapping):
        raise ValueError(
            f"scenario_config must be a mapping, got {type(scenario_config).__name__}"
        )
    section_matches = [
        (str(k), v)
        for k, v in scenario_config.items()
        if str(k).lower() == "financing_terms"
    ]
    if len(section_matches) > 1:
        names = [name for name, _ in section_matches]
        raise ValueError(
            f"ambiguous duplicate financing terms sections: {names} (#2295 T4)"
        )
    if not section_matches:
        return None
    section_name, section_value = section_matches[0]
    if not isinstance(section_value, Mapping):
        return None

    ps_matches = [
        (str(k), v)
        for k, v in section_value.items()
        if str(k).lower() == "payment_support"
    ]
    if not ps_matches:
        return None
    if len(ps_matches) > 1:
        raise ValueError(
            f"{section_name} declares duplicate 'payment_support' keys (#2295 T4)"
        )
    ps_key, raw_block = ps_matches[0]
    path = f"{section_name}.{ps_key}"
    if not isinstance(raw_block, Mapping):
        raise ValueError(
            f"{path} must be a mapping, got {type(raw_block).__name__} (#2295 T4)"
        )
    plain = _to_plain(raw_block)
    return PaymentSupportInput.model_validate(plain)


def parse_payment_support_block(
    scenario_config: Mapping[str, Any],
) -> PaymentSupportInput | None:
    """Validate ``Financing_Terms.payment_support`` as a record/advisory block or refuse ``enabled: true``.

    Payment-support cashflows are not wired into debt sizing or the three-statement
    waterfall until authenticated term-sheet cashflow admission is separately enabled.
    A block with ``enabled: true`` (or non-default support terms omitting ``enabled``)
    is therefore refused at the admission boundary so no scenario silently assumes
    modelled cashflow protection (#2295 T4, #1399).

    Raises:
        ValueError: If the block is malformed, if ``enabled`` is True, or if support
            terms are declared without explicitly stating ``enabled: false``.
    """
    block = extract_payment_support_block(scenario_config)
    if block is None:
        return None
    where = "Financing_Terms.payment_support"
    remedy = (
        f"{where} is currently record/advisory-only and does not alter engine debt sizing "
        "or cashflows until authenticated term-sheet cashflow admission is separately "
        f"enabled. Set {where}.enabled: false to record advisory disclosure (#2295 T4, #1399)"
    )
    if block.enabled:
        raise ValueError(f"{where}.enabled: true is refused. {remedy}")
    has_declared_terms = (
        block.instrument_kind != "none"
        or block.coverage_months is not None
        or block.annual_fee_pct is not None
        or block.upfront_fee_pct is not None
        or block.source_reference is not None
    )
    if has_declared_terms and "enabled" not in block.model_fields_set:
        raise ValueError(
            f"{where} declares payment-support terms but does not state enabled. {remedy}"
        )
    return block


__all__ = [
    "UNAUTHENTICATED_DEFAULT_TIERS",
    "VALID_PAYMENT_SUPPORT_CURRENCIES",
    "VALID_PAYMENT_SUPPORT_INSTRUMENTS",
    "VALID_PAYMENT_SUPPORT_ISSUER_ROLES",
    "PaymentSupportCurrency",
    "PaymentSupportExposureSummary",
    "PaymentSupportInput",
    "PaymentSupportInstrumentKind",
    "PaymentSupportIssuerRole",
    "extract_payment_support_block",
    "load_payment_support_evidence_tiers",
    "parse_payment_support_block",
    "reconcile_payment_support_exposure",
]
