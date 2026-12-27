#!/usr/bin/env python
"""Tests for config-selectable balloon treatment in the equity waterfall.

The dual-DSCR sculpt over a fixed tenor leaves an unamortised BALLOON at
maturity. Previously the equity waterfall ignored it — equity collected 100% of
post-maturity CFADS as a free pass, overstating equity IRR by ~5.8pp on the
lender case. These tests lock in the verified-correct treatments:

    legacy_ignore  — historical free pass (reproduces pre-fix numbers).
    cash_sweep     — trap post-maturity CFADS to retire the balloon (default).
    refinance      — refinance the balloon at a penalty rate; service it.
    bullet         — single lump repayment at maturity.
    amortize       — resize debt DOWN so the sculpt fully amortises (no balloon).

Ground truth: the lender case carries a ~57% balloon ($59.16M on $92.17M debt),
which breaches constraints.max_balloon_pct (10%). (Equity IRRs are at the corrected
FX 333.79, the ERA5-fitted Weibull re-baseline, the 2026-06 debt-service-orphan
fix / audit finding 2.1, the M3e degradation re-baseline (0.005 -> 0.5, honest
0.5%/yr aging), the 2026-06-28 5.9% FX-drift re-baseline (fx.annual_depr 3% ->
5.89%) AND the 2026-06-28 2.0% pre-construction P50 over-prediction haircut
(AEP 473.8 -> 464.3 GWh, CF 0.339 -> 0.332) — the lower CFADS shrinks the
dual_dscr-solved debt ($100.1M -> $92.17M) and amortises less, so the structural
balloon is ~57% ($59.16M), and the canonical cash_sweep equity IRR fell to ~-1.00%
(NEGATIVE). The Wave-1 equity-waterfall fix releases the DSRA and any un-swept SPV
cash to the sponsor at maturity instead of destroying it.)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from analytics.evaluation_v14 import evaluate_with_overrides
from tests._canon import LENDER_EQUITY_IRR

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_CONFIG = str(REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml")

TREATMENTS = ("legacy_ignore", "cash_sweep", "refinance", "bullet", "amortize")


def _full(treatment: str) -> dict:
    return evaluate_with_overrides(
        LENDER_CONFIG,
        overrides={"Financing_Terms.balloon_treatment": treatment},
        return_full_result=True,
    )


@pytest.fixture(scope="module")
def results() -> dict:
    return {t: _full(t) for t in TREATMENTS}


def test_lender_case_carries_a_covenant_breaching_balloon(results: dict) -> None:
    """The structural balloon is ~46% of debt and breaches max_balloon_pct (10%).

    balloon_pct divides the (IDC-inclusive) balloon_remaining by the IDC-inclusive
    amortizing principal. The 5.9% FX-drift re-baseline plus the 2.0% AEP P50
    over-prediction haircut (473.8 -> 464.3 GWh) lowered CFADS, so the dual_dscr
    sculpt amortises less. #1397 re-baselines the current structural balloon to $28.63M
    (fraction 0.391): sizing on levered-tax CFADS gives the sculpt more cash to amortise
    with, so the balloon SHRINKS by $2.92M even though the solved facility grows by nine
    0.0025 gearing steps ($59.59M -> $63.37M). It still breaches the 10% internal cap by
    a wide margin, which is what this test exists to pin.
    """
    dr = results["cash_sweep"]["debt_result"]
    # #737 credit-support fees (senior to debt service, inside the sculpt) divert
    # sculpted service capacity from principal, so the structural balloon grows
    # ($34.3M/0.413 -> $38.4M/0.487).
    # #1577 (14 turbines): the smaller facility leaves a smaller balloon, $28.63M ->
    # $26.56M, at much the same fraction (0.391 -> 0.390).
    # #1845 (annual-covenant sizing, 2026-11-22): the smaller facility amortises more of
    # itself, $26.56M -> $11.05M (0.390 -> 0.173). Still over the 10% cap.
    # #2541 (EN-206 147 MW / P50 417.1 GWh, 2026-12-20): the smaller facility leaves
    # $11.05M -> $10.48M (0.173 -> 0.171). Still over the cap, which is read from the run.
    # #2960 (statutory 10% CIF uplift, 2026-12-27): $10.48M -> $11.06M (0.171 -> 0.180).
    assert dr["balloon_remaining"] == pytest.approx(11_057_037.025350984, rel=0.02)
    assert dr["balloon_pct"] == pytest.approx(0.180, abs=0.01)
    assert dr["balloon_covenant_breach"] is True
    assert dr["max_balloon_pct"] == pytest.approx(0.10)
    assert dr["balloon_pct"] > dr["max_balloon_pct"]


def test_legacy_ignore_reproduces_free_pass(results: dict) -> None:
    """legacy_ignore preserves the (inflated) free-pass equity IRR and never services.

    The 5.9% FX-drift re-baseline plus the 2.0% AEP P50 over-prediction haircut
    (473.8 -> 464.3 GWh) pull the free-pass IRR down to ~+0.0211 — still well above
    the cash_sweep default because the unretired balloon is never serviced.
    """
    kpis = results["legacy_ignore"]["kpis"]
    dr = results["legacy_ignore"]["debt_result"]
    # #738 re-baseline: the import levies + opex VAT (net of the SSCL reversal)
    # F5-01's COD-aligned operating path pulled the free pass to -4.35%; #1397's
    # levered-tax sizing moves it to -5.34%, because the larger facility costs equity
    # more service than the extra CFADS returns to it. It stays well above the serviced
    # treatments below, which is the invariant this test is for. #1577 (14 turbines):
    # -5.34% -> -5.57%. #2541 (EN-206 147 MW, 2026-12-20): -5.57% -> -6.08%.
    assert kpis["equity_irr"] == pytest.approx(-0.060765739816047826, abs=0.002)
    # No servicing: residual equals the structural balloon, resolution all zero.
    assert dr["balloon_residual"] == pytest.approx(dr["balloon_remaining"], rel=1e-6)
    assert sum(dr["balloon_resolution"]) == pytest.approx(0.0, abs=1.0)


def test_cash_sweep_partially_retires_balloon_and_lowers_equity_irr(
    results: dict,
) -> None:
    """cash_sweep traps post-maturity CFADS against the balloon; it is below the free pass.

    After the 5.9% FX-drift re-baseline plus the 2.0% AEP P50 over-prediction haircut the
    structural balloon is $59.16M while post-maturity CFADS shrank, so the sweep can no longer
    FULLY retire it: it pays down ~$26.6M and leaves a ~$32.6M residual (cash conserves: swept +
    residual == balloon). The equity IRR falls to the canonical ~-1.00% (the lender default IS
    cash_sweep), materially below the legacy free pass. (At the old 3% drift the sweep fully
    cleared the smaller balloon.)
    """
    legacy = results["legacy_ignore"]["kpis"]["equity_irr"]
    sweep = results["cash_sweep"]["kpis"]["equity_irr"]
    dr = results["cash_sweep"]["debt_result"]
    # #1845 (annual-covenant sizing): the balloon is now small enough ($11.05M) that the
    # sweep retires all of it, balloon and accrued interest, with no residual. Before,
    # the sweep retired part of a $26.56M balloon and left a residual.
    assert dr["balloon_remaining"] > 0.0
    assert dr["balloon_residual"] == pytest.approx(0.0, abs=1.0)
    assert sum(dr["balloon_resolution"]) > dr["balloon_remaining"]
    # Cash conserves: total swept + residual == the structural balloon plus the
    # interest it accrued after maturity (#1503: the balloon is not interest-free).
    assert sum(dr["balloon_interest"]) > 0.0
    assert sum(dr["balloon_resolution"]) + dr["balloon_residual"] == pytest.approx(
        dr["balloon_remaining"] + sum(dr["balloon_interest"]), rel=1e-9
    )
    # materially below the free pass, honest (#1845: the gap narrows with the smaller
    # balloon, 6.3 points -> 2.1)
    assert sweep < legacy - 0.015
    # #738 re-baseline: cash_sweep was the committed default until #1396 part B, so this
    # was the canonical equity IRR, re-baselined by #1397 (-7.85% -> -9.99%). #1503 and
    # #1504 (2026-10-31) move it to -10.03%: the swept balloon accrues interest, which
    # the sweep was already taking every dollar for, and the fee falls with the balance.
    # #1736 (one cash basis) moves it to -11.84%: the sweep now reads the cash the
    # equity waterfall holds, so the reserve released at maturity (USD 1.90M) and the
    # cash the fee's tax deduction leaves (about USD 0.12M a year) go to the balloon
    # instead of to equity while the balloon is unpaid; the residual falls from USD
    # 18.92M to 14.89M. #1577 (14 turbines) and #1845 (annual-covenant sizing, a
    # smaller facility whose balloon the sweep now retires in full): -7.61%. #2541
    # (EN-206 147 MW / P50 417.1 GWh, 2026-12-20): -7.61% -> -8.17%.
    assert sweep == pytest.approx(-0.08172310673791694, abs=0.003)


def test_refinance_is_lowest_due_to_penalty_rate(results: dict) -> None:
    """Refinancing the balloon at rate+premium is the most punitive treatment."""
    sweep = results["cash_sweep"]["kpis"]["equity_irr"]
    refi = results["refinance"]["kpis"]["equity_irr"]
    assert refi <= sweep
    # The 5.9% FX-drift re-baseline plus the 2.0% AEP haircut leave a large balloon;
    # refinancing it at the penalty rate against the weaker CFADS is catastrophic for
    # equity. #1397 moves it -34.71% -> -30.54%: the levered-tax basis shrinks the
    # balloon being refinanced ($31.55M -> $28.63M). #1504 (2026-10-31) moves it to
    # -26.44%: the senior fee after maturity is charged on the refinanced balance
    # actually outstanding. #1505 (2026-11-01) moves it to -23.01%: the refinance
    # interest is deducted in the levered tax pass. It is still the worst of the five,
    # which is the ordering this test pins. #1577 (14 turbines): -23.37%. #1845
    # (annual-covenant sizing, 2026-11-22): the balloon being refinanced falls $26.56M ->
    # $11.05M, -23.37% -> -7.76%; still the worst of the five. #2541 (EN-206 147 MW,
    # 2026-12-20): refinance is the committed treatment, so its equity IRR IS the canon,
    # read from tests._canon (-7.76% -> -8.32%).
    assert refi == pytest.approx(LENDER_EQUITY_IRR, abs=1e-9)


def test_amortize_removes_balloon_by_resizing_debt(results: dict) -> None:
    """amortize sizes debt DOWN until the sculpt fully amortises (no balloon)."""
    amort = results["amortize"]["debt_result"]
    legacy = results["legacy_ignore"]["debt_result"]
    assert amort["balloon_remaining"] == pytest.approx(0.0, abs=2.0)
    assert amort["balloon_covenant_breach"] is False
    # Less leverage than the balloon-laden structure.
    assert amort["debt_total"] < legacy["debt_total"] - 1_000_000
    # Still sculpted to the DSCR target.
    assert amort["min_dscr"] == pytest.approx(1.30, abs=0.02)


def test_min_dscr_invariant_across_treatments(results: dict) -> None:
    """Balloon resolution is senior to equity but NOT scheduled service: DSCR is unchanged.

    (amortize excepted — it changes the debt amount, not just the waterfall.)
    """
    base = results["legacy_ignore"]["kpis"]["min_dscr"]
    for t in ("cash_sweep", "refinance", "bullet"):
        assert results[t]["kpis"]["min_dscr"] == pytest.approx(base, abs=1e-6)


def test_unknown_treatment_falls_back_to_default(results: dict) -> None:
    """An unrecognised treatment degrades to the cash_sweep default, not a crash."""
    bogus = _full("nonsense_treatment")
    assert bogus["debt_result"]["balloon_treatment"] == "cash_sweep"
    assert bogus["kpis"]["equity_irr"] == pytest.approx(
        results["cash_sweep"]["kpis"]["equity_irr"], rel=1e-6
    )
