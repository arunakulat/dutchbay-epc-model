"""Required-field registration for the debt configuration section."""

from __future__ import annotations

import numbers
from typing import Any

from finance.debt.helpers import _finite_number


def _register_debt_schema() -> None:
    """Register debt config specs so ``['cashflow','debt']`` strict validation guards them.

    The ``debt`` logical module previously registered ZERO specs, so strict validation over
    ``['cashflow','debt']`` guarded no debt field at all (audit D11, #579). The debt engine is
    default-tolerant for most fields (the tenor, gearing, target DSCR and build time are now
    required at pre-flight by ``resolve_debt_sizing_terms``, #1429) and several
    committed scenarios carry no debt block, so these are validate-WHEN-PRESENT specs
    (``required=False``): a missing value passes untouched, but a *present* malformed value
    (a non-positive tenor, a non-numeric/negative rate, an out-of-[0,1] gearing) now fails loud
    at pre-flight instead of silently reaching the sizer. Every committed scenario's declared
    debt values already satisfy these, so this is byte-identical today.
    """
    from analytics.config_schema import RequiredFieldSpec, register_required_fields

    def _is_bool(v: Any) -> bool:
        return isinstance(v, bool) or (
            type(v).__name__ in ("bool", "bool_")
            and type(v).__module__.startswith("numpy")
        )

    def _opt_positive(v: Any) -> bool:
        return v is None or (not _is_bool(v) and _finite_number(v) and float(v) > 0.0)

    def _opt_rate(v: Any) -> bool:
        return v is None or (
            not _is_bool(v)
            and isinstance(v, numbers.Real)
            and _finite_number(v)
            and 0.0 <= float(v) <= 100.0
        )

    def _opt_fraction(v: Any) -> bool:
        return v is None or (
            not _is_bool(v) and _finite_number(v) and 0.0 <= float(v) <= 1.0
        )

    specs = [
        RequiredFieldSpec(
            module="debt",
            name="debt_tenor_years",
            paths=(
                ("Financing_Terms", "tenor_years"),
                ("Financing_Terms", "term_years"),
                ("debt", "tenor_years"),
                ("debt", "term_years"),
                ("financing", "tenor_years"),
            ),
            required=False,
            severity="error",
            description="Senior-debt tenor in years (positive when declared).",
            validator=_opt_positive,
        ),
        RequiredFieldSpec(
            module="debt",
            name="debt_interest_rate",
            paths=(
                ("Financing_Terms", "interest_rate_nominal"),
                ("Financing_Terms", "interest_rate"),
                ("Financing_Terms", "interest_rate_pct"),
                ("debt", "interest_rate_nominal"),
                ("debt", "interest_rate"),
                ("debt", "interest_rate_pct"),
                ("debt", "coupon"),
            ),
            required=False,
            severity="error",
            description=(
                "Nominal senior-debt interest rate (finite, in [0, 100] when declared)."
            ),
            validator=_opt_rate,
        ),
        RequiredFieldSpec(
            module="debt",
            name="debt_tranche_lkr_rate",
            paths=(
                ("Financing_Terms", "rates", "lkr_nominal"),
                ("Financing_Terms", "rates", "lkr_min"),
                ("financing", "rates", "lkr_nominal"),
                ("financing", "rates", "lkr_min"),
                ("debt", "rates", "lkr_nominal"),
                ("debt", "rates", "lkr_min"),
            ),
            required=False,
            severity="error",
            description="LKR debt tranche nominal rate (finite, in [0, 100] when declared).",
            validator=_opt_rate,
        ),
        RequiredFieldSpec(
            module="debt",
            name="debt_tranche_usd_rate",
            paths=(
                ("Financing_Terms", "rates", "usd_nominal"),
                ("Financing_Terms", "rates", "usd_commercial_min"),
                ("financing", "rates", "usd_nominal"),
                ("financing", "rates", "usd_commercial_min"),
                ("debt", "rates", "usd_nominal"),
                ("debt", "rates", "usd_commercial_min"),
            ),
            required=False,
            severity="error",
            description="USD debt tranche nominal rate (finite, in [0, 100] when declared).",
            validator=_opt_rate,
        ),
        RequiredFieldSpec(
            module="debt",
            name="debt_tranche_dfi_rate",
            paths=(
                ("Financing_Terms", "rates", "dfi_nominal"),
                ("Financing_Terms", "rates", "dfi_min"),
                ("financing", "rates", "dfi_nominal"),
                ("financing", "rates", "dfi_min"),
                ("debt", "rates", "dfi_nominal"),
                ("debt", "rates", "dfi_min"),
            ),
            required=False,
            severity="error",
            description="DFI debt tranche nominal rate (finite, in [0, 100] when declared).",
            validator=_opt_rate,
        ),
        RequiredFieldSpec(
            module="debt",
            name="debt_gearing_ratio",
            paths=(
                ("Financing_Terms", "debt_ratio"),
                ("debt", "debt_ratio"),
                ("debt", "gearing"),
            ),
            required=False,
            severity="error",
            description="Max gearing / debt ratio, a fraction in [0, 1] when declared.",
            validator=_opt_fraction,
        ),
    ]
    register_required_fields("debt", specs)
