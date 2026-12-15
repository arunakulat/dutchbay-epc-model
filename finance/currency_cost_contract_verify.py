"""Fail-closed currency-aware project-cost contract verifier (#1629).

Implements the standalone verification contract for Row 1 of #1629 ("Shared
currency-aware project-cost contract"):
- Separately validates ``capex``, ``opex``, ``equipment``, and ``fees_reserves`` lines.
- Retains ``original_currency``, ``original_amount``, ``fx_date``, and ``fx_source``
  on every converted line through one centralized exact ``Fraction`` / ``Decimal``
  conversion path.
- Rejects unknown or conflicting monetary keys, invented/missing/non-positive FX
  rates, ``bool`` masquerading as numbers, non-finite values, and duplicate line IDs.
- Preserves exact unchanged-legacy USD pass-through parity.

Governance boundaries (always enforced):
- ``commercial_fx_terms_certified`` is always ``False``.
- ``independent_r3_approved`` is always ``False``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Final, Mapping, Sequence

VALID_BUCKETS: Final[frozenset[str]] = frozenset(
    {"capex", "opex", "equipment", "fees_reserves"}
)
VALID_CURRENCIES: Final[frozenset[str]] = frozenset({"USD", "LKR"})
ALLOWED_LINE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "item_id",
        "bucket",
        "original_currency",
        "original_amount",
        "fx_rate_lkr_per_usd",
        "fx_date",
        "fx_source",
        "reported_usd_amount",
    }
)
_CONSERVATION_TOL_USD: Final[Fraction] = Fraction(1, 100)


def _round_fraction_to_cents(exact_usd: Fraction) -> Decimal:
    """Round a non-negative exact USD ``Fraction`` to cents (``ROUND_HALF_UP``) without float/Decimal truncation."""
    scaled = exact_usd * 100
    quotient, remainder = divmod(scaled.numerator, scaled.denominator)
    if remainder * 2 >= scaled.denominator:
        quotient += 1
    # Decimal arithmetic uses the caller's precision and traps. Construct the
    # already-rounded coefficient directly, retaining every cent.
    digits = Decimal(quotient).as_tuple().digits
    return Decimal((0, digits, -2))


def _require_iso_calendar_date(value: object, name: str) -> str:
    """Require an explicit canonical ``YYYY-MM-DD`` calendar date."""
    raw = _require_non_empty_str(value, name)
    try:
        parsed = date.fromisoformat(raw)
    except ValueError as exc:
        raise CurrencyCostContractError(
            f"{name} must be a valid ISO calendar date YYYY-MM-DD, got {raw!r}"
        ) from exc
    if parsed.isoformat() != raw:
        raise CurrencyCostContractError(
            f"{name} must be a valid ISO calendar date YYYY-MM-DD, got {raw!r}"
        )
    return raw


class CurrencyCostContractError(ValueError):
    """Raised when a currency-aware project-cost contract fails closed."""


@dataclass(frozen=True)
class VerifiedMonetaryLine:
    """Single validated project-cost line with centralized exact USD conversion."""

    item_id: str
    bucket: str
    original_currency: str
    original_amount: Decimal
    fx_rate_lkr_per_usd: Decimal | None
    fx_date: str | None
    fx_source: str | None
    exact_usd_fraction: Fraction
    converted_usd: Decimal


@dataclass(frozen=True)
class BucketRollup:
    """Exact bucket-level USD rollup for one cost category."""

    bucket: str
    line_count: int
    usd_native_lines: int
    lkr_converted_lines: int
    exact_usd_fraction: Fraction
    total_usd: Decimal


@dataclass(frozen=True)
class CurrencyCostVerificationReport:
    """Immutable verification report for a currency-aware project-cost schedule."""

    lines: tuple[VerifiedMonetaryLine, ...]
    rollups: Mapping[str, BucketRollup]
    total_usd_exact: Fraction
    total_usd: Decimal
    legacy_usd_passthrough_only: bool
    conservation_verified: bool
    commercial_fx_terms_certified: bool = False
    independent_r3_approved: bool = False


def _parse_decimal(value: object, name: str) -> Decimal:
    if isinstance(value, bool):
        raise CurrencyCostContractError(f"{name} must not be a bool")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise CurrencyCostContractError(f"{name} must be finite, got {value!r}")
        dec = Decimal(str(value))
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise CurrencyCostContractError(
                f"{name} must be a non-empty numeric string"
            )
        try:
            dec = Decimal(stripped)
        except InvalidOperation as exc:
            raise CurrencyCostContractError(
                f"{name} is not a valid decimal: {value!r}"
            ) from exc
    else:
        raise CurrencyCostContractError(
            f"{name} must be Decimal, int, float, or numeric string, got {type(value).__name__}"
        )
    if not dec.is_finite():
        raise CurrencyCostContractError(f"{name} must be finite, got {value!r}")
    return dec


def _require_non_empty_str(value: object, name: str) -> str:
    if type(value) is not str or not value.strip():
        raise CurrencyCostContractError(f"{name} must be a non-empty string")
    return value.strip()


def _centralized_convert_to_usd(
    *,
    currency: str,
    amount: Decimal,
    fx_rate_lkr_per_usd: Decimal | None,
) -> tuple[Fraction, Decimal]:
    """Single centralized currency conversion path (no scattered ad-hoc FX math)."""
    if currency == "USD":
        exact = Fraction(amount)
        return exact, _round_fraction_to_cents(exact)
    if currency == "LKR":
        if fx_rate_lkr_per_usd is None or fx_rate_lkr_per_usd <= Decimal("0"):
            raise CurrencyCostContractError(
                "LKR line requires strictly positive fx_rate_lkr_per_usd"
            )
        exact = Fraction(amount) / Fraction(fx_rate_lkr_per_usd)
        return exact, _round_fraction_to_cents(exact)
    raise CurrencyCostContractError(f"unsupported currency {currency!r}")


def verify_currency_cost_contract(
    raw_lines: Sequence[Mapping[str, object]],
    *,
    declared_bucket_totals_usd: Mapping[str, object] | None = None,
    declared_grand_total_usd: object | None = None,
) -> CurrencyCostVerificationReport:
    """Validate and reconcile a currency-aware project-cost contract fail-closed."""
    if not raw_lines:
        raise CurrencyCostContractError("raw_lines must be non-empty")

    verified: list[VerifiedMonetaryLine] = []
    seen_ids: set[tuple[str, str]] = set()
    bucket_lines: dict[str, list[VerifiedMonetaryLine]] = {b: [] for b in VALID_BUCKETS}

    for idx, raw in enumerate(raw_lines):
        if not isinstance(raw, Mapping):
            raise CurrencyCostContractError(f"raw_lines[{idx}] must be a mapping")
        keys = set(raw.keys())
        unknown = keys - ALLOWED_LINE_KEYS
        if unknown:
            raise CurrencyCostContractError(
                f"raw_lines[{idx}] contains forbidden/unknown monetary keys: {sorted(unknown)}"
            )

        item_id = _require_non_empty_str(
            raw.get("item_id"), f"raw_lines[{idx}].item_id"
        )
        bucket = _require_non_empty_str(raw.get("bucket"), f"raw_lines[{idx}].bucket")
        if bucket not in VALID_BUCKETS:
            raise CurrencyCostContractError(
                f"raw_lines[{idx}].bucket must be one of {sorted(VALID_BUCKETS)}, got {bucket!r}"
            )
        pair = (bucket, item_id)
        if pair in seen_ids:
            raise CurrencyCostContractError(
                f"duplicate (bucket, item_id) detected: {pair!r}"
            )
        seen_ids.add(pair)

        currency = _require_non_empty_str(
            raw.get("original_currency"), f"raw_lines[{idx}].original_currency"
        )
        if currency not in VALID_CURRENCIES:
            raise CurrencyCostContractError(
                f"raw_lines[{idx}].original_currency must be in {sorted(VALID_CURRENCIES)}, "
                f"got {currency!r}"
            )

        amount = _parse_decimal(
            raw.get("original_amount"), f"raw_lines[{idx}].original_amount"
        )
        if amount < Decimal("0"):
            raise CurrencyCostContractError(
                f"raw_lines[{idx}].original_amount must be >= 0, got {amount}"
            )

        raw_fx = raw.get("fx_rate_lkr_per_usd")
        raw_fx_date = raw.get("fx_date")
        raw_fx_source = raw.get("fx_source")

        fx_rate: Decimal | None
        fx_date: str | None
        fx_source: str | None

        if currency == "USD":
            if raw_fx is not None:
                raise CurrencyCostContractError(
                    f"raw_lines[{idx}]: USD line must not supply fx_rate_lkr_per_usd"
                )
            fx_rate = None
            fx_date = (
                _require_iso_calendar_date(raw_fx_date, f"raw_lines[{idx}].fx_date")
                if raw_fx_date is not None
                else None
            )
            fx_source = (
                _require_non_empty_str(raw_fx_source, f"raw_lines[{idx}].fx_source")
                if raw_fx_source is not None
                else None
            )
        else:
            if raw_fx is None:
                raise CurrencyCostContractError(
                    f"raw_lines[{idx}]: LKR line requires explicit fx_rate_lkr_per_usd "
                    "(no invented FX quotation)"
                )
            fx_rate = _parse_decimal(raw_fx, f"raw_lines[{idx}].fx_rate_lkr_per_usd")
            if fx_rate <= Decimal("0"):
                raise CurrencyCostContractError(
                    f"raw_lines[{idx}].fx_rate_lkr_per_usd must be > 0, got {fx_rate}"
                )
            fx_date = _require_iso_calendar_date(
                raw_fx_date, f"raw_lines[{idx}].fx_date"
            )
            fx_source = _require_non_empty_str(
                raw_fx_source, f"raw_lines[{idx}].fx_source"
            )

        exact_frac, converted_usd = _centralized_convert_to_usd(
            currency=currency,
            amount=amount,
            fx_rate_lkr_per_usd=fx_rate,
        )

        if "reported_usd_amount" in raw and raw["reported_usd_amount"] is not None:
            reported = _parse_decimal(
                raw["reported_usd_amount"], f"raw_lines[{idx}].reported_usd_amount"
            )
            if (
                abs(Fraction(reported) - Fraction(converted_usd))
                > _CONSERVATION_TOL_USD
            ):
                raise CurrencyCostContractError(
                    f"raw_lines[{idx}] reported_usd_amount {reported} disagrees with "
                    f"centralized conversion {converted_usd}"
                )

        line = VerifiedMonetaryLine(
            item_id=item_id,
            bucket=bucket,
            original_currency=currency,
            original_amount=amount,
            fx_rate_lkr_per_usd=fx_rate,
            fx_date=fx_date,
            fx_source=fx_source,
            exact_usd_fraction=exact_frac,
            converted_usd=converted_usd,
        )
        verified.append(line)
        bucket_lines[bucket].append(line)

    rollups: dict[str, BucketRollup] = {}
    grand_exact = Fraction(0)
    for bucket in sorted(VALID_BUCKETS):
        blines = bucket_lines[bucket]
        b_exact = sum((ln.exact_usd_fraction for ln in blines), Fraction(0))
        b_rounded = _round_fraction_to_cents(b_exact)
        rollups[bucket] = BucketRollup(
            bucket=bucket,
            line_count=len(blines),
            usd_native_lines=sum(1 for ln in blines if ln.original_currency == "USD"),
            lkr_converted_lines=sum(
                1 for ln in blines if ln.original_currency == "LKR"
            ),
            exact_usd_fraction=b_exact,
            total_usd=b_rounded,
        )
        grand_exact += b_exact

    grand_usd = _round_fraction_to_cents(grand_exact)

    if declared_bucket_totals_usd is not None:
        unknown_b = set(declared_bucket_totals_usd.keys()) - VALID_BUCKETS
        if unknown_b:
            raise CurrencyCostContractError(
                f"declared_bucket_totals_usd has unknown buckets: {sorted(unknown_b)}"
            )
        for b_name, raw_val in declared_bucket_totals_usd.items():
            dec_val = _parse_decimal(raw_val, f"declared_bucket_totals_usd[{b_name}]")
            if (
                abs(Fraction(dec_val) - Fraction(rollups[b_name].total_usd))
                > _CONSERVATION_TOL_USD
            ):
                raise CurrencyCostContractError(
                    f"bucket {b_name!r} declared total {dec_val} != verified "
                    f"{rollups[b_name].total_usd}"
                )

    if declared_grand_total_usd is not None:
        dec_grand = _parse_decimal(declared_grand_total_usd, "declared_grand_total_usd")
        if abs(Fraction(dec_grand) - Fraction(grand_usd)) > _CONSERVATION_TOL_USD:
            raise CurrencyCostContractError(
                f"declared grand total {dec_grand} != verified {grand_usd}"
            )

    legacy_usd_only = all(ln.original_currency == "USD" for ln in verified)
    return CurrencyCostVerificationReport(
        lines=tuple(verified),
        rollups=rollups,
        total_usd_exact=grand_exact,
        total_usd=grand_usd,
        legacy_usd_passthrough_only=legacy_usd_only,
        conservation_verified=True,
        commercial_fx_terms_certified=False,
        independent_r3_approved=False,
    )
