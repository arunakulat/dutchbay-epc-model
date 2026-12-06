"""Closed-form, conservation and refusal oracles for synthetic settlement."""

from __future__ import annotations

import calendar

import pytest

from finance.bess_contract_profiles import load_bess_contract_profile
from finance.bess_synthetic_settlement import (
    SyntheticEvent,
    SyntheticMonth,
    SyntheticSettlementRequest,
    SyntheticSlot,
    rainflow_fec,
    settle_synthetic_bess,
)


def month(index: int = 0, *, available: float = 1.0) -> SyntheticMonth:
    """A full idle calendar bucket has a hand-checkable capacity payment."""
    year, number = 2027 + index // 12, index % 12 + 1
    slot = SyntheticSlot(
        available_mw=available,
        scheduled_net_mw=0.0,
        metered_net_mw=0.0,
        stored_energy_kwh=0.0,
        exemption="none",
    )
    return SyntheticMonth(
        contract_year=index // 12 + 1,
        contract_month=number,
        calendar_month=f"{year}-{number:02d}",
        repeats=calendar.monthrange(year, number)[1],
        opening_stored_energy_kwh=0.0,
        physical_storage_mwh=1.0,
        year_end_adsc_mwh=1.0 if number == 12 else None,
        peak_tariff_lkr_per_kwh=10.0,
        eligible_standby_hours=0.0,
        measured_natural_self_discharge_kwh=0.0,
        observations=(slot,) * 96,
        events=(),
    )


def request(
    months: tuple[SyntheticMonth, ...], policy: str = "ceb_2025_synthetic_inside"
) -> SyntheticSettlementRequest:
    return SyntheticSettlementRequest(
        schema_version="bess.synthetic-settlement.v1",
        evidence_kind="SYNTHETIC_NOT_CONTRACTUAL",
        policy_id=policy,
        contracted_power_mw=1.0,
        contracted_storage_mwh=1.0,
        commissioned_storage_mwh=1.0,
        months=months,
    )


@pytest.mark.parametrize(
    "samples,expected",
    [
        ((0.0, 1.0, 0.0), 1.0),
        ((0.0, 0.5, 0.0), 0.5),
        ((0.0, 1.0), 0.5),
        ((0.5, 0.5, 0.5), 0.0),
        ((0.0, 1.0, 0.0, 1.0, 0.0), 2.0),
        ((0.0, 1.0, 0.5, 0.8, 0.0), 1.3),
    ],
)
def test_rainflow_range_and_half_cycle_oracles(
    samples: tuple[float, ...], expected: float
) -> None:
    assert rainflow_fec(samples) == pytest.approx(expected)


def test_hand_energy_efficiency_cap_and_no_double_availability() -> None:
    charge = SyntheticSlot(
        available_mw=0.9,
        scheduled_net_mw=-0.9,
        metered_net_mw=-1.0,
        stored_energy_kwh=250.0,
        exemption="none",
    )
    discharge = SyntheticSlot(
        available_mw=0.9,
        scheduled_net_mw=0.8,
        metered_net_mw=0.8,
        stored_energy_kwh=0.0,
        exemption="none",
    )
    m = month().model_copy(update={"repeats": 1, "observations": (charge, discharge)})
    row = settle_synthetic_bess(request((m,)), 1_000_000.0).monthly[0]
    gross = 1_000_000 * 0.5 / (31 * 24)
    assert row.imported_energy_kwh == 250
    assert row.exported_energy_kwh == 200
    assert row.conversion_and_auxiliary_loss_kwh == 50
    assert row.round_trip_efficiency_fraction == 0.8
    assert row.full_equivalent_cycles == 0.25
    assert row.monthly_availability_fraction == 0.9
    assert row.efficiency_ld_lkr == pytest.approx(1.5 * 10 * (0.82 * 250 - 200))
    assert row.availability_deduction_lkr == pytest.approx(gross * 2 * (0.97 - 0.9))
    assert row.net_payment_lkr == pytest.approx(
        gross - min(0.2 * gross, 0.14 * gross + 75)
    )
    assert 0 <= row.net_payment_lkr <= row.gross_capacity_charge_lkr


def test_cap_policy_difference_and_nonnegative_cc() -> None:
    idle = month(available=0.0)
    inside = settle_synthetic_bess(request((idle,)), 1000.0).monthly[0]
    outside = settle_synthetic_bess(
        request((idle,), "ceb_2025_synthetic_outside"), 1000.0
    ).monthly[0]
    assert inside.net_payment_lkr == 800
    assert outside.net_payment_lkr == 0
    assert (
        inside.availability_adjusted_charge_lkr
        == outside.availability_adjusted_charge_lkr
        == 0
    )


def test_annual_refund_cash_timing_and_storage_ratio_cap() -> None:
    months = tuple(month(i, available=0.96 if i == 0 else 1.0) for i in range(24))
    result = settle_synthetic_bess(request(months), 1000.0)
    assert result.monthly[0].net_payment_lkr == pytest.approx(980)
    assert result.monthly[10].annual_refund_lkr == 0
    assert result.monthly[11].annual_refund_lkr == pytest.approx(20)
    assert result.annual[0].net_payment_lkr == pytest.approx(12_000)
    # Year2 ADSC=1 > previous-year contractual MDSC=.975 is capped at unity.
    assert result.monthly[12].storage_payment_fraction == 1
    assert result.annual[1].allocated_full_equivalent_cycles == 800


def test_partial_year_no_early_refund_and_cycle_proration() -> None:
    result = settle_synthetic_bess(request((month(available=0.96), month(1))), 1000.0)
    assert result.annual[0].annual_availability_fraction > 0.97
    assert result.annual[0].availability_refund_lkr == 0
    assert not result.annual[0].complete_reporting_year
    assert result.annual[0].allocated_full_equivalent_cycles == pytest.approx(
        400 * 2 / 12
    )


def test_eligible_event_cap_and_outside_control_exclusion() -> None:
    events = tuple(
        SyntheticEvent(event_id=str(i), cause="seller_failure") for i in range(15)
    )
    events += (SyntheticEvent(event_id="grid", cause="grid_outage"),)
    row = settle_synthetic_bess(
        request((month().model_copy(update={"events": events}),)), 1000.0
    ).monthly[0]
    assert row.eligible_functional_events == 15
    assert row.functional_ld_lkr == 100
    assert row.net_payment_lkr == 900


@pytest.mark.parametrize(
    "change",
    [
        {"opening_stored_energy_kwh": 1.0},
        {
            "observations": (
                SyntheticSlot(
                    available_mw=1.0,
                    scheduled_net_mw=0.0,
                    metered_net_mw=0.0,
                    stored_energy_kwh=1.0,
                    exemption="none",
                ),
            )
        },
        {"repeats": 32},
        {"eligible_standby_hours": 1000.0},
    ],
)
def test_conservation_and_coverage_fail_closed(change: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        settle_synthetic_bess(request((month().model_copy(update=change),)), 1000.0)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1.0, True])
def test_rate_refusal(value: float) -> None:
    with pytest.raises(ValueError):
        settle_synthetic_bess(request((month(),)), value)


def test_unknown_policy_duplicate_events_missing_adsc_refused() -> None:
    with pytest.raises(ValueError, match="Unknown"):
        settle_synthetic_bess(request((month(),), "imaginary"), 1000.0)
    event = SyntheticEvent(event_id="same", cause="seller_failure")
    with pytest.raises(ValueError, match="Duplicate"):
        request((month().model_copy(update={"events": (event, event)}),))
    months = tuple(month(i) for i in range(13))
    months = (
        months[:11]
        + (months[11].model_copy(update={"year_end_adsc_mwh": None}),)
        + months[12:]
    )
    with pytest.raises(ValueError, match="ADSC"):
        settle_synthetic_bess(request(months), 1000.0)


def test_synthetic_result_never_qualifies_official_profiles() -> None:
    result = settle_synthetic_bess(request((month(),)), 1000.0)
    assert result.evidence_kind == "SYNTHETIC_NOT_CONTRACTUAL"
    for name in ("ceb_2025_addendum2", "nso_2026_250mw"):
        with pytest.raises(ValueError):
            load_bess_contract_profile(name).require_settlement_ready()


def test_advisory_regressions_and_rate_identity() -> None:
    # A compressed five-slot block cannot preserve hourly minima across boundaries.
    unaligned = month().model_copy(
        update={"observations": month().observations[:5], "repeats": 4}
    )
    with pytest.raises(ValueError, match="complete hours"):
        settle_synthetic_bess(request((unaligned,)), 744.0)
    base = request((month(),))
    first, second = (
        settle_synthetic_bess(base, 100.0),
        settle_synthetic_bess(base, 200.0),
    )
    assert first.request_sha256 == second.request_sha256
    assert first.computation_sha256 != second.computation_sha256
    assert second.annual[0].net_payment_lkr == 2 * first.annual[0].net_payment_lkr
    with pytest.raises(ValueError, match="Commissioned"):
        settle_synthetic_bess(
            base.model_copy(update={"commissioned_storage_mwh": 100.0}), 100.0
        )
    with pytest.raises(ValueError, match="nonfinite"):
        settle_synthetic_bess(
            base.model_copy(update={"contracted_power_mw": 10.0}), 1e308
        )
    for malformed in (10**400, "100", None):
        with pytest.raises(ValueError):
            settle_synthetic_bess(base, malformed)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        rainflow_fec((10**400,))


def test_exemption_preserves_declared_capacity() -> None:
    slot = SyntheticSlot(
        available_mw=0.5,
        scheduled_net_mw=0.5,
        metered_net_mw=0.0,
        stored_energy_kwh=0.0,
        exemption="frequency_response",
    )
    m = month().model_copy(update={"repeats": 1, "observations": (slot,) * 4})
    row = settle_synthetic_bess(
        request((m,), "ceb_2025_synthetic_outside"), 744.0
    ).monthly[0]
    assert row.capacity_availability_fraction == 0.5
    assert row.dispatch_availability_fraction == 1
    assert row.net_payment_lkr == pytest.approx(0.06)


def test_applied_deduction_cash_identity_when_outside_cap_hits_zero() -> None:
    charge = SyntheticSlot(
        available_mw=1.0,
        scheduled_net_mw=-1.0,
        metered_net_mw=-1.0,
        stored_energy_kwh=250.0,
        exemption="none",
    )
    discharge = SyntheticSlot(
        available_mw=1.0,
        scheduled_net_mw=1.0,
        metered_net_mw=0.0,
        stored_energy_kwh=0.0,
        exemption="none",
    )
    m = month().model_copy(update={"repeats": 1, "observations": (charge, discharge)})
    row = settle_synthetic_bess(
        request((m,), "ceb_2025_synthetic_outside"), 100.0
    ).monthly[0]
    assert row.net_payment_lkr == 0
    assert row.total_applied_deductions_lkr == row.gross_capacity_charge_lkr


def test_carryover_energy_and_eligible_self_discharge_oracle() -> None:
    idle = SyntheticSlot(
        available_mw=1.0,
        scheduled_net_mw=0.0,
        metered_net_mw=0.0,
        stored_energy_kwh=999.0,
        exemption="none",
    )
    m = month().model_copy(
        update={
            "repeats": 1,
            "opening_stored_energy_kwh": 1000.0,
            "observations": (idle,) * 96,
            "eligible_standby_hours": 24.0,
            "measured_natural_self_discharge_kwh": 1.0,
        }
    )
    row = settle_synthetic_bess(request((m,)), 1000.0).monthly[0]
    assert row.allowable_self_discharge_kwh == 1
    assert row.closing_stored_energy_kwh == 999
    assert row.round_trip_efficiency_fraction == 1
    assert row.efficiency_ld_lkr == 0


def test_nso_precedence_alternative_has_independent_low_fec_oracle() -> None:
    charge = SyntheticSlot(
        available_mw=1.0,
        scheduled_net_mw=-1.0,
        metered_net_mw=-1.0,
        stored_energy_kwh=250.0,
        exemption="none",
    )
    discharge = SyntheticSlot(
        available_mw=1.0,
        scheduled_net_mw=0.83,
        metered_net_mw=0.83,
        stored_energy_kwh=0.0,
        exemption="none",
    )
    m = month().model_copy(update={"repeats": 1, "observations": (charge, discharge)})
    esa = settle_synthetic_bess(
        request((m,), "nso_2026_synthetic_esa"), 1_000_000.0
    ).monthly[0]
    fixed = settle_synthetic_bess(
        request((m,), "nso_2026_synthetic_fixed85"), 1_000_000.0
    ).monthly[0]
    assert esa.efficiency_ld_lkr == 0
    assert fixed.efficiency_ld_lkr == pytest.approx(1.5 * 10 * (0.85 * 250 - 207.5))
    assert fixed.net_payment_lkr < esa.net_payment_lkr
