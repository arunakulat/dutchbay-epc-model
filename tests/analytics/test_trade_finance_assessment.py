"""Canonical baseline and synthetic fixed-financing reconciliation."""

import copy
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.trade_finance_assessment import assess, shipment_reference, simulate
from finance.trade_finance import evaluate_synthetic_quote, load_synthetic_quote
from finance.trade_finance_structures import (
    Structure,
    Transfer,
    back_to_back,
    from_security,
    funded_credit,
)


@pytest.fixture(scope="module")
def canonical() -> Any:
    return evaluate_with_overrides(
        "scenarios/dutchbay_lendercase_2025Q4.yaml", return_full_result=True
    )


@pytest.fixture(scope="module")
def base() -> Structure:
    q = load_synthetic_quote(Path("conf/trade_finance_synthetic_2060.json"))
    return from_security(evaluate_synthetic_quote(q, as_of=date(2026, 12, 2)))


def test_fixed_financing_and_liquidity(canonical: Any, base: Structure) -> None:
    before = copy.deepcopy(canonical)
    off = assess(canonical, None, wbs_key="wtg_supply_usd", existing_fee_overlap_usd=0)
    on = assess(canonical, base, wbs_key="wtg_supply_usd", existing_fee_overlap_usd=0)
    assert off.project_irr == canonical["kpis"]["project_irr"]
    assert off.equity_irr == canonical["kpis"]["equity_irr"]
    assert off.project_npv_usd == canonical["kpis"]["project_npv"]
    assert off.min_dscr == on.min_dscr == canonical["kpis"]["min_dscr"]
    assert sum(on.project_cashflows_usd) - sum(
        off.project_cashflows_usd
    ) == pytest.approx(-560000)
    assert sum(on.equity_cashflows_usd) - sum(
        off.equity_cashflows_usd
    ) == pytest.approx(-560000)
    assert on.peak_transaction_liquidity_usd == 24560000
    assert on.peak_incremental_liquidity_usd == 4560000
    assert on.peak_refundable_margin_usd == 4000000
    assert canonical == before


def test_funded_cash_and_refusal(canonical: Any, base: Structure) -> None:
    x = funded_credit(
        base,
        draw_usd=10000000,
        annual_interest_pct=8,
        maturity_day=545,
        funding_fee_usd=50000,
    )
    a = assess(canonical, x, wbs_key="wtg_supply_usd", existing_fee_overlap_usd=0)
    assert a.incremental_buyer_cost_usd == 1410000
    assert a.peak_transaction_liquidity_usd == 21410000
    with pytest.raises(ValueError, match="post-construction"):
        assess(
            canonical,
            x,
            wbs_key="wtg_supply_usd",
            existing_fee_overlap_usd=0,
            funding_start_day=200,
        )
    with pytest.raises(ValueError, match="loan's own fees"):
        assess(canonical, x, wbs_key="financing_fees_usd", existing_fee_overlap_usd=0)


def test_seeded_population(canonical: Any, base: Structure) -> None:
    kw: dict[str, Any] = dict(
        wbs_key="wtg_supply_usd",
        existing_fee_overlap_usd=0,
        trials=20,
        seed=2060,
        fee_multiplier_bounds=(0.8, 1.2),
    )
    a = simulate(canonical, base, **kw)
    b = simulate(canonical, base, **kw)
    assert a == b and len(a) == 20
    assert len({x.incremental_buyer_cost_usd for x in a}) == 20
    assert all(448000 <= x.incremental_buyer_cost_usd <= 672000 for x in a)
    assert all(x.min_dscr == canonical["kpis"]["min_dscr"] for x in a)


@pytest.mark.parametrize(
    "scenario",
    [
        "blue_whale_wind_lot5b_2026",
        "blue_whale_solar_bess_lot5b_2026",
        "blue_whale_hybrid_lot5b_2026",
        "ceb_bess_10mw_capacity_charge",
        "ceb_solar_bess_nightpeak_10mw",
    ],
)
def test_disabled_baseline_across_technologies(scenario: str) -> None:
    result: Any = evaluate_with_overrides(
        f"scenarios/{scenario}.yaml", return_full_result=True
    )
    before = copy.deepcopy(result)
    a = assess(result, None, wbs_key="unused", existing_fee_overlap_usd=0)
    assert a.project_irr == result["kpis"]["project_irr"]
    assert a.equity_irr == result["kpis"]["equity_irr"]
    assert a.project_npv_usd == result["kpis"]["project_npv"]
    assert a.min_dscr == result["kpis"]["min_dscr"]
    assert result == before


def test_annexure_projection(tmp_path: Path) -> None:
    import pdfplumber
    import yaml
    from openpyxl import load_workbook

    from app.reports.trade_finance_annexure import compute, emit

    cfg = yaml.safe_load(Path("conf/trade_finance_assessment_2060.yaml").read_text())
    cfg["monte_carlo"]["trials"] = 3
    path = tmp_path / "case.yaml"
    path.write_text(yaml.safe_dump(cfg))
    scenario = "scenarios/dutchbay_lendercase_2025Q4.yaml"
    result = compute(path, repo_root=Path.cwd(), scenario=scenario)
    assert compute(path, repo_root=Path.cwd(), scenario=scenario) == result
    assert result["eligibility_verified"] is False
    assert all(v["count"] == 3 for v in result["monte_carlo"]["summary"].values())
    out = tmp_path / "output"
    receipt = emit(result, out)
    assert set(receipt) == {
        "json_sha256",
        "pdf_sha256",
        "xlsx_sha256",
        "pdf_font_provenance",
    }
    wb = load_workbook(out / "trade_finance.xlsx", data_only=True)
    assert wb["MC population"].max_row == 10
    rows = {r[0]: r for r in wb["Comparison"].values}
    assert rows["Project NPV"][4] == pytest.approx(
        result["cases"][0]["project_npv_usd"]
    )
    assert (
        rows["Incremental buyer cost"][4]
        == result["cases"][0]["incremental_buyer_cost_usd"]
    )
    with pdfplumber.open(out / "trade_finance_dbpl.pdf") as pdf:
        assert 3 <= len(pdf.pages) <= 4
        first, second, *rest = (page.extract_text() for page in pdf.pages)
        all_text = "\n".join([first, second, *rest])
        assert "OWNER_AUTHORIZED_SYNTHETIC" in first
        assert "HOLD unchanged" in first
        assert "Fixed-financing alternatives" not in first
        assert "Fixed-financing alternatives" in second
        assert "Common baseline and synthetic alternatives" in second
        assert "Reliance boundary" in all_text
        assert "No post-COD credit" in all_text
        assert "Population and KPI quantiles" in all_text
        assert "Gross contingent faces" in all_text
        assert "USD-only" in all_text
        assert "not lender-grade" in all_text
        assert all(
            any(
                w in result["canonical_warnings"][i]
                for i in range(len(result["canonical_warnings"]))
            )
            for w in (
                "missing explicit construction_schedule",
                "missing explicit debt_drawdown_pct",
            )
        )
    for v in result["monte_carlo"]["summary"].values():
        for metric in ("project_irr", "equity_irr", "project_npv"):
            assert (
                v[metric + "_effective_count"] + v[metric + "_undefined_count"]
                == v["count"]
                == 3
            )
    assert rows["NPV delta vs shipment"][4] == pytest.approx(
        -(0.20 * 102_782_400 * 0.0275 + 10_000), abs=0.01
    )
    assert rows["Gross contingent faces (not debt)"][5] == 2 * 0.20 * 102_782_400


def test_dated_independent_oracles(canonical: Any, base: Structure) -> None:
    off = assess(canonical, None, wbs_key="unused", existing_fee_overlap_usd=0)
    rate = canonical["kpis"]["discount_rate_used"]
    for day in (0, 1, 180, 365, 366, 730):
        null = replace(
            base,
            transfers=(
                Transfer(
                    day, "buyer", "supplier", "supplier_principal", base.principal_usd
                ),
            ),
            contingent_faces_usd=(0.0,),
        )
        a = assess(
            canonical, null, wbs_key="wtg_supply_usd", existing_fee_overlap_usd=0
        )
        expected = base.principal_usd * (1 - (1 + rate) ** (-day / 365))
        assert a.project_npv_usd - off.project_npv_usd == pytest.approx(
            expected, abs=0.01
        )
        assert a.project_npv_delta_vs_shipment_usd == pytest.approx(0, abs=0.01)
        if a.project_irr is not None:
            assert sum(
                v / (1 + a.project_irr) ** (d / 365) for d, v in a.dated_project
            ) == pytest.approx(0, abs=0.01)
    ref = shipment_reference(
        canonical, base, wbs_key="wtg_supply_usd", existing_fee_overlap_usd=0
    )
    bt = back_to_back(
        base,
        upstream_fee_usd=200000,
        downstream_fee_usd=300000,
        intermediary_margin_usd=2000000,
        release_day=380,
    )
    fc = funded_credit(
        base,
        draw_usd=10000000,
        annual_interest_pct=8,
        maturity_day=545,
        funding_fee_usd=50000,
    )
    for s, fee in ((base, 560000), (bt, 500000), (fc, 560000)):
        a = assess(canonical, s, wbs_key="wtg_supply_usd", existing_fee_overlap_usd=0)
        assert a.project_npv_usd - ref.project_npv_usd == pytest.approx(-fee, abs=0.01)
        assert a.schedule_sha256 == off.schedule_sha256
        assert a.project_irr is not None
        assert sum(
            v / (1 + a.project_irr) ** (d / 365) for d, v in a.dated_project
        ) == pytest.approx(0, abs=0.01)
    assert (
        assess(
            canonical, fc, wbs_key="wtg_supply_usd", existing_fee_overlap_usd=0
        ).equity_irr
        is None
    )


def test_overlap_and_interest_population(canonical: Any, base: Structure) -> None:
    x = simulate(
        canonical,
        base,
        wbs_key="wtg_supply_usd",
        existing_fee_overlap_usd=500000,
        trials=200,
        seed=42,
        fee_multiplier_bounds=(0.5, 1.5),
    )
    assert len(x) == 200
    assert any(v.incremental_buyer_cost_usd < 0 for v in x)
    assert all(v.existing_fee_overlap_usd == 500000 for v in x)
    assert all(
        v.incremental_buyer_cost_usd
        == pytest.approx(560000 * v.fee_multiplier - 500000)
        for v in x
    )
    with pytest.raises(ValueError, match="overlap exceeds"):
        assess(
            canonical, base, wbs_key="wtg_supply_usd", existing_fee_overlap_usd=600000
        )
    fc = funded_credit(
        base,
        draw_usd=10000000,
        annual_interest_pct=8,
        maturity_day=545,
        funding_fee_usd=50000,
    )
    ys = simulate(
        canonical,
        fc,
        wbs_key="wtg_supply_usd",
        existing_fee_overlap_usd=0,
        trials=20,
        seed=42,
        fee_multiplier_bounds=(0.8, 1.2),
        interest_multiplier_bounds=(0.5, 1.5),
    )
    assert len({v.interest_multiplier for v in ys}) == 20
    assert all(
        v.incremental_buyer_cost_usd
        == pytest.approx(610000 * v.fee_multiplier + 800000 * v.interest_multiplier)
        for v in ys
    )
    assert all(
        v.financing_cost_usd
        == pytest.approx(50000 * v.fee_multiplier + 800000 * v.interest_multiplier)
        for v in ys
    )


def test_schedule_and_equity_guard(canonical: Any, base: Structure) -> None:
    bad = copy.deepcopy(canonical)
    bad["debt_result"]["dscr_periods"] = []
    with pytest.raises(ValueError):
        assess(bad, base, wbs_key="wtg_supply_usd", existing_fee_overlap_usd=0)
    bad = copy.deepcopy(canonical)
    bad["scenario_result"]["config"]["capex"]["breakdown"]["wtg_supply_usd"] = 200e6
    oversized = replace(
        base,
        principal_usd=110e6,
        transfers=(Transfer(180, "buyer", "supplier", "supplier_principal", 110e6),),
        contingent_faces_usd=(0.0,),
    )
    with pytest.raises(ValueError, match="initial equity"):
        assess(bad, oversized, wbs_key="wtg_supply_usd", existing_fee_overlap_usd=0)


def test_refuses_unapplied_capex_price_basis(canonical: Any, base: Structure) -> None:
    """The named-WBS ceiling must not read a stated price-year capex (#1899, D2061-01)."""
    from finance.capex_price_basis import UnappliedCapexPriceBasisError

    stated = copy.deepcopy(canonical)
    stated["scenario_result"]["config"]["capex"]["price_basis"] = {"price_year": 2024}
    with pytest.raises(UnappliedCapexPriceBasisError, match="trade_finance_assessment"):
        assess(stated, base, wbs_key="wtg_supply_usd", existing_fee_overlap_usd=0)
