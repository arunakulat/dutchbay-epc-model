"""Tests for default-off FX hedging and CCS cost schedule (#2652).

``TEST-01`` independent oracles:
- Unhedged identity (zero fee, zero net delta).
- Hand-computed partial-hedge forward and CCS schedules with tenor tail drop-off.
- Three-regime collar clamping oracle (spot < floor, inside band, spot > cap).
- Bridge integration with ``finance.debt_v14.FacilityInputSpec`` (#2295 slice 3).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

import analytics.fx as fx_pkg
from analytics.fx.hedging_schedule import (
    DEFAULT_CONFIG_PATH,
    FxHedgingPeriodRow,
    FxHedgingScheduleDefaults,
    FxHedgingScheduleError,
    FxHedgingScheduleSpec,
    evaluate_facility_fx_hedging,
    evaluate_fx_hedging_schedule,
    load_fx_hedging_defaults,
)
from finance.debt_v14 import FacilityInputSpec


def test_lazy_package_export() -> None:
    assert hasattr(fx_pkg, "evaluate_fx_hedging_schedule")
    assert fx_pkg.FxHedgingScheduleSpec is FxHedgingScheduleSpec


def test_unhedged_identity_oracle() -> None:
    ds_usd = [100.0, 120.0, 80.0]
    spots = [300.0, 320.0, 350.0]
    spec = FxHedgingScheduleSpec(hedge_tenor_years=3)
    assert spec.enabled is False
    assert spec.instrument == "unhedged"

    res = evaluate_fx_hedging_schedule(ds_usd, spots, spec)
    expected_baseline = 100.0 * 300.0 + 120.0 * 320.0 + 80.0 * 350.0
    assert res.schema_id == "dutchbay.fx.hedging_schedule.v1"
    assert math.isclose(res.total_debt_service_usd, 300.0)
    assert math.isclose(res.total_unhedged_baseline_lkr, expected_baseline)
    assert math.isclose(res.total_hedged_debt_service_lkr, expected_baseline)
    assert res.total_hedge_spread_fee_lkr == 0.0
    assert res.total_net_fx_hedge_delta_lkr == 0.0
    assert math.isclose(res.unhedged_tail_usd, 300.0)
    assert res.authenticated_lender_commitment is False
    assert res.finance_eligible is False
    assert res.release_authorized is False


@pytest.mark.parametrize("instrument", ["forward", "cross_currency_swap"])
def test_forward_and_ccs_partial_hedge_and_tenor_tail_oracle(instrument: Any) -> None:
    ds_usd = [1000.0] * 6
    spots = [300.0, 320.0, 340.0, 360.0, 380.0, 400.0]
    locked = 330.0
    ratio = 0.70
    spread_bps = 150.0  # 1.50% p.a.

    spec = FxHedgingScheduleSpec(
        enabled=True,
        instrument=instrument,
        hedge_ratio=ratio,
        hedge_tenor_years=5,
        spread_bps=spread_bps,
        locked_fx_rate_lkr_per_usd=locked,
    )
    res = evaluate_fx_hedging_schedule(ds_usd, spots, spec)

    # Independent closed-form calculation for years 1..5 hedged + year 6 unhedged tail.
    fee_per_yr = 700.0 * locked * (150.0 / 10_000.0)
    hedged_yrs = sum(700.0 * locked + 300.0 * s + fee_per_yr for s in spots[:5])
    tail_yr = 1000.0 * spots[5]
    baseline = sum(1000.0 * s for s in spots)

    assert math.isclose(res.total_unhedged_baseline_lkr, baseline, rel_tol=1e-12)
    assert math.isclose(
        res.total_hedged_debt_service_lkr, hedged_yrs + tail_yr, rel_tol=1e-12
    )
    assert math.isclose(res.total_hedge_spread_fee_lkr, fee_per_yr * 5, rel_tol=1e-12)
    assert math.isclose(
        res.total_net_fx_hedge_delta_lkr,
        (hedged_yrs + tail_yr) - baseline,
        rel_tol=1e-12,
    )
    # 5 years * 300 USD + year 6 * 1000 USD = 2500 USD unhedged tail
    assert math.isclose(res.unhedged_tail_usd, 2500.0, rel_tol=1e-12)
    assert res.rows[5].effective_hedge_ratio == 0.0
    assert res.rows[5].hedge_spread_fee_lkr == 0.0
    assert res.rows[5].net_fx_hedge_delta_lkr == 0.0
    # Savings in year 5 (spot 380 >> locked 330)
    assert res.rows[4].net_fx_hedge_delta_lkr < 0.0
    # Cost in year 1 (spot 300 < locked 330)
    assert res.rows[0].net_fx_hedge_delta_lkr > 0.0


def test_collar_three_regime_clamping_oracle() -> None:
    ds_usd = [100.0, 100.0, 100.0]
    spots = [280.0, 320.0, 380.0]  # below floor, inside band, above cap
    spec = FxHedgingScheduleSpec(
        enabled=True,
        instrument="collar",
        hedge_ratio=1.0,
        hedge_tenor_years=3,
        spread_bps=50.0,
        collar_floor_lkr_per_usd=300.0,
        collar_cap_lkr_per_usd=350.0,
    )
    res = evaluate_fx_hedging_schedule(ds_usd, spots, spec)
    assert res.rows[0].effective_hedged_fx_lkr_per_usd == 300.0
    assert res.rows[1].effective_hedged_fx_lkr_per_usd == 320.0
    assert res.rows[2].effective_hedged_fx_lkr_per_usd == 350.0
    assert res.rows[0].net_fx_hedge_delta_lkr > 0.0  # floor hurts + fee
    assert res.rows[1].net_fx_hedge_delta_lkr == res.rows[1].hedge_spread_fee_lkr
    assert res.rows[2].net_fx_hedge_delta_lkr < 0.0  # cap protects against 380 spot


def test_facility_input_bridge_and_refusals() -> None:
    usd_fac = FacilityInputSpec.model_validate(
        {
            "facility_id": "USD-HEDGE-01",
            "label": "Senior USD Loan",
            "denomination_currency": "USD",
            "repayment_currency": "USD",
            "principal_amount": 1000.0,
            "interest_rate_pct": 6.0,
            "tenor_years": 5,
            "grace_period_years": 0,
            "committed_schedule": [
                {
                    "payment_date": "2027-12-31",
                    "principal_repayment": 500.0,
                    "interest_payment": 60.0,
                    "fee_payment": 5.0,
                },
                {
                    "payment_date": "2028-12-31",
                    "principal_repayment": 500.0,
                    "interest_payment": 30.0,
                    "fee_payment": 5.0,
                },
            ],
        }
    )
    spec = FxHedgingScheduleSpec(
        enabled=True,
        instrument="forward",
        hedge_ratio=0.5,
        hedge_tenor_years=2,
        spread_bps=100.0,
        locked_fx_rate_lkr_per_usd=310.0,
    )
    res = evaluate_facility_fx_hedging(usd_fac, [300.0, 340.0], spec)
    assert math.isclose(res.total_debt_service_usd, 1100.0)
    assert len(res.rows) == 2

    with pytest.raises(FxHedgingScheduleError, match="FacilityInputSpec"):
        evaluate_facility_fx_hedging({}, [300.0], spec)  # type: ignore[arg-type]

    lkr_fac = FacilityInputSpec.model_validate(
        {
            "facility_id": "LKR-01",
            "label": "Local LKR Loan",
            "denomination_currency": "LKR",
            "repayment_currency": "LKR",
            "principal_amount": 1000.0,
            "interest_rate_pct": 10.0,
            "tenor_years": 3,
            "grace_period_years": 0,
        }
    )
    with pytest.raises(FxHedgingScheduleError, match="USD/USD"):
        evaluate_facility_fx_hedging(lkr_fac, [300.0], spec)

    empty_usd = FacilityInputSpec.model_validate(
        {
            "facility_id": "USD-EMPTY",
            "label": "Empty Schedule",
            "denomination_currency": "USD",
            "repayment_currency": "USD",
            "principal_amount": 1000.0,
            "interest_rate_pct": 5.0,
            "tenor_years": 3,
            "grace_period_years": 0,
        }
    )
    with pytest.raises(FxHedgingScheduleError, match="empty committed_schedule"):
        evaluate_facility_fx_hedging(empty_usd, [300.0], spec)


def test_yaml_loader_guards(tmp_path: Path) -> None:
    loaded = load_fx_hedging_defaults(DEFAULT_CONFIG_PATH)
    assert loaded.bps_divisor == 10_000.0

    real = tmp_path / "defaults.yaml"
    real.write_text(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    link = tmp_path / "link.yaml"
    link.symlink_to(real)
    with pytest.raises(FxHedgingScheduleError, match="symlink"):
        load_fx_hedging_defaults(link)
    with pytest.raises(FxHedgingScheduleError, match="regular file"):
        load_fx_hedging_defaults(tmp_path / "missing.yaml")

    huge = tmp_path / "huge.yaml"
    huge.write_text("a: " + ("x" * 66_000), encoding="utf-8")
    with pytest.raises(FxHedgingScheduleError, match="byte limit"):
        load_fx_hedging_defaults(huge)

    bad_utf8 = tmp_path / "bad_utf8.yaml"
    bad_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(FxHedgingScheduleError, match="valid UTF-8"):
        load_fx_hedging_defaults(bad_utf8)

    bad_yaml = tmp_path / "bad_yaml.yaml"
    bad_yaml.write_text("min_spread_bps: [unclosed", encoding="utf-8")
    with pytest.raises(FxHedgingScheduleError, match="invalid YAML"):
        load_fx_hedging_defaults(bad_yaml)

    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text(
        "default_instrument: unhedged\ndefault_instrument: unhedged\n",
        encoding="utf-8",
    )
    with pytest.raises(FxHedgingScheduleError, match="duplicate key"):
        load_fx_hedging_defaults(dup_yaml)

    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- 1\n- 2\n", encoding="utf-8")
    with pytest.raises(FxHedgingScheduleError, match="YAML mapping"):
        load_fx_hedging_defaults(list_yaml)

    bad_bounds = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    bad_bounds["max_hedge_ratio"] = 1.5
    bad_file = tmp_path / "bad_bounds.yaml"
    bad_file.write_text(yaml.safe_dump(bad_bounds), encoding="utf-8")
    with pytest.raises(FxHedgingScheduleError, match="hedge ratio bounds"):
        load_fx_hedging_defaults(bad_file)


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"enabled": "yes"}, "strict bool"),
        ({"finance_eligible": True}, "strictly False"),
        ({"authenticated_lender_commitment": True}, "strictly False"),
        ({"release_authorized": True}, "strictly False"),
        ({"instrument": "swaption"}, "instrument"),
        ({"hedge_ratio": 0.5}, "hedge_ratio == 0.0"),
        ({"locked_fx_rate_lkr_per_usd": 310.0}, "forbids"),
        ({"instrument": "forward", "hedge_ratio": 0.0}, "hedge_ratio > 0.0"),
        (
            {"instrument": "forward", "hedge_ratio": 0.5},
            "requires locked_fx_rate_lkr_per_usd",
        ),
        (
            {
                "instrument": "forward",
                "hedge_ratio": 0.5,
                "locked_fx_rate_lkr_per_usd": 310.0,
                "collar_floor_lkr_per_usd": 290.0,
            },
            "forbids collar bounds",
        ),
        ({"instrument": "collar", "hedge_ratio": 0.0}, "hedge_ratio > 0.0"),
        (
            {
                "instrument": "collar",
                "hedge_ratio": 0.5,
                "locked_fx_rate_lkr_per_usd": 310.0,
            },
            "forbids locked_fx_rate_lkr_per_usd",
        ),
        ({"instrument": "collar", "hedge_ratio": 0.5}, "requires both"),
        (
            {
                "instrument": "collar",
                "hedge_ratio": 0.5,
                "collar_floor_lkr_per_usd": 350.0,
                "collar_cap_lkr_per_usd": 350.0,
            },
            "strictly less than",
        ),
        ({"hedge_ratio": True}, "bool/string rejected"),
        ({"hedge_ratio": 1.1}, "hedge_ratio"),
        ({"spread_bps": -1.0}, "non-negative"),
        ({"spread_bps": 2500.0}, "spread_bps"),
        ({"hedge_tenor_years": 0}, "hedge_tenor_years"),
        ({"hedge_tenor_years": 41}, "hedge_tenor_years"),
        ({"hedge_ratio": float("nan")}, "finite"),
        ({"spread_bps": 10**400}, "overflows"),
        ({"extra_key": 1}, "Extra inputs are not permitted"),
    ],
)
def test_spec_rejects_hostile_inputs(overrides: dict[str, Any], match: str) -> None:
    base: dict[str, Any] = {"hedge_tenor_years": 5}
    base.update(overrides)
    with pytest.raises(ValidationError, match=match):
        FxHedgingScheduleSpec.model_validate(base)


def test_evaluator_hostile_inputs_and_immutability() -> None:
    spec = FxHedgingScheduleSpec(hedge_tenor_years=3)
    with pytest.raises(FxHedgingScheduleError, match="FxHedgingScheduleSpec"):
        evaluate_fx_hedging_schedule([100.0], [300.0], {})  # type: ignore[arg-type]
    with pytest.raises(FxHedgingScheduleError, match="sequence"):
        evaluate_fx_hedging_schedule("bad", [300.0], spec)  # type: ignore[arg-type]
    with pytest.raises(FxHedgingScheduleError, match="sequence"):
        evaluate_fx_hedging_schedule([100.0], "bad", spec)  # type: ignore[arg-type]
    with pytest.raises(FxHedgingScheduleError, match="FxHedgingScheduleDefaults"):
        evaluate_fx_hedging_schedule([100.0], [300.0], spec, defaults={})  # type: ignore[arg-type]
    with pytest.raises(FxHedgingScheduleError, match="non-empty"):
        evaluate_fx_hedging_schedule([], [], spec)
    with pytest.raises(FxHedgingScheduleError, match="must equal"):
        evaluate_fx_hedging_schedule([100.0, 200.0], [300.0], spec)
    with pytest.raises(ValueError, match="bool/string rejected"):
        evaluate_fx_hedging_schedule([True], [300.0], spec)  # type: ignore[list-item]
    with pytest.raises(ValueError, match="strictly positive"):
        evaluate_fx_hedging_schedule([100.0], [0.0], spec)
    with pytest.raises(ValueError, match="finite"):
        evaluate_fx_hedging_schedule([100.0], [float("inf")], spec)

    res = evaluate_fx_hedging_schedule([100.0], [300.0], spec)
    assert isinstance(res.rows[0], FxHedgingPeriodRow)
    with pytest.raises(ValidationError):
        res.finance_eligible = True  # type: ignore[misc]
    assert isinstance(load_fx_hedging_defaults(), FxHedgingScheduleDefaults)
