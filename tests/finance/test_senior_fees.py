"""#737: annual credit-support fees on outstanding senior debt (fee-inside-sculpt).

The lendercase pays a DFI partial-credit-guarantee fee (75 bps/yr) and a PRI premium
(100 bps/yr), each on the OUTSTANDING (declining) senior debt balance
(``Financing_Terms.fees``). The combined 175 bps is:

- charged SENIOR to debt service (reduces CFADS),
- operations-period only (0 in construction and the synthetic bridge period),
- tax-deductible (it comes out at the EBITDA line, which feeds the tax engine),
- and sized INSIDE the DSCR sculpt — the gearing solve re-sizes the debt so the
  per-period DSCR series still holds the 1.30 target fee-inclusively (the rigorous
  "A" treatment). The CONSERVATIVE per-year covenant table reads year 1 slightly
  below target (~1.288) because it folds the orphaned bridge service into year 1 —
  reported honestly, see test_a_signature_dscr_holds_with_smaller_debt.

The empirical A-signature this file pins: with fees ON the per-period min DSCR
lands on target while CFADS / NPV / equity IRR drop AND the sized debt is SMALLER;
a pre-fee sizing ("B") would instead keep the debt and let the DSCR fall.

The fee-OFF variant must reproduce the pre-#737 canonical economics bit-for-bit —
the proof the feature is inert for every scenario that does not declare the keys.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict

import pytest

from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.scenario_loader import load_scenario_config
from finance.cashflow_v14 import build_annual_rows
from finance.debt_v14 import apply_debt_layer

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"

# Combined annual fee rate committed in the lendercase (75 bps PCG + 100 bps PRI).
FEE_RATE = 0.0075 + 0.01

# Pre-#737 canonical lendercase economics (the committed pins before the fees were
# switched on). The fee-OFF variant must reproduce them exactly: the #737 code path
# is a no-op without the config keys.
#
# #1397 re-measured the equity pin alone, and the four around it are evidence of how
# narrow the change is: the project IRR, project NPV, total CFADS and facility of this
# variant are untouched to 1e-12. What moved is the equity path, because the covenant
# DSCR the distribution waterfall tests against is now computed on levered-tax CFADS
# and reads higher, so fewer years lock and the sponsor is paid sooner.
#
# #1396 part B re-measured the equity pin alone again (-5.77% -> -6.35%): the committed
# case now refinances its balloon instead of sweeping it, which sits below CFADS, so the
# other four pins are untouched.
#
# #1505 (2026-11-01) re-measured the equity pin alone (-6.35% -> -6.19%): the levered
# tax pass now deducts the refinanced tranche's interest when it is paid, which sits
# below CFADS on the project pass, so the other four pins are untouched.
#
# #1577 (2026-11-08) re-measured all five: DutchBay drops to 14 turbines (148.9 MW, P50
# 433.2 GWh, pre-levy capex 151.4072M). Project IRR 1.099% -> 0.900%, equity IRR -6.19%
# -> -6.37%, NPV -78.60M -> -76.05M, CFADS 176.29M -> 164.29M, facility 63.04M -> 58.67M.
#
# #1779 (2026-11-21) re-measured the equity pin alone (-6.37% -> -6.26%): the lock-up now
# tests the refinanced balloon tranche, and without the fees this variant has cash to
# trap in the tranche's sub-covenant years, which then meets the later refinance
# shortfalls instead of a sponsor call. The tranche sits below CFADS, so the other four
# pins are untouched.
#
# #2541 (2026-12-20) re-measured all five for the EN-206/10.5 147 MW re-pin (P50 417.1
# GWh, Wariyapola POI; pre-levy capex unchanged at the 14-turbine WBS). Project IRR
# 0.900% -> 0.456%, equity IRR -6.26% -> -6.93%, NPV -76.05M -> -79.28M, CFADS 164.29M ->
# 157.85M, facility 58.67M -> 56.40M.
PRE_737_PROJECT_IRR = 0.004562986664750252
PRE_737_EQUITY_IRR = -0.06927525988141003
PRE_737_PROJECT_NPV = -79276806.95620865
PRE_737_TOTAL_CFADS = 157853180.44623992
PRE_737_DEBT_TOTAL = 56399182.0


def _fee_only_off_config() -> Dict[str, Any]:
    """ONLY the #737 fee keys deleted — the committed #738 posture stays.

    The A/B fixture for the fee-isolation tests below: on-vs-off must differ by
    NOTHING BUT THE FEE, so the #738 import-levy block and the SSCL exemption
    stay exactly as committed.
    """
    cfg = copy.deepcopy(dict(load_scenario_config(str(LENDER))))
    fees = cfg["Financing_Terms"]["fees"]
    del fees["guarantee_fee_pct_per_year"]
    del fees["pri_premium_pct_per_year"]
    return cfg


def _fee_off_config() -> Dict[str, Any]:
    """Fees stripped AND the #738 layer stripped: the pre-737 canon config.

    #738 strip-chain: ALSO remove the import-levy block and restore the
    pre-#738 revenue SSCL (0.025), so the PRE_737 pins below keep their
    historical meaning — and passing then PROVES the absent-block byte-identity
    property end-to-end (compositionality: strip #738 + #737 => pre-737 canon
    EXACT at 1e-12). `del` fails loud if the committed block ever disappears.
    """
    cfg = _fee_only_off_config()
    del cfg["taxes_indirect"]
    cfg["statutory"]["social_services_levy_pct"] = 0.025
    return cfg


@pytest.fixture(scope="module")
def res_on() -> Dict[str, Any]:
    return run_v14_pipeline(config=str(LENDER), validation_mode="strict")


@pytest.fixture(scope="module")
def res_off() -> Dict[str, Any]:
    """The FULL strip (fees + #738): reproduces the pre-737 canon exactly."""
    return run_v14_pipeline(config=_fee_off_config())


@pytest.fixture(scope="module")
def res_fee_only_off() -> Dict[str, Any]:
    """Fee keys off, #738 posture kept: the clean fee-only A/B counterpart."""
    return run_v14_pipeline(config=_fee_only_off_config())


@pytest.fixture(scope="module")
def res_fee_only_off_fixed_debt(res_on: Dict[str, Any]) -> Dict[str, Any]:
    """Fee keys off at the fee-ON solved gearing, with the DSCR auto-sizer opted out.

    #2541: holds the facility fixed so the A/B isolates the fee's cash cost from the
    gearing the fee-inclusive solve chooses (see test_a_signature_dscr_holds_with_
    smaller_debt).
    """
    cfg = _fee_only_off_config()
    cfg["Financing_Terms"].pop("debt_sizing", None)
    cfg["Financing_Terms"]["debt_ratio"] = float(
        (res_on["debt_result"] or {})["dual_dscr"]["solved_gearing"]
    )
    return run_v14_pipeline(config=cfg)


def test_fee_off_reproduces_pre_737_canon(res_off: Dict[str, Any]) -> None:
    """Deleting the fee keys reproduces the pre-#737 canonical economics exactly."""
    kpis = res_off["kpis"]
    assert kpis["project_irr"] == pytest.approx(PRE_737_PROJECT_IRR, abs=1e-12)
    assert kpis["equity_irr"] == pytest.approx(PRE_737_EQUITY_IRR, abs=1e-12)
    assert kpis["project_npv"] == pytest.approx(PRE_737_PROJECT_NPV, rel=1e-12)
    assert kpis["total_cfads_usd"] == pytest.approx(PRE_737_TOTAL_CFADS, rel=1e-12)
    debt = res_off["debt_result"] or {}
    assert debt["debt_total"] == pytest.approx(PRE_737_DEBT_TOTAL, rel=1e-12)
    # And the engine reports a zero fee stream.
    assert debt["senior_fee_rate"] == 0.0
    assert all(f == 0.0 for f in debt["senior_fee_usd"])


def test_fee_math_declining_outstanding_ops_only(res_on: Dict[str, Any]) -> None:
    """fee_t == 175 bps x the OPENING outstanding; 0 in construction + bridge."""
    debt = res_on["debt_result"] or {}
    fees = list(debt["senior_fee_usd"])
    outstanding = list(debt["debt_outstanding"])
    construction = int(debt["construction_years"])
    bridge = debt.get("cfads_bridge_debt_period")
    assert len(fees) == len(outstanding)
    positive = 0
    for period, (fee, bal) in enumerate(zip(fees, outstanding, strict=True)):
        if period < construction or (bridge is not None and period == int(bridge)):
            assert fee == 0.0, f"period {period} must carry no fee"
        else:
            assert fee == pytest.approx(FEE_RATE * bal, rel=1e-12), f"period {period}"
            positive += fee > 0.0
    assert positive >= 10  # the fee is live across the amortising life
    # Declining base: the outstanding balance never grows post-close, so the fee
    # is non-increasing across the live periods.
    live = [f for f in fees if f > 0.0]
    assert all(a >= b - 1e-9 for a, b in zip(live, live[1:], strict=False))


def test_a_signature_dscr_holds_with_smaller_debt(
    res_on: Dict[str, Any],
    res_fee_only_off: Dict[str, Any],
    res_fee_only_off_fixed_debt: Dict[str, Any],
) -> None:
    """Rigorous fee-inside-sculpt: the sculpt holds while the economics bear the fee.

    A/B against the FEE-ONLY-off fixture (#738 posture kept on both sides), so
    every delta below is attributable to the fee alone.

    #1845 gives it back on the lender case (see the assertions below).

    #2541 (EN-206 147 MW / P50 417.1 GWh, 2026-12-20) exposes a negative-leverage
    de-levering effect, documented here rather than hidden. Turning the fee on de-levers
    the solve (0.355 -> 0.3325, about USD 3.58M less debt) and so shrinks the
    post-maturity refinanced balloon that equity must cure. With the project IRR negative
    (-0.58%), less debt and a smaller balloon cure leave the fee-ON equity IRR (-8.32%)
    about 4.4 bps LESS negative than fee-off (-8.37%), and the smaller denominator lifts
    fee-ON LLCR/PLCR above fee-off, even though the fee strictly lowers CFADS, project
    NPV/IRR and equity NPV. Those three ratios therefore no longer isolate the fee under
    endogenous sizing; they are asserted on a FIXED-debt A/B (fee-off at the fee-on
    solved gearing), where the fee is the only difference and strictly costs equity.

    #1397 took the title's second half away, and that is worth stating rather than
    quietly dropping. The fee used to shrink the committed facility; it no longer does,
    because the extra levered-tax capacity puts both solves on the same 0.3775 gearing
    step and the fee's effect is smaller than the solver's 0.0025 granularity. The fee
    is still inside the sculpt -- the sculpted service carries it, and every economic
    assertion below still holds -- but the de-levering is no longer observable in
    ``debt_total``. That granularity is part of the gearing work item (#1353,
    issuecomment-6433557550), not something this change set out to do.
    """
    on, off = res_on["kpis"], res_fee_only_off["kpis"]
    debt_on = res_on["debt_result"] or {}
    debt_off = res_fee_only_off["debt_result"] or {}
    # The per-period DSCR series holds the sculpt target fee-inclusively (the solver
    # re-sizes the gearing against the fee-netted series) — surfaced as
    # min_dscr_period since #790...
    assert on["min_dscr_period"] == pytest.approx(1.30, abs=1e-6)
    # ...and the KPI HEADLINE agrees with the engine's fold-corrected covenant minimum
    # (#790): the two lender-facing surfaces can no longer diverge from each other.
    # They now sit BELOW the target rather than on it, at the year-1 fold value #1397
    # re-baselined (1.2196; the orphaned bridge service folded into year 1 -- #1353,
    # issuecomment-6433557550). This docstring used to record the same gap at ~1.288.
    # #1577 (14 turbines) moves the fold to 1.2214. #1845 (annual-covenant sizing,
    # 2026-11-22) holds the fold at the target too, so every covenant year reads 1.30.
    assert on["min_dscr"] == pytest.approx(debt_on["min_dscr"], abs=1e-9)
    assert debt_on["min_dscr"] == pytest.approx(1.30, abs=1e-9)
    by_year = [v for v in debt_on["dscr_by_year"].values() if v is not None]
    assert min(by_year) >= 1.30 - 1e-9, "every covenant year meets the target"
    # ...and the fee shrinks the facility again. #1397 had both solves on the same
    # 0.3775 step, so the fee's de-levering was below the solver's granularity; with the
    # fold binding (#1845), the fee-netted year-1 fold costs 0.0225 of gearing
    # (0.37 -> 0.3475), so "smaller debt" in the title is observable once more.
    assert (
        debt_on["dual_dscr"]["solved_gearing"] < debt_off["dual_dscr"]["solved_gearing"]
    )
    assert debt_on["debt_total"] < debt_off["debt_total"]
    # ...and the economics honestly bear the fee.
    assert on["total_cfads_usd"] < off["total_cfads_usd"]
    assert on["project_npv"] < off["project_npv"]
    assert on["project_irr"] < off["project_irr"]
    assert on["equity_npv"] < off["equity_npv"]
    # #2541: equity IRR and the coverage ratios are compared at FIXED debt. The fixed-
    # debt counterpart carries exactly the fee-on facility, so the fee is the only
    # difference; under endogenous sizing the de-levering above moves them the other way
    # at a negative project IRR (see the docstring).
    fixed_off = res_fee_only_off_fixed_debt["kpis"]
    debt_fixed_off = res_fee_only_off_fixed_debt["debt_result"] or {}
    assert debt_fixed_off["dual_dscr"] is None
    assert debt_fixed_off["debt_total"] == pytest.approx(
        debt_on["debt_total"], rel=1e-12
    )
    assert on["equity_irr"] < fixed_off["equity_irr"]
    assert on["equity_npv"] < fixed_off["equity_npv"]
    # Coverage ratios use the fee-netted CFADS numerator over the fee-sized debt.
    assert on["llcr"] < fixed_off["llcr"]
    assert on["plcr"] < fixed_off["plcr"]
    # Magnitude sanity: a 175 bps fee on a ~$70M declining facility is a
    # single-digit-percent CFADS haircut, not a rounding artifact and not a collapse.
    haircut = 1.0 - on["total_cfads_usd"] / off["total_cfads_usd"]
    assert 0.01 < haircut < 0.10


def test_rows_carry_the_fx_translated_fee(res_on: Dict[str, Any]) -> None:
    """senior_fee_lkr on each row == the engine's USD fee x that row's spot FX."""
    debt = res_on["debt_result"] or {}
    fees_usd = list(debt["senior_fee_usd"])
    row_to_period = {
        int(m["annual_row_index"]): int(m["debt_period"])
        for m in debt["annual_row_debt_period_map"]
    }
    rows = res_on["annual_rows"]
    total_fee_lkr = 0.0
    for idx, row in enumerate(rows):
        period = row_to_period[idx]
        expected = fees_usd[period] * float(row["fx_rate"])
        assert row["senior_fee_lkr"] == pytest.approx(expected, rel=1e-12), f"row {idx}"
        total_fee_lkr += row["senior_fee_lkr"]
    assert total_fee_lkr > 0.0
    # Year 1 hand-check: 175 bps on the post-IDC opening balance at year-1 spot FX.
    year1_period = row_to_period[0]
    year1_expected = (
        FEE_RATE * debt["debt_outstanding"][year1_period] * float(rows[0]["fx_rate"])
    )
    assert rows[0]["senior_fee_lkr"] == pytest.approx(year1_expected, rel=1e-12)


def test_fee_is_tax_deductible(
    res_on: Dict[str, Any], res_fee_only_off: Dict[str, Any]
) -> None:
    """The fee reduces taxable income year-by-year and total tax overall.

    A/B against the FEE-ONLY-off fixture (#738 posture kept on both sides) so
    the 30%-of-fee shield bound isolates the fee and nothing else.
    """
    rows_on, rows_off = res_on["annual_rows"], res_fee_only_off["annual_rows"]
    assert len(rows_on) == len(rows_off)
    for r_on, r_off in zip(rows_on, rows_off, strict=True):
        assert r_on["taxable_income_lkr"] <= r_off["taxable_income_lkr"] + 1e-6
    tax_on = sum(r["tax_lkr"] for r in rows_on)
    tax_off = sum(r["tax_lkr"] for r in rows_off)
    assert tax_on < tax_off
    # The aggregate saving is bounded by the statutory 30% CIT on the aggregate fee
    # (equality when every fee LKR is eventually deducted inside the horizon; less
    # when loss-carry-forward expiry forfeits some of the shield).
    total_fee_lkr = sum(r["senior_fee_lkr"] for r in rows_on)
    saving = tax_off - tax_on
    assert 0.0 < saving <= total_fee_lkr * 0.30 * 1.001
    # A no-tax year still bears the fee in CFADS: year 1 pays zero tax either way
    # (loss carry-forward) yet its CFADS is lower with the fee on.
    assert rows_on[0]["tax_lkr"] == rows_off[0]["tax_lkr"] == 0.0
    assert rows_on[0]["cfads_usd"] < rows_off[0]["cfads_usd"]


def test_builder_zero_series_is_byte_identical() -> None:
    """An explicit all-zero fee series builds bit-identical rows to None."""
    cfg = _fee_off_config()
    rows_none = build_annual_rows(cfg)
    rows_zero = build_annual_rows(cfg, senior_fee_lkr_series=[0.0] * len(rows_none))
    assert len(rows_none) == len(rows_zero)
    for r_a, r_b in zip(rows_none, rows_zero, strict=True):
        assert r_a == r_b


def test_negative_or_absurd_fee_rates_fail_loud() -> None:
    """CESSPIT: a negative or >=100%/yr fee is a config error, not a silent input."""
    base: Dict[str, Any] = {
        "Financing_Terms": {
            "construction_periods": 1,
            "tenor_years": 2,
            "debt_ratio": 0.5,
            "target_dscr": 1.30,  # no code default since #1429
            "rates": {"usd_nominal": 0.08},
            "mix": {"usd_commercial_min": 1.0},
            "fees": {"guarantee_fee_pct_per_year": -0.0075},
        },
        "capex": {"usd_total": 1_000_000.0},
    }
    rows = [{"year": 1, "cfads_usd": 500_000.0}]
    with pytest.raises(ValueError, match="fees"):
        apply_debt_layer(params=base, annual_rows=rows)
    absurd = copy.deepcopy(base)
    absurd["Financing_Terms"]["fees"] = {"pri_premium_pct_per_year": 1.5}
    with pytest.raises(ValueError, match="fees"):
        apply_debt_layer(params=absurd, annual_rows=rows)
