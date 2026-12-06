"""Source-table boundaries, procurement isolation and unresolved-entitlement refusals."""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from finance.bess_contract_profiles import (
    BessContractProfile,
    ContractResolutionRequired,
    load_bess_contract_profile,
)


@pytest.mark.parametrize("year", range(1, 16))
def test_mdsc_tables_have_distinct_sourced_floors(year: int) -> None:
    """CEB Table A2 follows 2.5 points/year; NSO changes to two after year four."""
    ceb = load_bess_contract_profile("ceb_2025_addendum2")
    nso = load_bess_contract_profile("nso_2026_250mw")
    assert ceb.mdsc_fraction_at_year_end(year) == pytest.approx(1 - 0.025 * year)
    expected_nso = 1 - 0.025 * year if year <= 4 else 0.90 - 0.02 * (year - 4)
    assert nso.mdsc_fraction_at_year_end(year) == pytest.approx(expected_nso)


@pytest.mark.parametrize(
    ("cycles", "expected"),
    [
        (0, 0.82),
        (10, 0.82),
        (10.001, 0.83),
        (15, 0.83),
        (15.001, 0.84),
        (25, 0.84),
        (25.001, 0.85),
        (40, 0.85),
    ],
)
def test_ceb_grte_tier_boundaries(cycles: float, expected: float) -> None:
    """Replay the inequalities visible on CEB scanner page eight."""
    profile = load_bess_contract_profile("ceb_2025_addendum2")
    assert profile.grte_fraction_for_month(cycles) == expected


def test_nso_does_not_choose_between_conflicting_grte_sources() -> None:
    """Keeping both sources is not permission to pick one at runtime."""
    profile = load_bess_contract_profile("nso_2026_250mw")
    assert profile.volume_i_monthly_rte_min_fraction == 0.85
    assert profile.appendix_grte_fraction_by_fec_band == (0.82, 0.83, 0.84, 0.85)
    with pytest.raises(ContractResolutionRequired, match="85_vs_esa_tiers"):
        profile.grte_fraction_for_month(20)


@pytest.mark.parametrize("profile_id", ["ceb_2025_addendum2", "nso_2026_250mw"])
def test_no_profile_qualifies_settlement(profile_id: str) -> None:
    """R02 parameter discovery must never silently turn into payment entitlement."""
    with pytest.raises(ContractResolutionRequired, match="settlement blocked"):
        load_bess_contract_profile(profile_id).require_settlement_ready()


def test_procurement_specific_policy_does_not_leak() -> None:
    """NSO clarification 54 and PCS two-minute requirement do not override CEB."""
    ceb = load_bess_contract_profile("ceb_2025_addendum2")
    nso = load_bess_contract_profile("nso_2026_250mw")
    assert ceb.availability_in_ld_cap == "unresolved"
    assert nso.availability_in_ld_cap == "excluded_by_clarification_54"
    assert ceb.annual_availability_denominator is None
    assert nso.annual_availability_denominator == 12
    assert ceb.first_year_storage_basis == "unresolved"
    assert nso.first_year_storage_basis == "declared_and_commissioned_storage"
    assert (
        ceb.pcs_120pct_min_duration_minutes,
        nso.pcs_120pct_min_duration_minutes,
    ) == (1, 2)
    assert (ceb.monthly_min_cycles_count, nso.monthly_min_cycles_count) == (None, 20)
    assert ceb.rate_basis != nso.rate_basis
    assert ceb.grid_forming_basis != nso.grid_forming_basis


@pytest.mark.parametrize("year", [0, 16, -1, True, 1.0])
def test_year_index_cannot_invent_year_zero(year: int) -> None:
    """The y-1 ambiguity is not papered over with an indexed Year 0 floor."""
    with pytest.raises(ValueError, match="contract_year"):
        load_bess_contract_profile("ceb_2025_addendum2").mdsc_fraction_at_year_end(year)


@pytest.mark.parametrize(
    "cycles", [-1.0, math.inf, -math.inf, math.nan, True, "20", 10**400]
)
def test_grte_rejects_invalid_operational_inputs(cycles: float) -> None:
    """Malformed cycles do not select a plausible-looking GRTE band."""
    with pytest.raises(ValueError, match="full_equivalent_cycles"):
        load_bess_contract_profile("ceb_2025_addendum2").grte_fraction_for_month(cycles)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("monthly_availability_min_fraction", 97.0),
        ("monthly_ld_cap_fraction", math.nan),
        ("monthly_ld_cap_fraction", math.inf),
        ("monthly_ld_cap_fraction", True),
        ("contract_years", 15.0),
        ("annual_base_fec_count", True),
        ("unresolved_gates", []),
        ("unresolved_gates", [""]),
        ("mdsc_end_year_fraction", [0.625] * 14),
        ("mdsc_end_year_fraction", [0.5, 0.6] + [0.4] * 13),
        ("grte_fec_upper_bounds", [10, 10, 25]),
        ("unexpected_policy", "accept"),
        ("settlement_status", "qualified"),
    ],
)
def test_schema_fails_closed(field: str, value: object) -> None:
    """Negative controls for unit scales, nonfinite values, extra keys and gate removal."""
    payload = load_bess_contract_profile("ceb_2025_addendum2").model_dump()
    payload[field] = value
    with pytest.raises(ValidationError):
        BessContractProfile.model_validate(payload)


def test_no_fallback_and_profiles_are_immutable() -> None:
    """A misspelled procurement never receives the other tender's terms."""
    with pytest.raises(ValueError, match="Unknown"):
        load_bess_contract_profile("CEB")
    profile = load_bess_contract_profile("ceb_2025_addendum2")
    with pytest.raises(ValidationError, match="frozen"):
        profile.monthly_ld_cap_fraction = 0.50
