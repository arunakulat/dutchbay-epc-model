"""Tests for default-off seasonal debt sculpting engine (#2651).

``TEST-01`` independent oracles:
- Closed-form annuity PV formula ``PMT * (1 - (1 + r)^(-N)) / r`` verified across
  uniform annual, semi-annual, and quarterly schedules.
- Hand-computed monsoon quarterly CFADS profile ``[0.15, 0.35, 0.35, 0.15]``
  checking exact intra-year debt service, trough DSRA peak, and annual rollup.
- Zero-interest linear sum oracle ``sum(CFADS) / target_dscr``.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from finance.debt_v14 import (
    DEFAULT_CONFIG_PATH,
    SculptedPeriodRow,
    SeasonalSculptingDefaults,
    SeasonalSculptingError,
    SeasonalSculptingSpec,
    load_seasonal_sculpting_defaults,
    solve_seasonal_sculpted_debt,
)


def _annuity_pv(pmt: float, rate: float, n_periods: int) -> float:
    return pmt * (1.0 - (1.0 + rate) ** (-n_periods)) / rate


@pytest.mark.parametrize(
    ("frequency", "periods_per_year"),
    [
        ("annual", 1),
        ("semi_annual", 2),
        ("quarterly", 4),
    ],
)
def test_uniform_annuity_closed_form_oracle(
    frequency: Any, periods_per_year: int
) -> None:
    tenor_years = 10
    annual_cfads = [12_000_000.0] * tenor_years
    target_dscr = 1.30
    annual_rate_pct = 8.0
    dsra_months = 6

    spec = SeasonalSculptingSpec(
        enabled=True,
        debt_service_frequency=frequency,
        target_dscr=target_dscr,
        annual_interest_rate_pct=annual_rate_pct,
        tenor_years=tenor_years,
        dsra_months=dsra_months,
        currency="USD",
    )
    result = solve_seasonal_sculpted_debt(annual_cfads, spec)

    n_periods = tenor_years * periods_per_year
    r_p = annual_rate_pct / (100.0 * periods_per_year)
    pmt = (12_000_000.0 / periods_per_year) / target_dscr
    expected_debt = _annuity_pv(pmt, r_p, n_periods)
    expected_total_ds = pmt * n_periods
    expected_dsra = (dsra_months / 12.0) * (12_000_000.0 / target_dscr)

    assert result.schema_id == "dutchbay.debt.seasonal_sculpting.v1"
    assert result.periods_per_year == periods_per_year
    assert len(result.rows) == n_periods
    assert math.isclose(result.sculpted_debt_capacity, expected_debt, rel_tol=1e-10)
    assert math.isclose(result.total_principal, expected_debt, rel_tol=1e-9)
    assert math.isclose(result.total_debt_service, expected_total_ds, rel_tol=1e-10)
    assert math.isclose(
        result.total_interest, expected_total_ds - expected_debt, rel_tol=1e-9
    )
    assert math.isclose(result.rows[-1].closing_balance, 0.0, abs_tol=1e-6)
    assert math.isclose(result.min_period_dscr, target_dscr, rel_tol=1e-12)
    assert math.isclose(result.llcr, target_dscr, rel_tol=1e-12)
    assert math.isclose(result.peak_dsra_requirement, expected_dsra, rel_tol=1e-10)
    assert result.rows[-1].required_dsra_balance == 0.0
    assert result.annual_rollup_parity_delta <= 1e-6
    assert result.finance_eligible is False
    assert result.release_authorized is False


def test_monsoon_quarterly_seasonal_profile_and_dsra_peak() -> None:
    annual_cfads = [100.0, 100.0, 100.0, 100.0]
    weights = (0.15, 0.35, 0.35, 0.15)
    target_dscr = 1.25
    annual_rate_pct = 6.0

    seasonal_spec = SeasonalSculptingSpec(
        enabled=True,
        debt_service_frequency="quarterly",
        seasonal_cfads_weights=weights,
        target_dscr=target_dscr,
        annual_interest_rate_pct=annual_rate_pct,
        tenor_years=4,
        dsra_months=6,
        currency="LKR",
    )
    uniform_spec = SeasonalSculptingSpec(
        enabled=True,
        debt_service_frequency="quarterly",
        target_dscr=target_dscr,
        annual_interest_rate_pct=annual_rate_pct,
        tenor_years=4,
        dsra_months=6,
        currency="LKR",
    )

    seasonal = solve_seasonal_sculpted_debt(annual_cfads, seasonal_spec)
    uniform = solve_seasonal_sculpted_debt(annual_cfads, uniform_spec)

    # Q2 + Q3 peak 6-month lookahead DSRA = (0.35 + 0.35) * (100 / 1.25) = 56.0
    # vs uniform 0.50 * (100 / 1.25) = 40.0
    assert math.isclose(seasonal.peak_dsra_requirement, 56.0, rel_tol=1e-12)
    assert math.isclose(uniform.peak_dsra_requirement, 40.0, rel_tol=1e-12)
    assert seasonal.peak_dsra_requirement > uniform.peak_dsra_requirement

    # Sub-period CFADS sums match annual CFADS exactly in every year.
    for year in range(1, 5):
        yr_sum = math.fsum(
            row.period_cfads for row in seasonal.rows if row.operating_year == year
        )
        assert math.isclose(yr_sum, annual_cfads[year - 1], abs_tol=1e-12)
    assert math.isclose(seasonal.rows[-1].closing_balance, 0.0, abs_tol=1e-9)
    assert seasonal.currency == "LKR"


def test_zero_interest_rate_closed_form_oracle() -> None:
    annual_cfads = [1000.0, 1200.0, 800.0]
    spec = SeasonalSculptingSpec(
        enabled=True,
        debt_service_frequency="semi_annual",
        seasonal_cfads_weights=(0.4, 0.6),
        target_dscr=1.5,
        annual_interest_rate_pct=0.0,
        tenor_years=3,
        dsra_months=6,
    )
    result = solve_seasonal_sculpted_debt(annual_cfads, spec)
    expected_debt = 3000.0 / 1.5
    assert math.isclose(result.sculpted_debt_capacity, expected_debt, rel_tol=1e-12)
    assert result.total_interest == 0.0
    assert math.isclose(result.total_principal, expected_debt, rel_tol=1e-12)
    assert math.isclose(result.rows[-1].closing_balance, 0.0, abs_tol=1e-12)
    assert math.isclose(result.llcr, 1.5, rel_tol=1e-12)
    assert math.isclose(result.peak_dsra_requirement, 0.6 * 1200.0 / 1.5, rel_tol=1e-12)


def test_negative_amortization_trough_fails_closed() -> None:
    # Extreme dry-quarter trough (0.01 weight) at high coupon over long tenor:
    # Period 1 interest exceeds target_debt_service -> must raise SeasonalSculptingError.
    spec = SeasonalSculptingSpec(
        enabled=True,
        debt_service_frequency="quarterly",
        seasonal_cfads_weights=(0.01, 0.49, 0.49, 0.01),
        target_dscr=1.2,
        annual_interest_rate_pct=15.0,
        tenor_years=15,
    )
    with pytest.raises(SeasonalSculptingError, match="negative amortisation"):
        solve_seasonal_sculpted_debt([1000.0] * 15, spec)


def test_yaml_loader_and_defaults_guards(tmp_path: Path) -> None:
    loaded = load_seasonal_sculpting_defaults(DEFAULT_CONFIG_PATH)
    assert loaded.default_frequency == "annual"
    assert loaded.periods_per_year["quarterly"] == 4

    real = tmp_path / "defaults.yaml"
    real.write_text(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    link = tmp_path / "link.yaml"
    link.symlink_to(real)
    with pytest.raises(SeasonalSculptingError, match="symlink"):
        load_seasonal_sculpting_defaults(link)
    with pytest.raises(SeasonalSculptingError, match="regular file"):
        load_seasonal_sculpting_defaults(tmp_path / "missing.yaml")

    huge = tmp_path / "huge.yaml"
    huge.write_text("a: " + ("x" * 66_000), encoding="utf-8")
    with pytest.raises(SeasonalSculptingError, match="byte limit"):
        load_seasonal_sculpting_defaults(huge)

    bad_utf8 = tmp_path / "bad_utf8.yaml"
    bad_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(SeasonalSculptingError, match="valid UTF-8"):
        load_seasonal_sculpting_defaults(bad_utf8)

    bad_yaml = tmp_path / "bad_yaml.yaml"
    bad_yaml.write_text("periods_per_year: [unclosed", encoding="utf-8")
    with pytest.raises(SeasonalSculptingError, match="invalid YAML"):
        load_seasonal_sculpting_defaults(bad_yaml)

    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text(
        "default_frequency: annual\ndefault_frequency: annual\n", encoding="utf-8"
    )
    with pytest.raises(SeasonalSculptingError, match="duplicate key"):
        load_seasonal_sculpting_defaults(dup_yaml)

    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- 1\n- 2\n", encoding="utf-8")
    with pytest.raises(SeasonalSculptingError, match="YAML mapping"):
        load_seasonal_sculpting_defaults(list_yaml)

    raw_bad = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    raw_bad["default_uniform_weights"]["quarterly"] = [0.2, 0.2, 0.2, 0.2]
    bad_sum = tmp_path / "bad_sum.yaml"
    bad_sum.write_text(yaml.safe_dump(raw_bad), encoding="utf-8")
    with pytest.raises(SeasonalSculptingError, match="sum to 1.0"):
        load_seasonal_sculpting_defaults(bad_sum)


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"enabled": "yes"}, "strict bool"),
        ({"finance_eligible": True}, "strictly False"),
        ({"debt_service_frequency": "monthly"}, "debt_service_frequency"),
        ({"currency": "EUR"}, "currency"),
        ({"target_dscr": 0.99}, ">= 1.0"),
        ({"target_dscr": True}, "bool/string rejected"),
        ({"target_dscr": float("nan")}, "finite"),
        ({"target_dscr": float("inf")}, "finite"),
        ({"target_dscr": 10**400}, "overflows"),
        ({"annual_interest_rate_pct": -0.1}, "non-negative"),
        ({"annual_interest_rate_pct": 100.1}, "<= 100.0"),
        ({"tenor_years": 0}, "tenor_years"),
        ({"tenor_years": 41}, "tenor_years"),
        ({"tenor_years": True}, "int"),
        ({"dsra_months": -1}, "dsra_months"),
        ({"dsra_months": 25}, "dsra_months"),
        ({"seasonal_cfads_weights": "bad"}, "list or tuple"),
        ({"seasonal_cfads_weights": [0.5, 0.5]}, "must equal periods_per_year"),
        ({"seasonal_cfads_weights": [0.0, 0.25, 0.25, 0.5]}, "strictly positive"),
        ({"seasonal_cfads_weights": [-0.1, 0.4, 0.4, 0.3]}, "strictly positive"),
        ({"seasonal_cfads_weights": [0.2, 0.2, 0.2, 0.2]}, "sum to 1.0"),
        ({"extra_key": 1}, "Extra inputs are not permitted"),
    ],
)
def test_spec_rejects_hostile_inputs(overrides: dict[str, Any], match: str) -> None:
    base: dict[str, Any] = {
        "debt_service_frequency": "quarterly",
        "target_dscr": 1.3,
        "annual_interest_rate_pct": 7.0,
        "tenor_years": 10,
    }
    base.update(overrides)
    with pytest.raises(ValidationError, match=match):
        SeasonalSculptingSpec.model_validate(base)


def test_solver_hostile_inputs_and_immutability() -> None:
    spec = SeasonalSculptingSpec(
        target_dscr=1.3, annual_interest_rate_pct=7.0, tenor_years=3
    )
    assert spec.enabled is False
    with pytest.raises(ValidationError):
        spec.target_dscr = 2.0  # type: ignore[misc]

    with pytest.raises(SeasonalSculptingError, match="SeasonalSculptingSpec"):
        solve_seasonal_sculpted_debt([100.0, 100.0, 100.0], {})  # type: ignore[arg-type]
    with pytest.raises(SeasonalSculptingError, match="sequence"):
        solve_seasonal_sculpted_debt("bad", spec)  # type: ignore[arg-type]
    with pytest.raises(SeasonalSculptingError, match="shorter than tenor_years"):
        solve_seasonal_sculpted_debt([100.0, 100.0], spec)
    with pytest.raises(SeasonalSculptingError, match="SeasonalSculptingDefaults"):
        solve_seasonal_sculpted_debt(
            [100.0, 100.0, 100.0], spec, defaults={}  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="bool/string rejected"):
        solve_seasonal_sculpted_debt([100.0, True, 100.0], spec)  # type: ignore[list-item]
    with pytest.raises(ValueError, match="strictly positive"):
        solve_seasonal_sculpted_debt([100.0, 0.0, 100.0], spec)
    with pytest.raises(ValueError, match="finite"):
        solve_seasonal_sculpted_debt([100.0, float("nan"), 100.0], spec)

    result = solve_seasonal_sculpted_debt([100.0, 100.0, 100.0], spec)
    assert isinstance(result.rows[0], SculptedPeriodRow)
    with pytest.raises(ValidationError):
        result.finance_eligible = True  # type: ignore[misc]
    assert isinstance(load_seasonal_sculpting_defaults(), SeasonalSculptingDefaults)
