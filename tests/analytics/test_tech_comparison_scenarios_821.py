"""4-way cross-technology comparison scenarios (#821, #745 follow-up) — tests.

#745 slice-1 shipped the comparison table over the TWO lender configs that existed then (wind +
hybrid). #821 authors the two missing bankable-input columns so the table becomes the full 4-way
(wind / solar / hybrid / hybrid+BESS) set:

  - ``scenarios/dutchbay_solar_only_2025Q4.yaml`` — a 150 MWac fixed-tilt PV lender case (CF 0.1685
    on the frozen PVGIS TMY; #529), on the same lender debt/tax/FX/WACC stack.
  - ``scenarios/dutchbay_hybrid_bess_2025Q4.yaml`` — the wind+solar hybrid with a co-located
    50 MW/200 MWh capacity-charge BESS whose $25M turnkey capex is rolled into ``capex.usd_total``
    (financed, BESS-3), booking a capacity charge additively on top of generation revenue.

These are COMPARISON scenarios (bankable inputs), NOT the committed 5th-gen canon. The load-bearing
guarantee this module pins is KPI-NEUTRALITY: adding these two configs (and their columns to the
comparison table) leaves the committed wind lendercase canon byte-identical — the wind column of the
4-way table still equals ``run_v14_pipeline`` on the lendercase EXACTLY, i.e. the frozen canonical
``project_irr`` / ``min_dscr`` / solved gearing.

These tests assert REAL evidence:
  - each new config runs through the CANONICAL strict pipeline and publishes finite, distinct KPIs;
  - the hybrid+BESS books a NON-ZERO BESS capacity charge additive to generation revenue, and the
    BESS capex is actually financed (usd_total grew by the battery cost — BESS-3, not free revenue);
  - the 4-way emitter yields four distinct columns whose wind column reconciles to the frozen canon.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from analytics.pipeline_v14_enhanced import run_v14_pipeline
from app.reports.report_model import TechComparisonBlock
from app.reports.tech_comparison_emit import build_tech_comparison_for_scenarios
from tests._canon import LENDER_MIN_DSCR as _CANON_MIN_DSCR
from tests._canon import LENDER_PROJECT_IRR as _CANON_PROJECT_IRR
from tests._lender_inputs import lender_solved_gearing

REPO_ROOT = Path(__file__).resolve().parents[2]
SCEN = REPO_ROOT / "scenarios"

WIND_SCENARIO = SCEN / "dutchbay_lendercase_2025Q4.yaml"
SOLAR_SCENARIO = SCEN / "dutchbay_solar_only_2025Q4.yaml"
HYBRID_SCENARIO = SCEN / "dutchbay_hybrid_windsolar_2025Q4.yaml"
HYBRID_BESS_SCENARIO = SCEN / "dutchbay_hybrid_bess_2025Q4.yaml"

#: The frozen committed 5th-gen wind lendercase canon (tests/_canon.py, #955 — the
#: KPI-neutrality gate). Gearing is not part of the canonical KPI vector, so it stays local.
#: #1397 re-baseline: sizing on levered-tax CFADS supports nine more 0.0025 solver
#: steps on the wind lendercase, 0.355 -> 0.3775. Solar is unchanged at 0.1775 (its
#: binding period is not the one the extra shield relieves).
#: #1577: 14 turbines shrink the levy-inclusive capex and CFADS, and the solver lands three
#: steps lower, 0.3775 -> 0.37.
#: #1845: annual-covenant sizing binds the year-1 fold too, 0.37 -> 0.3475.
#: #2541 (2026-12-20): EN-206 147 MW / 417.1 GWh, 0.3475 -> 0.3325. Derived from the
#: golden fixture's facility over the YAML levy-inclusive capex, not a literal.
_CANON_GEARING = lender_solved_gearing()


# --------------------------------------------------------------------------- #
# The two new configs exist and run through the canonical strict pipeline.
# --------------------------------------------------------------------------- #
def test_new_scenario_files_exist() -> None:
    """Both #821 bankable-input configs are present on disk (the emitter fail-loud needs the paths)."""
    assert SOLAR_SCENARIO.exists()
    assert HYBRID_BESS_SCENARIO.exists()


def test_solar_only_runs_canonically_with_finite_distinct_kpis() -> None:
    """The solar-only config validates + runs; its economics are finite and distinct from wind."""
    solar = run_v14_pipeline(config=str(SOLAR_SCENARIO), validation_mode="strict")
    wind = run_v14_pipeline(config=str(WIND_SCENARIO), validation_mode="strict")
    s_irr = solar["kpis"]["project_irr"]
    # #1874 (revenue SSCL dropped; IPP supply to CEB is exempt): -4.73% -> -4.45%.
    assert s_irr == pytest.approx(-0.04452870075898073)
    # A real, distinct second technology — the lower-CF flat-LKR PV is materially worse than wind,
    # not a copy of it (a spurious pass would be s_irr == wind_irr).
    assert s_irr != wind["kpis"]["project_irr"]
    assert s_irr < wind["kpis"]["project_irr"]
    # The solar column carries its OWN dual-DSCR solved gearing (distinct from wind's 0.41).
    solved = solar["debt_result"]["dual_dscr"]["solved_gearing"]
    # #1874 (revenue SSCL dropped): 0.1775 -> 0.185, the higher CFADS carrying more debt.
    assert solved == pytest.approx(0.185)
    assert solved != _CANON_GEARING


def test_hybrid_bess_books_financed_additive_capacity_charge() -> None:
    """The BESS capacity charge is booked ADDITIVELY on top of generation, and its capex is financed.

    Real evidence (BESS-3), not a trivially-true identity:
      - year-1 ``bess_revenue_lkr`` equals R x power_mw x 12 (1,752,500 x 50 x 12) exactly, R
        being the NSO 250 MW bid-clearing level committed in v15.11.0 (was 5,000,000);
      - generation revenue is still positive alongside it (additive, not a replacement);
      - the financed ``capex.usd_total`` grew by the battery cost vs the base hybrid (25M), so the
        project IRR reflects a battery that was paid for, not a free revenue uplift.
    """
    out = run_v14_pipeline(config=str(HYBRID_BESS_SCENARIO), validation_mode="strict")
    rows = out["annual_rows"]
    assert rows, "hybrid+BESS produced no annual rows"
    expected_year1_charge = 1_752_500 * 50 * 12  # R x power_mw x 12 (SoH 1.0, year 1)
    assert rows[0]["bess_revenue_lkr"] == pytest.approx(expected_year1_charge)
    assert rows[0]["generation_revenue_lkr"] > 0  # additive, not a replacement

    # BESS-3: the battery is financed — the hybrid+BESS financed capex is the base hybrid's plus 25M.
    # The engine sizes debt as gearing x financed_capex, so financed_capex = debt_total / gearing
    # recovers the base the battery was actually financed against (not a config echo).
    hybrid = run_v14_pipeline(config=str(HYBRID_SCENARIO), validation_mode="strict")
    bess_total = (
        out["debt_result"]["debt_total"]
        / out["debt_result"]["dual_dscr"]["solved_gearing"]
    )
    hybrid_total = (
        hybrid["debt_result"]["debt_total"]
        / hybrid["debt_result"]["dual_dscr"]["solved_gearing"]
    )
    assert bess_total == pytest.approx(
        216_407_200
    )  # #1577: 14-turbine wind (was 224.6M)
    assert bess_total == pytest.approx(hybrid_total + 25_000_000)

    # The battery gives the fourth column distinct, non-trivial economics, and the IRR stays
    # finite. v15.11.0 moved R from an illustrative 5,000,000 to the NSO 250 MW bid-clearing level
    # of 1,752,500 LKR/MW/month. At that rate the tolling revenue no longer covers the financed
    # USD 25M battery, so the BESS now LOWERS project IRR below the plain hybrid (0.164% against
    # 0.307%). Before v15.11.0 it raised it (1.774%). The direction is asserted, not assumed.
    # #1577 (14 turbines): -0.018% against the plain hybrid's 0.111%.
    # #1874 (revenue SSCL dropped): 0.270% against the plain hybrid's 0.404%.
    b_irr = out["kpis"]["project_irr"]
    assert b_irr == pytest.approx(0.00270048922024839)
    assert b_irr < hybrid["kpis"]["project_irr"]


# --------------------------------------------------------------------------- #
# The 4-way comparison table: four distinct columns; wind reconciles to canon.
# --------------------------------------------------------------------------- #
def test_four_way_comparison_columns_are_distinct() -> None:
    """The emitter yields four distinct columns (wind / solar / hybrid / hybrid+BESS)."""
    block = build_tech_comparison_for_scenarios(
        [
            ("Wind", str(WIND_SCENARIO)),
            ("Solar", str(SOLAR_SCENARIO)),
            ("Hybrid", str(HYBRID_SCENARIO)),
            ("Hybrid+BESS", str(HYBRID_BESS_SCENARIO)),
        ]
    )
    assert isinstance(block, TechComparisonBlock)
    assert [r.label for r in block.rows] == ["Wind", "Solar", "Hybrid", "Hybrid+BESS"]
    irrs = [r.project_irr for r in block.rows]
    assert all(v is not None for v in irrs)
    # Four genuinely different economics — no fabricated / duplicated column.
    assert len(set(irrs)) == 4
    gearings = [r.gearing for r in block.rows]
    assert all(g is not None for g in gearings)
    assert len(set(gearings)) == 4


def test_four_way_wind_column_reconciles_to_frozen_canon() -> None:
    """KPI-NEUTRALITY GATE: adding the two columns leaves the wind column on the frozen canon.

    The wind column of the 4-way table must still equal ``run_v14_pipeline`` on the committed
    lendercase EXACTLY — the frozen 5th-gen ``project_irr`` / ``min_dscr`` / solved gearing. If a
    new config or a comparison change perturbed the wind lendercase, this pin fails.
    """
    block = build_tech_comparison_for_scenarios(
        [
            ("Wind", str(WIND_SCENARIO)),
            ("Solar", str(SOLAR_SCENARIO)),
            ("Hybrid", str(HYBRID_SCENARIO)),
            ("Hybrid+BESS", str(HYBRID_BESS_SCENARIO)),
        ]
    )
    wind = block.rows[0]
    wind_run = run_v14_pipeline(config=str(WIND_SCENARIO), validation_mode="strict")
    # Reconciles to the independent canonical run of the same config ...
    assert wind.project_irr == wind_run["kpis"]["project_irr"]
    assert wind.min_dscr == wind_run["kpis"]["min_dscr"]
    # ... and that run is byte-identical to the frozen committed canon.
    assert wind.project_irr == _CANON_PROJECT_IRR
    assert wind.min_dscr == pytest.approx(_CANON_MIN_DSCR)
    assert wind.gearing == pytest.approx(_CANON_GEARING)
