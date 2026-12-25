"""Default-off multi-facility schedule input schema (#2295 T7/T8, slice 3).

Provides strict, immutable Pydantic v2 input models for an optional
``Financing_Terms.facilities`` block carrying explicit denomination currency,
repayment currency, evidence tier, source reference, and optional dated cashflow
rows per debt facility.

Default-off and KPI-neutral: when ``Financing_Terms.facilities`` is omitted,
:func:`extract_facilities_block` returns ``None`` and no canonical sizing, tax,
cashflow, DSCR, IRR, or NPV output is altered. Even when present and enabled,
``authenticated_lender_commitment`` and ``finance_eligible`` remain locked to
``False``: typed scenario inputs never self-certify as authenticated lender
commitments and do not replace the canonical debt engine.

The model does not size or service debt from this list. A model run therefore refuses a list
that is switched on, or that does not say whether it is (:func:`recorded_facilities_block`).
With ``enabled: false`` the list is a record that only the bankability pack reports, marked as
not used by the model.

Mapping to ``config/evidence_register.yaml``'s assumption taxonomy:
- ``"assumption"`` -> ``"assumption"``
- ``"indicative"`` -> ``"vendor_quote"``
- ``"executed_term_sheet"`` -> ``"contracted"``
- ``"facility_agreement"`` -> ``"contracted"``
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
    model_validator,
)

from finance.debt.committed_schedule import NativeAmount

DEFAULT_ASSUMPTION_SOURCE_REFERENCE = "unauthenticated_scenario_assumption"
_FACILITY_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_ISO_DATE_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")
_MAX_LABEL_LENGTH = 200
_MAX_SOURCE_REF_LENGTH = 500
_MAX_INTEREST_RATE_PCT = 100.0
_MIN_TENOR_YEARS = 1
_MAX_TENOR_YEARS = 40
_PRINCIPAL_TOL = 1e-6
_LKR_EQUIV_REL_TOL = 1e-10
_LKR_EQUIV_ABS_TOL = 1e-6

CurrencyCode = Literal["LKR", "USD"]
FacilityEvidenceTier = Literal[
    "assumption",
    "indicative",
    "executed_term_sheet",
    "facility_agreement",
]

EVIDENCE_TIER_TO_REGISTER_MAP: dict[FacilityEvidenceTier, str] = {
    "assumption": "assumption",
    "indicative": "vendor_quote",
    "executed_term_sheet": "contracted",
    "facility_agreement": "contracted",
}

_VALID_CURRENCIES = frozenset({"LKR", "USD"})
_VALID_EVIDENCE_TIERS = frozenset(EVIDENCE_TIER_TO_REGISTER_MAP)


def _to_plain(value: Any) -> Any:
    """Recursively convert generic mappings/sequences (e.g. OmegaConf) to plain containers."""
    if isinstance(value, Mapping):
        return {k: _to_plain(v) for k, v in value.items()}
    if isinstance(value, (str, bytes, bytearray)):
        return value
    if isinstance(value, Sequence):
        return [_to_plain(v) for v in value]
    return value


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


def _check_strict_date(value: Any, *, field_name: str) -> date:
    if isinstance(value, datetime):
        raise ValueError(
            f"{field_name} must be an ISO YYYY-MM-DD date, not datetime {value!r}"
        )
    if isinstance(value, date):
        return value
    if isinstance(value, str) and _ISO_DATE_RE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(
                f"{field_name} is not a valid calendar date: {value!r}"
            ) from exc
    raise ValueError(f"{field_name} must be an ISO YYYY-MM-DD date, got {value!r}")


def _check_bounded_text(value: Any, *, field_name: str, max_length: int) -> str:
    if type(value) is not str:
        raise ValueError(f"{field_name} must be a string, got {type(value).__name__}")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must be a non-empty string")
    if len(cleaned) > max_length:
        raise ValueError(
            f"{field_name} exceeds maximum length of {max_length} characters"
        )
    return cleaned


def _check_strict_bool(value: Any, *, field_name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field_name} must be a strict bool, got {value!r}")
    return value


def _check_currency(value: Any, *, field_name: str) -> CurrencyCode:
    if type(value) is not str or value not in _VALID_CURRENCIES:
        raise ValueError(
            f"{field_name} must be one of {sorted(_VALID_CURRENCIES)}, got {value!r}"
        )
    return value  # type: ignore[return-value]


class FacilityScheduleRow(BaseModel):
    """One dated cashflow event for a single debt facility."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    payment_date: date
    drawdown_amount: float = 0.0
    principal_repayment: float = 0.0
    interest_payment: float = 0.0
    fee_payment: float = 0.0

    @field_validator("payment_date", mode="before")
    @classmethod
    def _validate_payment_date(cls, value: Any) -> date:
        return _check_strict_date(value, field_name="payment_date")

    @field_validator(
        "drawdown_amount",
        "principal_repayment",
        "interest_payment",
        "fee_payment",
        mode="before",
    )
    @classmethod
    def _validate_amount(cls, value: Any, info: Any) -> float:
        return _check_finite_float(
            value, field_name=str(info.field_name), positive=False
        )


class FacilityInputSpec(BaseModel):
    """Typed, immutable specification of one debt facility input."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    facility_id: str
    label: str
    denomination_currency: CurrencyCode
    repayment_currency: CurrencyCode
    principal_amount: float
    interest_rate_pct: float
    tenor_years: StrictInt = Field(ge=_MIN_TENOR_YEARS, le=_MAX_TENOR_YEARS)
    grace_period_years: StrictInt = Field(ge=0)
    evidence_tier: FacilityEvidenceTier = "assumption"
    source_reference: str = DEFAULT_ASSUMPTION_SOURCE_REFERENCE
    committed_schedule: tuple[FacilityScheduleRow, ...] = ()

    @field_validator("facility_id", mode="before")
    @classmethod
    def _validate_facility_id(cls, value: Any) -> str:
        if type(value) is not str or not _FACILITY_ID_RE.fullmatch(value):
            raise ValueError(
                "facility_id must match [A-Za-z0-9][A-Za-z0-9._-]{0,63}, "
                f"got {value!r}"
            )
        return value

    @field_validator("label", mode="before")
    @classmethod
    def _validate_label(cls, value: Any) -> str:
        return _check_bounded_text(
            value, field_name="label", max_length=_MAX_LABEL_LENGTH
        )

    @field_validator("denomination_currency", "repayment_currency", mode="before")
    @classmethod
    def _validate_currency(cls, value: Any, info: Any) -> CurrencyCode:
        return _check_currency(value, field_name=str(info.field_name))

    @field_validator("principal_amount", mode="before")
    @classmethod
    def _validate_principal(cls, value: Any) -> float:
        return _check_finite_float(value, field_name="principal_amount", positive=True)

    @field_validator("interest_rate_pct", mode="before")
    @classmethod
    def _validate_interest_rate_pct(cls, value: Any) -> float:
        rate = _check_finite_float(
            value, field_name="interest_rate_pct", positive=False
        )
        if rate > _MAX_INTEREST_RATE_PCT:
            raise ValueError(
                f"interest_rate_pct must be <= {_MAX_INTEREST_RATE_PCT}, got {value!r}"
            )
        return rate

    @field_validator("evidence_tier", mode="before")
    @classmethod
    def _validate_evidence_tier(cls, value: Any) -> FacilityEvidenceTier:
        if type(value) is not str or value not in _VALID_EVIDENCE_TIERS:
            raise ValueError(
                f"evidence_tier must be one of {sorted(_VALID_EVIDENCE_TIERS)}, "
                f"got {value!r}"
            )
        return value  # type: ignore[return-value]

    @field_validator("source_reference", mode="before")
    @classmethod
    def _validate_source_reference(cls, value: Any) -> str:
        return _check_bounded_text(
            value,
            field_name="source_reference",
            max_length=_MAX_SOURCE_REF_LENGTH,
        )

    @field_validator("committed_schedule", mode="before")
    @classmethod
    def _validate_schedule_container(cls, value: Any) -> tuple[Any, ...]:
        if isinstance(value, (str, bytes, bytearray, Mapping)) or not isinstance(
            value, Sequence
        ):
            raise ValueError(
                "committed_schedule must be a list or tuple of row mappings"
            )
        return tuple(value)

    @model_validator(mode="after")
    def _validate_invariants(self) -> FacilityInputSpec:
        if self.grace_period_years >= self.tenor_years:
            raise ValueError(
                f"grace_period_years ({self.grace_period_years}) must be strictly "
                f"less than tenor_years ({self.tenor_years})"
            )
        if (
            self.evidence_tier != "assumption"
            and self.source_reference == DEFAULT_ASSUMPTION_SOURCE_REFERENCE
        ):
            raise ValueError(
                f"evidence_tier={self.evidence_tier!r} requires an explicit "
                "non-default source_reference"
            )
        prev_date: date | None = None
        for idx, row in enumerate(self.committed_schedule):
            if prev_date is not None and row.payment_date <= prev_date:
                raise ValueError(
                    f"committed_schedule[{idx}].payment_date ({row.payment_date}) "
                    f"must be strictly after {prev_date}"
                )
            prev_date = row.payment_date
        if self.committed_schedule and (
            self.denomination_currency == self.repayment_currency
        ):
            total_principal = math.fsum(
                row.principal_repayment for row in self.committed_schedule
            )
            if total_principal > self.principal_amount + _PRINCIPAL_TOL:
                raise ValueError(
                    f"facility {self.facility_id!r}: scheduled principal repayment "
                    f"({total_principal:.6f} {self.repayment_currency}) exceeds "
                    f"principal_amount ({self.principal_amount:.6f} "
                    f"{self.denomination_currency})"
                )
        return self


class FinancingFacilitiesBlock(BaseModel):
    """Default-off ``Financing_Terms.facilities`` input block."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    facilities: tuple[FacilityInputSpec, ...] = ()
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

    @field_validator("facilities", mode="before")
    @classmethod
    def _validate_facilities_container(cls, value: Any) -> tuple[Any, ...]:
        if isinstance(value, (str, bytes, bytearray, Mapping)) or not isinstance(
            value, Sequence
        ):
            raise ValueError("facilities must be a list or tuple of facility specs")
        return tuple(value)

    @model_validator(mode="after")
    def _validate_facilities(self) -> FinancingFacilitiesBlock:
        if self.enabled and not self.facilities:
            raise ValueError("facilities must be non-empty when enabled is True")
        seen: set[str] = set()
        for fac in self.facilities:
            if fac.facility_id in seen:
                raise ValueError(f"duplicate facility_id: {fac.facility_id!r}")
            seen.add(fac.facility_id)
        return self


class FacilityScheduleSummary(BaseModel):
    """Reconciled native and LKR-equivalent totals for one facility input."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    facility_id: str
    denomination_currency: CurrencyCode
    repayment_currency: CurrencyCode
    row_count: StrictInt = Field(ge=0)
    principal_amount: float
    total_drawdown: float
    total_principal_repayment: float
    total_interest_payment: float
    total_fee_payment: float
    total_service_repayment_native: float
    remaining_principal_balance: float
    lkr_per_usd: float
    principal_lkr_equiv: float
    total_drawdown_lkr_equiv: float
    total_principal_lkr_equiv: float
    total_interest_lkr_equiv: float
    total_fee_lkr_equiv: float
    total_service_lkr_equiv: float
    remaining_balance_lkr_equiv: float
    authenticated_lender_commitment: Literal[False] = False
    finance_eligible: Literal[False] = False


def row_to_native_amounts(
    spec: FacilityInputSpec, row: FacilityScheduleRow
) -> dict[str, NativeAmount]:
    """Convert one dated schedule row to explicit ``NativeAmount`` values."""
    if not isinstance(spec, FacilityInputSpec):
        raise ValueError(f"spec must be a FacilityInputSpec, got {type(spec).__name__}")
    if not isinstance(row, FacilityScheduleRow):
        raise ValueError(f"row must be a FacilityScheduleRow, got {type(row).__name__}")
    return {
        "drawdown": NativeAmount(
            currency=spec.denomination_currency,
            amount=row.drawdown_amount,
            source_reference=spec.source_reference,
        ),
        "principal_repayment": NativeAmount(
            currency=spec.repayment_currency,
            amount=row.principal_repayment,
            source_reference=spec.source_reference,
        ),
        "interest_payment": NativeAmount(
            currency=spec.repayment_currency,
            amount=row.interest_payment,
            source_reference=spec.source_reference,
        ),
        "fee_payment": NativeAmount(
            currency=spec.repayment_currency,
            amount=row.fee_payment,
            source_reference=spec.source_reference,
        ),
    }


def to_native_amounts(spec: FacilityInputSpec) -> dict[str, NativeAmount]:
    """Convert facility principal and scheduled totals into ``NativeAmount`` objects.

    ``remaining_principal_balance`` is included only when ``denomination_currency``
    equals ``repayment_currency`` so USD and LKR amounts are never subtracted directly.
    For cross-currency facilities, call :func:`reconcile_facility_schedule`.
    """
    if not isinstance(spec, FacilityInputSpec):
        raise ValueError(f"spec must be a FacilityInputSpec, got {type(spec).__name__}")
    total_drawdown = math.fsum(row.drawdown_amount for row in spec.committed_schedule)
    total_principal = math.fsum(
        row.principal_repayment for row in spec.committed_schedule
    )
    total_interest = math.fsum(row.interest_payment for row in spec.committed_schedule)
    total_fees = math.fsum(row.fee_payment for row in spec.committed_schedule)

    out: dict[str, NativeAmount] = {
        "principal": NativeAmount(
            currency=spec.denomination_currency,
            amount=spec.principal_amount,
            source_reference=spec.source_reference,
        ),
        "total_drawdown": NativeAmount(
            currency=spec.denomination_currency,
            amount=total_drawdown,
            source_reference=spec.source_reference,
        ),
        "total_principal_repayment": NativeAmount(
            currency=spec.repayment_currency,
            amount=total_principal,
            source_reference=spec.source_reference,
        ),
        "total_interest_payment": NativeAmount(
            currency=spec.repayment_currency,
            amount=total_interest,
            source_reference=spec.source_reference,
        ),
        "total_fee_payment": NativeAmount(
            currency=spec.repayment_currency,
            amount=total_fees,
            source_reference=spec.source_reference,
        ),
    }
    if spec.denomination_currency == spec.repayment_currency:
        remaining = max(0.0, spec.principal_amount - total_principal)
        out["remaining_principal_balance"] = NativeAmount(
            currency=spec.denomination_currency,
            amount=remaining,
            source_reference=spec.source_reference,
        )
    return out


def reconcile_facility_schedule(
    spec: FacilityInputSpec, *, lkr_per_usd: float
) -> FacilityScheduleSummary:
    """Reconcile scheduled totals and LKR equivalents via ``NativeAmount.value_lkr``."""
    if not isinstance(spec, FacilityInputSpec):
        raise ValueError(f"spec must be a FacilityInputSpec, got {type(spec).__name__}")
    fx = _check_finite_float(lkr_per_usd, field_name="lkr_per_usd", positive=True)

    # Validate every row converts cleanly to NativeAmount in its declared currencies.
    row_drawdowns: list[float] = []
    row_principals: list[float] = []
    row_interests: list[float] = []
    row_fees: list[float] = []
    for row in spec.committed_schedule:
        native_row = row_to_native_amounts(spec, row)
        row_drawdowns.append(native_row["drawdown"].amount)
        row_principals.append(native_row["principal_repayment"].amount)
        row_interests.append(native_row["interest_payment"].amount)
        row_fees.append(native_row["fee_payment"].amount)

    natives = to_native_amounts(spec)
    principal_lkr = natives["principal"].value_lkr(fx)
    drawdown_lkr = natives["total_drawdown"].value_lkr(fx)
    principal_repaid_lkr = natives["total_principal_repayment"].value_lkr(fx)
    interest_lkr = natives["total_interest_payment"].value_lkr(fx)
    fee_lkr = natives["total_fee_payment"].value_lkr(fx)

    principal_tol_lkr = (
        _PRINCIPAL_TOL * fx if spec.denomination_currency == "USD" else _PRINCIPAL_TOL
    )
    if principal_repaid_lkr > principal_lkr + principal_tol_lkr:
        raise ValueError(
            f"facility {spec.facility_id!r}: LKR-equivalent principal repayment "
            f"({principal_repaid_lkr:.6f} LKR) exceeds principal "
            f"({principal_lkr:.6f} LKR) at lkr_per_usd={fx}"
        )

    remaining_lkr = max(0.0, principal_lkr - principal_repaid_lkr)
    if spec.denomination_currency == spec.repayment_currency:
        remaining_native = natives["remaining_principal_balance"].amount
        expected_remaining_lkr = natives["remaining_principal_balance"].value_lkr(fx)
        if not math.isclose(
            remaining_lkr,
            expected_remaining_lkr,
            rel_tol=_LKR_EQUIV_REL_TOL,
            abs_tol=_LKR_EQUIV_ABS_TOL,
        ):
            raise ValueError(
                f"facility {spec.facility_id!r}: remaining balance reconciliation mismatch"
            )
    else:
        remaining_native = (
            remaining_lkr if spec.denomination_currency == "LKR" else remaining_lkr / fx
        )

    total_service_native = math.fsum(
        (
            natives["total_principal_repayment"].amount,
            natives["total_interest_payment"].amount,
            natives["total_fee_payment"].amount,
        )
    )
    total_service_lkr = NativeAmount(
        currency=spec.repayment_currency,
        amount=total_service_native,
        source_reference=spec.source_reference,
    ).value_lkr(fx)
    summed_service_lkr = math.fsum((principal_repaid_lkr, interest_lkr, fee_lkr))
    if not math.isclose(
        total_service_lkr,
        summed_service_lkr,
        rel_tol=_LKR_EQUIV_REL_TOL,
        abs_tol=_LKR_EQUIV_ABS_TOL,
    ):
        raise ValueError(
            f"facility {spec.facility_id!r}: total debt service LKR reconciliation mismatch"
        )

    return FacilityScheduleSummary(
        facility_id=spec.facility_id,
        denomination_currency=spec.denomination_currency,
        repayment_currency=spec.repayment_currency,
        row_count=len(spec.committed_schedule),
        principal_amount=spec.principal_amount,
        total_drawdown=math.fsum(row_drawdowns),
        total_principal_repayment=math.fsum(row_principals),
        total_interest_payment=math.fsum(row_interests),
        total_fee_payment=math.fsum(row_fees),
        total_service_repayment_native=total_service_native,
        remaining_principal_balance=remaining_native,
        lkr_per_usd=fx,
        principal_lkr_equiv=principal_lkr,
        total_drawdown_lkr_equiv=drawdown_lkr,
        total_principal_lkr_equiv=principal_repaid_lkr,
        total_interest_lkr_equiv=interest_lkr,
        total_fee_lkr_equiv=fee_lkr,
        total_service_lkr_equiv=total_service_lkr,
        remaining_balance_lkr_equiv=remaining_lkr,
    )


def extract_facilities_block(
    scenario_config: Mapping[str, Any],
) -> FinancingFacilitiesBlock | None:
    """Extract optional ``Financing_Terms.facilities`` block from a scenario mapping.

    Returns ``None`` when ``Financing_Terms`` or its ``facilities`` key is omitted so
    existing scenarios remain byte-identical and KPI-neutral. Raises ``ValueError``
    when the block is present but malformed (including explicit ``facilities: null``).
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
            f"ambiguous duplicate financing terms sections: {names} (#2295 slice 3)"
        )
    if not section_matches:
        return None
    section_name, section_value = section_matches[0]
    if not isinstance(section_value, Mapping):
        return None

    fac_matches = [
        (str(k), v) for k, v in section_value.items() if str(k).lower() == "facilities"
    ]
    if not fac_matches:
        return None
    if len(fac_matches) > 1:
        raise ValueError(
            f"{section_name} declares duplicate 'facilities' keys (#2295 slice 3)"
        )
    fac_key, raw_block = fac_matches[0]
    path = f"{section_name}.{fac_key}"
    if not isinstance(raw_block, Mapping):
        raise ValueError(
            f"{path} must be a mapping, got {type(raw_block).__name__} (#2295 slice 3)"
        )
    plain = _to_plain(raw_block)
    return FinancingFacilitiesBlock.model_validate(plain)


def recorded_facilities_block(
    scenario_config: Mapping[str, Any],
) -> FinancingFacilitiesBlock | None:
    """Return the facilities block as a record, or refuse one that claims to be used.

    The debt engine reads its terms from the other ``Financing_Terms`` inputs. A list that is
    switched on would look like model input and change nothing, so it is refused (#2295).

    Raises:
        ValueError: If the block is malformed, if ``enabled`` is true, or if facilities are
            listed and ``enabled`` is not stated.
    """
    block = extract_facilities_block(scenario_config)
    if block is None:
        return None
    where = "Financing_Terms.facilities"
    remedy = (
        "The model sizes debt from the other Financing_Terms inputs (debt_ratio, mix, rates, "
        "tenor_years) and does not use this list. Enter the lender's terms there, and set "
        f"{where}.enabled: false to keep the list as a record (#2295)"
    )
    if block.enabled:
        raise ValueError(f"{where}.enabled: true is refused. {remedy}")
    if block.facilities and "enabled" not in block.model_fields_set:
        raise ValueError(
            f"{where} lists facilities but does not state enabled. {remedy}"
        )
    return block


__all__ = [
    "DEFAULT_ASSUMPTION_SOURCE_REFERENCE",
    "EVIDENCE_TIER_TO_REGISTER_MAP",
    "CurrencyCode",
    "FacilityEvidenceTier",
    "FacilityInputSpec",
    "FacilityScheduleRow",
    "FacilityScheduleSummary",
    "FinancingFacilitiesBlock",
    "extract_facilities_block",
    "reconcile_facility_schedule",
    "recorded_facilities_block",
    "row_to_native_amounts",
    "to_native_amounts",
]
