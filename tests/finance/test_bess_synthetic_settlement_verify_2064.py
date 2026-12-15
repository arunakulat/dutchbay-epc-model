"""Positive and hostile negative controls for BESS synthetic settlement verification (#2064)."""

from __future__ import annotations

import calendar
from dataclasses import replace

import pytest

from analytics.contracts_v14 import BessSyntheticSettlementResult
from finance.bess_synthetic_settlement import (
    SyntheticMonth,
    SyntheticSettlementRequest,
    SyntheticSlot,
    settle_synthetic_bess,
)
from finance.bess_synthetic_settlement_verify import (
    EXPECTED_EVIDENCE_KIND,
    BessSettlementVerificationError,
    verify_synthetic_settlement_invariants,
    verify_synthetic_settlement_replay,
)


def _idle_month(index: int = 0, *, available: float = 1.0) -> SyntheticMonth:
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


def _build_request(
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


def test_verify_invariants_and_replay_accept_multiyear_settlement() -> None:
    months = tuple(_idle_month(i, available=0.96 if i == 0 else 1.0) for i in range(24))
    req = _build_request(months)
    result = settle_synthetic_bess(req, 1_000.0)

    inv_receipt = verify_synthetic_settlement_invariants(result)
    assert inv_receipt.policy_id == "ceb_2025_synthetic_inside"
    assert inv_receipt.source_profile_id == "ceb_2025_addendum2"
    assert inv_receipt.month_count == 24
    assert inv_receipt.year_count == 2
    assert inv_receipt.replay_verified is False
    assert inv_receipt.contractual_entitlement_granted is False

    replay_receipt = verify_synthetic_settlement_replay(result, req)
    assert replay_receipt.replay_verified is True
    assert replay_receipt.computation_sha256 == result.computation_sha256
    assert replay_receipt.contractual_entitlement_granted is False


def test_verify_invariants_rejects_tampered_evidence_kind() -> None:
    req = _build_request((_idle_month(),))
    result = settle_synthetic_bess(req, 1_000.0)
    tampered = replace(result, evidence_kind="CONTRACTUAL_CERTIFIED")
    assert EXPECTED_EVIDENCE_KIND == "SYNTHETIC_NOT_CONTRACTUAL"
    with pytest.raises(BessSettlementVerificationError, match="evidence_kind"):
        verify_synthetic_settlement_invariants(tampered)


def test_verify_invariants_rejects_invalid_digest() -> None:
    req = _build_request((_idle_month(),))
    result = settle_synthetic_bess(req, 1_000.0)
    tampered = replace(result, computation_sha256="not-a-sha256")
    with pytest.raises(BessSettlementVerificationError, match="computation_sha256"):
        verify_synthetic_settlement_invariants(tampered)


def test_verify_invariants_rejects_broken_energy_carryover() -> None:
    req = _build_request((_idle_month(0), _idle_month(1)))
    result = settle_synthetic_bess(req, 1_000.0)
    bad_month_2 = replace(result.monthly[1], opening_stored_energy_kwh=5.0)
    tampered = replace(result, monthly=(result.monthly[0], bad_month_2))
    with pytest.raises(BessSettlementVerificationError, match="carryover"):
        verify_synthetic_settlement_invariants(tampered)


def test_verify_invariants_rejects_broken_monthly_to_annual_payment_sum() -> None:
    req = _build_request((_idle_month(0), _idle_month(1)))
    result = settle_synthetic_bess(req, 1_000.0)
    bad_annual = replace(
        result.annual[0],
        net_payment_lkr=result.annual[0].net_payment_lkr + 10.0,
    )
    tampered = replace(result, annual=(bad_annual,))
    with pytest.raises(BessSettlementVerificationError, match="net_payment_lkr"):
        verify_synthetic_settlement_invariants(tampered)


def test_verify_invariants_rejects_early_refund_in_incomplete_year() -> None:
    req = _build_request((_idle_month(0, available=0.96), _idle_month(1)))
    result = settle_synthetic_bess(req, 1_000.0)
    bad_m1 = replace(
        result.monthly[1],
        annual_refund_lkr=20.0,
        net_payment_lkr=result.monthly[1].net_before_refund_lkr + 20.0,
    )
    bad_ann = replace(
        result.annual[0],
        availability_refund_lkr=20.0,
        net_payment_lkr=result.annual[0].monthly_net_before_refund_lkr + 20.0,
    )
    tampered = replace(result, monthly=(result.monthly[0], bad_m1), annual=(bad_ann,))
    with pytest.raises(BessSettlementVerificationError, match="incomplete"):
        verify_synthetic_settlement_invariants(tampered)


def test_verify_invariants_rejects_nonfinite_and_bool_values() -> None:
    req = _build_request((_idle_month(),))
    result = settle_synthetic_bess(req, 1_000.0)
    bad_nan = replace(
        result,
        monthly=(replace(result.monthly[0], net_payment_lkr=float("nan")),),
    )
    with pytest.raises(BessSettlementVerificationError, match="finite"):
        verify_synthetic_settlement_invariants(bad_nan)

    bad_bool = replace(
        result,
        monthly=(replace(result.monthly[0], contract_year=True),),
    )
    with pytest.raises(BessSettlementVerificationError, match="int"):
        verify_synthetic_settlement_invariants(bad_bool)


def test_verify_invariants_rejects_broken_cycle_conservation() -> None:
    req = _build_request((_idle_month(),))
    result = settle_synthetic_bess(req, 1_000.0)
    bad_ann = replace(
        result.annual[0],
        unused_cycle_carryforward=result.annual[0].unused_cycle_carryforward + 5.0,
    )
    tampered = replace(result, annual=(bad_ann,))
    with pytest.raises(BessSettlementVerificationError, match="carryforward"):
        verify_synthetic_settlement_invariants(tampered)


def test_verify_replay_rejects_mutated_request_and_tampered_payload() -> None:
    req = _build_request((_idle_month(0, available=0.98),))
    result = settle_synthetic_bess(req, 1_000.0)

    mutated_req = _build_request((_idle_month(0, available=0.95),))
    with pytest.raises(BessSettlementVerificationError, match="request_sha256"):
        verify_synthetic_settlement_replay(result, mutated_req)

    # Preserve invariants while forging a different rate & matching gross/net
    # so invariant check passes, then replay must still catch the computation_sha256 mismatch.
    forged_result: BessSyntheticSettlementResult = replace(
        result,
        computation_sha256="0" * 64,
    )
    with pytest.raises(BessSettlementVerificationError, match="computation_sha256"):
        verify_synthetic_settlement_replay(forged_result, req)
