"""Independent TEST-01 oracles, responsiveness guards, and negative controls for Wave SA-1
South Asia jurisdiction packs (IN, BD, NP) and multi-country registry binding (#3014).
"""

from __future__ import annotations

import copy
import json
from datetime import date
from fractions import Fraction as F
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from pydantic import ValidationError

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.feasibility_report_contract.project_case import (
    ContractSupportStatus,
    JurisdictionSubject,
)
from analytics.feasibility_report_contract.vocabulary import PackStatus
from analytics.jurisdiction_packs import (
    PACKS_ROOT,
    JurisdictionPack,
    JurisdictionRefusal,
    ParameterStatus,
    RefusalReason,
    SubjectDisposition,
    load_pack_file,
    load_registered_pack,
    resolve,
)
from analytics.jurisdiction_packs.resolver import InMemoryPackSource
from analytics.jurisdiction_packs.scenario_binding import (
    ScenarioBindingRegistry,
    load_scenario_binding_registry,
    scenario_jurisdiction_bindings,
    scenario_jurisdiction_entry,
)
from analytics.pipeline_v14_enhanced import PipelineValidationError
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import validate_config_for_v14
from finance.cashflow_v14 import build_annual_rows
from finance.cashflow_v14_tax import (
    PACK_GOVERNED_TAX_FIELDS,
    TaxConfig,
    require_sri_lanka_jurisdiction,
    resolve_direct_tax_from_pack,
)
from finance.equity_distribution_v14_hydra import _build_distribution_config
from finance.import_levies import resolve_indirect_taxes
from finance.tax_regime_registry import (
    AnnualBookAndTaxPeriodInput,
    ParametricCorporateTaxRegime,
    TaxRegimeError,
    TaxRegimeInput,
    get_tax_regime,
    list_available_tax_regime_ids,
    verify_tax_schedule_result,
)
from finance.wacc_v14 import compute_build_up_wacc

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIOS_DIR = REPO_ROOT / "scenarios"
IN_SCENARIO_PATH = SCENARIOS_DIR / "india_wind_solar_hybrid_screening.yaml"
BD_SCENARIO_PATH = SCENARIOS_DIR / "bangladesh_solar_bess_screening.yaml"
LK_LENDER_PATH = SCENARIOS_DIR / "dutchbay_lendercase_2025Q4.yaml"


def _p(
    year: int,
    ebitda: F | int,
    *,
    book_dep: F | int = 0,
    interest: F | int = 0,
    capex: F | int = 0,
    xborder_int: F | int = 0,
    dividends: F | int = 0,
    services: F | int = 0,
) -> AnnualBookAndTaxPeriodInput:
    return AnnualBookAndTaxPeriodInput(
        year=year,
        ebitda=F(ebitda),
        book_depreciation=F(book_dep),
        interest_expense=F(interest),
        debt_instrument_value=F(0),
        issued_capital_and_reserves=F(0),
        capex_addition=F(capex),
        generation_mwh=F(0),
        cpi_index=None,
        cross_border_interest_paid=F(xborder_int),
        dividends_declared=F(dividends),
        cross_border_service_fees=F(services),
        evidence_ref=f"sa1-ref-{year}",
    )


def _load_yaml(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _pack_from_dict(data: dict[str, Any]) -> JurisdictionPack:
    return JurisdictionPack.model_validate_json(json.dumps(data, default=str))


# ---------------------------------------------------------------------------
# 1. Scenario-bound JurisdictionPack metadata, bounds, and governance checks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    (
        "code",
        "expected_pack_id",
        "currency",
        "window_start",
        "window_end",
        "expected_tax",
    ),
    [
        (
            "IN",
            "dutchbay.jurisdiction.in",
            "INR",
            date(2025, 4, 1),
            date(2055, 4, 1),
            {
                "tax.corporate_tax_rate": 0.25168,
                "tax.loss_carryforward_years": 8,
                "tax.plant_depreciation_years": 5,
                "tax.civil_depreciation_years": 10,
                "tax.wht_on_interest_to_nonresidents": 0.05,
                "tax.wht_on_dividends": 0.20,
            },
        ),
        (
            "BD",
            "dutchbay.jurisdiction.bd",
            "BDT",
            date(2025, 7, 1),
            date(2055, 7, 1),
            {
                "tax.corporate_tax_rate": 0.275,
                "tax.loss_carryforward_years": 6,
                "tax.plant_depreciation_years": 5,
                "tax.civil_depreciation_years": 20,
                "tax.wht_on_interest_to_nonresidents": 0.20,
                "tax.wht_on_dividends": 0.20,
            },
        ),
        (
            "NP",
            "dutchbay.jurisdiction.np",
            "NPR",
            date(2025, 7, 16),
            date(2055, 7, 16),
            {
                "tax.corporate_tax_rate": 0.20,
                "tax.loss_carryforward_years": 12,
                "tax.plant_depreciation_years": 5,
                "tax.civil_depreciation_years": 20,
                "tax.wht_on_interest_to_nonresidents": 0.15,
                "tax.wht_on_dividends": 0.05,
            },
        ),
    ],
)
def test_south_asia_jurisdiction_packs_metadata_windows_and_citations(
    code: str,
    expected_pack_id: str,
    currency: str,
    window_start: date,
    window_end: date,
    expected_tax: dict[str, Any],
) -> None:
    pack = load_registered_pack(code, "1.0.0")
    assert pack.pack_id == expected_pack_id
    assert pack.jurisdiction_code == code
    assert pack.status is PackStatus.SUPPORTED
    assert pack.functional_currency == currency
    assert pack.fx_basis_note is not None and currency in pack.fx_basis_note
    assert pack.bankable is False
    assert pack.release_authorized is False

    limitations_blob = " ".join(pack.limitations)
    for token in ("#1110", "v15.6.1", "bankable=false", "release_authorized=false"):
        assert token in limitations_blob

    by_scenario_key = {p.scenario_key: p for p in pack.parameters}
    assert set(PACK_GOVERNED_TAX_FIELDS.values()) <= set(by_scenario_key)
    for key, expected_val in expected_tax.items():
        param = by_scenario_key[key]
        assert param.subject is JurisdictionSubject.TAX
        assert param.value == pytest.approx(expected_val, rel=0.0, abs=1e-12)
        assert param.status is ParameterStatus.AS_RECORDED

    for param in pack.parameters:
        assert param.effective_from == window_start
        assert param.effective_to == window_end
        assert param.sources
        for src in param.sources:
            assert src.instrument
            assert src.clause
            assert src.repository_record


@pytest.mark.parametrize(
    ("spelling", "expected_code", "expected_pack_id"),
    [
        ("IN", "IN", "dutchbay.jurisdiction.in"),
        ("India", "IN", "dutchbay.jurisdiction.in"),
        ("ind", "IN", "dutchbay.jurisdiction.in"),
        ("Republic of India", "IN", "dutchbay.jurisdiction.in"),
        ("BD", "BD", "dutchbay.jurisdiction.bd"),
        ("Bangladesh", "BD", "dutchbay.jurisdiction.bd"),
        ("bgd", "BD", "dutchbay.jurisdiction.bd"),
        ("People's Republic of Bangladesh", "BD", "dutchbay.jurisdiction.bd"),
        ("NP", "NP", "dutchbay.jurisdiction.np"),
        ("Nepal", "NP", "dutchbay.jurisdiction.np"),
        ("npl", "NP", "dutchbay.jurisdiction.np"),
        ("Federal Democratic Republic of Nepal", "NP", "dutchbay.jurisdiction.np"),
    ],
)
def test_registry_binds_all_south_asia_spellings_and_resolves_subjects(
    spelling: str, expected_code: str, expected_pack_id: str
) -> None:
    cfg = {"project": {"jurisdiction": spelling}}
    entry = scenario_jurisdiction_entry(cfg)
    assert entry.jurisdiction_code == expected_code
    assert entry.pack_id == expected_pack_id
    assert entry.pack_version == "1.0.0"

    bindings = scenario_jurisdiction_bindings(cfg)
    assert {b.subject for b in bindings} == {
        JurisdictionSubject.SUPPLY,
        JurisdictionSubject.TAX,
    }
    for binding in bindings:
        assert binding.support_status is ContractSupportStatus.DECLARED
        assert binding.contract_pack_id == expected_pack_id
    res = resolve(bindings, [date(2027, 12, 31), date(2046, 12, 31)])
    for subj in (JurisdictionSubject.TAX, JurisdictionSubject.SUPPLY):
        assert res.subject(subj).disposition is SubjectDisposition.SUPPORTED


# ---------------------------------------------------------------------------
# 2. Exact-Rational TaxRegime Oracles (TEST-01 closed-form derivation)
# ---------------------------------------------------------------------------


def test_india_s115baa_exact_rational_40pct_wdv_s94b_cap_and_8yr_loss_oracle() -> None:
    """Independent TEST-01 closed-form oracle for India (in_reference_v1):
    - CIT rate: 22% * 1.10 * 1.04 = 25.168% = 3146/12500 exact
    - 40% WDV pool (2/5): Yr 0 WDA = 40M on 100M capex (closing 60M), Yr 1 WDA = 24M
    - s. 94B 30% EBITDA interest barrier (3/10) with 8-yr carryforward recovery
    - s. 72 8-yr business loss carryforward expiry
    - s. 194LC 5% interest WHT, s. 195 20% dividend & service WHT
    """
    assert {
        "in_reference_v1",
        "bd_reference_v1",
        "np_reference_v1",
    } <= set(list_available_tax_regime_ids())

    regime = get_tax_regime("in_reference_v1")
    assert isinstance(regime, ParametricCorporateTaxRegime)
    assert regime.metadata.jurisdiction_code == "IN"
    assert regime.metadata.functional_currency == "INR"
    assert regime.metadata.assessment_year_start_month == 4
    assert regime.metadata.bankable is False

    # Independent closed-form derivation of s. 115BAA rate: (22/100)*(11/10)*(26/25)
    expected_cit_rate = F(22, 100) * F(11, 10) * F(26, 25)
    assert expected_cit_rate == F(3146, 12500)
    assert regime.statutory_cit_rate == expected_cit_rate

    periods = (
        # Yr 2026: capex=100M -> 40% WDV dep=40M (closing pool=60M);
        # EBITDA=20M -> s.94B 30% cap=6M; interest=10M -> deductible=6M, disallowed=4M;
        # pre-loss taxable = 20M - 6M - 40M = -26M -> loss pool=26M, CIT=0.
        # WHT: 5% on 10M xborder_int = 500k; 20% on 2M services = 400k.
        _p(
            2026,
            20_000_000,
            interest=10_000_000,
            capex=100_000_000,
            xborder_int=10_000_000,
            services=2_000_000,
        ),
        # Yr 2027: opening pool=60M -> 40% WDV dep=24M (closing pool=36M);
        # EBITDA=100M -> s.94B 30% cap=30M; current interest=10M + 4M prior disallowed = 14M <= 30M;
        # pre-loss profit = 100M - 14M - 24M = 62M;
        # loss carryforward 26M fully offset -> taxable_income = 36M;
        # exact CIT = 36,000,000 * 3146 / 12500 = 9,060,480.
        # Dividend WHT: 20% on 15M = 3,000,000.
        _p(2027, 100_000_000, interest=10_000_000, dividends=15_000_000),
    )
    res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="in-hybrid-1",
            taxpayer_entity="SPV-IN",
            currency="INR",
            periods=periods,
        )
    )
    assert res.bankable is False and res.release_authorized is False
    assert res.hold_union == HOLD_UNION
    assert res.non_reliance_notice == F5_NON_RELIANCE_NOTICE

    r0, r1 = res.annual_rows
    assert (r0.tax_depreciation, r0.deductible_interest, r0.disallowed_interest) == (
        F(40_000_000),
        F(6_000_000),
        F(4_000_000),
    )
    assert (r0.closing_loss_pool, r0.gross_cit, r0.wht_interest, r0.wht_services) == (
        F(26_000_000),
        F(0),
        F(500_000),
        F(400_000),
    )
    assert (r1.tax_depreciation, r1.deductible_interest, r1.disallowed_interest) == (
        F(24_000_000),
        F(14_000_000),
        F(0),
    )
    assert (r1.loss_carryforward_used, r1.closing_loss_pool, r1.taxable_income) == (
        F(26_000_000),
        F(0),
        F(36_000_000),
    )
    assert r1.gross_cit == F(36_000_000) * expected_cit_rate == F(9_060_480)
    assert r1.wht_dividends == F(3_000_000)
    assert verify_tax_schedule_result(res.to_canonical_dict()) == res

    # Verify s. 72 8-year business loss expiry (2026 loss valid through 2034, expires in 2035)
    loss_exp = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="in-loss-exp",
            taxpayer_entity="SPV-IN",
            currency="INR",
            periods=(_p(2026, -500_000), *(_p(y, 0) for y in range(2027, 2036))),
        )
    )
    assert loss_exp.annual_rows[8].loss_expired == F(0)  # 2034 (year + 8)
    assert loss_exp.annual_rows[9].loss_expired == F(500_000)  # 2035 (year + 9)


def test_bangladesh_sro400_10yr_holiday_27p5pct_cit_6yr_loss_and_wht_oracle() -> None:
    """Independent TEST-01 closed-form oracle for Bangladesh (bd_reference_v1):
    - 10-year 100% renewable tax holiday (yrs 1-10 CIT = 0), then 27.5% (11/40) from yr 11
    - 20% WDV (1/5) plant depreciation pool: Yr t dep = Capex * (1/5) * (4/5)^t
    - 6-year s. 70 business loss expiry
    - 20% (1/5) non-resident interest, dividend, and service WHT
    - Holiday clawback responsiveness when holiday_clawback_breach_year is triggered
    """
    regime = get_tax_regime("bd_reference_v1")
    assert regime.metadata.jurisdiction_code == "BD"
    assert regime.metadata.functional_currency == "BDT"
    assert regime.metadata.assessment_year_start_month == 7
    assert regime.statutory_cit_rate == F(11, 40)

    capex = F(50_000_000)
    periods = tuple(
        _p(
            2027 + i,
            15_000_000,
            capex=capex if i == 0 else 0,
            xborder_int=1_000_000 if i == 0 else 0,
            dividends=2_000_000 if i == 10 else 0,
        )
        for i in range(12)
    )
    res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="bd-solar-1",
            taxpayer_entity="SPV-BD",
            currency="BDT",
            periods=periods,
            holiday_enabled=True,
        )
    )
    # Closed-form WDV geometric series check: dep_i = 50M * (1/5) * (4/5)^i
    for idx in range(10):
        row = res.annual_rows[idx]
        expected_dep = capex * F(1, 5) * (F(4, 5) ** idx)
        assert row.tax_depreciation == expected_dep
        assert row.applied_cit_rate == F(0)
        assert row.gross_cit == F(0)

    # Year 11 (index 10, calendar 2037): holiday ended -> 27.5% (11/40) statutory CIT
    r10 = res.annual_rows[10]
    expected_dep_10 = capex * F(1, 5) * (F(4, 5) ** 10)
    expected_ti_10 = F(15_000_000) - expected_dep_10
    assert r10.applied_cit_rate == F(11, 40)
    assert r10.taxable_income == expected_ti_10
    assert r10.gross_cit == expected_ti_10 * F(11, 40)
    assert res.annual_rows[0].wht_interest == F(200_000)
    assert r10.wht_dividends == F(400_000)
    assert verify_tax_schedule_result(res.to_canonical_dict()) == res

    # Responsiveness guard: disabling holiday charges 27.5% CIT in years 1..10
    no_hol = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="bd-no-hol",
            taxpayer_entity="SPV-BD",
            currency="BDT",
            periods=periods,
            holiday_enabled=False,
        )
    )
    # Yr 0: EBITDA 15M - WDA 10M = 5M -> CIT = 5M * 11/40 = 1,375,000
    assert no_hol.annual_rows[0].gross_cit == F(1_375_000)
    assert no_hol.total_gross_cit > res.total_gross_cit

    # Verify s. 70 6-year business loss expiry (2027 loss expires in 2034)
    bd_exp = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="bd-loss-exp",
            taxpayer_entity="SPV-BD",
            currency="BDT",
            periods=(_p(2027, -300_000), *(_p(y, 0) for y in range(2028, 2035))),
        )
    )
    assert bd_exp.annual_rows[6].loss_expired == F(0)  # 2033
    assert bd_exp.annual_rows[7].loss_expired == F(300_000)  # 2034


def test_nepal_s11_10yr_holiday_20pct_energy_cit_12yr_loss_and_wht_oracle() -> None:
    """Independent TEST-01 closed-form oracle for Nepal (np_reference_v1):
    - 10-year 100% s. 11(3)(dha) holiday, then 20% (1/5) Schedule 1 energy CIT
    - Pool D 15% * (1 + 1/3) = 20% (1/5) accelerated declining-balance depreciation
    - s. 20(1)(kha) 12-year infrastructure loss carry-forward expiry
    - s. 88 / s. 92 15% (3/20) interest/service WHT and 5% (1/20) dividend WHT
    """
    regime = get_tax_regime("np_reference_v1")
    assert regime.metadata.jurisdiction_code == "NP"
    assert regime.metadata.functional_currency == "NPR"
    assert regime.metadata.assessment_year_start_month == 7

    # Independent Schedule 1 & Schedule 2 statutory arithmetic checks
    assert F(25, 100) * (F(1) - F(1, 5)) == F(1, 5) == regime.statutory_cit_rate
    assert regime.metadata.parametric_rules is not None
    assert (
        F(15, 100) * (F(1) + F(1, 3))
        == F(1, 5)
        == regime.metadata.parametric_rules.writing_down_rate
    )

    capex = F(80_000_000)
    periods = tuple(
        _p(
            2027 + i,
            20_000_000,
            capex=capex if i == 0 else 0,
            xborder_int=2_000_000 if i == 0 else 0,
            dividends=4_000_000 if i == 10 else 0,
            services=1_000_000 if i == 0 else 0,
        )
        for i in range(12)
    )
    res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="np-hydro-1",
            taxpayer_entity="SPV-NP",
            currency="NPR",
            periods=periods,
            holiday_enabled=True,
        )
    )
    for idx in range(10):
        assert res.annual_rows[idx].gross_cit == F(0)
        assert res.annual_rows[idx].tax_depreciation == capex * F(1, 5) * (
            F(4, 5) ** idx
        )

    r0 = res.annual_rows[0]
    assert (r0.wht_interest, r0.wht_services) == (F(300_000), F(150_000))
    r10 = res.annual_rows[10]
    expected_ti_10 = F(20_000_000) - capex * F(1, 5) * (F(4, 5) ** 10)
    assert r10.applied_cit_rate == F(1, 5)
    assert r10.gross_cit == expected_ti_10 * F(1, 5)
    assert r10.wht_dividends == F(200_000)
    assert verify_tax_schedule_result(res.to_canonical_dict()) == res

    # Verify s. 20(1)(kha) 12-year infrastructure loss carry-forward (survives yr+12, expires yr+13)
    np_exp = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="np-loss-exp",
            taxpayer_entity="SPV-NP",
            currency="NPR",
            periods=(_p(2027, -400_000), *(_p(y, 0) for y in range(2028, 2041))),
        )
    )
    assert np_exp.annual_rows[12].loss_expired == F(0)  # 2039 (2027 + 12)
    assert np_exp.annual_rows[13].loss_expired == F(400_000)  # 2040 (2027 + 13)


# ---------------------------------------------------------------------------
# 3. Live v14 Scenario Evaluation & Closed-Form Pack Responsiveness Guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("scenario_path", "expected_code", "expected_cit", "expected_loss_yrs"),
    [
        (IN_SCENARIO_PATH, "IN", 0.25168, 8),
        (BD_SCENARIO_PATH, "BD", 0.275, 6),
    ],
)
def test_screening_scenarios_validate_and_evaluate_end_to_end(
    scenario_path: Path,
    expected_code: str,
    expected_cit: float,
    expected_loss_yrs: int,
) -> None:
    cfg = dict(load_scenario_config(scenario_path))
    validate_config_for_v14(
        raw_config=cfg,
        config_path=str(scenario_path),
        modules=["cashflow", "debt"],
    )
    entry = scenario_jurisdiction_entry(cfg)
    assert entry.jurisdiction_code == expected_code

    # Strip statutory tax fields from in-memory copy to prove pack supplies them live
    stripped = copy.deepcopy(cfg)
    for field_name in PACK_GOVERNED_TAX_FIELDS:
        stripped["tax"].pop(field_name, None)
    tc = TaxConfig.from_yaml(stripped)
    assert tc.corporate_tax_rate == pytest.approx(expected_cit)
    assert tc.loss_carryforward_years == expected_loss_yrs

    full_res = cast(
        dict[str, Any],
        evaluate_with_overrides(raw_config=cfg, return_full_result=True),
    )
    assert full_res["status"] == "success"
    kpis = full_res["kpis"]
    assert isinstance(kpis["project_irr"], float)
    target_dscr = float(cfg["Financing_Terms"]["target_dscr"])
    assert (
        isinstance(kpis["avg_dscr"], float) and kpis["avg_dscr"] >= target_dscr - 1e-6
    )
    assert isinstance(kpis["min_dscr"], float) and kpis["min_dscr"] > 0.80
    assert len(full_res["annual_rows"]) == int(cfg["project"]["life_years"])

    # Evaluated with stripped YAML tax fields gives bit-identical KPIs from the pack alone
    stripped_res = cast(
        dict[str, Any],
        evaluate_with_overrides(raw_config=stripped, return_full_result=True),
    )
    assert stripped_res["kpis"]["project_irr"] == pytest.approx(kpis["project_irr"])
    assert stripped_res["kpis"]["max_debt_usd"] == pytest.approx(kpis["max_debt_usd"])

    # For Bangladesh (10-yr holiday), verify tax_lkr == 0 in years 1..10 and > 0 post-holiday
    if expected_code == "BD":
        rows = full_res["annual_rows"]
        for yr_idx in range(10):
            assert float(rows[yr_idx]["tax_lkr"]) == 0.0
        assert any(float(rows[yr_idx]["tax_lkr"]) > 0.0 for yr_idx in range(10, 20))


def test_nepal_scenario_config_binds_and_evaluates_live_from_np_pack() -> None:
    """Verify NP pack binds live through TaxConfig, WACC, equity WHT, and evaluate_with_overrides."""
    np_cfg = copy.deepcopy(dict(load_scenario_config(BD_SCENARIO_PATH)))
    np_cfg["project"]["name"] = "Nepal Run-of-River Screening Probe"
    np_cfg["project"]["jurisdiction"] = "Nepal"
    np_cfg["constraints"]["jurisdiction"] = "Nepal"
    for field_name in PACK_GOVERNED_TAX_FIELDS:
        np_cfg["tax"].pop(field_name, None)

    resolved = resolve_direct_tax_from_pack(np_cfg)
    assert resolved.corporate_tax_rate == pytest.approx(0.20)
    assert resolved.loss_carryforward_years == 12
    assert resolved.plant_depreciation_years == 5
    assert resolved.civil_depreciation_years == 20
    assert resolved.wht_on_interest_to_nonresidents == pytest.approx(0.15)
    assert resolved.wht_on_dividends == pytest.approx(0.05)

    eq_cfg = _build_distribution_config(np_cfg)
    assert eq_cfg.wht_on_interest_rate == pytest.approx(0.15)
    assert eq_cfg.wht_on_dividends_rate == pytest.approx(0.05)

    wacc = compute_build_up_wacc(np_cfg, debt_to_value=0.70, cost_of_debt_pretax=0.08)
    assert wacc["tax_rate"] == pytest.approx(0.20)

    res = cast(
        dict[str, Any],
        evaluate_with_overrides(raw_config=np_cfg, return_full_result=True),
    )
    assert res["status"] == "success"


def test_india_pack_rate_perturbation_moves_cashflow_tax_closed_form(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Responsiveness guard (TEST-01): perturbing in.cit.s115baa_effective_rate from
    0.25168 to 0.35168 (+0.10) changes annual tax_lkr by exactly +0.10 * taxable_income.
    """
    cfg = _load_yaml(IN_SCENARIO_PATH)
    base_rows = build_annual_rows(cfg)

    raw_in_pack = _load_yaml(PACKS_ROOT / "in" / "1.0.0.yaml")
    for param in raw_in_pack["parameters"]:
        if param["parameter_id"] == "in.cit.s115baa_effective_rate":
            param["value"] = 0.35168
        if param["parameter_id"] == "in.wht.dividend_nonresident_rate":
            param["value"] = 0.10
    mod_source = InMemoryPackSource([_pack_from_dict(raw_in_pack)])

    monkeypatch.setattr(
        "finance.cashflow_v14_tax.DirectoryPackSource",
        lambda *_a, **_kw: mod_source,
    )
    mod_rows = build_annual_rows(cfg)

    taxed_years = 0
    for base_r, mod_r in zip(base_rows, mod_rows, strict=True):
        ti = float(base_r["taxable_income_lkr"])
        if ti <= 0.0:
            continue
        taxed_years += 1
        assert float(mod_r["taxable_income_lkr"]) == pytest.approx(ti, rel=1e-12)
        expected_delta = 0.10 * ti
        assert float(mod_r["tax_lkr"]) - float(base_r["tax_lkr"]) == pytest.approx(
            expected_delta, rel=1e-12
        )
    assert taxed_years >= 10

    eq_cfg = _build_distribution_config(cfg)
    assert eq_cfg.wht_on_dividends_rate == pytest.approx(0.10)


# ---------------------------------------------------------------------------
# 4. Fail-Closed Negative Controls & Sri Lanka Zero-Drift Regression
# ---------------------------------------------------------------------------


def test_fail_closed_out_of_window_missing_ambiguous_and_hostile_packs(
    tmp_path: Path,
) -> None:
    in_cfg = _load_yaml(IN_SCENARIO_PATH)

    # 1. Operating year before effective_from (2025-04-01) -> NO_VALUE_IN_FORCE
    early_cfg = copy.deepcopy(in_cfg)
    early_cfg["project"]["cod_year"] = 2024
    with pytest.raises(JurisdictionRefusal) as exc_early:
        resolve_direct_tax_from_pack(early_cfg)
    assert exc_early.value.reason is RefusalReason.NO_VALUE_IN_FORCE
    assert "before its first window" in exc_early.value.detail

    # 2. Operating horizon extending past effective_to (2055-04-01) -> NO_VALUE_IN_FORCE
    late_cfg = copy.deepcopy(in_cfg)
    late_cfg["project"]["cod_year"] = 2035  # 25 yrs -> reaches 2059-12-31 >= 2055-04-01
    with pytest.raises(JurisdictionRefusal) as exc_late:
        resolve_direct_tax_from_pack(late_cfg)
    assert exc_late.value.reason is RefusalReason.NO_VALUE_IN_FORCE
    assert "after its last window" in exc_late.value.detail

    # 3. Unknown / missing jurisdiction fails closed in pipeline and validate_parameters
    from finance.cashflow_v14_params import validate_parameters

    unk_cfg = copy.deepcopy(in_cfg)
    unk_cfg["project"]["jurisdiction"] = "Atlantis"  # unregistered negative control
    with pytest.raises(PipelineValidationError, match="unknown_jurisdiction"):
        evaluate_with_overrides(raw_config=unk_cfg)

    unk_no_tax_rate = copy.deepcopy(unk_cfg)
    unk_no_tax_rate["tax"].pop("corporate_tax_rate", None)
    with pytest.raises(ValueError, match="corporate_tax_rate: missing"):
        validate_parameters(unk_no_tax_rate)

    # 4. Ambiguous / duplicate spelling across two registry entries fails closed
    reg_raw = _load_yaml(REPO_ROOT / "conf" / "jurisdiction_scenario_bindings.yaml")
    reg_raw["jurisdictions"][2]["names"].append("IND")  # collides with IN
    with pytest.raises(ValidationError, match="names both"):
        ScenarioBindingRegistry.model_validate_json(json.dumps(reg_raw))

    # 5. Pack schema refuses bankable=True, release_authorized=True, and bad currency
    bad_pack_cases: list[tuple[dict[str, Any], str]] = [
        ({"bankable": True}, "bankable must remain False"),
        ({"release_authorized": True}, "release_authorized must remain False"),
        ({"functional_currency": "india"}, "functional_currency"),
        ({"status": "assured"}, "cannot be 'assured'"),
    ]
    for bad_patch, err_match in bad_pack_cases:
        bad_pack = _load_yaml(PACKS_ROOT / "in" / "1.0.0.yaml")
        bad_pack.update(bad_patch)
        bad_path = tmp_path / f"bad_{next(iter(bad_patch))}.yaml"
        bad_path.write_text(yaml.safe_dump(bad_pack, sort_keys=False), encoding="utf-8")
        with pytest.raises(ValidationError, match=err_match):
            load_pack_file(bad_path)

    # 6. Sri Lanka indirect import levies refuse IN, BD, and NP scenarios (#1882)
    for country in ("India", "Bangladesh", "Nepal"):
        with pytest.raises(ValueError, match="#1841"):
            require_sri_lanka_jurisdiction(
                {"project": {"jurisdiction": country}}, "taxes_indirect"
            )
        with pytest.raises(ValueError, match="#1841"):
            resolve_indirect_taxes(
                {
                    "project": {"jurisdiction": country},
                    "taxes_indirect": {
                        "import_share_pct": 0.5,
                        "cid_pct": 0.0,
                        "pal_pct": 0.05,
                        "sscl_import_pct": 0.025,
                        "vat_capex_pct": 0.18,
                    },
                }
            )

    # 7. Parametric holiday refusal on IN (holiday_years=0 refuses holiday_enabled=True)
    in_regime = get_tax_regime("in_reference_v1")
    with pytest.raises(TaxRegimeError, match="holiday_years=0"):
        in_regime.assess_tax_schedule(
            TaxRegimeInput(
                project_id="in-hol-err",
                taxpayer_entity="SPV-IN",
                currency="INR",
                periods=(_p(2026, 100_000),),
                holiday_enabled=True,
            )
        )
    # And currency mismatch refuses INR input against BD (BDT) or NP (NPR)
    for rid, wrong_ccy in [("bd_reference_v1", "INR"), ("np_reference_v1", "USD")]:
        with pytest.raises(TaxRegimeError, match="currency"):
            get_tax_regime(rid).assess_tax_schedule(
                TaxRegimeInput(
                    project_id="ccy-err",
                    taxpayer_entity="SPV",
                    currency=wrong_ccy,
                    periods=(_p(2026, 100_000),),
                )
            )


def test_sri_lanka_pack_and_lender_case_zero_drift_regression() -> None:
    """Confirm LK 1.0.0 pack and primary Sri Lanka lender case KPIs remain bit-identical."""
    lk_pack = load_registered_pack("LK", "1.0.0")
    assert lk_pack.functional_currency is None
    assert lk_pack.bankable is False
    assert lk_pack.release_authorized is False
    assert len(lk_pack.parameters) == 13

    registry = load_scenario_binding_registry()
    assert [e.jurisdiction_code for e in registry.jurisdictions] == [
        "LK",
        "IN",
        "BD",
        "NP",
        "PK",
        "BT",
        "MV",
        "VN",
        "ID",
        "PH",
    ]

    f5_json = json.loads(
        (REPO_ROOT / "docs" / "finance" / "f5_exit_evidence_1893.json").read_text(
            encoding="utf-8"
        )
    )
    primary_ref = f5_json["gate_1_baseline_canon_invariance"]["references"]["primary"]
    live_kpis = cast(
        dict[str, Any],
        evaluate_with_overrides(LK_LENDER_PATH),
    )
    for metric in (
        "max_debt_usd",
        "min_dscr",
        "project_irr",
        "equity_irr",
        "project_npv",
    ):
        assert live_kpis[metric] == pytest.approx(
            primary_ref[metric], rel=1e-12, abs=1e-12
        )
