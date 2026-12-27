"""Independent TEST-01 oracles & integration tests for reference tax packs (#2633)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from fractions import Fraction as F
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

import analytics.sensitivity.tax as tax_sens
from analytics.contracts_v14 import ParameterRangeConfig
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.run_manifest import config_sha256
from app.reports.feasibility_contract_projection_emit import (
    FeasibilityContractProjection,
    FeasibilityContractProjectionError,
    build_feasibility_contract_projection,
    verify_feasibility_contract_projection,
)
from finance.lk_statutory_ledger import TaxAsset
from finance.tax_regime_registry import (
    DEFAULT_REGIMES_DIR,
    AnnualBookAndTaxPeriodInput,
    ParametricCorporateTaxRegime,
    TaxRegime,
    TaxRegimeError,
    TaxRegimeInput,
    TaxRegimeMetadata,
    get_tax_regime,
    list_available_tax_regime_ids,
    load_tax_regime_metadata,
    tax_regime_input_from_dict,
    verify_tax_schedule_result,
)


def _p(
    year: int,
    ebitda: F | int,
    *,
    book_dep: F | int = 0,
    interest: F | int = 0,
    capex: F | int = 0,
    mwh: F | int = 0,
    cpi: F | None = None,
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
        generation_mwh=F(mwh),
        cpi_index=cpi,
        cross_border_interest_paid=F(xborder_int),
        dividends_declared=F(dividends),
        cross_border_service_fees=F(services),
        evidence_ref=f"ref-{year}",
    )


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


def _synthetic_manifest(cfg: dict[str, Any]) -> dict[str, Any]:
    return {
        "config_sha256": config_sha256(cfg),
        "engine_version": "15.39.0",
        "git_sha": "b" * 40,
        "generated_at": "2026-12-21T00:00:00Z",
        "manifest_schema_version": "1.0",
        "validation_mode": "strict",
        "seed": None,
    }


def _write_param_pack(tmp_path: Path, regime_id: str, mutate: Any = None) -> Path:
    src = DEFAULT_REGIMES_DIR / "us_ira_ptc_itc_reference_v1.yaml"
    doc = yaml.safe_load(src.read_text(encoding="utf-8"))
    doc["regime_id"] = regime_id
    if mutate is not None:
        mutate(doc)
    out = tmp_path / f"{regime_id}.yaml"
    out.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return out


def test_all_five_packs_catalog_metadata_and_governance() -> None:
    ids = list_available_tax_regime_ids()
    assert {
        "lk_ird_2026",
        "gcc_reference_v1",
        "uk_eu_atad_reference_v1",
        "latam_wht_reference_v1",
        "us_ira_ptc_itc_reference_v1",
    } <= set(ids)
    for rid in ids:
        regime = get_tax_regime(rid)
        assert isinstance(regime, TaxRegime)
        meta = regime.metadata
        assert meta.assurance_status == "as_recorded_reference"
        assert meta.bankable is False
        assert TaxRegimeMetadata.from_canonical_dict(meta.to_canonical_dict()) == meta
        if rid != "lk_ird_2026":
            assert isinstance(regime, ParametricCorporateTaxRegime)
            assert meta.parametric_rules is not None
            assert regime.statutory_cit_rate == meta.parametric_rules.statutory_cit_rate


def test_gcc_free_zone_holiday_and_clawback_oracle() -> None:
    """TEST-01 oracle: 0% free-zone holiday yrs 1-2, 9% clawback in breach yr 3 + 75% loss cap."""
    regime = get_tax_regime("gcc_reference_v1")
    periods = (
        _p(2026, 1_000_000, capex=1_000_000),  # dep=100k, TI=900k -> hol tax=0
        _p(2027, 600_000),  # dep=100k, TI=500k -> hol tax=0; relief=(900k+500k)*9%=126k
        _p(2028, 300_000),  # breach yr: dep=100k, TI=200k -> 18k + 126k clawback = 144k
        _p(2029, 0),  # dep=100k -> loss created = 100k
        _p(
            2030, 180_000
        ),  # dep=100k, profit=80k -> 75% loss cap=60k -> TI=20k, tax=1,800
    )
    tax_in = TaxRegimeInput(
        project_id="gcc-1",
        taxpayer_entity="FZCO-1",
        currency="USD",
        periods=periods,
        holiday_enabled=True,
        holiday_clawback_breach_year=2028,
    )
    res = regime.assess_tax_schedule(tax_in)
    assert res.bankable is False and res.release_authorized is False
    assert res.hold_union == HOLD_UNION
    assert res.non_reliance_notice == F5_NON_RELIANCE_NOTICE

    r0, r1, r2, r3, r4 = res.annual_rows
    assert (r0.applied_cit_rate, r0.gross_cit, r0.holiday_clawback_tax) == (
        F(0),
        F(0),
        F(0),
    )
    assert (r1.applied_cit_rate, r1.gross_cit, r1.holiday_clawback_tax) == (
        F(0),
        F(0),
        F(0),
    )
    assert r2.applied_cit_rate == F(9, 100)
    assert r2.holiday_clawback_tax == F(126_000)
    assert r2.gross_cit == F(144_000)
    assert (r3.closing_loss_pool, r3.taxable_income) == (F(100_000), F(0))
    assert (r4.loss_carryforward_used, r4.closing_loss_pool, r4.taxable_income) == (
        F(60_000),
        F(40_000),
        F(20_000),
    )
    assert r4.gross_cit == F(1_800)
    assert (
        verify_tax_schedule_result(json.loads(json.dumps(res.to_canonical_dict())))
        == res
    )

    # Without breach, years 1-3 remain at 0% holiday CIT.
    no_breach = regime.assess_tax_schedule(
        replace(tax_in, holiday_clawback_breach_year=None)
    )
    assert no_breach.annual_rows[2].gross_cit == F(0)
    assert no_breach.annual_rows[2].holiday_clawback_tax == F(0)


def test_uk_eu_atad_interest_barrier_db_pool_and_loss_cap_oracle() -> None:
    """TEST-01 oracle: 18% WDA pool, 30% EBITDA barrier w/ FIFO recovery, 5M + 50% loss cap."""
    regime = get_tax_regime("uk_eu_atad_reference_v1")
    periods = (
        # Yr 0: capex=10M -> WDA=1.8M; EBITDA=1M -> barrier=300k; int=500k -> denied=200k;
        #       pre=1M-300k-1.8M=-1.1M loss; closing loss=1.1M, int_pool=200k
        _p(2026, 1_000_000, interest=500_000, capex=10_000_000),
        # Yr 1: pool=8.2M -> WDA=1.476M; EBITDA=10M -> barrier=3M; int=500k -> prior=200k recovered;
        #       pre=10M-700k-1.476M=7.824M; loss=1.1M <= 5M allowance -> fully used -> TI=6.724M
        _p(2027, 10_000_000, interest=500_000),
        # Yr 2: pool=8.2M*0.82=6.724M -> WDA=1.21032M; closing pool=5,513,680
        _p(2028, -20_000_000),
        # Yr 3: pool=5,513,680 -> WDA=992,462.40 (4962312/5); EBITDA=11M+WDA -> profit=11M
        #       max_offset = 5M + 50%*(11M - 5M) = 8M -> TI=3M, tax=750k
        _p(2029, F(11_000_000) + F(4_962_312, 5)),
    )
    res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="atad-1",
            taxpayer_entity="SPV-EU",
            currency="EUR",
            periods=periods,
        )
    )
    r0, r1, r2, r3 = res.annual_rows
    assert (r0.tax_depreciation, r0.deductible_interest, r0.disallowed_interest) == (
        F(1_800_000),
        F(300_000),
        F(200_000),
    )
    assert r0.closing_loss_pool == F(1_100_000)
    assert (r1.tax_depreciation, r1.deductible_interest, r1.disallowed_interest) == (
        F(1_476_000),
        F(700_000),
        F(0),
    )
    assert r1.taxable_income == F(6_724_000)
    assert r1.gross_cit == F(1_681_000)
    assert r2.tax_depreciation == F(1_210_320)
    assert r2.closing_loss_pool == F(21_210_320)
    assert r3.tax_depreciation == F(4_962_312, 5)
    assert r3.loss_carryforward_used == F(8_000_000)
    assert r3.taxable_income == F(3_000_000)
    assert r3.gross_cit == F(750_000)
    assert verify_tax_schedule_result(res.to_canonical_dict()) == res


def test_latam_wht_gross_up_and_capex_levy_oracle() -> None:
    """TEST-01 oracle: exact (P_net + WHT)*(1-r) == P_net across int/div/svc + 5% capex levy."""
    regime = get_tax_regime("latam_wht_reference_v1")
    net_int = F(170_000)  # r=15/100 -> WHT = 170k*0.15/0.85 = 30,000 exact
    net_div = F(90_000)  # r=10/100 -> WHT = 90k*0.10/0.90 = 10,000 exact
    net_svc = F(80_000)  # r=20/100 -> WHT = 80k*0.20/0.80 = 20,000 exact
    capex = F(1_000_000)
    res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="latam-1",
            taxpayer_entity="SPV-LA",
            currency="USD",
            periods=(
                _p(
                    2026,
                    500_000,
                    capex=capex,
                    xborder_int=net_int,
                    dividends=net_div,
                    services=net_svc,
                ),
            ),
        )
    )
    r0 = res.annual_rows[0]
    assert (r0.wht_interest, r0.wht_dividends, r0.wht_services) == (
        F(30_000),
        F(10_000),
        F(20_000),
    )
    assert (net_int + r0.wht_interest) * (1 - F(15, 100)) == net_int
    assert (net_div + r0.wht_dividends) * (1 - F(10, 100)) == net_div
    assert (net_svc + r0.wht_services) * (1 - F(20, 100)) == net_svc
    assert r0.indirect_tax_non_recoverable == F(50_000)
    assert res.total_wht_services == F(20_000)
    # 5% non-recoverable capex levy (50k) capitalizes into 1,050k basis -> dep=105k,
    # TI=395k, CIT=118.5k, total outflow = 118.5k+30k+10k+20k+50k = 228.5k
    assert r0.tax_depreciation == F(105_000)
    assert r0.gross_cit == F(118_500)
    assert r0.total_tax_and_levy_cash_outflow == F(228_500)
    assert verify_tax_schedule_result(res.to_canonical_dict()) == res

    # Verify finite 10-year loss expiry in LATAM (2026 loss expires in 2037)
    exp_res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="latam-exp",
            taxpayer_entity="SPV-LA",
            currency="USD",
            periods=(_p(2026, -100), *(_p(y, 0) for y in range(2027, 2038))),
        )
    )
    assert exp_res.annual_rows[10].loss_expired == F(0)
    assert exp_res.annual_rows[11].loss_expired == F(100)


def test_us_ira_itc_macrs_ptc_monetization_and_mutual_exclusion() -> None:
    """TEST-01 oracle: MACRS 5-yr half-year, ITC 50% basis reduction, §45Y PTC CPI & §6417/§6418."""
    regime = get_tax_regime("us_ira_ptc_itc_reference_v1")
    capex = F(100_000_000)

    # Case A: ITC election + transferable monetization (93/100) -> 85% MACRS basis, negative cash tax
    itc_periods = tuple(
        _p(2026 + i, 10_000_000 if i > 0 else 0, capex=capex if i == 0 else 0)
        for i in range(6)
    )
    itc_res = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="us-itc",
            taxpayer_entity="SPV-US",
            currency="USD",
            periods=itc_periods,
            credit_election="itc",
        )
    )
    macrs_pct = (F(1, 5), F(8, 25), F(24, 125), F(72, 625), F(72, 625), F(36, 625))
    assert sum(macrs_pct, F(0)) == F(1)
    expected_basis = capex * (1 - F(1, 2) * F(3, 10))  # 85M
    actual_deps = tuple(r.tax_depreciation for r in itc_res.annual_rows)
    assert actual_deps == tuple(expected_basis * pct for pct in macrs_pct)
    assert sum(actual_deps, F(0)) == expected_basis
    # Yr 0: CIT=0, earned ITC=30M, transferable cash=30M*0.93=27.9M -> cash_tax=-27.9M
    assert itc_res.annual_rows[0].gross_cit == F(0)
    assert itc_res.annual_rows[0].tax_credits_applied == F(27_900_000)
    assert itc_res.annual_rows[0].cash_tax_payable == F(-27_900_000)
    assert itc_res.total_cash_tax_payable < 0
    assert verify_tax_schedule_result(itc_res.to_canonical_dict()) == itc_res

    # Case B: PTC election (10-yr CPI-indexed window; 0 in yr 11) + full 100% MACRS basis
    ptc_periods = tuple(
        _p(
            2026 + i,
            20_000_000,
            capex=capex if i == 0 else 0,
            mwh=100_000,
            cpi=F(100 + 2 * i),
        )
        for i in range(11)
    )
    ptc_offset = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="us-ptc-off",
            taxpayer_entity="SPV-US",
            currency="USD",
            periods=ptc_periods,
            credit_election="ptc",
            credit_monetization_override="offset_only",
            base_cpi_index=F(100),
        )
    )
    assert ptc_offset.annual_rows[0].tax_depreciation == capex * F(1, 5)
    # Yr 0: EBITDA=20M, dep=20M -> TI=0, CIT=0; PTC=100k*27.50=2.75M carried forward
    assert ptc_offset.annual_rows[0].closing_credit_carryforward_pool == F(2_750_000)
    # Yr 1: CPI=102/100 -> PTC=100k*27.50*1.02 = 2,805,000
    assert ptc_offset.annual_rows[1].closing_credit_carryforward_pool == F(5_555_000)
    # Yr 10 (11th year): PTC window expired -> no new credit earned
    ptc_direct = regime.assess_tax_schedule(
        TaxRegimeInput(
            project_id="us-ptc-dp",
            taxpayer_entity="SPV-US",
            currency="USD",
            periods=ptc_periods,
            credit_election="ptc",
            credit_monetization_override="direct_pay_refundable",
            base_cpi_index=F(100),
        )
    )
    assert ptc_direct.annual_rows[0].tax_credits_applied == F(2_750_000)
    assert ptc_direct.annual_rows[0].cash_tax_payable == F(-2_750_000)
    assert ptc_direct.annual_rows[10].tax_credits_applied == F(0)
    assert verify_tax_schedule_result(ptc_offset.to_canonical_dict()) == ptc_offset
    assert verify_tax_schedule_result(ptc_direct.to_canonical_dict()) == ptc_direct

    # Case C: Mutual-exclusion refusals (PTC + ITC)
    with pytest.raises(TaxRegimeError, match="mutually exclusive"):
        TaxRegimeInput(
            project_id="bad",
            taxpayer_entity="e",
            currency="USD",
            periods=(_p(2026, 100),),
            credit_election="both",  # type: ignore[arg-type]
        )
    bad_credit_reqs: list[dict[str, Any]] = [
        {"claim_ptc": True, "claim_itc": True},
        {"credit_election": "both"},
        {"credit_election": "itc", "claim_ptc": True},
    ]
    for bad_req in bad_credit_reqs:
        with pytest.raises(TaxRegimeError, match="mutually exclusive"):
            tax_regime_input_from_dict(
                {
                    "project_id": "bad",
                    "taxpayer_entity": "e",
                    "currency": "USD",
                    "periods": [
                        {
                            "year": 2026,
                            "ebitda": "100",
                            "interest_expense": "0",
                            "debt_instrument_value": "0",
                            "issued_capital_and_reserves": "0",
                            "evidence_ref": "e",
                        }
                    ],
                    **bad_req,
                }
            )
    # Half-specified CPI fails closed
    with pytest.raises(TaxRegimeError, match="base_cpi_index"):
        regime.assess_tax_schedule(
            TaxRegimeInput(
                project_id="bad-cpi",
                taxpayer_entity="e",
                currency="USD",
                periods=(_p(2026, 100, mwh=10),),
                credit_election="ptc",
                base_cpi_index=F(100),
            )
        )


def test_parametric_validation_tamper_and_sensitivity_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ParametricTaxRules invalid configurations
    base_rules = load_tax_regime_metadata(
        "us_ira_ptc_itc_reference_v1"
    ).parametric_rules
    assert base_rules is not None
    bad_mutations: list[tuple[dict[str, Any], str]] = [
        ({"statutory_cit_rate": F(1)}, "statutory_cit_rate"),
        ({"holiday_cit_rate": F(1)}, "holiday_cit_rate"),
        ({"holiday_years": -1}, "holiday_years"),
        ({"ebitda_interest_cap_fraction": F(0)}, "ebitda_interest_cap_fraction"),
        ({"disallowed_interest_carryforward_years": -1}, "disallowed_interest"),
        (
            {
                "depreciation_method": "straight_line",
                "straight_line_life_years": 0,
                "depreciation_table_fractions": None,
            },
            "straight_line_life_years",
        ),
        (
            {
                "depreciation_method": "straight_line",
                "straight_line_life_years": 5,
            },
            "forbids",
        ),
        (
            {
                "depreciation_method": "declining_balance_pool",
                "writing_down_rate": F(0),
                "depreciation_table_fractions": None,
            },
            "writing_down_rate",
        ),
        (
            {
                "depreciation_method": "declining_balance_pool",
                "writing_down_rate": F(1, 5),
                "straight_line_life_years": 5,
                "depreciation_table_fractions": None,
            },
            "forbids",
        ),
        (
            {"straight_line_life_years": 5},
            "forbids",
        ),
        (
            {"depreciation_table_fractions": (F(1, 2), F(1, 4))},
            "sum exactly to 1",
        ),
        (
            {"depreciation_method": "bogus"},
            "depreciation_method",
        ),
        ({"loss_carryforward_years": -1}, "loss_carryforward_years"),
        (
            {"loss_offset_cap_fraction_above_allowance": F(2)},
            "loss_offset_cap_fraction_above_allowance",
        ),
        (
            {"indirect_non_recoverable_levy_rate_on_capex": F(1)},
            "indirect_non_recoverable_levy_rate_on_capex",
        ),
        ({"ptc_window_years": -1}, "ptc_window_years"),
        ({"itc_rate": F(1)}, "itc_rate"),
        (
            {"itc_depreciable_basis_reduction_fraction": F(2)},
            "itc_depreciable_basis_reduction_fraction",
        ),
        ({"credit_monetization_mode": "bogus"}, "credit_monetization_mode"),
        (
            {"transferability_price_per_credit_unit": F(0)},
            "transferability_price_per_credit_unit",
        ),
        ({"credit_carryforward_years": -1}, "credit_carryforward_years"),
    ]
    for kw, match in bad_mutations:
        with pytest.raises(TaxRegimeError, match=match):
            replace(base_rules, **kw)

    # Gross-up with WHT rate == 1 refused on metadata
    bad_wht = _write_param_pack(
        tmp_path,
        "bad_grossup",
        mutate=lambda d: (
            d["parametric_rules"].update(wht_gross_up_enabled=True),
            d["wht_rates"].update(service_wht_rate="1"),
        ),
    )
    with pytest.raises(TaxRegimeError, match="strictly below 1"):
        load_tax_regime_metadata(bad_wht)

    # LK metadata forbids parametric_rules; parametric requires it
    lk_meta = load_tax_regime_metadata("lk_ird_2026")
    with pytest.raises(TaxRegimeError, match="must not define parametric_rules"):
        replace(lk_meta, parametric_rules=base_rules)
    us_meta = load_tax_regime_metadata("us_ira_ptc_itc_reference_v1")
    with pytest.raises(TaxRegimeError, match="requires parametric_rules"):
        replace(us_meta, parametric_rules=None)

    # Parametric request validation refusals
    gcc = get_tax_regime("gcc_reference_v1")
    with pytest.raises(TaxRegimeError, match="does not enable tax credits"):
        gcc.assess_tax_schedule(
            TaxRegimeInput(
                project_id="p",
                taxpayer_entity="e",
                currency="USD",
                periods=(_p(2026, 100),),
                credit_election="ptc",
            )
        )
    with pytest.raises(TaxRegimeError, match="credit_monetization_override"):
        gcc.assess_tax_schedule(
            TaxRegimeInput(
                project_id="p",
                taxpayer_entity="e",
                currency="USD",
                periods=(_p(2026, 100),),
                credit_monetization_override="direct_pay_refundable",
            )
        )
    with pytest.raises(TaxRegimeError, match="LK-specific inputs"):
        gcc.assess_tax_schedule(
            TaxRegimeInput(
                project_id="p",
                taxpayer_entity="e",
                currency="USD",
                periods=(_p(2026, 100),),
                lk_assets=(TaxAsset("a", 3, F(10), 2026, "c", "o"),),
            )
        )
    with pytest.raises(TaxRegimeError, match="requires holiday_enabled=True"):
        gcc.assess_tax_schedule(
            TaxRegimeInput(
                project_id="p",
                taxpayer_entity="e",
                currency="USD",
                periods=(_p(2026, 100),),
                holiday_clawback_breach_year=2026,
            )
        )
    with pytest.raises(TaxRegimeError, match="outside input periods"):
        gcc.assess_tax_schedule(
            TaxRegimeInput(
                project_id="p",
                taxpayer_entity="e",
                currency="USD",
                periods=(_p(2026, 100),),
                holiday_enabled=True,
                holiday_clawback_breach_year=2030,
            )
        )
    latam = get_tax_regime("latam_wht_reference_v1")
    with pytest.raises(TaxRegimeError, match="holiday_years=0"):
        latam.assess_tax_schedule(
            TaxRegimeInput(
                project_id="p",
                taxpayer_entity="e",
                currency="USD",
                periods=(_p(2026, 100),),
                holiday_enabled=True,
            )
        )

    # Re-signed parametric tamper checks
    gcc_base = gcc.assess_tax_schedule(
        TaxRegimeInput(
            project_id="t",
            taxpayer_entity="e",
            currency="USD",
            periods=(_p(2026, -100), _p(2027, 100)),
        )
    ).to_canonical_dict()
    tamper_list: list[tuple[Any, str]] = [
        (
            lambda d: d.update(statutory_cit_rate="1/2"),
            "disagrees with parametric_rules",
        ),
        (
            lambda d: d["annual_rows"][0].update(applied_cit_rate="1/2"),
            "not permitted by parametric_rules",
        ),
        (
            lambda d: d["annual_rows"][0].update(
                applied_cit_rate="0",
                holiday_clawback_tax="10",
                gross_cit="10",
                cash_tax_payable="10",
                total_tax_and_levy_cash_outflow="10",
            )
            or d.update(
                total_gross_cit="10",
                total_cash_tax_payable="10",
                total_tax_and_levy_cash_outflow="10",
            ),
            "requires statutory_cit_rate",
        ),
        (
            lambda d: d["annual_rows"][1].update(
                loss_carryforward_used="100",
                taxable_income="0",
                gross_cit="0",
                cash_tax_payable="0",
                total_tax_and_levy_cash_outflow="0",
            ),
            "exceeds statutory loss cap",
        ),
        (
            lambda d: d["annual_rows"][1].update(
                tax_credits_applied="5",
                cash_tax_payable=str(F(d["annual_rows"][1]["gross_cit"]) - 5),
            ),
            "tax credits not enabled",
        ),
    ]
    for mut, match in tamper_list:
        bad_d = json.loads(json.dumps(gcc_base))
        mut(bad_d)
        with pytest.raises(TaxRegimeError, match=match):
            verify_tax_schedule_result(_resign_schedule(bad_d))

    # LK sensitivity hook across all 4 new reference packs
    captured: list[float] = []
    monkeypatch.setattr(
        tax_sens,
        "build_one_way_sensitivity_suite",
        lambda **kw: captured.append(kw["base_config"]["tax"]["corporate_tax_rate"]),
    )
    for rid, expected_rate in [
        ("gcc_reference_v1", 0.09),
        ("uk_eu_atad_reference_v1", 0.25),
        ("latam_wht_reference_v1", 0.30),
        ("us_ira_ptc_itc_reference_v1", 0.21),
    ]:
        tax_sens.run_tax_one_way(
            base_config={},
            parameter=ParameterRangeConfig(
                variable_name="tax.corporate_tax_rate",
                base_value=expected_rate,
                low_pct=-10.0,
                high_pct=10.0,
                points=3,
                label="cit",
            ),
            cfg=tax_sens.TaxSensitivityConfig(tax_regime_id=rid),
        )
        assert captured[-1] == pytest.approx(expected_rate)


def test_feasibility_contract_projection_tax_regime_wiring() -> None:
    # Mode 1: derived from pipeline_annual_rows (US IRA ITC + transferable)
    cfg_derived: dict[str, Any] = {
        "project": {"name": "proj-2633", "cod_year": 2026},
        "tax_regime_projection": {
            "enabled": True,
            "regime_id": "us_ira_ptc_itc_reference_v1",
            "source": "pipeline_annual_rows",
            "credit_election": "itc",
            "initial_capex_addition": "10000000",
        },
    }
    res_derived: dict[str, Any] = {
        "run_manifest": _synthetic_manifest(cfg_derived),
        "annual_rows": [
            {"ebitda_usd": 0.0, "interest_expense_usd": 0.0, "depreciation_usd": 0.0},
            {
                "ebitda_usd": 5_000_000.0,
                "interest_expense_usd": 500_000.0,
                "depreciation_usd": 1_000_000.0,
                "net_energy_mwh": 100_000.0,
            },
        ],
    }
    proj = build_feasibility_contract_projection(res_derived, cfg_derived)
    assert proj.tax_regime_schedule is not None
    sched = verify_tax_schedule_result(proj.tax_regime_schedule)
    # ITC = 3M * 0.93 = 2.79M cash credit in Yr 0
    assert sched.annual_rows[0].cash_tax_payable == F(-2_790_000)
    assert verify_feasibility_contract_projection(proj.model_dump(mode="json")) == proj

    # Tampered embedded tax_regime_schedule fails closed in both Pydantic & verifier
    tampered = proj.model_dump(mode="json")
    tampered["tax_regime_schedule"]["total_gross_cit"] = "999999999"
    with pytest.raises(ValidationError, match="invalid tax_regime_schedule"):
        FeasibilityContractProjection.model_validate(tampered)
    with pytest.raises(FeasibilityContractProjectionError, match="invalid"):
        verify_feasibility_contract_projection(tampered)

    # Mode 2: explicit tax_input mapping (GCC)
    cfg_explicit: dict[str, Any] = {
        "tax_regime_projection": {
            "enabled": True,
            "regime_id": "gcc_reference_v1",
            "tax_input": {
                "project_id": "gcc-proj",
                "taxpayer_entity": "FZCO",
                "currency": "USD",
                "holiday_enabled": True,
                "periods": [
                    {
                        "year": 2026,
                        "ebitda": "1000000",
                        "interest_expense": "0",
                        "debt_instrument_value": "0",
                        "issued_capital_and_reserves": "0",
                        "evidence_ref": "ev-0",
                    }
                ],
            },
        }
    }
    proj_exp = build_feasibility_contract_projection(
        {"run_manifest": _synthetic_manifest(cfg_explicit)}, cfg_explicit
    )
    assert proj_exp.tax_regime_schedule is not None
    assert proj_exp.tax_regime_schedule["total_gross_cit"] == "0"

    # Disabled & invalid configurations
    cfg_off: dict[str, Any] = {"tax_regime_projection": {"enabled": False}}
    assert (
        build_feasibility_contract_projection(
            {"run_manifest": _synthetic_manifest(cfg_off)}, cfg_off
        ).tax_regime_schedule
        is None
    )
    for bad_block, match in [
        ("bad", "must be a mapping"),
        ({"enabled": True, "rogue": 1}, "unknown"),
        ({"enabled": "yes"}, "strict bool"),
        ({"enabled": True, "regime_id": "nope"}, "failed to load"),
        (
            {
                "enabled": True,
                "regime_id": "gcc_reference_v1",
                "tax_input": {},
                "source": "pipeline_annual_rows",
            },
            "cannot combine",
        ),
        (
            {
                "enabled": True,
                "regime_id": "gcc_reference_v1",
                "tax_input": "bad",
            },
            "must be a mapping",
        ),
        (
            {
                "enabled": True,
                "regime_id": "gcc_reference_v1",
                "source": "other",
            },
            "unsupported",
        ),
        (
            {
                "enabled": True,
                "regime_id": "gcc_reference_v1",
                "source": "pipeline_annual_rows",
            },
            "non-empty list",
        ),
        (
            {
                "enabled": True,
                "regime_id": "gcc_reference_v1",
                "tax_input": {"bad": 1},
            },
            "invalid tax_regime_projection.tax_input",
        ),
    ]:
        bad_cfg: dict[str, Any] = {"tax_regime_projection": bad_block}
        with pytest.raises(FeasibilityContractProjectionError, match=match):
            build_feasibility_contract_projection(
                {"run_manifest": _synthetic_manifest(bad_cfg)}, bad_cfg
            )

    # Projection helper branches: _to_exact_fraction + start_year/missing-ebitda/failure
    from app.reports.feasibility_contract_projection_emit import _to_exact_fraction

    assert _to_exact_fraction(F(1, 3), "x") == F(1, 3)
    assert _to_exact_fraction(5, "x") == F(5)
    assert _to_exact_fraction("2/7", "x") == F(2, 7)
    for bad_num in (float("nan"), "not-a-num", True):
        with pytest.raises(FeasibilityContractProjectionError):
            _to_exact_fraction(bad_num, "x")

    # Explicit start_year & row year & error branches
    cfg_start: dict[str, Any] = {
        "tax_regime_projection": {
            "enabled": True,
            "regime_id": "gcc_reference_v1",
            "source": "pipeline_annual_rows",
            "start_year": 2028,
        }
    }
    p_start = build_feasibility_contract_projection(
        {
            "run_manifest": _synthetic_manifest(cfg_start),
            "annual_rows": [{"ebitda_usd": 100.0}],
        },
        cfg_start,
    )
    assert p_start.tax_regime_schedule is not None
    assert p_start.tax_regime_schedule["annual_rows"][0]["year"] == 2028

    cfg_row_yr: dict[str, Any] = {
        "tax_regime_projection": {
            "enabled": True,
            "regime_id": "gcc_reference_v1",
            "source": "pipeline_annual_rows",
        }
    }
    p_row_yr = build_feasibility_contract_projection(
        {
            "run_manifest": _synthetic_manifest(cfg_row_yr),
            "annual_rows": [{"year": 2029, "ebitda_usd": 100.0}],
        },
        cfg_row_yr,
    )
    assert p_row_yr.tax_regime_schedule is not None
    assert p_row_yr.tax_regime_schedule["annual_rows"][0]["year"] == 2029

    for bad_cfg_dict, res_dict, match in [
        (
            {
                "tax_regime_projection": {
                    "enabled": True,
                    "regime_id": "gcc_reference_v1",
                    "source": "pipeline_annual_rows",
                    "start_year": "2026",
                }
            },
            {"annual_rows": [{"ebitda_usd": 10.0}]},
            "strict int",
        ),
        (
            cfg_row_yr,
            {"annual_rows": [{"ebitda_usd": 10.0}]},
            "requires start_year",
        ),
        (
            cfg_start,
            {"annual_rows": [{"interest_expense": 1.0}]},
            "lacks 'ebitda_usd'",
        ),
        (
            {
                "tax_regime_projection": {
                    "enabled": True,
                    "regime_id": "gcc_reference_v1",
                    "source": "pipeline_annual_rows",
                    "start_year": 2026,
                    "credit_election": "ptc",
                }
            },
            {"annual_rows": [{"ebitda_usd": 10.0}]},
            "assessment failed",
        ),
        (
            {
                "tax_regime_projection": {
                    "enabled": True,
                    "regime_id": "gcc_reference_v1",
                    "source": "pipeline_annual_rows",
                    "start_year": 2026,
                    "credit_election": "both",
                }
            },
            {"annual_rows": [{"ebitda_usd": 10.0}]},
            "invalid derived TaxRegimeInput",
        ),
    ]:
        with pytest.raises(FeasibilityContractProjectionError, match=match):
            build_feasibility_contract_projection(
                {"run_manifest": _synthetic_manifest(bad_cfg_dict), **res_dict},
                bad_cfg_dict,
            )


def test_cycle2_currency_parity_and_parametric_verifier_hardening(
    tmp_path: Path,
) -> None:
    # C1-D-02: inverted holiday_cit_rate > statutory_cit_rate refused
    gcc_meta = load_tax_regime_metadata("gcc_reference_v1")
    assert gcc_meta.parametric_rules is not None
    with pytest.raises(TaxRegimeError, match="must not exceed statutory_cit_rate"):
        replace(
            gcc_meta.parametric_rules,
            holiday_cit_rate=F(1, 5),
            statutory_cit_rate=F(9, 100),
        )

    # N3: ptc_inflation_index_enabled=False refuses CPI inputs
    no_cpi_pack = _write_param_pack(
        tmp_path,
        "us_no_cpi",
        mutate=lambda d: d["parametric_rules"].update(
            ptc_inflation_index_enabled=False
        ),
    )
    no_cpi_regime = get_tax_regime(no_cpi_pack)
    with pytest.raises(TaxRegimeError, match="CPI indexing inputs are not permitted"):
        no_cpi_regime.assess_tax_schedule(
            TaxRegimeInput(
                project_id="p",
                taxpayer_entity="e",
                currency="USD",
                periods=(_p(2026, 100, mwh=10, cpi=F(105)),),
                credit_election="ptc",
                base_cpi_index=F(100),
            )
        )

    # N4: finite disallowed_interest_carryforward_years expiry oracle (window=1 -> 2026 expires 2028)
    fin_int_pack = _write_param_pack(
        tmp_path,
        "fin_int",
        mutate=lambda d: d["parametric_rules"].update(
            disallowed_interest_carryforward_years=1
        ),
    )
    fin_int_res = get_tax_regime(fin_int_pack).assess_tax_schedule(
        TaxRegimeInput(
            project_id="int-exp",
            taxpayer_entity="e",
            currency="USD",
            periods=(
                _p(2026, 1000, interest=500),  # limit=300, denied=200
                _p(2027, 100, interest=30),  # limit=30, prior used=0
                _p(2028, 10_000, interest=0),  # 2026 denial expired (2028-2026=2 > 1)
            ),
        )
    )
    assert fin_int_res.annual_rows[0].disallowed_interest == F(200)
    assert fin_int_res.annual_rows[2].deductible_interest == F(0)

    # N4: 22-year credit_carryforward_years expiry oracle on US IRA (offset_only)
    us = get_tax_regime("us_ira_ptc_itc_reference_v1")
    credit_24yr = us.assess_tax_schedule(
        TaxRegimeInput(
            project_id="cred-exp",
            taxpayer_entity="e",
            currency="USD",
            periods=(
                _p(2026, 0, capex=100_000_000),  # earns 30M ITC, offset 0, pool=30M
                *(_p(y, 0) for y in range(2027, 2049)),  # yrs 2027..2048: live (<=22)
                _p(2049, 200_000_000),  # 2049-2026=23 > 22 -> expired!
            ),
            credit_election="itc",
            credit_monetization_override="offset_only",
        )
    )
    assert credit_24yr.annual_rows[0].closing_credit_carryforward_pool == F(30_000_000)
    assert credit_24yr.annual_rows[22].closing_credit_carryforward_pool == F(30_000_000)
    assert credit_24yr.annual_rows[23].tax_credits_applied == F(0)
    assert credit_24yr.annual_rows[23].closing_credit_carryforward_pool == F(0)

    # Re-signed tamper tests covering every Cycle 2 verifier invariant
    # 1. LK adapter rejects credit_monetization_mode != 'none'
    lk_base = (
        get_tax_regime("lk_ird_2026")
        .assess_tax_schedule(
            TaxRegimeInput(
                project_id="lk-m",
                taxpayer_entity="e",
                currency="LKR",
                periods=(_p(2026, 1000),),
                lk_assets=(TaxAsset("a", 3, F(500), 2026, "c", "o"),),
            )
        )
        .to_canonical_dict()
    )
    lk_base["credit_monetization_mode"] = "offset_only"
    with pytest.raises(TaxRegimeError, match="credit_monetization_mode='none'"):
        verify_tax_schedule_result(_resign_schedule(lk_base))

    # 2. GCC tamper cases (credits disabled mode, enhanced_allowance, uncapped interest,
    #    opening_loss_pool==0 forged offset, indefinite loss_expired, closing_loss_pool conservation,
    #    holiday clawback / repeated clawback / out-of-window holiday)
    gcc = get_tax_regime("gcc_reference_v1")
    gcc_hol = gcc.assess_tax_schedule(
        TaxRegimeInput(
            project_id="gcc-tamper",
            taxpayer_entity="e",
            currency="USD",
            periods=(
                _p(2026, 1000),
                _p(2027, 1000),
                _p(2028, 1000),
                _p(2029, 1000),
            ),
            holiday_enabled=True,
            holiday_clawback_breach_year=2027,
        )
    ).to_canonical_dict()
    gcc_tampers: list[tuple[Any, str]] = [
        (
            lambda d: d.update(credit_monetization_mode="offset_only"),
            "when credits_enabled=False",
        ),
        (
            lambda d: d["annual_rows"][0].update(
                enhanced_allowance="10", taxable_income="990"
            ),
            "enhanced_allowance",
        ),
        (
            lambda d: d["annual_rows"][0].update(disallowed_interest="5"),
            "uncapped interest",
        ),
        (
            lambda d: d["annual_rows"][0].update(
                loss_carryforward_used="100", taxable_income="900"
            ),
            "exceeds opening_loss_pool",
        ),
        (
            lambda d: d["annual_rows"][0].update(loss_expired="10"),
            "remaining opening_loss_pool",
        ),
        (
            lambda d: d["annual_rows"][0].update(closing_loss_pool="99"),
            "closing_loss_pool",
        ),
        (
            lambda d: d["annual_rows"][1].update(
                holiday_clawback_tax="999",
                gross_cit="1089",
                cash_tax_payable="1089",
                total_tax_and_levy_cash_outflow="1089",
            )
            or d.update(
                total_gross_cit="1269",
                total_cash_tax_payable="1269",
                total_tax_and_levy_cash_outflow="1269",
            ),
            "exceeds accumulated holiday relief",
        ),
        (
            lambda d: d["annual_rows"][2].update(
                holiday_clawback_tax="10",
                gross_cit="100",
                cash_tax_payable="100",
                total_tax_and_levy_cash_outflow="100",
            )
            or d.update(
                total_gross_cit="370",
                total_cash_tax_payable="370",
                total_tax_and_levy_cash_outflow="370",
            ),
            "repeated holiday_clawback_tax",
        ),
        (
            lambda d: d["annual_rows"][2].update(
                applied_cit_rate="0",
                gross_cit="0",
                cash_tax_payable="0",
                total_tax_and_levy_cash_outflow="0",
            )
            or d.update(
                total_gross_cit="270",
                total_cash_tax_payable="270",
                total_tax_and_levy_cash_outflow="270",
            ),
            "outside permitted holiday window",
        ),
    ]
    for mut, match in gcc_tampers:
        d = json.loads(json.dumps(gcc_hol))
        mut(d)
        with pytest.raises(TaxRegimeError, match=match):
            verify_tax_schedule_result(_resign_schedule(d))

    # 3. holiday_years==0 clawback bypass on UK/EU ATAD
    atad = get_tax_regime("uk_eu_atad_reference_v1")
    atad_base = atad.assess_tax_schedule(
        TaxRegimeInput(
            project_id="atad-t",
            taxpayer_entity="e",
            currency="EUR",
            periods=(_p(2026, 1000),),
        )
    ).to_canonical_dict()
    atad_base["annual_rows"][0].update(
        holiday_clawback_tax="10",
        gross_cit="260",
        cash_tax_payable="260",
        total_tax_and_levy_cash_outflow="260",
    )
    atad_base.update(
        total_gross_cit="260",
        total_cash_tax_payable="260",
        total_tax_and_levy_cash_outflow="260",
    )
    with pytest.raises(TaxRegimeError, match="when holiday_years == 0"):
        verify_tax_schedule_result(_resign_schedule(atad_base))

    # 4. Negative cash_tax_payable forged under offset_only on US IRA
    us_off = us.assess_tax_schedule(
        TaxRegimeInput(
            project_id="us-off-t",
            taxpayer_entity="e",
            currency="USD",
            periods=(_p(2026, 1000),),
            credit_election="itc",
            credit_monetization_override="offset_only",
        )
    ).to_canonical_dict()
    us_off["annual_rows"][0].update(
        tax_credits_applied="500",
        cash_tax_payable="-290",
        total_tax_and_levy_cash_outflow="-290",
    )
    us_off.update(
        total_tax_credits_applied="500",
        total_cash_tax_payable="-290",
        total_tax_and_levy_cash_outflow="-290",
    )
    with pytest.raises(TaxRegimeError, match="exceeds gross_cit under offset_only"):
        verify_tax_schedule_result(_resign_schedule(us_off))

    # 5. credit_monetization_mode='none' carrying credits
    us_none = us.assess_tax_schedule(
        TaxRegimeInput(
            project_id="us-none-t",
            taxpayer_entity="e",
            currency="USD",
            periods=(_p(2026, 1000),),
            credit_election="none",
        )
    ).to_canonical_dict()
    us_none["annual_rows"][0].update(
        tax_credits_applied="10",
        cash_tax_payable="200",
        total_tax_and_levy_cash_outflow="200",
    )
    us_none.update(
        total_tax_credits_applied="10",
        total_cash_tax_payable="200",
        total_tax_and_levy_cash_outflow="200",
    )
    with pytest.raises(TaxRegimeError, match="active credit_monetization_mode"):
        verify_tax_schedule_result(_resign_schedule(us_none))

    # C1-D-01, A2641-01, N1: projection currency parity, strict string & year guards
    bad_proj_cases: list[tuple[dict[str, Any], dict[str, Any], str]] = [
        (
            {
                "tax_regime_projection": {
                    "enabled": True,
                    "regime_id": "uk_eu_atad_reference_v1",
                    "source": "pipeline_annual_rows",
                    "start_year": 2026,
                }
            },
            {"annual_rows": [{"ebitda_usd": 1000.0}]},
            "lacks 'ebitda_eur'",
        ),
        (
            {
                "tax_regime_projection": {
                    "enabled": True,
                    "regime_id": "gcc_reference_v1",
                    "source": "pipeline_annual_rows",
                    "start_year": 2026,
                }
            },
            {"annual_rows": [{"ebitda_usd": 1000.0, "interest_expense_lkr": 50.0}]},
            "currency-matched 'interest_expense_usd'",
        ),
        (
            {
                "tax_regime_projection": {
                    "enabled": True,
                    "regime_id": "gcc_reference_v1",
                    "source": "pipeline_annual_rows",
                    "start_year": 2026,
                    "project_id": 123,
                }
            },
            {"annual_rows": [{"ebitda_usd": 1000.0}]},
            "non-empty string",
        ),
        (
            {
                "tax_regime_projection": {
                    "enabled": True,
                    "regime_id": "gcc_reference_v1",
                    "source": "pipeline_annual_rows",
                    "start_year": 2026,
                    "taxpayer_entity": True,
                }
            },
            {"annual_rows": [{"ebitda_usd": 1000.0}]},
            "non-empty string",
        ),
        (
            {
                "tax_regime_projection": {
                    "enabled": True,
                    "regime_id": "gcc_reference_v1",
                    "tax_input": {},
                    "credit_election": "itc",
                }
            },
            {},
            "derived-mode key",
        ),
        (
            {
                "tax_regime_projection": {
                    "enabled": True,
                    "regime_id": "gcc_reference_v1",
                    "source": "pipeline_annual_rows",
                }
            },
            {
                "annual_rows": [
                    {"year": 2026, "ebitda_usd": 100.0},
                    {"ebitda_usd": 100.0},
                ]
            },
            "every row or on none",
        ),
        (
            {
                "tax_regime_projection": {
                    "enabled": True,
                    "regime_id": "gcc_reference_v1",
                    "source": "pipeline_annual_rows",
                }
            },
            {"annual_rows": [{"year": "2026", "ebitda_usd": 100.0}]},
            "strict int",
        ),
        (
            {
                "tax_regime_projection": {
                    "enabled": True,
                    "regime_id": "gcc_reference_v1",
                    "source": "pipeline_annual_rows",
                }
            },
            {
                "annual_rows": [
                    {"year": 2026, "ebitda_usd": 100.0},
                    {"year": 2028, "ebitda_usd": 100.0},
                ]
            },
            "strictly consecutive",
        ),
        (
            {
                "tax_regime_projection": {
                    "enabled": True,
                    "regime_id": "gcc_reference_v1",
                    "source": "pipeline_annual_rows",
                    "start_year": 2025,
                }
            },
            {"annual_rows": [{"year": 2026, "ebitda_usd": 100.0}]},
            "disagrees with annual_rows",
        ),
    ]
    for cfg_b, res_b, match in bad_proj_cases:
        with pytest.raises(FeasibilityContractProjectionError, match=match):
            build_feasibility_contract_projection(
                {"run_manifest": _synthetic_manifest(cfg_b), **res_b},
                cfg_b,
            )
