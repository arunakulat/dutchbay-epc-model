"""Independent TEST-01 exact-rational oracles, boundary guards, and end-to-end scenario
verification for Wave Global-1a Southeast Asia jurisdiction packs (VN, ID, PH) (#3059).
"""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from datetime import date, timedelta
from fractions import Fraction as F
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from pydantic import ValidationError

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.jurisdiction_packs import (
    JurisdictionPack,
    JurisdictionRefusal,
    ParameterStatus,
    RefusalReason,
    SubjectDisposition,
    load_registered_pack,
    resolve,
)
from analytics.jurisdiction_packs.scenario_binding import (
    load_scenario_binding_registry,
    scenario_jurisdiction_bindings,
)
from analytics.pipeline_v14_enhanced import PipelineValidationError
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import validate_config_for_v14
from finance.cashflow_v14_tax import (
    TaxConfig,
    require_sri_lanka_jurisdiction,
    resolve_direct_tax_from_pack,
)
from finance.tax_regime_registry import (
    AnnualBookAndTaxPeriodInput,
    ParametricCorporateTaxRegime,
    TaxRegimeInput,
    get_tax_regime,
    list_available_tax_regime_ids,
    verify_tax_schedule_result,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIOS_DIR = REPO_ROOT / "scenarios"
VN_SCENARIO_PATH = SCENARIOS_DIR / "vietnam_wind_solar_screening.yaml"
ID_SCENARIO_PATH = SCENARIOS_DIR / "indonesia_solar_bess_screening.yaml"
PH_SCENARIO_PATH = SCENARIOS_DIR / "philippines_wind_bess_screening.yaml"
LK_LENDER_PATH = SCENARIOS_DIR / "dutchbay_lendercase_2025Q4.yaml"

GLOBAL_1A_SPECS: tuple[tuple[str, str, str, date, date, Path, str], ...] = (
    (
        "VN",
        "dutchbay.jurisdiction.vn",
        "VND",
        date(2025, 10, 1),
        date(2055, 10, 1),
        VN_SCENARIO_PATH,
        "vn_reference_v1",
    ),
    (
        "ID",
        "dutchbay.jurisdiction.id",
        "IDR",
        date(2025, 1, 1),
        date(2055, 1, 1),
        ID_SCENARIO_PATH,
        "id_reference_v1",
    ),
    (
        "PH",
        "dutchbay.jurisdiction.ph",
        "PHP",
        date(2025, 1, 1),
        date(2055, 1, 1),
        PH_SCENARIO_PATH,
        "ph_reference_v1",
    ),
)


def _p(
    year: int,
    ebitda: F | int,
    *,
    interest: F | int = 0,
    capex: F | int = 0,
    xborder_int: F | int = 0,
    dividends: F | int = 0,
    services: F | int = 0,
) -> AnnualBookAndTaxPeriodInput:
    return AnnualBookAndTaxPeriodInput(
        year=year,
        ebitda=F(ebitda),
        book_depreciation=F(0),
        interest_expense=F(interest),
        debt_instrument_value=F(0),
        issued_capital_and_reserves=F(0),
        capex_addition=F(capex),
        generation_mwh=F(0),
        cpi_index=None,
        cross_border_interest_paid=F(xborder_int),
        dividends_declared=F(dividends),
        cross_border_service_fees=F(services),
        evidence_ref=f"g1a-ref-{year}",
    )


def _load_yaml(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _pack_from_dict(data: dict[str, Any]) -> JurisdictionPack:
    return JurisdictionPack.model_validate_json(json.dumps(data, default=str))


# ---------------------------------------------------------------------------
# 1. Registry Catalog, Governance Stamps & Effective-Window Boundary Guards
# ---------------------------------------------------------------------------


def test_global_1a_packs_registered_stamped_and_free_of_prohibited_tokens() -> None:
    registry = load_scenario_binding_registry()
    codes = [e.jurisdiction_code for e in registry.jurisdictions]
    assert codes[-3:] == ["VN", "ID", "PH"]
    assert {
        "vn_reference_v1",
        "id_reference_v1",
        "ph_reference_v1",
    } <= set(list_available_tax_regime_ids())

    for code, pack_id, ccy, _, _, scenario_path, regime_id in GLOBAL_1A_SPECS:
        pack = load_registered_pack(code, "1.0.0")
        assert pack.pack_id == pack_id
        assert pack.functional_currency == ccy
        assert pack.bankable is False
        assert pack.release_authorized is False
        assert pack.local_counsel_signoff_required is True
        assert all(p.status is ParameterStatus.AS_RECORDED for p in pack.parameters)

        regime = get_tax_regime(regime_id)
        assert isinstance(regime, ParametricCorporateTaxRegime)
        assert regime.metadata.functional_currency == ccy
        assert regime.metadata.bankable is False
        assert regime.metadata.assurance_status == "as_recorded_reference"

        for yaml_file in (
            REPO_ROOT / "conf" / "jurisdiction_packs" / code.lower() / "1.0.0.yaml",
            REPO_ROOT / "config" / "tax_regimes" / f"{regime_id}.yaml",
            scenario_path,
        ):
            raw_text = yaml_file.read_text(encoding="utf-8")
            assert "F-5" not in raw_text
            assert "solargis" not in raw_text.lower()
            assert "grdc" not in raw_text.lower()


def test_local_counsel_signoff_required_and_non_bankable_schema_guards() -> None:
    vn_raw = _load_yaml(REPO_ROOT / "conf" / "jurisdiction_packs" / "vn" / "1.0.0.yaml")
    assert _pack_from_dict(vn_raw).local_counsel_signoff_required is True

    bad_counsel = copy.deepcopy(vn_raw)
    bad_counsel["local_counsel_signoff_required"] = False
    with pytest.raises(ValidationError, match="local_counsel_signoff_required"):
        _pack_from_dict(bad_counsel)

    non_bool_counsel = copy.deepcopy(vn_raw)
    non_bool_counsel["local_counsel_signoff_required"] = "true"
    with pytest.raises(ValidationError):
        _pack_from_dict(non_bool_counsel)


@pytest.mark.parametrize(
    ("code", "window_start", "window_end", "scenario_path"),
    [(s[0], s[3], s[4], s[5]) for s in GLOBAL_1A_SPECS],
)
def test_effective_date_half_open_window_boundaries_fail_closed(
    code: str,
    window_start: date,
    window_end: date,
    scenario_path: Path,
) -> None:
    cfg = load_scenario_config(scenario_path)
    bindings = scenario_jurisdiction_bindings(cfg)

    # Exact effective_from and effective_to - 1 day succeed.
    for valid_dt in (window_start, window_end - timedelta(days=1)):
        res_ok = resolve(bindings, [valid_dt])
        assert all(
            subj.disposition is SubjectDisposition.SUPPORTED for subj in res_ok.subjects
        )

    # One day before effective_from and exact effective_to (exclusive) refuse fail-closed.
    for out_dt in (window_start - timedelta(days=1), window_end):
        with pytest.raises(JurisdictionRefusal) as exc_res:
            resolve(bindings, [out_dt])
        assert exc_res.value.reason is RefusalReason.NO_VALUE_IN_FORCE

        cfg_bad_date = copy.deepcopy(cfg)
        cfg_bad_date["project"]["valuation_date"] = out_dt.isoformat()
        with pytest.raises(JurisdictionRefusal) as exc_dt:
            resolve_direct_tax_from_pack(cfg_bad_date)
        assert exc_dt.value.reason is RefusalReason.NO_VALUE_IN_FORCE

    # Pre-window COD year refuses during pipeline evaluation.
    cfg_old_cod = copy.deepcopy(cfg)
    cfg_old_cod["project"]["cod_year"] = 2023
    with pytest.raises(PipelineValidationError):
        evaluate_with_overrides(raw_config=cfg_old_cod)

    # Sri Lanka indirect levy guard refuses VN / ID / PH fail-closed.
    with pytest.raises(ValueError, match="#1841"):
        require_sri_lanka_jurisdiction(cfg, code)


# ---------------------------------------------------------------------------
# 2. Exact-Rational (fractions.Fraction) Closed-Form TEST-01 Tax Oracles
# ---------------------------------------------------------------------------


def test_vietnam_exact_rational_cit_holiday_straight_line_loss_and_fct_wht_oracle() -> (
    None
):
    """TEST-01 oracle for Vietnam (vn_reference_v1):
    - 4-year 0% CIT holiday (years 1-4), 20% ("1/5") standard CIT from year 5
    - 10-year straight-line depreciation (1/10 of CAPEX per year in years 1-10, 0 in year 11)
    - 5-year consecutive loss carry-forward expiry
    - 5% ("1/20") FCT interest & service WHT, 0% ("0") corporate dividend WHT
    """
    regime = get_tax_regime("vn_reference_v1")
    capex = F(100_000_000)  # 10M/yr depreciation across years 1..10

    periods = (
        # Y1-Y4 (holiday 0%): EBITDA=25M, dep=10M -> TI=15M, CIT=0; FCT int WHT=5% of 2M=100k, div WHT=0
        _p(2027, 25_000_000, capex=capex, xborder_int=2_000_000, dividends=5_000_000),
        _p(2028, 25_000_000),
        _p(2029, 25_000_000),
        _p(2030, 25_000_000),
        # Y5 (post-holiday 20%): EBITDA=25M, dep=10M -> TI=15M -> CIT=3M; svc WHT=5% of 1M=50k
        _p(2031, 25_000_000, services=1_000_000),
        # Y6..Y10: 5 more years of 10M dep; in Y10 EBITDA=30M -> TI=20M -> CIT=4M
        _p(2032, 10_000_000),
        _p(2033, 10_000_000),
        _p(2034, 10_000_000),
        _p(2035, 10_000_000),
        _p(2036, 30_000_000),
        # Y11: 10-yr depreciation fully exhausted -> dep=0, EBITDA=30M -> TI=30M -> CIT=6M
        _p(2037, 30_000_000),
    )
    res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="vn-dppa-1",
            taxpayer_entity="VN-SPV",
            currency="VND",
            periods=periods,
            holiday_enabled=True,
        )
    )
    assert res.bankable is False and res.release_authorized is False
    assert res.hold_union == HOLD_UNION
    assert res.non_reliance_notice == F5_NON_RELIANCE_NOTICE

    rows = res.annual_rows
    for yr_idx in range(4):
        assert rows[yr_idx].tax_depreciation == F(10_000_000)
        assert rows[yr_idx].applied_cit_rate == F(0)
        assert rows[yr_idx].gross_cit == F(0)
    assert rows[0].wht_interest == F(100_000)
    assert rows[0].wht_dividends == F(0)

    assert rows[4].applied_cit_rate == F(1, 5)
    assert rows[4].taxable_income == F(15_000_000)
    assert rows[4].gross_cit == F(3_000_000)
    assert rows[4].wht_services == F(50_000)

    assert rows[9].tax_depreciation == F(10_000_000)
    assert rows[9].gross_cit == F(4_000_000)
    assert rows[10].tax_depreciation == F(0)
    assert rows[10].gross_cit == F(6_000_000)
    assert sum((r.tax_depreciation for r in rows), F(0)) == capex
    assert verify_tax_schedule_result(res.to_canonical_dict()) == res

    # 5-year consecutive loss carry-forward expiry check (2027 loss expires in 2033).
    loss_res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="vn-loss",
            taxpayer_entity="VN-SPV",
            currency="VND",
            periods=(
                _p(2027, -500),
                *(_p(y, 0) for y in range(2028, 2033)),
                _p(2033, 500),
            ),
        )
    )
    assert loss_res.annual_rows[5].loss_expired == F(0)
    assert loss_res.annual_rows[6].loss_expired == F(500)
    assert loss_res.annual_rows[6].taxable_income == F(500)
    assert loss_res.annual_rows[6].gross_cit == F(100)


def test_indonesia_exact_rational_22pct_cit_group3_16yr_dep_and_pioneer_holiday_oracle() -> (
    None
):
    """TEST-01 oracle for Indonesia (id_reference_v1):
    - 22% ("11/50") UU HPP statutory CIT
    - Opt-in 5-year 0% PMK 130/2020 & PMK 69/2024 pioneer CIT holiday vs standard track
    - Group 3 16-year straight-line depreciation ("1/16" exact rational per year)
    - 20% ("1/5") Art. 26 WHT on cross-border interest, dividends, and services
    """
    regime = get_tax_regime("id_reference_v1")
    capex = F(100_000_000)  # 100M / 16 = 6,250,000/yr exact
    periods = tuple(
        _p(
            2027 + i,
            16_250_000,
            capex=capex if i == 0 else 0,
            xborder_int=1_000_000 if i == 0 else 0,
            dividends=2_000_000 if i == 0 else 0,
            services=500_000 if i == 0 else 0,
        )
        for i in range(7)
    )
    tx_holiday = TaxRegimeInput(
        project_id="id-pln-1",
        taxpayer_entity="PT-SPV",
        currency="IDR",
        periods=periods,
        holiday_enabled=True,
    )
    res_hol = regime.assess_tax_schedule(tx_holiday)
    res_std = regime.assess_tax_schedule(replace(tx_holiday, holiday_enabled=False))

    # Every year: dep = 6.25M, taxable_income = 16.25M - 6.25M = 10M.
    for idx in range(7):
        assert res_hol.annual_rows[idx].tax_depreciation == F(6_250_000)
        assert res_std.annual_rows[idx].gross_cit == F(2_200_000)
        if idx < 5:
            assert res_hol.annual_rows[idx].gross_cit == F(0)
        else:
            assert res_hol.annual_rows[idx].gross_cit == F(2_200_000)

    # Pioneer 5-year holiday saves exactly 5 * 2.2M = 11M CIT vs non-pioneer standard track.
    assert res_std.total_gross_cit - res_hol.total_gross_cit == F(11_000_000)
    assert (
        res_hol.annual_rows[0].wht_interest,
        res_hol.annual_rows[0].wht_dividends,
        res_hol.annual_rows[0].wht_services,
    ) == (F(200_000), F(400_000), F(100_000))
    assert verify_tax_schedule_result(res_hol.to_canonical_dict()) == res_hol


def test_philippines_exact_rational_ra9513_7yr_ith_10pct_special_cit_15yr_fraction_and_nolco_oracle() -> (
    None
):
    """TEST-01 oracle for Philippines (ph_reference_v1):
    - RA 9513 s. 15(a) & (c): 7-year 0% ITH (years 1-7) + 10% ("1/10") special RE CIT (year 8+)
    - 15-year straight-line depreciation preserving non-terminating Fraction(100_000_000, 15)
      = Fraction(20_000_000, 3) with zero rounding error across all 15 years
    - RA 9513 s. 15(d): 7-year NOLCO carry-forward (vs 25% general CREATE RCIT counterfactual)
    - NIRC s. 28(B): 20% ("1/5") foreign-loan interest WHT, 25% ("1/4") dividend & service WHT
    """
    regime = get_tax_regime("ph_reference_v1")
    capex = F(100_000_000)  # non-terminating decimal: 20,000,000 / 3 per year!
    expected_annual_dep = F(20_000_000, 3)

    periods = tuple(
        _p(
            2027 + i,
            20_000_000,
            capex=capex if i == 0 else 0,
            xborder_int=1_000_000 if i == 0 else 0,
            dividends=1_000_000 if i == 0 else 0,
            services=400_000 if i == 0 else 0,
        )
        for i in range(16)
    )
    res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="ph-geap-1",
            taxpayer_entity="PH-RE-SPV",
            currency="PHP",
            periods=periods,
            holiday_enabled=True,
        )
    )

    # Exact rational depreciation conservation across 15 years (sum == 100,000,000 exact!).
    for idx in range(15):
        assert res.annual_rows[idx].tax_depreciation == expected_annual_dep
    assert res.annual_rows[15].tax_depreciation == F(0)
    assert sum((r.tax_depreciation for r in res.annual_rows), F(0)) == capex

    # Years 1-7: 0% ITH; Years 8-15: TI = 20M - 20M/3 = 40M/3 -> 10% CIT = 4M/3 exact!
    for idx in range(7):
        assert res.annual_rows[idx].applied_cit_rate == F(0)
        assert res.annual_rows[idx].gross_cit == F(0)
    for idx in range(7, 15):
        assert res.annual_rows[idx].applied_cit_rate == F(1, 10)
        assert res.annual_rows[idx].taxable_income == F(40_000_000, 3)
        assert res.annual_rows[idx].gross_cit == F(4_000_000, 3)
    # Year 16 (depreciation finished): TI = 20M -> 10% CIT = 2M exact.
    assert res.annual_rows[15].gross_cit == F(2_000_000)

    # Compare post-ITH 10% special RE CIT against 25% general NIRC CREATE / CREATE MORE RCIT:
    general_rcit_yr8 = res.annual_rows[7].taxable_income * F(1, 4)
    assert res.annual_rows[7].gross_cit == general_rcit_yr8 * F(2, 5)

    # WHT check: 20% interest = 200k, 25% dividend = 250k, 25% service = 100k.
    assert (
        res.annual_rows[0].wht_interest,
        res.annual_rows[0].wht_dividends,
        res.annual_rows[0].wht_services,
    ) == (F(200_000), F(250_000), F(100_000))
    assert verify_tax_schedule_result(res.to_canonical_dict()) == res

    # 7-year RA 9513 s. 15(d) NOLCO survival in year 7 after loss & expiry in year 8.
    nolco_survive = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="ph-nolco-ok",
            taxpayer_entity="PH-RE-SPV",
            currency="PHP",
            periods=(
                _p(2027, -700),
                *(_p(y, 0) for y in range(2028, 2034)),
                _p(2034, 700),  # 7th year following 2027 -> fully absorbed!
            ),
        )
    )
    assert nolco_survive.annual_rows[7].loss_carryforward_used == F(700)
    assert nolco_survive.annual_rows[7].gross_cit == F(0)

    nolco_expire = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="ph-nolco-exp",
            taxpayer_entity="PH-RE-SPV",
            currency="PHP",
            periods=(
                _p(2027, -700),
                *(_p(y, 0) for y in range(2028, 2035)),
                _p(2035, 700),  # 8th year following 2027 -> expired!
            ),
        )
    )
    assert nolco_expire.annual_rows[8].loss_expired == F(700)
    assert nolco_expire.annual_rows[8].gross_cit == F(70)


# ---------------------------------------------------------------------------
# 3. End-to-End Pipeline Runs, Live Pack Resolution & Monotonic Responsiveness
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "scenario_path", "expected_holiday_years"),
    [
        ("VN", VN_SCENARIO_PATH, 4),
        ("ID", ID_SCENARIO_PATH, 5),
        ("PH", PH_SCENARIO_PATH, 7),
    ],
)
def test_screening_scenarios_end_to_end_live_pack_resolution_and_responsiveness(
    code: str,
    scenario_path: Path,
    expected_holiday_years: int,
) -> None:
    cfg = load_scenario_config(scenario_path)
    validate_config_for_v14(cfg, str(scenario_path), ["cashflow", "debt"])
    assert cfg["metadata"]["reliance_tier"] == "SCREENING_ONLY"
    assert cfg["metadata"]["bankable"] is False
    assert cfg["metadata"]["release_authorized"] is False

    base_res = cast(
        dict[str, Any],
        evaluate_with_overrides(scenario_path, return_full_result=True),
    )
    base_kpis = base_res["kpis"]
    assert base_kpis["project_irr"] is not None and base_kpis["project_irr"] > 0.0
    assert base_kpis["equity_irr"] is not None
    assert base_kpis["project_npv"] is not None
    assert base_kpis["min_dscr"] >= 1.20
    assert base_kpis["max_debt_usd"] > 0.0

    # Stripping governed direct-tax scalars from scenario YAML resolves identical KPIs live from pack!
    stripped_cfg = copy.deepcopy(cfg)
    for governed_key in (
        "corporate_tax_rate",
        "loss_carryforward_years",
        "plant_depreciation_years",
        "civil_depreciation_years",
        "wht_on_interest_to_nonresidents",
        "wht_on_dividends",
    ):
        stripped_cfg["tax"].pop(governed_key, None)

    tax_from_pack = TaxConfig.from_yaml(stripped_cfg)
    tax_from_yaml = TaxConfig.from_yaml(cfg)
    assert tax_from_pack.corporate_tax_rate == pytest.approx(
        tax_from_yaml.corporate_tax_rate
    )
    assert (
        tax_from_pack.loss_carryforward_years == tax_from_yaml.loss_carryforward_years
    )

    stripped_kpis = cast(
        dict[str, Any], evaluate_with_overrides(raw_config=stripped_cfg)
    )
    assert stripped_kpis["project_npv"] == pytest.approx(
        base_kpis["project_npv"], rel=1e-12
    )
    assert stripped_kpis["max_debt_usd"] == pytest.approx(
        base_kpis["max_debt_usd"], rel=1e-12
    )

    # Holiday years check: years 1..holiday_years pay 0 corporate income tax in annual_rows.
    annual_rows = base_res["annual_rows"]
    assert len(annual_rows) == cfg["project"]["life_years"]
    for yr_idx in range(expected_holiday_years):
        assert float(annual_rows[yr_idx]["tax_lkr"]) == 0.0

    # Responsiveness 1: +15% tariff strictly increases CFADS, project_npv, and project_irr
    # (max_debt_usd increases or binds at the gearing cap); -35% tariff strictly reduces
    # max_debt_usd below the gearing cap via DSCR debt sculpting.
    hi_tariff_cfg = copy.deepcopy(cfg)
    hi_tariff_cfg["tariff"]["lkr_per_kwh"] = float(cfg["tariff"]["lkr_per_kwh"]) * 1.15
    hi_tariff_kpis = cast(
        dict[str, Any], evaluate_with_overrides(raw_config=hi_tariff_cfg)
    )
    assert hi_tariff_kpis["total_cfads_usd"] > base_kpis["total_cfads_usd"]
    assert hi_tariff_kpis["project_npv"] > base_kpis["project_npv"]
    assert hi_tariff_kpis["project_irr"] > base_kpis["project_irr"]
    assert hi_tariff_kpis["max_debt_usd"] >= base_kpis["max_debt_usd"]

    lo_tariff_cfg = copy.deepcopy(cfg)
    lo_tariff_cfg["tariff"]["lkr_per_kwh"] = float(cfg["tariff"]["lkr_per_kwh"]) * 0.65
    lo_tariff_kpis = cast(
        dict[str, Any], evaluate_with_overrides(raw_config=lo_tariff_cfg)
    )
    assert lo_tariff_kpis["total_cfads_usd"] < base_kpis["total_cfads_usd"]
    assert lo_tariff_kpis["max_debt_usd"] < base_kpis["max_debt_usd"]

    # Responsiveness 2: +15% CAPEX strictly decreases project_npv and project_irr.
    hi_capex_cfg = copy.deepcopy(cfg)
    hi_capex_cfg["capex"]["usd_total"] = float(cfg["capex"]["usd_total"]) * 1.15
    hi_capex_kpis = cast(
        dict[str, Any], evaluate_with_overrides(raw_config=hi_capex_cfg)
    )
    assert hi_capex_kpis["project_npv"] < base_kpis["project_npv"]
    assert hi_capex_kpis["project_irr"] < base_kpis["project_irr"]

    # Responsiveness 3: Removing tax holiday (0 years) increases lifetime tax paid & lowers project_npv.
    no_hol_cfg = copy.deepcopy(cfg)
    no_hol_cfg["tax"]["tax_holiday_years"] = 0
    no_hol_res = cast(
        dict[str, Any],
        evaluate_with_overrides(raw_config=no_hol_cfg, return_full_result=True),
    )
    total_tax_base = sum(float(r["tax_lkr"]) for r in annual_rows)
    total_tax_no_hol = sum(float(r["tax_lkr"]) for r in no_hol_res["annual_rows"])
    assert total_tax_no_hol > total_tax_base, code
    assert no_hol_res["kpis"]["project_npv"] < base_kpis["project_npv"], code


def test_sri_lanka_canonical_lender_case_zero_drift() -> None:
    """Confirm primary Sri Lanka lender case KPIs remain 100% unchanged."""
    f5_json = json.loads(
        (REPO_ROOT / "docs" / "finance" / "f5_exit_evidence_1893.json").read_text(
            encoding="utf-8"
        )
    )
    primary_ref = f5_json["gate_1_baseline_canon_invariance"]["references"]["primary"]
    live_kpis = cast(dict[str, Any], evaluate_with_overrides(LK_LENDER_PATH))
    for metric in (
        "max_debt_usd",
        "min_dscr",
        "project_irr",
        "equity_irr",
        "project_npv",
    ):
        assert live_kpis[metric] == pytest.approx(primary_ref[metric], rel=0, abs=1e-12)
