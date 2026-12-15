"""Fail-closed CFADS completeness and fixed-debt covenant qualification verifier (#1991).

Independently audits ``fixed_debt_coverage_by_row`` against a committed base debt
schedule and a trial operating result, ensuring zero partial-sample survivor bias,
exact bridge-period allocation parity, and exact per-row DSCR recomputation.

Verification proves completeness and arithmetic parity ONLY; it never grants lender
feasibility certification or independent R3 approval.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from analytics.mc.fixed_debt_coverage import fixed_debt_coverage_by_row


class CfadsQualificationError(ValueError):
    """Raised when fixed-debt CFADS coverage fails completeness or parity checks."""


@dataclass(frozen=True, slots=True)
class CfadsCoverageRowReceipt:
    """Validated per-row fixed-debt coverage observation."""

    annual_row_index: int
    debt_period: int
    trial_cfads_usd: float
    base_senior_fee_usd: float
    base_debt_service_usd: float
    net_cfads_usd: float
    dscr: float


@dataclass(frozen=True, slots=True)
class CfadsQualificationReceipt:
    """Immutable receipt returned after qualifying fixed-debt CFADS coverage."""

    covenant_row_count: int
    zero_service_row_count: int
    bridge_allocated_to_row_zero: bool
    min_dscr: float
    mean_dscr: float
    rows: tuple[CfadsCoverageRowReceipt, ...]
    qualification_sha256: str
    lender_feasibility_certified: bool = False
    independent_r3_approved: bool = False


def _require_strict_nonneg_int(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise CfadsQualificationError(
            f"{name} must be a non-negative int (got {value!r})"
        )
    return value


def _require_finite_float(
    value: object,
    name: str,
    *,
    min_value: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CfadsQualificationError(
            f"{name} must be a finite number (got {type(value).__name__})"
        )
    try:
        numeric = float(value)
    except OverflowError as exc:
        raise CfadsQualificationError(f"{name} overflows float") from exc
    if not math.isfinite(numeric):
        raise CfadsQualificationError(f"{name} must be finite (got {value!r})")
    if min_value is not None and numeric < min_value:
        raise CfadsQualificationError(f"{name} must be >= {min_value} (got {numeric})")
    return numeric


def verify_fixed_debt_cfads_qualification(
    base_debt_result: Mapping[str, Any],
    trial_debt_result: Mapping[str, Any],
    *,
    abs_tol: float = 1e-9,
    rel_tol: float = 1e-9,
) -> CfadsQualificationReceipt:
    """Independently verify completeness and arithmetic parity of fixed-debt CFADS coverage."""
    if not isinstance(base_debt_result, Mapping):
        raise CfadsQualificationError("base_debt_result must be a mapping")
    if not isinstance(trial_debt_result, Mapping):
        raise CfadsQualificationError("trial_debt_result must be a mapping")
    checked_abs = _require_finite_float(abs_tol, "abs_tol", min_value=0.0)
    checked_rel = _require_finite_float(rel_tol, "rel_tol", min_value=0.0)

    raw_base_map = base_debt_result.get("annual_row_debt_period_map")
    raw_base_svc = base_debt_result.get("debt_service_total")
    raw_base_fee = base_debt_result.get("senior_fee_usd")
    if (
        not isinstance(raw_base_map, (list, tuple))
        or not isinstance(raw_base_svc, (list, tuple))
        or not isinstance(raw_base_fee, (list, tuple))
    ):
        raise CfadsQualificationError(
            "base_debt_result must provide list/tuple annual_row_debt_period_map, "
            "debt_service_total, and senior_fee_usd"
        )
    if not raw_base_map:
        raise CfadsQualificationError(
            "base_debt_result.annual_row_debt_period_map is empty"
        )

    services = [
        _require_finite_float(val, f"debt_service_total[{idx}]", min_value=0.0)
        for idx, val in enumerate(raw_base_svc)
    ]

    row_to_period: dict[int, int] = {}
    seen_periods: set[int] = set()
    for idx, entry in enumerate(raw_base_map):
        if not isinstance(entry, Mapping):
            raise CfadsQualificationError(
                f"annual_row_debt_period_map[{idx}] must be a mapping"
            )
        row_idx = _require_strict_nonneg_int(
            entry.get("annual_row_index"), f"base_map[{idx}].annual_row_index"
        )
        period = _require_strict_nonneg_int(
            entry.get("debt_period"), f"base_map[{idx}].debt_period"
        )
        if period >= len(services):
            raise CfadsQualificationError(
                f"base_map[{idx}].debt_period ({period}) out of range for debt_service_total"
            )
        if row_idx in row_to_period or period in seen_periods:
            raise CfadsQualificationError(
                f"Duplicate row or period in annual_row_debt_period_map at index {idx}"
            )
        row_to_period[row_idx] = period
        seen_periods.add(period)

    if set(row_to_period) != set(range(len(row_to_period))):
        raise CfadsQualificationError(
            "annual_row_debt_period_map row indices must be contiguous starting at 0"
        )

    bridge_raw = base_debt_result.get("bridge_debt_period")
    bridge_period: int | None = None
    bridge_service = 0.0
    if bridge_raw is not None:
        bridge_period = _require_strict_nonneg_int(bridge_raw, "bridge_debt_period")
        if bridge_period >= len(services):
            raise CfadsQualificationError("bridge_debt_period out of range")
        if bridge_period not in seen_periods:
            bridge_service = services[bridge_period]

    allowed_periods = seen_periods | (
        {bridge_period} if bridge_period is not None else set()
    )
    for idx, svc_val in enumerate(services):
        if svc_val > 0.0 and idx not in allowed_periods:
            raise CfadsQualificationError(
                f"Unmapped positive base debt service at period {idx} ({svc_val})"
            )

    raw_trial_map = trial_debt_result.get("annual_row_debt_period_map")
    if not isinstance(raw_trial_map, (list, tuple)):
        raise CfadsQualificationError(
            "trial_debt_result.annual_row_debt_period_map must be a list/tuple"
        )

    trial_cfads_by_row: dict[int, float] = {}
    for idx, entry in enumerate(raw_trial_map):
        if not isinstance(entry, Mapping):
            raise CfadsQualificationError(f"trial_map[{idx}] must be a mapping")
        row_idx = _require_strict_nonneg_int(
            entry.get("annual_row_index"), f"trial_map[{idx}].annual_row_index"
        )
        if row_idx in trial_cfads_by_row:
            raise CfadsQualificationError(
                f"Duplicate annual_row_index {row_idx} in trial_debt_result"
            )
        if "cfads_usd" in entry and entry["cfads_usd"] is not None:
            trial_cfads_by_row[row_idx] = _require_finite_float(
                entry["cfads_usd"], f"trial_map[{idx}].cfads_usd"
            )

    expected_rows: list[CfadsCoverageRowReceipt] = []
    zero_service_count = 0
    for row_idx in sorted(row_to_period):
        period = row_to_period[row_idx]
        svc = services[period] + (bridge_service if row_idx == 0 else 0.0)
        if svc == 0.0:
            zero_service_count += 1
            continue
        if period >= len(raw_base_fee):
            raise CfadsQualificationError(
                f"senior_fee_usd missing period {period} for covenant row {row_idx}"
            )
        fee = _require_finite_float(
            raw_base_fee[period], f"senior_fee_usd[{period}]", min_value=0.0
        )
        if row_idx not in trial_cfads_by_row:
            raise CfadsQualificationError(
                f"Missing required trial CFADS for positive-service covenant row {row_idx}"
            )
        cfads = trial_cfads_by_row[row_idx]
        net_cfads = cfads - fee
        dscr = net_cfads / svc
        if not math.isfinite(net_cfads) or not math.isfinite(dscr):
            raise CfadsQualificationError(
                f"Non-finite net CFADS or DSCR at covenant row {row_idx}"
            )
        expected_rows.append(
            CfadsCoverageRowReceipt(
                annual_row_index=row_idx,
                debt_period=period,
                trial_cfads_usd=cfads,
                base_senior_fee_usd=fee,
                base_debt_service_usd=svc,
                net_cfads_usd=net_cfads,
                dscr=dscr,
            )
        )

    if not expected_rows:
        raise CfadsQualificationError(
            "No positive-service covenant rows exist in base_debt_result"
        )

    # Cross-check against the canonical production evaluator.
    actual_coverage = fixed_debt_coverage_by_row(base_debt_result, trial_debt_result)
    if len(actual_coverage) != len(expected_rows):
        raise CfadsQualificationError(
            f"fixed_debt_coverage_by_row returned {len(actual_coverage)} rows; "
            f"expected {len(expected_rows)} complete covenant rows"
        )

    for exp, (act_row, act_net, act_dscr) in zip(
        expected_rows, actual_coverage, strict=True
    ):
        if act_row != exp.annual_row_index:
            raise CfadsQualificationError(
                f"Row order mismatch: actual={act_row}, expected={exp.annual_row_index}"
            )
        if not math.isclose(
            act_net, exp.net_cfads_usd, rel_tol=checked_rel, abs_tol=checked_abs
        ):
            raise CfadsQualificationError(
                f"Row {act_row} net_cfads_usd mismatch: actual={act_net}, expected={exp.net_cfads_usd}"
            )
        if not math.isclose(
            act_dscr, exp.dscr, rel_tol=checked_rel, abs_tol=checked_abs
        ):
            raise CfadsQualificationError(
                f"Row {act_row} dscr mismatch: actual={act_dscr}, expected={exp.dscr}"
            )

    min_dscr = min(r.dscr for r in expected_rows)
    mean_dscr = sum(r.dscr for r in expected_rows) / len(expected_rows)
    digest_payload: dict[str, Any] = {
        "covenant_row_count": len(expected_rows),
        "zero_service_row_count": zero_service_count,
        "bridge_allocated_to_row_zero": bridge_service > 0.0,
        "rows": [
            {
                "annual_row_index": r.annual_row_index,
                "debt_period": r.debt_period,
                "net_cfads_usd": r.net_cfads_usd,
                "dscr": r.dscr,
            }
            for r in expected_rows
        ],
    }
    qualification_sha256 = hashlib.sha256(
        json.dumps(
            digest_payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    ).hexdigest()

    return CfadsQualificationReceipt(
        covenant_row_count=len(expected_rows),
        zero_service_row_count=zero_service_count,
        bridge_allocated_to_row_zero=bridge_service > 0.0,
        min_dscr=min_dscr,
        mean_dscr=mean_dscr,
        rows=tuple(expected_rows),
        qualification_sha256=qualification_sha256,
        lender_feasibility_certified=False,
        independent_r3_approved=False,
    )


def verify_monte_carlo_trial_completeness(
    base_debt_result: Mapping[str, Any],
    trial_debt_results: Sequence[Mapping[str, Any]],
) -> tuple[CfadsQualificationReceipt, ...]:
    """Require every Monte Carlo trial in a batch to pass complete CFADS qualification."""
    if not trial_debt_results:
        raise CfadsQualificationError("trial_debt_results must not be empty")
    return tuple(
        verify_fixed_debt_cfads_qualification(base_debt_result, trial)
        for trial in trial_debt_results
    )


__all__ = [
    "CfadsCoverageRowReceipt",
    "CfadsQualificationError",
    "CfadsQualificationReceipt",
    "verify_fixed_debt_cfads_qualification",
    "verify_monte_carlo_trial_completeness",
]
