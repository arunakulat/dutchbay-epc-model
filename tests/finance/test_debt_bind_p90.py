"""The bankable P90 (downside) case can BIND debt sizing — gap #5.

Best practice sizes to min(P50-DSCR, P90-DSCR). Previously the dual-DSCR P90/P99
capacity was computed into lender-pack metadata but never resized the gearing (only
the P50 solve drove it), and the report-only downside used a flat 0.80 CFADS proxy
instead of the real bankable P90 AEP. This adds an opt-in `Financing_Terms.bind_downside`
(default off) that solves a second gearing against P90 CFADS (rescaled by the real
P90/P50 AEP ratio) at `target_dscr_p90` and applies min(P50, P90). Default-off preserves
canonical economics exactly.
"""

from __future__ import annotations

import json
import warnings
from pathlib import Path

import pytest

from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.scenario_loader import load_scenario_config
from tests._canon import LENDER_EQUITY_IRR, LENDER_MIN_DSCR, LENDER_PROJECT_IRR
from tests._lender_inputs import REPO_ROOT as _INPUTS_ROOT
from tests._lender_inputs import lender_solved_gearing, lender_yaml

warnings.filterwarnings("ignore")
REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER = str(REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml")


def _yaml_p50_p90_gwh() -> tuple[float, float]:
    """The bankable P50 / 1-yr P90 the YAML declares, cross-checked to its AEP summary.

    #2541: read from ``expected_results`` (what the sizer consumes) and tied to the
    exceedance block of the YAML's own ``resource.aep_summary_path`` instead of
    restating 404.4 / 464.3 (the #1577 IEA-10MW figures).
    """
    cfg = lender_yaml()
    er = cfg["expected_results"]
    p50 = float(er["net_aep_p50_gwh"])
    p90 = float(er["net_aep_p90_gwh"])
    summary_path = _INPUTS_ROOT / str(cfg["resource"]["aep_summary_path"])
    exceedance = json.loads(summary_path.read_text(encoding="utf-8"))["exceedance"]
    assert p50 == pytest.approx(float(exceedance["net_aep_p50_gwh"]), abs=1e-9)
    assert p90 == pytest.approx(float(exceedance["net_aep_p90_1yr_gwh"]), abs=1e-9)
    return p50, p90


def _run(**fin_overrides):
    cfg = dict(load_scenario_config(LENDER))
    cfg["Financing_Terms"] = {**cfg["Financing_Terms"], **fin_overrides}
    r = run_v14_pipeline(config=cfg)
    return r["kpis"], (r.get("debt_result") or {}).get("dual_dscr") or {}


def test_default_off_preserves_canonical() -> None:
    kpis, d = _run()  # no bind_downside -> default off
    # Canonical after the #738 import-levy re-baseline (2026-07-05): PRUDENT duties
    # capitalized on the imported capex share + 18% opex VAT, net of the revenue-SSCL
    # exemption reversal — projIRR ~1.46%, equity IRR ~-5.84%, and the fee+levy-
    # inclusive sculpt solves ~0.41 gearing on the grossed ($167.86M) base.
    assert kpis["project_irr"] == pytest.approx(LENDER_PROJECT_IRR, abs=0.003)
    assert kpis["equity_irr"] == pytest.approx(LENDER_EQUITY_IRR, abs=0.003)
    assert kpis["min_dscr"] == pytest.approx(LENDER_MIN_DSCR, abs=0.02)
    # P50 is the sole driver; the detail uses the legacy flat-factor downside.
    assert d["binding_production_case"] == "P50"
    assert d["downside_source"] == "flat_factor"
    assert d["downside_ratio"] == pytest.approx(
        float(lender_yaml()["Financing_Terms"]["dscr_p99_downside_factor"]), abs=1e-6
    )
    assert "solved_gearing_p90" not in d
    # No downside solve => no P90 target detail either (report renders no P90 rows).
    assert "target_dscr_p90" not in d
    # PR-B UIP LKR rate + #737 fees + #738 levies, sculpted on the grossed base; #1397
    # lifts it 0.355 -> 0.3775 by sculpting on levered-tax CFADS; #1845's annual-covenant
    # basis also binds the year-1 fold, 0.3775 -> 0.3475; #2541's EN-206 147 MW re-pin
    # lowers it to 0.3325 (fixture facility over the YAML levy-inclusive capex).
    assert d["solved_gearing_p50"] == pytest.approx(lender_solved_gearing(), abs=1e-6)


def test_p90_binds_when_floor_is_high() -> None:
    kpis, d = _run(bind_downside=True, target_dscr_p90=1.20)
    assert d["binding_production_case"] == "P90"
    assert d["solved_gearing_p90"] < d["solved_gearing_p50"]  # downside deleverages
    assert d["solved_gearing"] == pytest.approx(d["solved_gearing_p90"], abs=1e-6)
    # The resolved P90 DSCR target is recorded on the detail for the lender pack (#613).
    assert d["target_dscr_p90"] == pytest.approx(1.20, abs=1e-6)
    # the real bankable P90/P50 AEP ratio (#2541: 363.2/417.1 = 0.871 on EN-206, read
    # from the YAML and its AEP summary), NOT the flat 0.80
    assert d["downside_source"] == "p90_aep"
    p50_gwh, p90_gwh = _yaml_p50_p90_gwh()
    assert d["downside_ratio"] == pytest.approx(p90_gwh / p50_gwh, abs=1e-6)
    # the base-case DSCR floor still holds (the structure is only ever MORE conservative)
    assert kpis["min_dscr"] >= 1.30 - 0.02


def test_low_p90_floor_keeps_p50_binding() -> None:
    # At a 0.65 P90 floor the canonical still clears the downside, so P50 binds and
    # gearing is unchanged from the default solve. (The crossover keeps dropping as the
    # deal weakens: the 5.9% FX-drift re-baseline moved it below 1.00; the #737
    # credit-support fees — a fixed charge that eats a LARGER share of the scaled-down
    # P90 CFADS — moved it below 0.80, to between 0.65 and 0.70.)
    _, d_off = _run()
    _, d_on = _run(bind_downside=True, target_dscr_p90=0.65)
    assert d_on["binding_production_case"] == "P50"
    assert d_on["solved_gearing"] == pytest.approx(d_off["solved_gearing"], abs=1e-6)


def test_explicit_downside_factor_override() -> None:
    _, d = _run(bind_downside=True, target_dscr_p90=1.20, downside_cfads_factor=0.70)
    assert d["downside_source"] == "explicit_factor"
    assert d["downside_ratio"] == pytest.approx(0.70, abs=1e-6)
