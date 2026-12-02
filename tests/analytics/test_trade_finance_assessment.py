"""Canonical baseline and synthetic fixed-financing reconciliation."""

import copy
from datetime import date
from pathlib import Path

import pytest

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.trade_finance_assessment import assess, simulate
from finance.trade_finance import evaluate_synthetic_quote, load_synthetic_quote
from finance.trade_finance_structures import from_security, funded_credit


@pytest.fixture(scope="module")
def canonical():
    return evaluate_with_overrides(
        "scenarios/dutchbay_lendercase_2025Q4.yaml", return_full_result=True
    )


@pytest.fixture(scope="module")
def base():
    q = load_synthetic_quote(Path("conf/trade_finance_synthetic_2060.json"))
    return from_security(evaluate_synthetic_quote(q, as_of=date(2026, 12, 2)))


def test_fixed_financing_and_liquidity(canonical, base):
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


def test_funded_cash_and_refusal(canonical, base):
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
    with pytest.raises(ValueError, match="named WBS"):
        assess(canonical, x, wbs_key="financing_fees_usd", existing_fee_overlap_usd=0)


def test_seeded_population(canonical, base):
    kw = dict(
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
def test_disabled_baseline_across_technologies(scenario):
    result = evaluate_with_overrides(
        f"scenarios/{scenario}.yaml", return_full_result=True
    )
    before = copy.deepcopy(result)
    a = assess(result, None, wbs_key="unused", existing_fee_overlap_usd=0)
    assert a.project_irr == result["kpis"]["project_irr"]
    assert a.equity_irr == result["kpis"]["equity_irr"]
    assert a.project_npv_usd == result["kpis"]["project_npv"]
    assert a.min_dscr == result["kpis"]["min_dscr"]
    assert result == before


def test_annexure_projection(tmp_path):
    import pdfplumber
    import yaml
    from openpyxl import load_workbook

    from app.reports.trade_finance_annexure import compute, emit

    cfg = yaml.safe_load(Path("conf/trade_finance_assessment_2060.yaml").read_text())
    cfg["monte_carlo"]["trials"] = 3
    path = tmp_path / "case.yaml"
    path.write_text(yaml.safe_dump(cfg))
    result = compute(path, repo_root=Path.cwd())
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
    assert rows["Project NPV"][3] == pytest.approx(
        result["cases"][0]["project_npv_usd"]
    )
    assert (
        rows["Incremental buyer cost"][3]
        == result["cases"][0]["incremental_buyer_cost_usd"]
    )
    with pdfplumber.open(out / "trade_finance_dbpl.pdf") as pdf:
        assert len(pdf.pages) == 2
        first, second = (page.extract_text() for page in pdf.pages)
        assert "OWNER_AUTHORIZED_SYNTHETIC" in first
        assert "HOLD unchanged" in first
        assert "Fixed-financing alternatives" not in first
        assert "Fixed-financing alternatives" in second
        assert "Common baseline and synthetic alternatives" in second
        assert "Reliance boundary" in second
        assert "No post-COD credit" in second
