"""AACE estimate class + accuracy band + LandBOSSE BoP split — gap #7.

Lifts the AACE estimate class out of the QRA-only path into a first-class, config-first
attribute with an expected-accuracy band, and uses the band as a sanity-floor for the
probabilistic-CAPEX 1-sigma. The canonical CAPEX is unchanged (the BoP split sums to the
prior total), so economics are unaffected.
"""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

from analytics.cost.estimate_class import (
    accuracy_band,
    default_estimate_class,
    resolve_accuracy_band,
    resolve_estimate_class,
)
from tests._canon import LENDER_PROJECT_IRR
from tests._lender_inputs import lender_levy_inclusive_capex_usd

warnings.filterwarnings("ignore")
REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER = str(REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml")


def test_default_class_is_config_sourced() -> None:
    assert (
        default_estimate_class() == 3
    )  # config/defaults.yaml cost_reference.estimate_class


def test_scenario_override_then_default() -> None:
    assert resolve_estimate_class({"capex": {"estimate_class": 2}}) == 2
    assert resolve_estimate_class({"capex": {}}) == 3  # falls back to default


def test_accuracy_band_and_implied_sigma() -> None:
    b = accuracy_band(3)
    assert (b.low_pct, b.high_pct) == (-15.0, 22.0)
    # implied 1-sigma = (|low| + high) / 2 / 2  (band ~= +/-2 sigma)
    assert b.implied_sigma_pct == pytest.approx((15.0 + 22.0) / 2.0 / 2.0)  # 9.25
    # tighter class -> tighter band
    assert accuracy_band(1).implied_sigma_pct < accuracy_band(5).implied_sigma_pct


def test_canonical_is_class_3() -> None:
    from analytics.scenario_loader import load_scenario_config

    assert resolve_estimate_class(load_scenario_config(LENDER)) == 3
    assert resolve_accuracy_band(load_scenario_config(LENDER)).estimate_class == 3


def test_mc_sigma_floored_to_class_band() -> None:
    from analytics.cost.mc_capex import run_capex_mc

    # 5% is tighter than Class 3 implies (9.25%) -> floored
    floored = run_capex_mc(LENDER, n_samples=8, sigma_pct=5.0, seed=1)
    assert floored.sigma_pct == pytest.approx(9.25, abs=0.01)
    # 12% (the QRA value) exceeds the class floor -> unchanged
    free = run_capex_mc(LENDER, n_samples=8, sigma_pct=12.0, seed=1)
    assert free.sigma_pct == pytest.approx(12.0)


def test_cost_block_surfaces_estimate_class() -> None:
    from api.pipeline_api import RunPipelineRequest, run_pipeline

    resp = run_pipeline(RunPipelineRequest(config_path=LENDER))
    assert resp.cost.estimate_class == 3
    assert resp.cost.accuracy_low_pct == -15.0
    assert resp.cost.accuracy_high_pct == 22.0
    # #738: the cost block reports the FINANCED (levy-inclusive) capex — base
    # 159.6M + the PRUDENT $8.2593M duties. projIRR is the #738 canon.
    # #1577 (14 turbines): 151.4072M + 7.70814M duties. #2541 (2026-12-20): the capex is
    # read from the YAML levy cascade and projIRR from tests._canon, not literals.
    assert resp.cost.capex_total_usd == pytest.approx(
        lender_levy_inclusive_capex_usd(), rel=1e-4
    )
    assert resp.kpis.project_irr == pytest.approx(LENDER_PROJECT_IRR, abs=1e-9)
