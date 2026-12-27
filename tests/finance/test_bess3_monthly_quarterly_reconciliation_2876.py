"""Independent TEST-01 suite for BESS-3 monthly reconciliation & quarterly CFADS (#2876)."""

from __future__ import annotations

import copy
import math
from typing import Any

import numpy as np
import pytest
import yaml
from pydantic import ValidationError

from analytics.run_identity import HOLD_UNION
from finance.bess_monthly_reconciliation import (
    AnnualBessReconciliationPack,
    MonthlyBessCommercialRecord,
    MonthlyBessPhysicalRecord,
    reconcile_bess_year_monthly,
)
from finance.bess_revenue import (
    bess_augmentation_capex_lkr_for_year,
    bess_revenue_lkr_for_year,
    bess_standby_cost_lkr_for_year,
    mdsc_soh_for_year,
    resolve_bess_specs,
)
from finance.monthly_cascade_v14 import (
    HAIRCUT_RULE_MONTH_ADVERSE,
    _cascade_year,
    build_monthly_cascade,
)

_FX = 300.0
_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
# Illustrative Sri Lanka SW/NE monsoon seasonal dispatch profile (low inter-monsoon Mar-Apr / Oct-Nov).
_MONSOON_WEIGHTS = (
    0.09,
    0.08,
    0.04,
    0.04,
    0.09,
    0.12,
    0.13,
    0.12,
    0.09,
    0.04,
    0.06,
    0.10,
)
_ENVISION_PROFILE = (
    "config/bess_profiles/envision_11mw_44mwh_synthetic_placeholder.yaml"
)


def _spec_from_cfg(tech_cfg: dict[str, Any]) -> list[dict[str, Any]]:
    cfg = {
        "project": {"life_years": 20},
        "generation": {"technologies": {"bess_unit": tech_cfg}},
    }
    specs = resolve_bess_specs(cfg)
    assert specs is not None and len(specs) == 1
    return specs


def _capacity_charge_cfg(availability_factor: float = 0.98) -> dict[str, Any]:
    return {
        "type": "bess",
        "power_mw": 10.0,
        "duration_h": 4.0,
        "capex_usd": 15_000_000.0,
        "revenue": {
            "model": "capacity_charge",
            "capacity_charge_lkr_per_mw_month": 5_000_000.0,
            "availability_factor": availability_factor,
            "dispatchable_ratio": 1.0,
            "standby_load_kw": 120.0,
            "standby_tariff_lkr_per_kwh": 25.0,
        },
    }


def _energy_tariff_cfg() -> dict[str, Any]:
    return {
        "type": "bess",
        "power_mw": 10.0,
        "duration_h": 4.0,
        "capex_usd": 15_000_000.0,
        "revenue": {
            "model": "energy_tariff",
            "tariff_lkr_per_kwh": 45.0,
            "cycles_per_year": 365.0,
            "round_trip_efficiency": 0.85,
            "availability_factor": 0.97,
        },
    }


def _combined_tabular_aug_cfg() -> dict[str, Any]:
    return {
        "type": "bess",
        "power_mw": 11.0,
        "duration_h": 4.0,
        "capex_usd": 18_000_000.0,
        "revenue": {
            "model": "capacity_charge_plus_night_peak",
            "capacity_charge_lkr_per_mw_month": 4_200_000.0,
            "tariff_lkr_per_kwh": 42.0,
            "cycles_per_year": 401.5,
            "depth_of_discharge": 0.90,
            "availability_factor": 0.97,
            "dispatchable_ratio": 1.0,
            "soh_model": "tabular_curve",
            "profile_path": _ENVISION_PROFILE,
            "standby_load_kw": 100.0,
            "converter_idle_loss_pct": 0.002,
            "standby_tariff_lkr_per_kwh": 28.0,
            "augmentation_schedule": [
                {"year": 8, "capex_usd": 2_500_000.0, "restore_to_soh": 1.0}
            ],
        },
    }


def _held_cfg() -> dict[str, Any]:
    return {
        "type": "bess",
        "power_mw": 5.0,
        "duration_h": 4.0,
        "revenue": {"model": "held"},
    }


@pytest.mark.parametrize(
    "tech_cfg,year_index,weights",
    [
        (_capacity_charge_cfg(), 0, None),
        (_energy_tariff_cfg(), 2, _MONSOON_WEIGHTS),
        (_combined_tabular_aug_cfg(), 7, _MONSOON_WEIGHTS),
        (_held_cfg(), 0, None),
    ],
)
def test_annual_conservation_across_all_bess_models(
    tech_cfg: dict[str, Any],
    year_index: int,
    weights: tuple[float, ...] | None,
) -> None:
    specs = _spec_from_cfg(tech_cfg)
    pack = reconcile_bess_year_monthly(
        specs,
        year_index,
        _FX,
        monthly_dispatch_weights=weights,
        augmentation_month=9,
    )
    assert len(pack.physical) == 12
    assert len(pack.commercial) == 12
    assert len(pack.quarterly) == 4
    assert pack.surviving_holds == HOLD_UNION
    assert pack.lender_reliance_granted is False

    want_rev = bess_revenue_lkr_for_year(specs, year_index)
    want_sb = bess_standby_cost_lkr_for_year(specs, year_index)
    want_aug = bess_augmentation_capex_lkr_for_year(specs, year_index, _FX)

    assert pack.revenue_conservation_err_lkr < 1e-6
    assert pack.standby_conservation_err_lkr < 1e-6
    assert pack.augmentation_conservation_err_lkr < 1e-6
    assert pack.net_cfads_conservation_err_lkr < 1e-6
    assert math.fsum(
        r.total_bess_revenue_lkr for r in pack.commercial
    ) == pytest.approx(want_rev, abs=1e-6)
    assert math.fsum(r.standby_cost_lkr for r in pack.commercial) == pytest.approx(
        want_sb, abs=1e-6
    )
    assert math.fsum(
        r.augmentation_capex_lkr for r in pack.commercial
    ) == pytest.approx(want_aug, abs=1e-6)
    assert math.fsum(q.net_bess_cfads_lkr for q in pack.quarterly) == pytest.approx(
        pack.annual_net_bess_cfads_lkr, abs=1e-6
    )
    # Physical calendar-day check on capacity charge & zero discharge > charge violation.
    for phys in pack.physical:
        assert phys.days_in_month == _DAYS[phys.month - 1]
        assert phys.discharge_mwh <= phys.charge_mwh + 1e-6


def test_lumpy_augmentation_lands_in_exact_month_and_dips_single_quarter() -> None:
    specs = _spec_from_cfg(_combined_tabular_aug_cfg())
    aug_year_idx = 7  # Operating year 8
    pack = reconcile_bess_year_monthly(
        specs,
        aug_year_idx,
        _FX,
        monthly_dispatch_weights=_MONSOON_WEIGHTS,
        augmentation_month=9,
    )
    want_aug = 2_500_000.0 * _FX
    assert pack.commercial[8].month == 9
    assert pack.commercial[8].augmentation_capex_lkr == pytest.approx(
        want_aug, abs=1e-6
    )
    for idx, rec in enumerate(pack.commercial):
        if idx != 8:
            assert rec.augmentation_capex_lkr == 0.0

    # Q3 (months 7, 8, 9) absorbs the full lumpy capex; Q1/Q2/Q4 carry zero.
    assert pack.quarterly[2].augmentation_capex_lkr == pytest.approx(want_aug, abs=1e-6)
    assert pack.quarterly[0].augmentation_capex_lkr == 0.0
    assert pack.quarterly[1].augmentation_capex_lkr == 0.0
    assert pack.quarterly[3].augmentation_capex_lkr == 0.0
    assert (
        pack.quarterly[2].min_monthly_net_cfads_lkr
        == pack.commercial[8].net_bess_cfads_lkr
    )
    assert pack.quarterly[2].net_bess_cfads_lkr < pack.quarterly[1].net_bess_cfads_lkr
    # Augmentation month permits SoH restoration step-up.
    assert pack.physical[8].is_augmentation_month is True


def test_seasonal_monsoon_weights_shift_quarters_while_conserving_annual_sum() -> None:
    specs = _spec_from_cfg(_energy_tariff_cfg())
    flat_pack = reconcile_bess_year_monthly(
        specs, 0, _FX, monthly_dispatch_weights=None
    )
    seasonal_pack = reconcile_bess_year_monthly(
        specs, 0, _FX, monthly_dispatch_weights=_MONSOON_WEIGHTS
    )

    assert all(r.calculation_basis == "time_accrued" for r in flat_pack.commercial)
    assert all(
        r.calculation_basis == "computed_seasonal" for r in seasonal_pack.commercial
    )
    assert seasonal_pack.annual_bess_revenue_lkr == pytest.approx(
        flat_pack.annual_bess_revenue_lkr, abs=1e-6
    )
    # Q3 peak SW monsoon (0.13 + 0.12 + 0.09 = 0.34) exceeds Q2 / inter-monsoon trough.
    q3_seasonal = seasonal_pack.quarterly[2].night_peak_revenue_lkr
    q3_flat = flat_pack.quarterly[2].night_peak_revenue_lkr
    assert q3_seasonal > q3_flat
    # Inter-monsoon April (month 4, weight 0.04) is far below day-weighted share (~0.082).
    assert seasonal_pack.commercial[3].night_peak_revenue_lkr < (
        flat_pack.commercial[3].night_peak_revenue_lkr
    )


def test_monthly_availability_ld_targets_only_shortfall_month() -> None:
    specs = _spec_from_cfg(_capacity_charge_cfg(availability_factor=1.0))
    avails = [100.0] * 12
    avails[4] = (
        92.0  # May shortfall vs 97.0% guarantee -> 2.0 * (97 - 92)/100 = 10% of May revenue
    )
    pack = reconcile_bess_year_monthly(
        specs,
        0,
        _FX,
        monthly_availability_pct=avails,
        availability_guarantee_pct=97.0,
    )
    expected_may_ld = pack.commercial[4].total_bess_revenue_lkr * (
        2.0 * (97.0 - 92.0) / 100.0
    )
    assert pack.commercial[4].availability_ld_lkr == pytest.approx(
        expected_may_ld, rel=1e-12
    )
    for idx, rec in enumerate(pack.commercial):
        if idx != 4:
            assert rec.availability_ld_lkr == 0.0
    assert pack.quarterly[1].availability_ld_lkr == pytest.approx(
        expected_may_ld, rel=1e-12
    )
    assert pack.net_cfads_conservation_err_lkr < 1e-6


def test_availability_ld_double_count_guard_and_revenue_cap() -> None:
    for cfg in (
        _capacity_charge_cfg(availability_factor=0.98),
        _energy_tariff_cfg(),
        _combined_tabular_aug_cfg(),
    ):
        specs = _spec_from_cfg(cfg)
        with pytest.raises(ValueError, match="double-charging"):
            reconcile_bess_year_monthly(
                specs,
                0,
                _FX,
                monthly_availability_pct=[98.0] * 12,
                availability_guarantee_pct=97.0,
            )

    specs = _spec_from_cfg(_capacity_charge_cfg(availability_factor=1.0))
    avails = [100.0] * 12
    avails[4] = 20.0
    pack = reconcile_bess_year_monthly(
        specs,
        0,
        _FX,
        monthly_availability_pct=avails,
        availability_guarantee_pct=97.0,
        ld_penalty_multiplier=2.0,
    )
    assert pack.commercial[4].availability_ld_lkr == pytest.approx(
        pack.commercial[4].total_bess_revenue_lkr, abs=1e-12
    )
    assert (
        pack.commercial[4].availability_ld_lkr
        <= pack.commercial[4].total_bess_revenue_lkr
    )


@pytest.mark.parametrize("aug_month", [1, 9, 12])
def test_soh_trajectory_continuity_and_exact_augmentation_year(aug_month: int) -> None:
    specs = _spec_from_cfg(_combined_tabular_aug_cfg())
    pack_y7 = reconcile_bess_year_monthly(
        specs,
        6,  # Operating year 7 (pre-augmentation year)
        _FX,
        monthly_dispatch_weights=_MONSOON_WEIGHTS,
        augmentation_month=aug_month,
    )
    assert pack_y7.annual_augmentation_capex_lkr == 0.0
    assert all(not p.is_augmentation_month for p in pack_y7.physical)
    assert pack_y7.physical[0].soh_start == pytest.approx(0.884, abs=1e-12)
    assert pack_y7.physical[11].soh_end == pytest.approx(0.869, abs=1e-12)
    for m in range(11):
        assert pack_y7.physical[m + 1].soh_start == pytest.approx(
            pack_y7.physical[m].soh_end, abs=1e-12
        )
        assert pack_y7.physical[m].soh_end <= pack_y7.physical[m].soh_start

    pack_y8 = reconcile_bess_year_monthly(
        specs,
        7,  # Operating year 8 (augmentation year)
        _FX,
        monthly_dispatch_weights=_MONSOON_WEIGHTS,
        augmentation_month=aug_month,
    )
    assert pack_y8.annual_augmentation_capex_lkr == pytest.approx(
        2_500_000.0 * _FX, abs=1e-6
    )
    for m, phys in enumerate(pack_y8.physical):
        assert phys.is_augmentation_month is ((m + 1) == aug_month)
        if m < 11:
            assert pack_y8.physical[m + 1].soh_start == pytest.approx(
                phys.soh_end, abs=1e-12
            )
        if (m + 1) != aug_month:
            assert phys.soh_end <= phys.soh_start
    assert pack_y8.physical[0].soh_start == pytest.approx(
        pack_y7.physical[11].soh_end, abs=1e-12
    )
    assert pack_y8.physical[aug_month - 1].soh_end == pytest.approx(1.0, abs=1e-12)
    if aug_month < 12:
        pack_y9 = reconcile_bess_year_monthly(
            specs, 8, _FX, augmentation_month=aug_month
        )
        assert pack_y8.physical[11].soh_end == pytest.approx(
            mdsc_soh_for_year(specs[0], 8), abs=1e-12
        )
        assert pack_y8.physical[11].soh_end == pytest.approx(
            pack_y9.physical[0].soh_start, abs=1e-12
        )


def test_multi_spec_mixed_augmentation_soh_continuity() -> None:
    aug_spec = _spec_from_cfg(_combined_tabular_aug_cfg())[0]
    flat_spec = _spec_from_cfg(_capacity_charge_cfg(availability_factor=1.0))[0]
    pack = reconcile_bess_year_monthly(
        [aug_spec, flat_spec], 7, _FX, augmentation_month=9
    )
    assert pack.physical[8].is_augmentation_month is True
    for m in range(11):
        assert pack.physical[m + 1].soh_start == pytest.approx(
            pack.physical[m].soh_end, abs=1e-12
        )
        if m != 8:
            assert pack.physical[m].soh_end <= pack.physical[m].soh_start


def test_monthly_cascade_opt_in_wiring_and_default_off_identity() -> None:
    with open("scenarios/dutchbay_lendercase_2025Q4.yaml", encoding="utf-8") as handle:
        base_cfg = yaml.safe_load(handle)
    cfg = copy.deepcopy(base_cfg)
    cfg["cashflow"] = {
        **dict(cfg.get("cashflow") or {}),
        "monthly": {"cod_month": 1},
    }
    cfg.setdefault("generation", {}).setdefault("technologies", {})[
        "bess_unit"
    ] = _combined_tabular_aug_cfg()
    specs = resolve_bess_specs(cfg)
    assert specs is not None

    # Default path (None) matches calling without the kwarg byte-for-byte.
    default_a = build_monthly_cascade(cfg)
    default_b = build_monthly_cascade(cfg, monthly_bess_reconciliation=None)
    assert default_a.rows == default_b.rows
    assert default_a.assumptions == default_b.assumptions

    # Build reconciliation pack for Year 8 (index 7, lumpy augmentation in month 9).
    yr8_fx = float(default_a.annual_rows[7]["fx_rate"])
    yr8_pack = reconcile_bess_year_monthly(
        specs,
        7,
        yr8_fx,
        monthly_dispatch_weights=_MONSOON_WEIGHTS,
        augmentation_month=9,
    )
    reconciled = build_monthly_cascade(cfg, monthly_bess_reconciliation={7: yr8_pack})
    yr8_rows = [r for r in reconciled.rows if int(r["year"]) == 8]
    yr8_default = [r for r in default_a.rows if int(r["year"]) == 8]

    assert yr8_rows[8]["bess_augmentation_capex_lkr"] == pytest.approx(
        yr8_pack.commercial[8].augmentation_capex_lkr, abs=1e-6
    )
    assert yr8_rows[0]["bess_augmentation_capex_lkr"] == 0.0
    # Default path smeared augmentation across months; reconciled concentrates it in Sep.
    assert yr8_default[0]["bess_augmentation_capex_lkr"] > 0.0
    assert math.fsum(r["bess_revenue_lkr"] for r in yr8_rows) == pytest.approx(
        default_a.annual_rows[7]["bess_revenue_lkr"], abs=1e-6
    )
    assert any("bess_monthly_reconciliation" in note for note in reconciled.assumptions)


@pytest.mark.parametrize("rule", [None, HAIRCUT_RULE_MONTH_ADVERSE])
def test_monthly_cascade_deducts_availability_ld_and_checks_bess_om(
    rule: str | None,
) -> None:
    with open("scenarios/dutchbay_lendercase_2025Q4.yaml", encoding="utf-8") as handle:
        base_cfg = yaml.safe_load(handle)
    cfg = copy.deepcopy(base_cfg)
    cfg["cashflow"] = {
        **dict(cfg.get("cashflow") or {}),
        "monthly": {"cod_month": 1},
    }
    cfg.setdefault("generation", {}).setdefault("technologies", {})["bess_unit"] = (
        _capacity_charge_cfg(availability_factor=1.0)
    )
    specs = resolve_bess_specs(cfg)
    assert specs is not None

    baseline = build_monthly_cascade(cfg, risk_haircut_rule=rule)
    yr0_fx = float(baseline.annual_rows[0]["fx_rate"])
    avails = [100.0] * 12
    avails[4] = 85.0
    yr0_pack = reconcile_bess_year_monthly(
        specs,
        0,
        yr0_fx,
        monthly_availability_pct=avails,
        availability_guarantee_pct=97.0,
        monthly_bess_om_lkr=[100_000.0] * 12,
    )
    assert yr0_pack.annual_availability_ld_lkr > 0.0
    reconciled = build_monthly_cascade(
        cfg,
        risk_haircut_rule=rule,
        monthly_bess_reconciliation={0: yr0_pack},
    )
    yr0_rows = [r for r in reconciled.rows if int(r["year"]) == 1]
    yr0_base = [r for r in baseline.rows if int(r["year"]) == 1]
    assert math.fsum(r["bess_revenue_lkr"] for r in yr0_rows) == pytest.approx(
        baseline.annual_rows[0]["bess_revenue_lkr"]
        - yr0_pack.annual_availability_ld_lkr,
        rel=1e-12,
    )
    assert yr0_rows[4]["bess_revenue_lkr"] == pytest.approx(
        yr0_pack.commercial[4].total_bess_revenue_lkr
        - yr0_pack.commercial[4].availability_ld_lkr,
        rel=1e-12,
    )
    assert yr0_rows[4]["ebitda_lkr"] < yr0_base[4]["ebitda_lkr"]
    assert yr0_rows[4]["cfads_final_lkr"] < yr0_base[4]["cfads_final_lkr"]
    assert any("annual_bess_om_lkr" in note for note in reconciled.assumptions)

    # Excess BESS O&M exceeding annual opex_lkr must fail loudly.
    huge_om = [float(baseline.annual_rows[0]["opex_lkr"])] * 12
    bad_om_pack = reconcile_bess_year_monthly(
        specs, 0, yr0_fx, monthly_bess_om_lkr=huge_om
    )
    with pytest.raises(ValueError, match="exceeding annual opex_lkr"):
        build_monthly_cascade(cfg, monthly_bess_reconciliation={0: bad_om_pack})


def test_monthly_cascade_rejects_mismatched_and_corrupted_bess_packs() -> None:
    with open("scenarios/dutchbay_lendercase_2025Q4.yaml", encoding="utf-8") as handle:
        base_cfg = yaml.safe_load(handle)
    cfg = copy.deepcopy(base_cfg)
    cfg["cashflow"] = {
        **dict(cfg.get("cashflow") or {}),
        "monthly": {"cod_month": 1},
    }
    cfg.setdefault("generation", {}).setdefault("technologies", {})["bess_unit"] = (
        _capacity_charge_cfg(availability_factor=1.0)
    )
    specs = resolve_bess_specs(cfg)
    assert specs is not None
    baseline = build_monthly_cascade(cfg)
    pack_y1 = reconcile_bess_year_monthly(
        specs, 1, float(baseline.annual_rows[1]["fx_rate"])
    )

    with pytest.raises(ValueError, match="AnnualBessReconciliationPack"):
        build_monthly_cascade(
            cfg, monthly_bess_reconciliation={0: "bad"}  # type: ignore[dict-item]
        )
    with pytest.raises(ValueError, match="mismatched pack.year_index"):
        build_monthly_cascade(cfg, monthly_bess_reconciliation={0: pack_y1})
    with pytest.raises(ValueError, match="does not match operating year_index"):
        _cascade_year(
            baseline.annual_rows[0],
            tariff=20.0,
            energy_w=(1.0 / 12.0,) * 12,
            time_w=(1.0 / 12.0,) * 12,
            params={
                "success_fee_pct": 0.0,
                "env_surcharge_pct": 0.0,
                "social_levy_pct": 0.0,
            },
            hedge_ratio=0.0,
            spread=0.0,
            forward=0.0,
            bess_reconciliation=pack_y1,
            year_index=0,
        )

    dup_commercial = list(pack_y1.commercial)
    dup_commercial[11] = dup_commercial[0]
    corrupt_pack = AnnualBessReconciliationPack.model_construct(
        year_index=1,
        augmentation_month=pack_y1.augmentation_month,
        monthly_dispatch_weights=pack_y1.monthly_dispatch_weights,
        physical=pack_y1.physical,
        commercial=tuple(dup_commercial),
        quarterly=pack_y1.quarterly,
        annual_bess_revenue_lkr=pack_y1.annual_bess_revenue_lkr,
        annual_availability_ld_lkr=pack_y1.annual_availability_ld_lkr,
        annual_standby_cost_lkr=pack_y1.annual_standby_cost_lkr,
        annual_bess_om_lkr=pack_y1.annual_bess_om_lkr,
        annual_augmentation_capex_lkr=pack_y1.annual_augmentation_capex_lkr,
        annual_net_bess_cfads_lkr=pack_y1.annual_net_bess_cfads_lkr,
        revenue_conservation_err_lkr=0.0,
        standby_conservation_err_lkr=0.0,
        augmentation_conservation_err_lkr=0.0,
        net_cfads_conservation_err_lkr=0.0,
    )
    with pytest.raises(ValueError, match="12 distinct calendar-month records"):
        build_monthly_cascade(cfg, monthly_bess_reconciliation={1: corrupt_pack})


def test_fail_loud_negative_inputs_and_physical_guard() -> None:
    specs = _spec_from_cfg(_energy_tariff_cfg())
    with pytest.raises(ValueError, match="length 12"):
        reconcile_bess_year_monthly(specs, 0, _FX, monthly_dispatch_weights=[0.5, 0.5])
    with pytest.raises(ValueError, match="sum to 1.0"):
        reconcile_bess_year_monthly(specs, 0, _FX, monthly_dispatch_weights=[0.1] * 12)
    bad_neg = list(_MONSOON_WEIGHTS)
    bad_neg[0] = -0.01
    bad_neg[1] += 0.01
    with pytest.raises(ValueError, match="non-negative"):
        reconcile_bess_year_monthly(specs, 0, _FX, monthly_dispatch_weights=bad_neg)
    bad_nan = list(_MONSOON_WEIGHTS)
    bad_nan[0] = float("nan")
    with pytest.raises(ValueError, match="finite"):
        reconcile_bess_year_monthly(specs, 0, _FX, monthly_dispatch_weights=bad_nan)
    for bad_m in (0, 13, True):
        with pytest.raises(ValueError, match="augmentation_month"):
            reconcile_bess_year_monthly(specs, 0, _FX, augmentation_month=bad_m)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="fx_rate_lkr_per_usd"):
        reconcile_bess_year_monthly(specs, 0, 0.0)
    with pytest.raises(ValidationError, match="exceeds charge_mwh"):
        MonthlyBessPhysicalRecord(
            year_index=0,
            month=1,
            days_in_month=31,
            charge_mwh=10.0,
            discharge_mwh=12.0,
            standby_aux_mwh=0.0,
            curtailed_mwh=0.0,
            efc_month=1.0,
            soh_start=1.0,
            soh_end=0.99,
            effective_rte=0.85,
        )
    with pytest.raises(ValidationError, match="effective_rte"):
        MonthlyBessPhysicalRecord(
            year_index=0,
            month=1,
            days_in_month=31,
            charge_mwh=10.0,
            discharge_mwh=9.5,
            standby_aux_mwh=0.0,
            curtailed_mwh=0.0,
            efc_month=1.0,
            soh_start=1.0,
            soh_end=0.99,
            effective_rte=0.85,
        )


def test_hostile_scalars_zero_standby_hours_commercial_validators_and_large_scale() -> (
    None
):
    specs = _spec_from_cfg(_capacity_charge_cfg(availability_factor=1.0))

    for bad_num in (True, np.bool_(True), "97", float("nan"), float("inf")):
        with pytest.raises(ValueError, match="finite real number"):
            reconcile_bess_year_monthly(specs, 0, bad_num)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="finite real number"):
            reconcile_bess_year_monthly(
                specs, 0, _FX, availability_guarantee_pct=bad_num  # type: ignore[arg-type]
            )
        with pytest.raises(ValueError, match="finite real number"):
            reconcile_bess_year_monthly(
                specs, 0, _FX, ld_penalty_multiplier=bad_num  # type: ignore[arg-type]
            )
        with pytest.raises(ValueError, match="finite real number"):
            reconcile_bess_year_monthly(
                specs, 0, _FX, scenario_tariff_lkr_per_kwh=bad_num  # type: ignore[arg-type]
            )

    # numpy real scalars are accepted cleanly.
    np_pack = reconcile_bess_year_monthly(
        specs,
        np.int64(0),  # type: ignore[arg-type]
        np.float64(300.0),  # type: ignore[arg-type]
        availability_guarantee_pct=np.float64(97.0),  # type: ignore[arg-type]
        ld_penalty_multiplier=np.float64(1.0),  # type: ignore[arg-type]
    )
    assert np_pack.year_index == 0

    # All-zero monthly_standby_hours with positive standby cost must fail loudly.
    with pytest.raises(ValueError, match="sums to 0.0"):
        reconcile_bess_year_monthly(specs, 0, _FX, monthly_standby_hours=[0.0] * 12)

    # All-zero monthly_standby_hours with zero standby cost returns exact zeros.
    zero_sb_pack = reconcile_bess_year_monthly(
        _spec_from_cfg(_energy_tariff_cfg()),
        0,
        _FX,
        monthly_standby_hours=[0.0] * 12,
    )
    assert all(r.standby_cost_lkr == 0.0 for r in zero_sb_pack.commercial)

    # Commercial record invariants reject bad month, non-finite, negative costs, and LD > rev.
    base_kwargs: dict[str, Any] = {
        "year_index": 0,
        "month": 1,
        "capacity_charge_lkr": 100.0,
        "night_peak_revenue_lkr": 0.0,
        "availability_ld_lkr": 0.0,
        "total_bess_revenue_lkr": 100.0,
        "standby_cost_lkr": 0.0,
        "bess_om_lkr": 0.0,
        "augmentation_capex_lkr": 0.0,
        "net_bess_cfads_lkr": 100.0,
        "calculation_basis": "time_accrued",
    }
    for overrides in (
        {"month": 0},
        {"month": 13},
        {"month": True},
        {"year_index": -1},
        {"capacity_charge_lkr": float("nan")},
        {"availability_ld_lkr": -1.0},
        {"availability_ld_lkr": 100.01},
        {"standby_cost_lkr": -1.0},
        {"bess_om_lkr": -1.0},
        {"augmentation_capex_lkr": -1.0},
    ):
        with pytest.raises(ValidationError):
            MonthlyBessCommercialRecord(**{**base_kwargs, **overrides})

    # Large multi-hundred-billion-LKR scale test passes under scale-aware tolerance.
    large_cfg = _capacity_charge_cfg(availability_factor=1.0)
    large_cfg["power_mw"] = 500.0
    large_cfg["revenue"]["capacity_charge_lkr_per_mw_month"] = 50_000_000.0
    large_pack = reconcile_bess_year_monthly(_spec_from_cfg(large_cfg), 0, _FX)
    assert large_pack.annual_bess_revenue_lkr == pytest.approx(3.0e11, rel=1e-12)
    assert large_pack.revenue_conservation_err_lkr < 1e-9 * 3.0e11
