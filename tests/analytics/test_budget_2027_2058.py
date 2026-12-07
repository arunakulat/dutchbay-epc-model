"""Closed-form checks for disconnected Budget 2027 advisory screens."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from analytics.budget_2027_advisory import (
    EvidenceRefusal,
    LevyEvidence,
    StorageCapacityQuote,
    pal_advisory_saving,
    storage_capacity_screen,
    upstream_schedule_screen,
    validate_mpip_totals,
)


def test_pal_requires_legal_and_classification_evidence() -> None:
    source = LevyEvidence(
        category="battery_module",
        hs_code="unverified-test-code",
        cif_lkr=Decimal("1000000"),
        original_pal_rate=Decimal("0.05"),
        effective_pal_rate=Decimal("0"),
        import_date=date(2027, 1, 2),
        project_technology="wind_bess",
        classification_ruling_ref="fixture-ruling",
        implementing_instrument_ref="fixture-gazette",
        eligibility_determination_ref="fixture-eligibility",
    )
    assert pal_advisory_saving(source) == Decimal("50000")
    for invalid in (
        replace(source, classification_ruling_ref=""),
        replace(source, implementing_instrument_ref=""),
        replace(source, eligibility_determination_ref=""),
        replace(source, hs_code=""),
    ):
        with pytest.raises(EvidenceRefusal):
            pal_advisory_saving(invalid)
    with pytest.raises(EvidenceRefusal, match="before"):
        pal_advisory_saving(replace(source, import_date=date(2026, 12, 31)))
    with pytest.raises(EvidenceRefusal):
        pal_advisory_saving(replace(source, category="turbine"))
    with pytest.raises(EvidenceRefusal):
        pal_advisory_saving(replace(source, original_pal_rate=Decimal("NaN")))
    with pytest.raises(EvidenceRefusal):
        pal_advisory_saving(replace(source, effective_pal_rate=Decimal("0.06")))
    assert pal_advisory_saving(replace(source, effective_pal_rate=Decimal("0.05"))) == 0


def test_ceb_capacity_charge_is_not_capex() -> None:
    quote = StorageCapacityQuote(
        rate_lkr_per_mw_month=Decimal("2033000"),
        power_mw=Decimal("10"),
        energy_mwh=Decimal("40"),
        contract_years=15,
        vat_excluded=True,
        non_escalating=True,
        evidence_ref="Synthetic use of published reported rate, not an award",
    )
    result = storage_capacity_screen(quote)
    assert result.duration_hours == 4
    assert result.annual_capacity_charge_lkr == Decimal("243960000")
    assert result.undiscounted_tenor_charge_lkr == Decimal("3659400000")
    assert storage_capacity_screen(
        replace(quote, rate_lkr_per_mw_month=Decimal("1808000"))
    ).annual_capacity_charge_lkr == Decimal("216960000")
    with pytest.raises(EvidenceRefusal):
        storage_capacity_screen(replace(quote, power_mw=Decimal("0")))
    with pytest.raises(EvidenceRefusal):
        storage_capacity_screen(replace(quote, energy_mwh=Decimal("0")))
    with pytest.raises(EvidenceRefusal):
        storage_capacity_screen(replace(quote, vat_excluded=False))


def test_refuse_unreconciled_mpip() -> None:
    with pytest.raises(EvidenceRefusal, match="exceed"):
        validate_mpip_totals(
            Decimal("504"), (Decimal("300"), Decimal("650"), Decimal("400"))
        )
    validate_mpip_totals(
        Decimal("1350"), (Decimal("300"), Decimal("650"), Decimal("400"))
    )


def test_refuse_incomplete_mpip_schedule() -> None:
    with pytest.raises(EvidenceRefusal, match="do not reconcile"):
        validate_mpip_totals(Decimal("1350"), (Decimal("300"), Decimal("650")))


def test_upstream_schedule_advisory_is_not_grid_readiness() -> None:
    # Independent calendar arithmetic, with the published planning-year conflict.
    later = upstream_schedule_screen(2029, 2030)
    assert later.upstream_minus_cod_years == 1
    assert later.upstream_later_than_cod is True
    for year, expected in ((2028, -1), (2029, 0), (2032, 3)):
        result = upstream_schedule_screen(2029, year)
        assert result.upstream_minus_cod_years == expected
        assert result.upstream_later_than_cod is (expected > 0)
        assert result.assumed_project_cod_year == 2029
    with pytest.raises(EvidenceRefusal, match="calendar years"):
        upstream_schedule_screen(2029, 0)
    with pytest.raises(EvidenceRefusal, match="calendar years"):
        upstream_schedule_screen(True, 2030)
