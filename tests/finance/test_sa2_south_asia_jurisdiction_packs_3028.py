"""Independent TEST-01 oracles, responsiveness guards, and negative controls for Wave SA-2
South Asia jurisdiction packs (PK, BT, MV) and complete 7-country registry binding (#3028).
"""

from __future__ import annotations

import copy
import hashlib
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
    TaxRegimeMetadata,
    get_tax_regime,
    list_available_tax_regime_ids,
    verify_tax_schedule_result,
)
from finance.wacc_v14 import compute_build_up_wacc

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIOS_DIR = REPO_ROOT / "scenarios"
PK_SCENARIO_PATH = SCENARIOS_DIR / "pakistan_wind_solar_screening.yaml"
BT_SCENARIO_PATH = SCENARIOS_DIR / "bhutan_mini_hydro_screening.yaml"
MV_SCENARIO_PATH = SCENARIOS_DIR / "maldives_solar_bess_screening.yaml"
LK_LENDER_PATH = SCENARIOS_DIR / "dutchbay_lendercase_2025Q4.yaml"

ALL_SOUTH_ASIA_CODES = ["LK", "IN", "BD", "NP", "PK", "BT", "MV"]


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
        evidence_ref=f"sa2-ref-{year}",
    )


def _load_yaml(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _pack_from_dict(data: dict[str, Any]) -> JurisdictionPack:
    return JurisdictionPack.model_validate_json(json.dumps(data, default=str))


def _resign_schedule(payload: dict[str, Any]) -> dict[str, Any]:
    copy_d: dict[str, Any] = json.loads(json.dumps(payload))
    copy_d.pop("schedule_sha256", None)
    raw = json.dumps(
        copy_d,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    copy_d["schedule_sha256"] = hashlib.sha256(raw).hexdigest()
    return copy_d


# ---------------------------------------------------------------------------
# 1. Complete 7-Country South Asia Catalog & Pack Metadata / Bounds Checks
# ---------------------------------------------------------------------------


def test_complete_seven_south_asia_countries_registered_and_loadable() -> None:
    registry = load_scenario_binding_registry()
    assert [
        e.jurisdiction_code for e in registry.jurisdictions[: len(ALL_SOUTH_ASIA_CODES)]
    ] == ALL_SOUTH_ASIA_CODES
    for entry in registry.jurisdictions:
        pack = load_registered_pack(entry.jurisdiction_code, entry.pack_version)
        assert pack.pack_id == entry.pack_id
        assert pack.bankable is False
        assert pack.release_authorized is False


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
            "PK",
            "dutchbay.jurisdiction.pk",
            "PKR",
            date(2025, 7, 1),
            date(2055, 7, 1),
            {
                "tax.corporate_tax_rate": 0.29,
                "tax.loss_carryforward_years": 6,
                "tax.plant_depreciation_years": 7,
                "tax.civil_depreciation_years": 10,
                "tax.wht_on_interest_to_nonresidents": 0.10,
                "tax.wht_on_dividends": 0.15,
            },
        ),
        (
            "BT",
            "dutchbay.jurisdiction.bt",
            "BTN",
            date(2026, 1, 1),
            date(2066, 1, 1),
            {
                "tax.corporate_tax_rate": 0.22,
                "tax.loss_carryforward_years": 5,
                "tax.plant_depreciation_years": 7,
                "tax.civil_depreciation_years": 33,
                "tax.wht_on_interest_to_nonresidents": 0.05,
                "tax.wht_on_dividends": 0.0,
            },
        ),
        (
            "MV",
            "dutchbay.jurisdiction.mv",
            "MVR",
            date(2025, 7, 1),
            date(2055, 7, 1),
            {
                "tax.corporate_tax_rate": 0.15,
                "tax.loss_carryforward_years": 5,
                "tax.plant_depreciation_years": 10,
                "tax.civil_depreciation_years": 25,
                "tax.wht_on_interest_to_nonresidents": 0.10,
                "tax.wht_on_dividends": 0.10,
            },
        ),
    ],
)
def test_sa2_jurisdiction_packs_metadata_windows_and_citations(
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
        assert param.effective_from == window_start
        assert param.effective_to == window_end

    for param in pack.parameters:
        assert param.effective_to == window_end
        if param.parameter_id == "bt.customs.approved_re_capital_inputs_rate":
            assert param.effective_from == date(2026, 5, 15)
        else:
            assert param.effective_from == window_start
        assert param.sources
        for src in param.sources:
            assert src.instrument
            assert src.clause
            assert src.repository_record


@pytest.mark.parametrize(
    ("spelling", "expected_code", "expected_pack_id", "expected_subjects"),
    [
        (
            "PK",
            "PK",
            "dutchbay.jurisdiction.pk",
            {JurisdictionSubject.SUPPLY, JurisdictionSubject.TAX},
        ),
        (
            "Pakistan",
            "PK",
            "dutchbay.jurisdiction.pk",
            {JurisdictionSubject.SUPPLY, JurisdictionSubject.TAX},
        ),
        (
            "pak",
            "PK",
            "dutchbay.jurisdiction.pk",
            {JurisdictionSubject.SUPPLY, JurisdictionSubject.TAX},
        ),
        (
            "Islamic Republic of Pakistan",
            "PK",
            "dutchbay.jurisdiction.pk",
            {JurisdictionSubject.SUPPLY, JurisdictionSubject.TAX},
        ),
        (
            "BT",
            "BT",
            "dutchbay.jurisdiction.bt",
            {
                JurisdictionSubject.CONTRACT,
                JurisdictionSubject.SUPPLY,
                JurisdictionSubject.TAX,
            },
        ),
        (
            "Bhutan",
            "BT",
            "dutchbay.jurisdiction.bt",
            {
                JurisdictionSubject.CONTRACT,
                JurisdictionSubject.SUPPLY,
                JurisdictionSubject.TAX,
            },
        ),
        (
            "btn",
            "BT",
            "dutchbay.jurisdiction.bt",
            {
                JurisdictionSubject.CONTRACT,
                JurisdictionSubject.SUPPLY,
                JurisdictionSubject.TAX,
            },
        ),
        (
            "Kingdom of Bhutan",
            "BT",
            "dutchbay.jurisdiction.bt",
            {
                JurisdictionSubject.CONTRACT,
                JurisdictionSubject.SUPPLY,
                JurisdictionSubject.TAX,
            },
        ),
        (
            "MV",
            "MV",
            "dutchbay.jurisdiction.mv",
            {JurisdictionSubject.SUPPLY, JurisdictionSubject.TAX},
        ),
        (
            "Maldives",
            "MV",
            "dutchbay.jurisdiction.mv",
            {JurisdictionSubject.SUPPLY, JurisdictionSubject.TAX},
        ),
        (
            "mdv",
            "MV",
            "dutchbay.jurisdiction.mv",
            {JurisdictionSubject.SUPPLY, JurisdictionSubject.TAX},
        ),
        (
            "Republic of Maldives",
            "MV",
            "dutchbay.jurisdiction.mv",
            {JurisdictionSubject.SUPPLY, JurisdictionSubject.TAX},
        ),
    ],
)
def test_registry_binds_sa2_spellings_and_resolves_subjects(
    spelling: str,
    expected_code: str,
    expected_pack_id: str,
    expected_subjects: set[JurisdictionSubject],
) -> None:
    cfg = {"project": {"jurisdiction": spelling}}
    entry = scenario_jurisdiction_entry(cfg)
    assert entry.jurisdiction_code == expected_code
    assert entry.pack_id == expected_pack_id
    assert entry.pack_version == "1.0.0"

    bindings = scenario_jurisdiction_bindings(cfg)
    assert {b.subject for b in bindings} == expected_subjects
    for binding in bindings:
        assert binding.support_status is ContractSupportStatus.DECLARED
        assert binding.contract_pack_id == expected_pack_id
    res = resolve(bindings, [date(2027, 12, 31), date(2048, 12, 31)])
    for subj in expected_subjects:
        assert res.subject(subj).disposition is SubjectDisposition.SUPPORTED


# ---------------------------------------------------------------------------
# 2. Exact-Rational TaxRegime Oracles (TEST-01 closed-form derivation)
# ---------------------------------------------------------------------------


def test_pakistan_ito2001_post_cl132_sunset_29pct_cit_15pct_wdv_6yr_loss_oracle() -> (
    None
):
    """Independent TEST-01 closed-form oracle for Pakistan (pk_reference_v1):
    - Post-30-Jun-2021 Cl. 132 sunset: 29% (29/100) CIT from Yr 1 (holiday_years=0)
    - 15% WDV (3/20) plant pool: Yr t dep = Capex * (3/20) * (17/20)^t
    - s. 57(2) 6-year business loss carry-forward expiry
    - s. 152(2) 10% (1/10) foreign-lender interest WHT; s. 150 15% (3/20) dividend & service WHT
    """
    assert {
        "pk_reference_v1",
        "bt_reference_v1",
        "mv_reference_v1",
    } <= set(list_available_tax_regime_ids())

    regime = get_tax_regime("pk_reference_v1")
    assert isinstance(regime, ParametricCorporateTaxRegime)
    meta = regime.metadata
    assert meta.jurisdiction_code == "PK"
    assert meta.functional_currency == "PKR"
    assert meta.assessment_year_start_month == 7
    assert meta.bankable is False
    assert TaxRegimeMetadata.from_canonical_dict(meta.to_canonical_dict()) == meta
    assert regime.statutory_cit_rate == F(29, 100)

    capex = F(100_000_000)
    periods = (
        # Yr 2026: capex=100M -> 15% WDV dep=15M (closing pool=85M);
        # EBITDA=10M, interest=8M -> pre-loss = 10M - 8M - 15M = -13M -> loss pool=13M, CIT=0;
        # WHT: 10% on 8M xborder_int = 800k; 15% on 2M services = 300k.
        _p(
            2026,
            10_000_000,
            interest=8_000_000,
            capex=capex,
            xborder_int=8_000_000,
            services=2_000_000,
        ),
        # Yr 2027: opening pool=85M -> 15% WDV dep = 85M * 3/20 = 12,750,000;
        # EBITDA=50M, interest=7M -> pre-loss = 50M - 7M - 12.75M = 30,250,000;
        # offset 13M carryforward loss -> taxable_income = 17,250,000;
        # exact CIT = 17,250,000 * 29/100 = 5,002,500;
        # Dividend WHT: 15% on 10M = 1,500,000.
        _p(2027, 50_000_000, interest=7_000_000, dividends=10_000_000),
    )
    res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="pk-wind-solar-1",
            taxpayer_entity="SPV-PK",
            currency="PKR",
            periods=periods,
        )
    )
    assert res.bankable is False and res.release_authorized is False
    assert res.hold_union == HOLD_UNION
    assert res.non_reliance_notice == F5_NON_RELIANCE_NOTICE

    r0, r1 = res.annual_rows
    assert r0.tax_depreciation == capex * F(3, 20) == F(15_000_000)
    assert (r0.closing_loss_pool, r0.gross_cit, r0.wht_interest, r0.wht_services) == (
        F(13_000_000),
        F(0),
        F(800_000),
        F(300_000),
    )
    assert r1.tax_depreciation == capex * F(3, 20) * F(17, 20) == F(12_750_000)
    assert (r1.loss_carryforward_used, r1.closing_loss_pool, r1.taxable_income) == (
        F(13_000_000),
        F(0),
        F(17_250_000),
    )
    assert r1.gross_cit == F(17_250_000) * F(29, 100) == F(5_002_500)
    assert r1.wht_dividends == F(1_500_000)
    assert verify_tax_schedule_result(res.to_canonical_dict()) == res

    # Verify s. 57(2) 6-year business loss expiry (2026 loss valid through 2032, expires 2033)
    pk_exp = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="pk-loss-exp",
            taxpayer_entity="SPV-PK",
            currency="PKR",
            periods=(_p(2026, -600_000), *(_p(y, 0) for y in range(2027, 2034))),
        )
    )
    assert pk_exp.annual_rows[6].loss_expired == F(0)  # 2032 (2026 + 6)
    assert pk_exp.annual_rows[7].loss_expired == F(600_000)  # 2033 (2026 + 7)


def test_bhutan_ita2025_22pct_cit_10yr_holiday_30pct_ebitda_indefinite_cap_oracle() -> (
    None
):
    """Independent TEST-01 closed-form oracle for Bhutan (bt_reference_v1):
    - Income Tax Act of Bhutan 2025 unified 22% (11/50) CIT eff. 1 Jan 2026
    - 10-year 0% Renewable Energy Tax Exemption Act holiday + clawback responsiveness
    - 30% EBITDA (3/10) net interest cap with INDEFINITE carry-forward
      (verify disallowed interest from Yr 0 survives > 10 years without expiring and recovers in Yr 12)
    - DRC 15% WDV (3/20) plant pool, 5-year business loss expiry
    - 5% (1/20) non-resident interest & service WHT, 0% inter-corporate dividend WHT
    """
    regime = get_tax_regime("bt_reference_v1")
    meta = regime.metadata
    assert meta.jurisdiction_code == "BT"
    assert meta.functional_currency == "BTN"
    assert meta.assessment_year_start_month == 1
    assert meta.bankable is False
    assert TaxRegimeMetadata.from_canonical_dict(meta.to_canonical_dict()) == meta
    assert regime.statutory_cit_rate == F(11, 50)

    # 1. Prove indefinite disallowed-interest carryforward survives 12 years (beyond 10-yr caps)
    # Yr 2026 (idx 0): EBITDA=10M -> 30% cap=3M; interest=8M -> deductible=3M, disallowed=5M;
    #   profit = 10M - 3M = 7M.
    # Yrs 2027..2037 (idx 1..11): EBITDA=0, interest=0 -> 30% cap=0 -> 5M disallowed interest stays carried!
    # Yr 2038 (idx 12, 12 years later): EBITDA=30M -> 30% cap=9M; current interest=1M + 5M carried = 6M <= 9M
    #   -> full 6M deducted in Yr 2038, taxable_income = 24M, CIT (no holiday) = 24M * 11/50 = 5,280,000!
    indef_periods = (
        _p(
            2026,
            10_000_000,
            interest=8_000_000,
            xborder_int=4_000_000,
            dividends=5_000_000,
            services=1_000_000,
        ),
        *(_p(y, 0) for y in range(2027, 2038)),
        _p(2038, 30_000_000, interest=1_000_000),
    )
    indef_res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="bt-indef-int",
            taxpayer_entity="SPV-BT",
            currency="BTN",
            periods=indef_periods,
            holiday_enabled=False,
        )
    )
    r_2026 = indef_res.annual_rows[0]
    assert (r_2026.deductible_interest, r_2026.disallowed_interest) == (
        F(3_000_000),
        F(5_000_000),
    )
    assert (r_2026.wht_interest, r_2026.wht_dividends, r_2026.wht_services) == (
        F(200_000),
        F(0),
        F(50_000),
    )
    r_2038 = indef_res.annual_rows[12]
    assert (r_2038.deductible_interest, r_2038.disallowed_interest) == (
        F(6_000_000),
        F(0),
    )
    assert r_2038.taxable_income == F(24_000_000)
    assert r_2038.gross_cit == F(24_000_000) * F(11, 50) == F(5_280_000)
    assert verify_tax_schedule_result(indef_res.to_canonical_dict()) == indef_res

    # 2. 10-year RE holiday + 15% WDV geometric depreciation + Year-11 22% CIT + clawback check
    capex = F(60_000_000)
    hol_periods = tuple(
        _p(2028 + i, 20_000_000, capex=capex if i == 0 else 0) for i in range(12)
    )
    hol_res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="bt-hydro-hol",
            taxpayer_entity="SPV-BT",
            currency="BTN",
            periods=hol_periods,
            holiday_enabled=True,
        )
    )
    for idx in range(10):
        row = hol_res.annual_rows[idx]
        assert row.tax_depreciation == capex * F(3, 20) * (F(17, 20) ** idx)
        assert row.applied_cit_rate == F(0)
        assert row.gross_cit == F(0)
    r10 = hol_res.annual_rows[10]
    expected_ti_10 = F(20_000_000) - capex * F(3, 20) * (F(17, 20) ** 10)
    assert r10.applied_cit_rate == F(11, 50)
    assert r10.gross_cit == expected_ti_10 * F(11, 50)

    # Clawback responsiveness if concession breached in year 3 (2030)
    claw_res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="bt-hydro-claw",
            taxpayer_entity="SPV-BT",
            currency="BTN",
            periods=hol_periods[:4],
            holiday_enabled=True,
            holiday_clawback_breach_year=2030,
        )
    )
    expected_relief_yrs_0_1 = (
        (F(20_000_000) - capex * F(3, 20))
        + (F(20_000_000) - capex * F(3, 20) * F(17, 20))
    ) * F(11, 50)
    assert claw_res.annual_rows[2].holiday_clawback_tax == expected_relief_yrs_0_1

    # 3. Verify 5-year business loss carry-forward expiry (2026 loss expires in 2032)
    bt_exp = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="bt-loss-exp",
            taxpayer_entity="SPV-BT",
            currency="BTN",
            periods=(_p(2026, -500_000), *(_p(y, 0) for y in range(2027, 2033))),
        )
    )
    assert bt_exp.annual_rows[5].loss_expired == F(0)  # 2031 (2026 + 5)
    assert bt_exp.annual_rows[6].loss_expired == F(500_000)  # 2032 (2026 + 6)


def test_maldives_law25_2019_15pct_cit_10yr_sl_depreciation_dtl_conservation_and_nrwt_oracle() -> (
    None
):
    """Independent TEST-01 closed-form oracle for Maldives (mv_reference_v1):
    - Law No. 25/2019 s. 7(b) 15% (3/20) CIT (holiday_years=0)
    - MIRA Reg. s. 83 10-year straight-line plant allowance (Capex / 10 in yrs 1..10, 0 thereafter)
    - Exact 20-year deferred-tax temporary-difference conservation (sum(DTL movement) == 0
      when 10-yr tax SL meets 20-yr book SL on identical 40M base)
    - 30% EBITDA (3/10) thin-cap interest limit with 10-year carryforward expiry
    - s. 33 5-year loss carryforward expiry & s. 55 10% (1/10) NRWT across interest/dividends/services
    """
    regime = get_tax_regime("mv_reference_v1")
    meta = regime.metadata
    assert meta.jurisdiction_code == "MV"
    assert meta.functional_currency == "MVR"
    assert meta.assessment_year_start_month == 1
    assert meta.bankable is False
    assert TaxRegimeMetadata.from_canonical_dict(meta.to_canonical_dict()) == meta
    assert regime.statutory_cit_rate == F(3, 20)

    capex = F(40_000_000)
    book_dep_annual = F(2_000_000)  # 20-year straight-line book depreciation
    periods_20 = tuple(
        _p(
            2027 + i,
            10_000_000,
            book_dep=book_dep_annual,
            capex=capex if i == 0 else 0,
            xborder_int=1_500_000 if i == 0 else 0,
            dividends=3_000_000 if i == 5 else 0,
            services=500_000 if i == 0 else 0,
        )
        for i in range(20)
    )
    res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="mv-island-pv-1",
            taxpayer_entity="SPV-MV",
            currency="MVR",
            periods=periods_20,
        )
    )
    # Years 1..10: tax_dep = 4M/yr, TI = 6M/yr, CIT = 6M * 3/20 = 900,000/yr;
    # DTL movement = 15% * (4M - 2M) = +300,000/yr.
    for idx in range(10):
        row = res.annual_rows[idx]
        assert row.tax_depreciation == F(4_000_000)
        assert row.taxable_income == F(6_000_000)
        assert row.gross_cit == F(900_000)
        assert row.deferred_tax_movement == F(300_000)

    # Years 11..20: tax_dep = 0, TI = 10M/yr, CIT = 10M * 3/20 = 1,500,000/yr;
    # DTL movement = 15% * (0 - 2M) = -300,000/yr -> cumulative DTL closes at exact 0!
    for idx in range(10, 20):
        row = res.annual_rows[idx]
        assert row.tax_depreciation == F(0)
        assert row.taxable_income == F(10_000_000)
        assert row.gross_cit == F(1_500_000)
        assert row.deferred_tax_movement == F(-300_000)

    assert sum(r.tax_depreciation for r in res.annual_rows) == capex
    assert sum(r.deferred_tax_movement for r in res.annual_rows) == F(0)
    # Cumulative DTL peaks at +3,000,000 at Yr 10 and reverses to exact 0 at Yr 20
    assert sum(r.deferred_tax_movement for r in res.annual_rows[:10]) == F(3_000_000)
    assert (res.annual_rows[0].wht_interest, res.annual_rows[0].wht_services) == (
        F(150_000),
        F(50_000),
    )
    assert res.annual_rows[5].wht_dividends == F(300_000)
    assert verify_tax_schedule_result(res.to_canonical_dict()) == res

    # Verify 10-year disallowed-interest carryforward expiry on Maldives (2027 disallowed expires after 2037)
    int_exp_periods = (
        _p(2027, 10_000_000, interest=7_000_000),  # cap=3M -> disallowed=4M in 2027
        *(_p(y, 0) for y in range(2028, 2038)),  # 10 years with 0 EBITDA cap
        _p(
            2038, 20_000_000, interest=1_000_000
        ),  # 2038 = 2027 + 11 -> 2027 vintage expired!
    )
    int_exp_res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="mv-int-exp",
            taxpayer_entity="SPV-MV",
            currency="MVR",
            periods=int_exp_periods,
        )
    )
    assert int_exp_res.annual_rows[0].disallowed_interest == F(4_000_000)
    # In 2038 (11 years after 2027), the 4M disallowed interest from 2027 has expired (>10 yrs),
    # so only current 1M interest is deducted!
    assert int_exp_res.annual_rows[-1].deductible_interest == F(1_000_000)
    assert int_exp_res.annual_rows[-1].taxable_income == F(19_000_000)


# ---------------------------------------------------------------------------
# 3. Live v14 Scenario Evaluation & Closed-Form Pack Responsiveness Guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("scenario_path", "expected_code", "expected_cit", "expected_loss_yrs"),
    [
        (PK_SCENARIO_PATH, "PK", 0.29, 6),
        (BT_SCENARIO_PATH, "BT", 0.22, 5),
        (MV_SCENARIO_PATH, "MV", 0.15, 5),
    ],
)
def test_sa2_screening_scenarios_validate_and_evaluate_end_to_end(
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

    if expected_code == "MV":
        # MIRA Reg. s. 83 forbids capitalizing IDC into the depreciable asset base
        assert cfg["tax"]["capitalize_idc_in_depreciable_base"] is False

    wacc = compute_build_up_wacc(cfg, debt_to_value=0.70, cost_of_debt_pretax=0.08)
    assert wacc["tax_rate"] == pytest.approx(expected_cit)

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

    # For Bhutan (10-yr holiday), verify tax_lkr == 0 in years 1..10 and > 0 post-holiday
    if expected_code == "BT":
        rows = full_res["annual_rows"]
        for yr_idx in range(10):
            assert float(rows[yr_idx]["tax_lkr"]) == 0.0
        assert any(float(rows[yr_idx]["tax_lkr"]) > 0.0 for yr_idx in range(10, 30))


def test_maldives_mira_approved_lender_zero_interest_wht_pack_override() -> None:
    """Law No. 25/2019 s. 55 exempts (0% NRWT) interest paid to MIRA-approved foreign banks/NBFIs
    when explicitly declared with provenance in tax.pack_overrides.
    """
    mv_cfg = _load_yaml(MV_SCENARIO_PATH)
    base_tc = TaxConfig.from_yaml(mv_cfg)
    assert base_tc.wht_on_interest_to_nonresidents == pytest.approx(0.10)

    override_cfg = copy.deepcopy(mv_cfg)
    override_cfg["tax"]["pack_overrides"] = {
        "mv.wht.interest_nonresident_rate": {
            "value": 0.0,
            "provenance": "Law No. 25/2019 s. 55 MIRA-approved DFI lender exemption letter (illustrative test)",
        }
    }
    ov_tc = TaxConfig.from_yaml(override_cfg)
    assert ov_tc.wht_on_interest_to_nonresidents == pytest.approx(0.0)
    eq_cfg = _build_distribution_config(override_cfg)
    assert eq_cfg.wht_on_interest_rate == pytest.approx(0.0)
    assert eq_cfg.wht_on_dividends_rate == pytest.approx(0.10)


@pytest.mark.parametrize(
    ("scenario_path", "pack_dir", "cit_param_id", "base_rate", "bumped_rate"),
    [
        (
            PK_SCENARIO_PATH,
            "pk",
            "pk.cit.standard_corporate_rate",
            0.29,
            0.39,
        ),
        (
            BT_SCENARIO_PATH,
            "bt",
            "bt.cit.unified_corporate_rate",
            0.22,
            0.32,
        ),
        (
            MV_SCENARIO_PATH,
            "mv",
            "mv.cit.corporate_rate",
            0.15,
            0.25,
        ),
    ],
)
def test_sa2_pack_cit_perturbation_moves_cashflow_tax_closed_form(
    scenario_path: Path,
    pack_dir: str,
    cit_param_id: str,
    base_rate: float,
    bumped_rate: float,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Responsiveness guard (TEST-01): perturbing each SA-2 pack's CIT rate by +0.10
    changes annual post-holiday tax_lkr by exactly +0.10 * taxable_income_lkr.
    """
    cfg = _load_yaml(scenario_path)
    for field_name in PACK_GOVERNED_TAX_FIELDS:
        cfg["tax"].pop(field_name, None)
    base_rows = build_annual_rows(cfg)

    raw_pack = _load_yaml(PACKS_ROOT / pack_dir / "1.0.0.yaml")
    for param in raw_pack["parameters"]:
        if param["parameter_id"] == cit_param_id:
            assert param["value"] == pytest.approx(base_rate)
            param["value"] = bumped_rate
    mod_source = InMemoryPackSource([_pack_from_dict(raw_pack)])

    monkeypatch.setattr(
        "finance.cashflow_v14_tax.DirectoryPackSource",
        lambda *_a, **_kw: mod_source,
    )
    mod_rows = build_annual_rows(cfg)

    delta_rate = bumped_rate - base_rate
    holiday_years = int(cfg["tax"].get("tax_holiday_years", 0))
    taxed_years = 0
    for idx, (base_r, mod_r) in enumerate(zip(base_rows, mod_rows, strict=True)):
        if idx < holiday_years:
            assert float(base_r["tax_lkr"]) == 0.0
            assert float(mod_r["tax_lkr"]) == 0.0
            continue
        ti = float(base_r["taxable_income_lkr"])
        if ti <= 0.0:
            continue
        taxed_years += 1
        assert float(mod_r["taxable_income_lkr"]) == pytest.approx(ti, rel=1e-12)
        assert float(mod_r["tax_lkr"]) - float(base_r["tax_lkr"]) == pytest.approx(
            delta_rate * ti, rel=1e-12
        )
    assert taxed_years >= 8


# ---------------------------------------------------------------------------
# 4. Fail-Closed Negative Controls, Tamper Checks & Sri Lanka Zero-Drift
# ---------------------------------------------------------------------------


def test_sa2_fail_closed_bounds_tamper_currency_and_governance_guards(
    tmp_path: Path,
) -> None:
    # 1. Bhutan pre-ITA-2025 valuation (cod_year=2025 -> 2025-12-31 < 2026-01-01) fails closed!
    bt_cfg = _load_yaml(BT_SCENARIO_PATH)
    bt_early = copy.deepcopy(bt_cfg)
    bt_early["project"]["cod_year"] = 2025
    with pytest.raises(JurisdictionRefusal) as exc_bt_early:
        resolve_direct_tax_from_pack(bt_early)
    assert exc_bt_early.value.reason is RefusalReason.NO_VALUE_IN_FORCE
    assert "before its first window" in exc_bt_early.value.detail

    # 2. Bhutan post-window valuation (cod_year=2040, 30 yrs -> 2069-12-31 >= 2066-01-01) fails closed!
    bt_late = copy.deepcopy(bt_cfg)
    bt_late["project"]["cod_year"] = 2040
    with pytest.raises(JurisdictionRefusal) as exc_bt_late:
        resolve_direct_tax_from_pack(bt_late)
    assert exc_bt_late.value.reason is RefusalReason.NO_VALUE_IN_FORCE
    assert "after its last window" in exc_bt_late.value.detail

    # 3. Pakistan & Maldives pre-window (2024) and post-window (2036 + 25 yrs) fail closed!
    for path in (PK_SCENARIO_PATH, MV_SCENARIO_PATH):
        sc = _load_yaml(path)
        sc_early = copy.deepcopy(sc)
        sc_early["project"]["cod_year"] = 2024
        with pytest.raises(JurisdictionRefusal) as exc_e:
            resolve_direct_tax_from_pack(sc_early)
        assert exc_e.value.reason is RefusalReason.NO_VALUE_IN_FORCE

        sc_late = copy.deepcopy(sc)
        sc_late["project"]["cod_year"] = 2040
        with pytest.raises(JurisdictionRefusal) as exc_l:
            resolve_direct_tax_from_pack(sc_late)
        assert exc_l.value.reason is RefusalReason.NO_VALUE_IN_FORCE

    # 4. Pack schema refuses bankable=True, release_authorized=True, status='assured', bad currency
    bad_pack_cases: list[tuple[dict[str, Any], str]] = [
        ({"bankable": True}, "bankable must remain False"),
        ({"release_authorized": True}, "release_authorized must remain False"),
        ({"functional_currency": "rupees"}, "functional_currency"),
        ({"status": "assured"}, "cannot be 'assured'"),
    ]
    for pack_dir in ("pk", "bt", "mv"):
        for bad_patch, err_match in bad_pack_cases:
            bad_pack = _load_yaml(PACKS_ROOT / pack_dir / "1.0.0.yaml")
            bad_pack.update(bad_patch)
            bad_path = tmp_path / f"bad_{pack_dir}_{next(iter(bad_patch))}.yaml"
            bad_path.write_text(
                yaml.safe_dump(bad_pack, sort_keys=False), encoding="utf-8"
            )
            with pytest.raises(ValidationError, match=err_match):
                load_pack_file(bad_path)

    # 5. TaxRegime pack refuses holiday_enabled=True when holiday_years=0 (PK & MV)
    for rid, ccy in [("pk_reference_v1", "PKR"), ("mv_reference_v1", "MVR")]:
        with pytest.raises(TaxRegimeError, match="holiday_years=0"):
            get_tax_regime(rid).assess_tax_schedule(
                TaxRegimeInput(
                    project_id="hol-refusal",
                    taxpayer_entity="SPV",
                    currency=ccy,
                    periods=(_p(2027, 100_000),),
                    holiday_enabled=True,
                )
            )

    # 6. Cross-currency mismatch refusal across PK (PKR), BT (BTN), MV (MVR)
    for rid, wrong_ccy in [
        ("pk_reference_v1", "USD"),
        ("bt_reference_v1", "INR"),
        ("mv_reference_v1", "USD"),
    ]:
        with pytest.raises(TaxRegimeError, match="currency"):
            get_tax_regime(rid).assess_tax_schedule(
                TaxRegimeInput(
                    project_id="ccy-mismatch",
                    taxpayer_entity="SPV",
                    currency=wrong_ccy,
                    periods=(_p(2027, 100_000),),
                )
            )

    # 7. Tampered TaxScheduleResult SHA-256 and re-signed bankable=True refusal
    pk_res = get_tax_regime("pk_reference_v1").assess_tax_schedule(
        TaxRegimeInput(
            project_id="pk-tamper",
            taxpayer_entity="SPV-PK",
            currency="PKR",
            periods=(_p(2027, 1_000_000),),
        )
    )
    tampered_sha = pk_res.to_canonical_dict()
    tampered_sha["project_id"] = "pk-tampered-id"
    with pytest.raises(TaxRegimeError, match="schedule_sha256"):
        verify_tax_schedule_result(tampered_sha)

    tampered_total = pk_res.to_canonical_dict()
    tampered_total["total_gross_cit"] = "0"
    with pytest.raises(TaxRegimeError, match="disagrees with annual_rows sum"):
        verify_tax_schedule_result(tampered_total)

    resigned_bankable = pk_res.to_canonical_dict()
    resigned_bankable["bankable"] = True
    resigned_bankable = _resign_schedule(resigned_bankable)
    with pytest.raises(TaxRegimeError, match="bankable"):
        verify_tax_schedule_result(resigned_bankable)

    # 8. Sri Lanka indirect import levies refuse Pakistan, Bhutan, and Maldives (#1882)
    for country in ("Pakistan", "Bhutan", "Maldives"):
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

    # 9. Unregistered jurisdiction still fails closed
    unk = copy.deepcopy(bt_cfg)
    unk["project"]["jurisdiction"] = "Afghanistan"
    with pytest.raises(PipelineValidationError, match="unknown_jurisdiction"):
        evaluate_with_overrides(raw_config=unk)


def test_sri_lanka_lender_case_zero_drift_after_full_south_asia_expansion() -> None:
    """Confirm LK 1.0.0 pack and primary Sri Lanka lender case KPIs remain bit-identical."""
    lk_pack = load_registered_pack("LK", "1.0.0")
    assert lk_pack.functional_currency is None
    assert lk_pack.bankable is False
    assert lk_pack.release_authorized is False
    assert len(lk_pack.parameters) == 13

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
    assert live_kpis["max_debt_usd"] == pytest.approx(
        primary_ref["max_debt_usd"], rel=1e-12, abs=1e-12
    )
    assert live_kpis["min_dscr"] == pytest.approx(
        primary_ref["min_dscr"], rel=1e-12, abs=1e-12
    )
    assert live_kpis["project_irr"] == pytest.approx(
        primary_ref["project_irr"], rel=1e-12, abs=1e-12
    )
    assert live_kpis["equity_irr"] == pytest.approx(
        primary_ref["equity_irr"], rel=1e-12, abs=1e-12
    )
    assert live_kpis["project_npv"] == pytest.approx(
        primary_ref["project_npv"], rel=1e-12, abs=1e-12
    )
