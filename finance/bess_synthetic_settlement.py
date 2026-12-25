"""Explicit synthetic BESS settlement assumptions; never contractual entitlement.

Compressed repeating operating blocks are synthetic observations, not site evidence.
All tariff, cap, cycle, proration and reconciliation choices come from versioned YAML.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import math
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path
from typing import Annotated, Literal, Mapping

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    model_validator,
)

from analytics.contracts_v14 import (
    BessSyntheticAnnualSettlement,
    BessSyntheticMonthlySettlement,
    BessSyntheticSettlementResult,
)
from finance.bess_contract_profiles import load_bess_contract_profile

_POLICY_DIR = Path(__file__).resolve().parents[1] / "config/bess_synthetic_policies"

Number = Annotated[StrictFloat, Field(ge=0.0, allow_inf_nan=False)]
Positive = Annotated[StrictFloat, Field(gt=0.0, allow_inf_nan=False)]
Fraction = Annotated[StrictFloat, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
Count = Annotated[StrictInt, Field(ge=0)]


class SyntheticModel(BaseModel):
    """Reject extra fields, nonfinite numbers and accidental record mutation."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class SyntheticPolicy(SyntheticModel):
    """Versioned assumptions; the official source profile remains unqualified."""

    policy_id: str
    source_profile_id: Literal["ceb_2025_addendum2", "nso_2026_250mw"]
    evidence_kind: Literal["SYNTHETIC_NOT_CONTRACTUAL"]
    availability_inside_gross_ld_cap: StrictBool
    annual_weighting: Literal["represented_hours"]
    refund_method: Literal["remove_availability_reapply_cap_hold_other_ld"]
    refund_payment: Literal["last_month_of_complete_reporting_year"]
    first_year_basis: Literal["explicit_commissioned_storage"]
    grte_resolution: Literal["esa_fec_tiers", "fixed_volume_i_minimum"]
    rainflow_window: Literal["each_month_with_residual_half_cycles"]
    energy_carryover_basis: Literal["stored_kwh_inventory"]
    slot_minutes: Annotated[StrictInt, Field(gt=0)]
    minimum_dispatch_instructions: Annotated[StrictInt, Field(gt=0)]
    failed_instruction_exception_fraction: Fraction
    efficiency_tariff_multiplier: Positive
    functional_event_fraction: Fraction
    functional_monthly_cap_fraction: Fraction
    self_discharge_fraction_per_day: Fraction
    annual_denominator_months: Annotated[StrictInt, Field(gt=0)]
    assumptions: tuple[str, ...] = Field(min_length=6)


class SyntheticSlot(SyntheticModel):
    """One equally spaced synthetic meter/declaration/SOC observation."""

    available_mw: Number
    scheduled_net_mw: Annotated[StrictFloat, Field(allow_inf_nan=False)]
    metered_net_mw: Annotated[StrictFloat, Field(allow_inf_nan=False)]
    stored_energy_kwh: Number
    exemption: Literal["none", "grid_outage", "operator_change", "frequency_response"]


class SyntheticEvent(SyntheticModel):
    """Unique imposed functional event, or an explicitly excluded outside-control event."""

    event_id: str = Field(min_length=1)
    cause: Literal["seller_failure", "grid_outage", "operator_instruction"]


class SyntheticMonth(SyntheticModel):
    """One calendar-labelled reporting bucket; repeated blocks must close inventory."""

    contract_year: Annotated[StrictInt, Field(ge=1, le=15)]
    contract_month: Annotated[StrictInt, Field(ge=1, le=12)]
    calendar_month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    repeats: Annotated[StrictInt, Field(ge=1, le=2976)]
    opening_stored_energy_kwh: Number
    physical_storage_mwh: Positive
    year_end_adsc_mwh: Number | None
    peak_tariff_lkr_per_kwh: Number
    eligible_standby_hours: Number
    measured_natural_self_discharge_kwh: Number
    observations: tuple[SyntheticSlot, ...] = Field(min_length=1, max_length=2976)
    events: tuple[SyntheticEvent, ...]


class SyntheticSettlementRequest(SyntheticModel):
    """An explicit synthetic input ledger, not an authenticated operational record."""

    schema_version: Literal["bess.synthetic-settlement.v1"]
    evidence_kind: Literal["SYNTHETIC_NOT_CONTRACTUAL"]
    policy_id: str
    contracted_power_mw: Positive
    contracted_storage_mwh: Positive
    commissioned_storage_mwh: Number
    months: tuple[SyntheticMonth, ...] = Field(min_length=1, max_length=180)

    @model_validator(mode="after")
    def validate_sequence(self) -> SyntheticSettlementRequest:
        """Require contiguous reporting and calendar buckets and unique event IDs."""
        ids: set[str] = set()
        prior_calendar: int | None = None
        for index, month in enumerate(self.months):
            if (month.contract_year, month.contract_month) != (
                index // 12 + 1,
                index % 12 + 1,
            ):
                raise ValueError(
                    "Synthetic months must start at year1/month1 and be contiguous"
                )
            stamp = date.fromisoformat(month.calendar_month + "-01")
            serial = stamp.year * 12 + stamp.month
            if prior_calendar is not None and serial != prior_calendar + 1:
                raise ValueError("Calendar month labels must be contiguous")
            prior_calendar = serial
            for event in month.events:
                if event.event_id in ids:
                    raise ValueError("Duplicate functional event identity")
                ids.add(event.event_id)
        return self


def synthetic_policy_ids() -> tuple[str, ...]:
    """Every committed placeholder policy, by file name."""
    return tuple(sorted(path.stem for path in _POLICY_DIR.glob("*.yaml")))


def load_synthetic_policy(policy_id: str) -> SyntheticPolicy:
    """Load a named governed assumption set; arbitrary policy bodies never enter here."""
    if policy_id not in synthetic_policy_ids():
        raise ValueError(f"Unknown synthetic policy: {policy_id!r}")
    policy = SyntheticPolicy.model_validate(
        yaml.safe_load((_POLICY_DIR / f"{policy_id}.yaml").read_text(encoding="utf-8"))
    )
    if policy.policy_id != policy_id:
        raise ValueError("Synthetic policy file identity mismatch")
    profile = load_bess_contract_profile(policy.source_profile_id)
    # A placeholder may choose between open readings, never against a settled one.
    if (
        profile.availability_in_ld_cap == "excluded_by_clarification_54"
        and policy.availability_inside_gross_ld_cap
    ):
        raise ValueError("NSO clarification54 excludes availability from the LD cap")
    if (
        policy.grte_resolution == "fixed_volume_i_minimum"
        and profile.volume_i_monthly_rte_min_fraction is None
    ):
        raise ValueError("Fixed Volume I GRTE resolution is NSO-specific")
    return policy


def _finite_number(value: int | float) -> bool:
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError):
        return False


def _require_finite_tree(value: object) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Synthetic settlement arithmetic produced a nonfinite result")
    if isinstance(value, dict):
        for member in value.values():
            _require_finite_tree(member)
    elif isinstance(value, (tuple, list)):
        for member in value:
            _require_finite_tree(member)


def rainflow_fec(samples: tuple[float, ...]) -> float:
    """Count range-weighted equivalent cycles, including residual half cycles.

    The explicitly synthetic monthly window uses the conventional three-point stack
    Rainflow closure rule. It does not claim a certified standard implementation.
    """
    if not samples or any(
        isinstance(x, bool)
        or not isinstance(x, (int, float))
        or not _finite_number(x)
        or not 0 <= x <= 1
        for x in samples
    ):
        raise ValueError("SOC samples must be finite fractions in [0,1]")
    turning: list[float] = []
    for value in samples:
        if turning and value == turning[-1]:
            continue
        if (
            len(turning) >= 2
            and (value - turning[-1]) * (turning[-1] - turning[-2]) >= 0
        ):
            turning[-1] = value
        else:
            turning.append(value)
    stack: list[float] = []
    fec = 0.0
    for point in turning:
        stack.append(point)
        while len(stack) >= 3:
            older, newer = abs(stack[-2] - stack[-3]), abs(stack[-1] - stack[-2])
            if newer < older:
                break
            if len(stack) == 3:
                fec += older / 2
                stack.pop(0)
            else:
                fec += older
                stack[-3:-1] = []
    return fec + sum(abs(b - a) / 2 for a, b in zip(stack[:-1], stack[1:], strict=True))


def _net_payment(
    gross: float,
    availability: float,
    efficiency: float,
    functional: float,
    cap_fraction: float,
    inside: bool,
) -> tuple[float, float]:
    """Apply an explicit synthetic gross-charge cap without duplicate availability."""
    if inside:
        total = min(availability + efficiency + functional, cap_fraction * gross)
    else:
        total = min(
            gross, availability + min(efficiency + functional, cap_fraction * gross)
        )
    return max(0.0, gross - total), total


def settle_synthetic_bess(
    request: SyntheticSettlementRequest, rate_lkr_per_mw_month: float
) -> BessSyntheticSettlementResult:
    """Compute synthetic monthly payments and reporting-year reconciliation.

    All output remains SYNTHETIC_NOT_CONTRACTUAL, including through finance adapters.
    Requires conserved inventory and complete source/procurement-bound policy identity.
    """
    if (
        isinstance(rate_lkr_per_mw_month, bool)
        or not isinstance(rate_lkr_per_mw_month, (int, float))
        or not _finite_number(rate_lkr_per_mw_month)
        or rate_lkr_per_mw_month < 0
    ):
        raise ValueError(
            "Synthetic capacity rate must be finite nonnegative LKR/MW/month"
        )
    if request.commissioned_storage_mwh > request.months[0].physical_storage_mwh:
        raise ValueError("Commissioned storage exceeds first-month physical storage")
    policy = load_synthetic_policy(request.policy_id)
    profile = load_bess_contract_profile(policy.source_profile_id)
    serialized = request.model_dump_json()
    request_hash = hashlib.sha256(serialized.encode()).hexdigest()
    policy_hash = hashlib.sha256(policy.model_dump_json().encode()).hexdigest()
    rows: list[BessSyntheticMonthlySettlement] = []
    annual: list[BessSyntheticAnnualSettlement] = []
    prior_adsc = request.commissioned_storage_mwh
    carry_energy = request.months[0].opening_stored_energy_kwh
    cycle_carry = 0.0
    for year in range(1, request.months[-1].contract_year + 1):
        year_months = [m for m in request.months if m.contract_year == year]
        mdsc = request.contracted_storage_mwh * (
            1.0 if year == 1 else profile.mdsc_fraction_at_year_end(year - 1)
        )
        storage_factor = min(1.0, prior_adsc / mdsc)
        start_index = len(rows)
        for month in year_months:
            if not math.isclose(
                month.opening_stored_energy_kwh, carry_energy, abs_tol=1e-6
            ):
                raise ValueError("Monthly stored-energy carryover is not conserved")
            if not math.isfinite(month.physical_storage_mwh * 1000):
                raise ValueError("Physical storage conversion is nonfinite")
            samples = month.observations
            if month.repeats > 1 and len(samples) * policy.slot_minutes % 60:
                raise ValueError("Repeated blocks must align to complete hours")
            if (
                month.year_end_adsc_mwh is not None
                and month.year_end_adsc_mwh > month.physical_storage_mwh
            ):
                raise ValueError("Year-end ADSC exceeds physical storage")
            minutes = len(samples) * policy.slot_minutes
            hours = minutes * month.repeats / 60.0
            calendar_hours = (
                calendar.monthrange(
                    int(month.calendar_month[:4]), int(month.calendar_month[5:])
                )[1]
                * 24.0
            )
            if hours > calendar_hours + 1e-9 or 60 % policy.slot_minutes:
                raise ValueError(
                    "Represented observations exceed the calendar month or slot grid"
                )
            fraction = hours / calendar_hours
            previous = month.opening_stored_energy_kwh
            if previous > month.physical_storage_mwh * 1000:
                raise ValueError("Opening inventory exceeds physical storage")
            imported = exported = losses = 0.0
            capacities: list[float] = []
            dispatch: list[float] = []
            failed = 0
            soc = [previous / (month.physical_storage_mwh * 1000)]
            for sample in samples:
                if (
                    sample.available_mw > request.contracted_power_mw
                    or abs(sample.scheduled_net_mw) > sample.available_mw
                    or abs(sample.metered_net_mw) > request.contracted_power_mw
                ):
                    raise ValueError("Power observation exceeds contracted power")
                c = max(0.0, -sample.metered_net_mw) * policy.slot_minutes / 60 * 1000
                d = max(0.0, sample.metered_net_mw) * policy.slot_minutes / 60 * 1000
                loss = c - d - (sample.stored_energy_kwh - previous)
                if (
                    loss < -1e-6
                    or sample.stored_energy_kwh > month.physical_storage_mwh * 1000
                ):
                    raise ValueError(
                        "Meter/SOC energy balance creates energy or exceeds storage"
                    )
                imported += c
                exported += d
                losses += max(0.0, loss)
                previous = sample.stored_energy_kwh
                soc.append(previous / (month.physical_storage_mwh * 1000))
                exempt = sample.exemption != "none"
                available = sample.available_mw
                if not exempt and abs(sample.metered_net_mw) < abs(
                    sample.scheduled_net_mw
                ):
                    available = min(available, abs(sample.metered_net_mw))
                capacities.append(available / request.contracted_power_mw)
                if sample.scheduled_net_mw != 0:
                    ratio = (
                        1.0
                        if exempt
                        else min(
                            1.0,
                            abs(sample.metered_net_mw) / abs(sample.scheduled_net_mw),
                        )
                    )
                    # Opposite direction cannot satisfy a dispatch instruction.
                    if (
                        not exempt
                        and sample.metered_net_mw * sample.scheduled_net_mw < 0
                    ):
                        ratio = 0.0
                    dispatch.append(ratio)
                    failed += int(ratio < 1.0)
            if month.repeats > 1 and not math.isclose(
                previous, month.opening_stored_energy_kwh, abs_tol=1e-6
            ):
                raise ValueError(
                    "A repeated operating block must close its stored inventory"
                )
            imported *= month.repeats
            exported *= month.repeats
            losses *= month.repeats
            carry_energy = previous
            hourly = 60 // policy.slot_minutes
            mca = sum(
                min(capacities[i : i + hourly]) * len(capacities[i : i + hourly])
                for i in range(0, len(capacities), hourly)
            ) / len(capacities)
            n = len(dispatch) * month.repeats
            failure_fraction = failed / len(dispatch) if dispatch else 0.0
            mda = sum(dispatch) / len(dispatch) if dispatch else 1.0
            if (
                n < policy.minimum_dispatch_instructions
                and failure_fraction <= policy.failed_instruction_exception_fraction
            ):
                mda = 1.0
            ma = mca * mda
            fec = rainflow_fec(tuple(soc)) * month.repeats
            adjusted_charge = imported + month.opening_stored_energy_kwh - previous
            if (
                month.eligible_standby_hours > hours
                or month.measured_natural_self_discharge_kwh > losses + 1e-6
            ):
                raise ValueError(
                    "Self-discharge evidence exceeds represented time or metered losses"
                )
            allowable = min(
                month.measured_natural_self_discharge_kwh,
                month.opening_stored_energy_kwh
                * policy.self_discharge_fraction_per_day
                * month.eligible_standby_hours
                / 24,
            )
            if adjusted_charge < -1e-6:
                raise ValueError("Adjusted charge energy cannot be negative")
            if adjusted_charge <= 1e-9:
                if exported > 1e-9 or allowable > 1e-9:
                    raise ValueError(
                        "Zero-import efficiency ledger has unexplained exported/adjustment energy"
                    )
                rte = None
                efficiency_ld = 0.0
            else:
                rte = (exported + allowable) / adjusted_charge
                if rte > 1 + 1e-9:
                    raise ValueError("Adjusted efficiency exceeds physical unity")
                if policy.grte_resolution == "fixed_volume_i_minimum":
                    grte = profile.volume_i_monthly_rte_min_fraction
                    if grte is None:
                        raise ValueError(
                            "Selected procurement has no fixed Volume I efficiency"
                        )
                else:
                    band = sum(fec > bound for bound in profile.grte_fec_upper_bounds)
                    grte = profile.appendix_grte_fraction_by_fec_band[band]
                efficiency_ld = max(
                    0.0,
                    policy.efficiency_tariff_multiplier
                    * month.peak_tariff_lkr_per_kwh
                    * (grte * adjusted_charge - exported - allowable),
                )
            gross = (
                rate_lkr_per_mw_month
                * request.contracted_power_mw
                * storage_factor
                * fraction
            )
            availability_ld = gross * min(
                1.0,
                profile.availability_deduction_multiplier
                * max(0.0, profile.monthly_availability_min_fraction - ma),
            )
            cc = gross - availability_ld
            eligible_events = sum(
                event.cause == "seller_failure" for event in month.events
            )
            functional_ld = cc * min(
                policy.functional_monthly_cap_fraction,
                eligible_events * policy.functional_event_fraction,
            )
            net, total_ld = _net_payment(
                gross,
                availability_ld,
                efficiency_ld,
                functional_ld,
                profile.monthly_ld_cap_fraction,
                policy.availability_inside_gross_ld_cap,
            )
            rows.append(
                BessSyntheticMonthlySettlement(
                    year,
                    month.contract_month,
                    month.calendar_month,
                    hours,
                    fraction,
                    mca,
                    mda,
                    ma,
                    storage_factor,
                    imported,
                    exported,
                    month.opening_stored_energy_kwh,
                    previous,
                    losses,
                    allowable,
                    rte,
                    fec,
                    gross,
                    cc,
                    availability_ld,
                    efficiency_ld,
                    functional_ld,
                    total_ld,
                    net,
                    0.0,
                    net,
                    eligible_events,
                    n,
                    profile.monthly_min_cycles_count is not None
                    and fec < profile.monthly_min_cycles_count * fraction,
                )
            )
        year_rows = rows[start_index:]
        represented = sum(r.represented_hours for r in year_rows)
        aa = (
            sum(
                r.monthly_availability_fraction * r.represented_hours for r in year_rows
            )
            / represented
        )
        refund = 0.0
        if (
            len(year_rows) == policy.annual_denominator_months
            and aa >= profile.monthly_availability_min_fraction
        ):
            for row in year_rows:
                without_availability, _ = _net_payment(
                    row.gross_capacity_charge_lkr,
                    0.0,
                    row.efficiency_ld_lkr,
                    row.functional_ld_lkr,
                    profile.monthly_ld_cap_fraction,
                    policy.availability_inside_gross_ld_cap,
                )
                refund += max(0.0, without_availability - row.net_before_refund_lkr)
            rows[-1] = replace(
                rows[-1],
                annual_refund_lkr=refund,
                net_payment_lkr=rows[-1].net_before_refund_lkr + refund,
            )
        used_cycles = sum(r.full_equivalent_cycles for r in year_rows)
        allocation = (
            profile.annual_base_fec_count
            * sum(r.coverage_fraction for r in year_rows)
            / policy.annual_denominator_months
            + cycle_carry
        )
        next_carry = max(0.0, allocation - used_cycles)
        annual.append(
            BessSyntheticAnnualSettlement(
                year,
                aa,
                sum(r.net_before_refund_lkr for r in year_rows),
                refund,
                sum(r.net_before_refund_lkr for r in year_rows) + refund,
                used_cycles,
                allocation,
                next_carry,
                max(0.0, used_cycles - allocation),
                len(year_rows) == policy.annual_denominator_months,
            )
        )
        cycle_carry = next_carry
        if year < request.months[-1].contract_year:
            measured = year_months[-1].year_end_adsc_mwh
            if measured is None or measured > year_months[-1].physical_storage_mwh:
                raise ValueError(
                    "Subsequent-year settlement requires valid prior year-end ADSC"
                )
            prior_adsc = measured
    result = BessSyntheticSettlementResult(
        request.policy_id,
        policy.source_profile_id,
        request_hash,
        policy_hash,
        rate_lkr_per_mw_month,
        hashlib.sha256(
            json.dumps(
                {
                    "request": request_hash,
                    "policy": policy_hash,
                    "profile": profile.model_dump(mode="json"),
                    "rate_lkr_per_mw_month": rate_lkr_per_mw_month,
                },
                sort_keys=True,
            ).encode()
        ).hexdigest(),
        tuple(rows),
        tuple(annual),
        policy.assumptions,
    )

    _require_finite_tree(asdict(result))
    return result


def resolve_synthetic_revenue(
    binding: Mapping[str, object],
    *,
    rate_lkr_per_mw_month: float,
    power_mw: float,
    energy_mwh: float,
    contract_years: int | None,
) -> BessSyntheticSettlementResult:
    """Validate explicit synthetic opt-in and bind an exact inline request to a technology."""
    if (
        set(binding) != {"evidence_kind", "request", "request_sha256"}
        or binding.get("evidence_kind") != "SYNTHETIC_NOT_CONTRACTUAL"
    ):
        raise ValueError("Synthetic settlement requires its explicit labelled binding")
    request = SyntheticSettlementRequest.model_validate(binding["request"])
    digest = hashlib.sha256(request.model_dump_json().encode()).hexdigest()
    if binding["request_sha256"] != digest:
        raise ValueError("Synthetic settlement request hash mismatch")
    if (
        request.contracted_power_mw != power_mw
        or request.contracted_storage_mwh != energy_mwh
    ):
        raise ValueError("Synthetic settlement technology sizing mismatch")
    result = settle_synthetic_bess(request, rate_lkr_per_mw_month)
    if contract_years is None or len(result.annual) != contract_years:
        raise ValueError(
            "Synthetic settlement horizon must exactly match explicit contract_years"
        )
    return result
