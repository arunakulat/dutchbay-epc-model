"""Fail-closed invariant and deterministic replay verifier for synthetic BESS settlement.

This module verifies that a ``BessSyntheticSettlementResult`` satisfies every
evidence-labelling, conservation, financial-identity, and cycle-allocation
invariant, and optionally replays the settlement deterministically from its
``SyntheticSettlementRequest`` to prove digest and row-level parity.

Verification proves internal consistency and replay determinism ONLY. All
verified outputs remain ``SYNTHETIC_NOT_CONTRACTUAL`` and never grant
contractual entitlement or qualify official procurement profiles.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date
from typing import Final

from analytics.contracts_v14 import (
    BessSyntheticAnnualSettlement,
    BessSyntheticMonthlySettlement,
    BessSyntheticSettlementResult,
)
from finance.bess_synthetic_settlement import (
    SyntheticSettlementRequest,
    settle_synthetic_bess,
)

EXPECTED_EVIDENCE_KIND: Final[str] = "SYNTHETIC_NOT_CONTRACTUAL"
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_CALENDAR_MONTH_RE: Final[re.Pattern[str]] = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class BessSettlementVerificationError(ValueError):
    """Raised when a synthetic BESS settlement fails any invariant or replay check."""


@dataclass(frozen=True, slots=True)
class BessSettlementVerificationReceipt:
    """Immutable receipt returned after verifying a synthetic BESS settlement."""

    policy_id: str
    source_profile_id: str
    request_sha256: str
    policy_sha256: str
    computation_sha256: str
    month_count: int
    year_count: int
    replay_verified: bool
    contractual_entitlement_granted: bool = False


def _require_strict_int(
    value: object,
    name: str,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    if type(value) is not int:
        raise BessSettlementVerificationError(
            f"{name} must be an int (got {type(value).__name__})"
        )
    if min_value is not None and value < min_value:
        raise BessSettlementVerificationError(
            f"{name} must be >= {min_value} (got {value})"
        )
    if max_value is not None and value > max_value:
        raise BessSettlementVerificationError(
            f"{name} must be <= {max_value} (got {value})"
        )
    return value


def _require_strict_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise BessSettlementVerificationError(
            f"{name} must be a bool (got {type(value).__name__})"
        )
    return value


def _require_finite_float(
    value: object,
    name: str,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
    strictly_positive: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BessSettlementVerificationError(
            f"{name} must be a finite number (got {type(value).__name__})"
        )
    try:
        numeric = float(value)
    except OverflowError as exc:
        raise BessSettlementVerificationError(f"{name} overflows float") from exc
    if not math.isfinite(numeric):
        raise BessSettlementVerificationError(f"{name} must be finite (got {value!r})")
    if strictly_positive and numeric <= 0.0:
        raise BessSettlementVerificationError(
            f"{name} must be strictly positive (got {numeric})"
        )
    if min_value is not None and numeric < min_value:
        raise BessSettlementVerificationError(
            f"{name} must be >= {min_value} (got {numeric})"
        )
    if max_value is not None and numeric > max_value:
        raise BessSettlementVerificationError(
            f"{name} must be <= {max_value} (got {numeric})"
        )
    return numeric


def _require_nonempty_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BessSettlementVerificationError(f"{name} must be a non-empty string")
    return value


def _require_hex64(value: object, name: str) -> str:
    if not isinstance(value, str) or _HEX64_RE.fullmatch(value) is None:
        raise BessSettlementVerificationError(
            f"{name} must be a 64-character lowercase hex SHA-256 digest"
        )
    return value


def _require_close(
    actual: float,
    expected: float,
    name: str,
    *,
    rel_tol: float,
    abs_tol: float,
) -> None:
    if not math.isclose(actual, expected, rel_tol=rel_tol, abs_tol=abs_tol):
        raise BessSettlementVerificationError(
            f"{name} mismatch: actual={actual!r}, expected={expected!r}"
        )


def _validate_tolerances(abs_tol: float, rel_tol: float) -> tuple[float, float]:
    checked_abs = _require_finite_float(abs_tol, "abs_tol", min_value=0.0)
    checked_rel = _require_finite_float(rel_tol, "rel_tol", min_value=0.0)
    return checked_abs, checked_rel


def _verify_monthly_rows(
    monthly: tuple[BessSyntheticMonthlySettlement, ...],
    *,
    abs_tol: float,
    rel_tol: float,
) -> dict[int, list[BessSyntheticMonthlySettlement]]:
    if not isinstance(monthly, tuple) or not monthly:
        raise BessSettlementVerificationError(
            "monthly must be a non-empty tuple of BessSyntheticMonthlySettlement rows"
        )

    by_year: dict[int, list[BessSyntheticMonthlySettlement]] = {}
    prior_calendar_serial: int | None = None
    prior_closing_kwh: float | None = None

    for idx, row in enumerate(monthly):
        if not isinstance(row, BessSyntheticMonthlySettlement):
            raise BessSettlementVerificationError(
                f"monthly[{idx}] must be BessSyntheticMonthlySettlement"
            )
        prefix = f"monthly[{idx}]"
        year = _require_strict_int(
            row.contract_year, f"{prefix}.contract_year", min_value=1, max_value=15
        )
        month_num = _require_strict_int(
            row.contract_month, f"{prefix}.contract_month", min_value=1, max_value=12
        )
        expected_year, expected_month = idx // 12 + 1, idx % 12 + 1
        if (year, month_num) != (expected_year, expected_month):
            raise BessSettlementVerificationError(
                f"{prefix} contract period ({year}, {month_num}) is not contiguous; "
                f"expected ({expected_year}, {expected_month})"
            )

        cal_month = _require_nonempty_str(
            row.calendar_month, f"{prefix}.calendar_month"
        )
        if _CALENDAR_MONTH_RE.fullmatch(cal_month) is None:
            raise BessSettlementVerificationError(
                f"{prefix}.calendar_month must match YYYY-MM (got {cal_month!r})"
            )
        stamp = date.fromisoformat(f"{cal_month}-01")
        serial = stamp.year * 12 + stamp.month
        if prior_calendar_serial is not None and serial != prior_calendar_serial + 1:
            raise BessSettlementVerificationError(
                f"{prefix}.calendar_month {cal_month!r} is not contiguous with prior month"
            )
        prior_calendar_serial = serial

        _require_finite_float(
            row.represented_hours,
            f"{prefix}.represented_hours",
            strictly_positive=True,
        )
        _require_finite_float(
            row.coverage_fraction,
            f"{prefix}.coverage_fraction",
            strictly_positive=True,
            max_value=1.0 + 1e-9,
        )
        mca = _require_finite_float(
            row.capacity_availability_fraction,
            f"{prefix}.capacity_availability_fraction",
            min_value=0.0,
            max_value=1.0,
        )
        mda = _require_finite_float(
            row.dispatch_availability_fraction,
            f"{prefix}.dispatch_availability_fraction",
            min_value=0.0,
            max_value=1.0,
        )
        ma = _require_finite_float(
            row.monthly_availability_fraction,
            f"{prefix}.monthly_availability_fraction",
            min_value=0.0,
            max_value=1.0,
        )
        _require_close(
            ma,
            mca * mda,
            f"{prefix}.monthly_availability_fraction",
            rel_tol=rel_tol,
            abs_tol=abs_tol,
        )
        _require_finite_float(
            row.storage_payment_fraction,
            f"{prefix}.storage_payment_fraction",
            min_value=0.0,
            max_value=1.0,
        )

        _require_finite_float(
            row.imported_energy_kwh, f"{prefix}.imported_energy_kwh", min_value=0.0
        )
        _require_finite_float(
            row.exported_energy_kwh, f"{prefix}.exported_energy_kwh", min_value=0.0
        )
        opening_kwh = _require_finite_float(
            row.opening_stored_energy_kwh,
            f"{prefix}.opening_stored_energy_kwh",
            min_value=0.0,
        )
        closing_kwh = _require_finite_float(
            row.closing_stored_energy_kwh,
            f"{prefix}.closing_stored_energy_kwh",
            min_value=0.0,
        )
        if prior_closing_kwh is not None:
            _require_close(
                opening_kwh,
                prior_closing_kwh,
                f"{prefix}.opening_stored_energy_kwh carryover",
                rel_tol=rel_tol,
                abs_tol=abs_tol,
            )
        prior_closing_kwh = closing_kwh

        _require_finite_float(
            row.conversion_and_auxiliary_loss_kwh,
            f"{prefix}.conversion_and_auxiliary_loss_kwh",
            min_value=0.0,
        )
        _require_finite_float(
            row.allowable_self_discharge_kwh,
            f"{prefix}.allowable_self_discharge_kwh",
            min_value=0.0,
        )
        if row.round_trip_efficiency_fraction is not None:
            _require_finite_float(
                row.round_trip_efficiency_fraction,
                f"{prefix}.round_trip_efficiency_fraction",
                min_value=0.0,
                max_value=1.0 + 1e-9,
            )
        _require_finite_float(
            row.full_equivalent_cycles,
            f"{prefix}.full_equivalent_cycles",
            min_value=0.0,
        )

        gross = _require_finite_float(
            row.gross_capacity_charge_lkr,
            f"{prefix}.gross_capacity_charge_lkr",
            min_value=0.0,
        )
        avail_adj = _require_finite_float(
            row.availability_adjusted_charge_lkr,
            f"{prefix}.availability_adjusted_charge_lkr",
            min_value=0.0,
        )
        avail_ld = _require_finite_float(
            row.availability_deduction_lkr,
            f"{prefix}.availability_deduction_lkr",
            min_value=0.0,
        )
        _require_finite_float(
            row.efficiency_ld_lkr, f"{prefix}.efficiency_ld_lkr", min_value=0.0
        )
        _require_finite_float(
            row.functional_ld_lkr, f"{prefix}.functional_ld_lkr", min_value=0.0
        )
        total_ld = _require_finite_float(
            row.total_applied_deductions_lkr,
            f"{prefix}.total_applied_deductions_lkr",
            min_value=0.0,
        )
        net_before_refund = _require_finite_float(
            row.net_before_refund_lkr,
            f"{prefix}.net_before_refund_lkr",
            min_value=0.0,
        )
        annual_refund = _require_finite_float(
            row.annual_refund_lkr, f"{prefix}.annual_refund_lkr", min_value=0.0
        )
        net_payment = _require_finite_float(
            row.net_payment_lkr, f"{prefix}.net_payment_lkr", min_value=0.0
        )

        _require_close(
            avail_adj,
            gross - avail_ld,
            f"{prefix}.availability_adjusted_charge_lkr",
            rel_tol=rel_tol,
            abs_tol=abs_tol,
        )
        _require_close(
            net_before_refund,
            max(0.0, gross - total_ld),
            f"{prefix}.net_before_refund_lkr",
            rel_tol=rel_tol,
            abs_tol=abs_tol,
        )
        _require_close(
            net_payment,
            net_before_refund + annual_refund,
            f"{prefix}.net_payment_lkr",
            rel_tol=rel_tol,
            abs_tol=abs_tol,
        )
        if net_before_refund > gross + abs_tol:
            raise BessSettlementVerificationError(
                f"{prefix}.net_before_refund_lkr exceeds gross_capacity_charge_lkr"
            )

        _require_strict_int(
            row.eligible_functional_events,
            f"{prefix}.eligible_functional_events",
            min_value=0,
        )
        _require_strict_int(
            row.valid_dispatch_instructions,
            f"{prefix}.valid_dispatch_instructions",
            min_value=0,
        )
        _require_strict_bool(
            row.monthly_cycle_floor_breach, f"{prefix}.monthly_cycle_floor_breach"
        )

        by_year.setdefault(year, []).append(row)

    return by_year


def _verify_annual_rows(
    annual: tuple[BessSyntheticAnnualSettlement, ...],
    by_year: dict[int, list[BessSyntheticMonthlySettlement]],
    *,
    abs_tol: float,
    rel_tol: float,
) -> None:
    if not isinstance(annual, tuple) or not annual:
        raise BessSettlementVerificationError(
            "annual must be a non-empty tuple of BessSyntheticAnnualSettlement rows"
        )
    if len(annual) != len(by_year):
        raise BessSettlementVerificationError(
            f"annual row count ({len(annual)}) does not match distinct monthly years ({len(by_year)})"
        )

    for idx, ann in enumerate(annual):
        if not isinstance(ann, BessSyntheticAnnualSettlement):
            raise BessSettlementVerificationError(
                f"annual[{idx}] must be BessSyntheticAnnualSettlement"
            )
        prefix = f"annual[{idx}]"
        expected_year = idx + 1
        year = _require_strict_int(
            ann.contract_year, f"{prefix}.contract_year", min_value=1, max_value=15
        )
        if year != expected_year:
            raise BessSettlementVerificationError(
                f"{prefix}.contract_year must be {expected_year} (got {year})"
            )
        year_rows = by_year.get(year)
        if not year_rows:
            raise BessSettlementVerificationError(
                f"{prefix} references contract_year {year} with no monthly rows"
            )

        aa = _require_finite_float(
            ann.annual_availability_fraction,
            f"{prefix}.annual_availability_fraction",
            min_value=0.0,
            max_value=1.0,
        )
        monthly_net_sum = _require_finite_float(
            ann.monthly_net_before_refund_lkr,
            f"{prefix}.monthly_net_before_refund_lkr",
            min_value=0.0,
        )
        avail_refund = _require_finite_float(
            ann.availability_refund_lkr,
            f"{prefix}.availability_refund_lkr",
            min_value=0.0,
        )
        net_payment = _require_finite_float(
            ann.net_payment_lkr, f"{prefix}.net_payment_lkr", min_value=0.0
        )
        used_cycles = _require_finite_float(
            ann.used_full_equivalent_cycles,
            f"{prefix}.used_full_equivalent_cycles",
            min_value=0.0,
        )
        allocated_cycles = _require_finite_float(
            ann.allocated_full_equivalent_cycles,
            f"{prefix}.allocated_full_equivalent_cycles",
            min_value=0.0,
        )
        carryforward = _require_finite_float(
            ann.unused_cycle_carryforward,
            f"{prefix}.unused_cycle_carryforward",
            min_value=0.0,
        )
        excess = _require_finite_float(
            ann.cycle_allocation_excess,
            f"{prefix}.cycle_allocation_excess",
            min_value=0.0,
        )
        complete_year = _require_strict_bool(
            ann.complete_reporting_year, f"{prefix}.complete_reporting_year"
        )

        represented_hours = sum(r.represented_hours for r in year_rows)
        expected_aa = (
            sum(
                r.monthly_availability_fraction * r.represented_hours for r in year_rows
            )
            / represented_hours
        )
        _require_close(
            aa,
            expected_aa,
            f"{prefix}.annual_availability_fraction",
            rel_tol=rel_tol,
            abs_tol=abs_tol,
        )

        expected_monthly_net = sum(r.net_before_refund_lkr for r in year_rows)
        expected_refund_sum = sum(r.annual_refund_lkr for r in year_rows)
        expected_net_sum = sum(r.net_payment_lkr for r in year_rows)
        _require_close(
            monthly_net_sum,
            expected_monthly_net,
            f"{prefix}.monthly_net_before_refund_lkr",
            rel_tol=rel_tol,
            abs_tol=abs_tol,
        )
        _require_close(
            avail_refund,
            expected_refund_sum,
            f"{prefix}.availability_refund_lkr",
            rel_tol=rel_tol,
            abs_tol=abs_tol,
        )
        _require_close(
            net_payment,
            monthly_net_sum + avail_refund,
            f"{prefix}.net_payment_lkr (monthly_net + refund)",
            rel_tol=rel_tol,
            abs_tol=abs_tol,
        )
        _require_close(
            net_payment,
            expected_net_sum,
            f"{prefix}.net_payment_lkr (sum of monthly net_payment_lkr)",
            rel_tol=rel_tol,
            abs_tol=abs_tol,
        )

        # Refunds may only be paid in the final month of a complete reporting year.
        for non_final in year_rows[:-1]:
            if non_final.annual_refund_lkr > abs_tol:
                raise BessSettlementVerificationError(
                    f"{prefix} carries non-zero annual_refund_lkr in non-final month "
                    f"{non_final.contract_month}"
                )
        if not complete_year and avail_refund > abs_tol:
            raise BessSettlementVerificationError(
                f"{prefix} cannot pay an availability refund for an incomplete reporting year"
            )

        expected_used_cycles = sum(r.full_equivalent_cycles for r in year_rows)
        _require_close(
            used_cycles,
            expected_used_cycles,
            f"{prefix}.used_full_equivalent_cycles",
            rel_tol=rel_tol,
            abs_tol=abs_tol,
        )
        _require_close(
            carryforward,
            max(0.0, allocated_cycles - used_cycles),
            f"{prefix}.unused_cycle_carryforward",
            rel_tol=rel_tol,
            abs_tol=abs_tol,
        )
        _require_close(
            excess,
            max(0.0, used_cycles - allocated_cycles),
            f"{prefix}.cycle_allocation_excess",
            rel_tol=rel_tol,
            abs_tol=abs_tol,
        )
        if carryforward > abs_tol and excess > abs_tol:
            raise BessSettlementVerificationError(
                f"{prefix} cannot simultaneously have positive cycle carryforward and excess"
            )


def verify_synthetic_settlement_invariants(
    result: BessSyntheticSettlementResult,
    *,
    abs_tol: float = 1e-6,
    rel_tol: float = 1e-9,
) -> BessSettlementVerificationReceipt:
    """Verify every synthetic-labelling, conservation, and accounting invariant."""
    if not isinstance(result, BessSyntheticSettlementResult):
        raise BessSettlementVerificationError(
            "result must be a BessSyntheticSettlementResult instance"
        )
    checked_abs, checked_rel = _validate_tolerances(abs_tol, rel_tol)

    if result.evidence_kind != EXPECTED_EVIDENCE_KIND:
        raise BessSettlementVerificationError(
            f"evidence_kind must be {EXPECTED_EVIDENCE_KIND!r} "
            f"(got {result.evidence_kind!r})"
        )
    policy_id = _require_nonempty_str(result.policy_id, "policy_id")
    source_profile_id = _require_nonempty_str(
        result.source_profile_id, "source_profile_id"
    )
    request_sha256 = _require_hex64(result.request_sha256, "request_sha256")
    policy_sha256 = _require_hex64(result.policy_sha256, "policy_sha256")
    computation_sha256 = _require_hex64(result.computation_sha256, "computation_sha256")
    _require_finite_float(
        result.rate_lkr_per_mw_month, "rate_lkr_per_mw_month", min_value=0.0
    )

    if not isinstance(result.assumptions, tuple) or not result.assumptions:
        raise BessSettlementVerificationError(
            "assumptions must be a non-empty tuple of strings"
        )
    for idx, item in enumerate(result.assumptions):
        _require_nonempty_str(item, f"assumptions[{idx}]")

    by_year = _verify_monthly_rows(
        result.monthly, abs_tol=checked_abs, rel_tol=checked_rel
    )
    _verify_annual_rows(
        result.annual, by_year, abs_tol=checked_abs, rel_tol=checked_rel
    )

    return BessSettlementVerificationReceipt(
        policy_id=policy_id,
        source_profile_id=source_profile_id,
        request_sha256=request_sha256,
        policy_sha256=policy_sha256,
        computation_sha256=computation_sha256,
        month_count=len(result.monthly),
        year_count=len(result.annual),
        replay_verified=False,
        contractual_entitlement_granted=False,
    )


def verify_synthetic_settlement_replay(
    result: BessSyntheticSettlementResult,
    request: SyntheticSettlementRequest,
    *,
    abs_tol: float = 1e-6,
    rel_tol: float = 1e-9,
) -> BessSettlementVerificationReceipt:
    """Verify invariants and deterministically replay the settlement from its request."""
    base_receipt = verify_synthetic_settlement_invariants(
        result, abs_tol=abs_tol, rel_tol=rel_tol
    )
    if not isinstance(request, SyntheticSettlementRequest):
        raise BessSettlementVerificationError(
            "request must be a SyntheticSettlementRequest instance"
        )

    try:
        replayed = settle_synthetic_bess(request, result.rate_lkr_per_mw_month)
    except ValueError as exc:
        raise BessSettlementVerificationError(
            f"Deterministic replay failed: {exc}"
        ) from exc

    if result.request_sha256 != replayed.request_sha256:
        raise BessSettlementVerificationError(
            "Replay request_sha256 mismatch against SyntheticSettlementRequest"
        )
    if result.policy_sha256 != replayed.policy_sha256:
        raise BessSettlementVerificationError(
            "Replay policy_sha256 mismatch against governed synthetic policy"
        )
    if result.computation_sha256 != replayed.computation_sha256:
        raise BessSettlementVerificationError(
            "Replay computation_sha256 mismatch against deterministic replay"
        )
    if result != replayed:
        raise BessSettlementVerificationError(
            "Synthetic settlement payload diverges from deterministic replay"
        )

    return BessSettlementVerificationReceipt(
        policy_id=base_receipt.policy_id,
        source_profile_id=base_receipt.source_profile_id,
        request_sha256=base_receipt.request_sha256,
        policy_sha256=base_receipt.policy_sha256,
        computation_sha256=base_receipt.computation_sha256,
        month_count=base_receipt.month_count,
        year_count=base_receipt.year_count,
        replay_verified=True,
        contractual_entitlement_granted=False,
    )


__all__ = [
    "BessSettlementVerificationError",
    "BessSettlementVerificationReceipt",
    "EXPECTED_EVIDENCE_KIND",
    "verify_synthetic_settlement_invariants",
    "verify_synthetic_settlement_replay",
]
