"""Wind-resource AEP sensitivity in the lender report (#1615 step B).

The AEP cluster's tornado and Monte Carlo reach the report through one seam, as a labelled
resource sensitivity beside the committed basis, reconciled against it, never in its place.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Mapping

import pytest

from analytics.scenario_loader import load_scenario_config
from app.reports.aep_resource_sensitivity import (
    AEP_MC_N_SAMPLES,
    SECTION_AEP_RESOURCE,
    build_aep_resource_sensitivity,
)
from app.reports.renderer import render_report_html
from app.reports.report_model import AepResourceSensitivityBlock

_REPO_ROOT = Path(__file__).resolve().parents[2]
_LENDER_CFG = _REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"

#: The committed basis the finance run carries, as the pipeline records it.
_RUN_RESULT: Dict[str, Any] = {
    "yield_reconciliation": {
        "implied_net_aep_gwh": 433.0,
        "p90": {"frozen_net_aep_p90_gwh": 377.3},
    }
}


@pytest.fixture(scope="module")
def scenario() -> Dict[str, Any]:
    import copy

    cfg = copy.deepcopy(dict(load_scenario_config(str(_LENDER_CFG))))
    pc = cfg.get("resource", {}).get("power_curve", {})
    if pc.get("curve_key") == "envision_en206_10p5_rho1148":
        pc["curve_key"] = "iea_reference_10mw"
        pc["source_id"] = "IEA_REFERENCE_10MW_198_PC"
        pc["source_type"] = "REFERENCE"
        pc["air_density_ref_kgm3"] = 1.225
        pc["alt_curve_key"] = "dtu_reference_10mw"
        pc.pop("external_only", None)
    return cfg


@pytest.fixture(scope="module")
def block(scenario: Dict[str, Any]) -> AepResourceSensitivityBlock:
    built = build_aep_resource_sensitivity(scenario, _RUN_RESULT)
    assert isinstance(built, AepResourceSensitivityBlock), built
    return built


# ── the figures ───────────────────────────────────────────────────────────────


def test_the_cluster_base_reconciles_to_the_committed_basis_before_the_haircut(
    scenario: Dict[str, Any], block: AepResourceSensitivityBlock
) -> None:
    haircut = float(scenario["resource"]["uncertainty"]["p50_haircut_pct"])
    pre_haircut = 433.0 / (1.0 - haircut / 100.0)
    # The analytic integral lands on the committed modelled P50 within 0.5%: two AEP
    # figures in one report, and the reason they differ is the stated haircut.
    assert abs(block.base_net_aep_gwh - pre_haircut) / pre_haircut < 0.005
    assert block.committed_p50_gwh == 433.0
    assert block.committed_p90_gwh == 377.3


def test_the_tornado_sweeps_every_resource_driver_widest_first(
    block: AepResourceSensitivityBlock,
) -> None:
    drivers = [r.driver for r in block.tornado]
    assert sorted(drivers) == sorted(
        ["Mean wind speed", "Shear exponent", "Loss stack (relative)", "Power curve"]
    )
    swings = [r.swing_gwh for r in block.tornado]
    assert swings == sorted(swings, reverse=True)
    for row in block.tornado:
        assert row.swing_gwh == pytest.approx(abs(row.high_gwh - row.low_gwh), abs=0.01)


def test_the_monte_carlo_uses_the_scenario_uncertainty_and_exceedance_order(
    scenario: Dict[str, Any], block: AepResourceSensitivityBlock
) -> None:
    assert block.weibull_uncertainty_pct == float(
        scenario["monte_carlo"]["weibull_uncertainty_pct"]
    )
    assert block.mc_n_samples == AEP_MC_N_SAMPLES
    # Exceedance convention: P50 >= P75 >= P90 >= P99.
    assert block.mc_p50_gwh >= block.mc_p75_gwh >= block.mc_p90_gwh >= block.mc_p99_gwh
    # The MC centre sits on the cluster base: the spread is resource uncertainty, not a
    # shifted basis.
    assert (
        abs(block.mc_p50_gwh - block.base_net_aep_gwh) / block.base_net_aep_gwh < 0.01
    )


def test_the_section_is_reproducible(scenario: Dict[str, Any]) -> None:
    first = build_aep_resource_sensitivity(scenario, _RUN_RESULT)
    second = build_aep_resource_sensitivity(scenario, _RUN_RESULT)
    assert first == second


def test_the_reconciliation_says_why_the_figures_differ(
    block: AepResourceSensitivityBlock,
) -> None:
    text = " ".join(block.reconciliation)
    assert "pre-construction over-prediction haircut" in text
    assert "IEC 61400-15-2" in text
    assert "monte_carlo.weibull_uncertainty_pct" in text
    assert "the report basis stays the committed figure" in text


def test_without_a_committed_basis_no_comparison_is_claimed(
    scenario: Dict[str, Any],
) -> None:
    built = build_aep_resource_sensitivity(scenario, {})
    assert isinstance(built, AepResourceSensitivityBlock)
    assert built.committed_p50_gwh is None and built.committed_p90_gwh is None
    # The method line, and the note on the tornado's shared ranges (#2697).
    assert len(built.reconciliation) == 2
    assert "Shared defaults that belong to no project" in built.reconciliation[1]


# ── not run, with a reason ────────────────────────────────────────────────────


def _without(scenario: Mapping[str, Any], dotted: str) -> Dict[str, Any]:
    import copy

    out = copy.deepcopy(dict(scenario))
    *head, last = dotted.split(".")
    node: Any = out
    for key in head:
        node = node[key]
    node.pop(last)
    return out


@pytest.mark.parametrize(
    ("dropped", "named"),
    [
        ("wind_resource", "wind_resource"),
        ("wind_resource.weibull_k", "weibull_k"),
        ("resource.losses", "resource.losses"),
        ("resource.power_curve.curve_key", "curve_key"),
        ("monte_carlo.weibull_uncertainty_pct", "weibull_uncertainty_pct"),
    ],
)
def test_a_missing_input_is_a_stated_reason_not_a_default(
    scenario: Dict[str, Any], dropped: str, named: str
) -> None:
    built = build_aep_resource_sensitivity(_without(scenario, dropped), _RUN_RESULT)
    assert isinstance(built, str)
    assert built.startswith("not run:")
    assert named in built


def test_the_section_name_is_stable() -> None:
    assert SECTION_AEP_RESOURCE.startswith("Wind resource sensitivity")


# ── the rendered section ──────────────────────────────────────────────────────


def _render(block: AepResourceSensitivityBlock | None) -> str:
    from app.models.inputs import WindFarmInputs
    from app.reports.report_orchestration import (
        ORDINARY_REPORT_SENSITIVITY_PROFILE,
        build_report_context_from_case,
        compute_report_sensitivity,
        run_report_case,
    )

    inputs = WindFarmInputs(
        scenario_variant="lendercase",
        site_name="Report seam",
        capacity_mw=147.0,  # reconciles with the frozen AEP (tests/app/test_api.py)
        capacity_factor=0.324,
        project_life_years=20,
        ppa_price_lkr_per_kwh=20.30,
        ppa_term_years=20,
        capex_total_usd=159_600_000.0,
        opex_annual_usd=5_000_000.0,
        fx_start_lkr_per_usd=333.79,
    )
    case = run_report_case(inputs, generated_at="2026-11-21T00:00:00+00:00")
    bundle = compute_report_sensitivity(
        case.scenario_config,
        profile=ORDINARY_REPORT_SENSITIVITY_PROFILE,
        tornado_computer=lambda _s: None,
        morris_computer=lambda _s, *, n_trajectories: None,
        pawn_computer=lambda _s, *, n, s: None,
    )
    return render_report_html(
        build_report_context_from_case(case, bundle, aep_resource_sensitivity=block)
    )


def test_the_section_is_labelled_and_carries_f5(
    block: AepResourceSensitivityBlock,
) -> None:
    html = _render(block)
    section = html.split("Wind Resource Sensitivity &mdash; Net AEP", 1)[1].split(
        "</section>", 1
    )[0]
    section = " ".join(section.split())
    assert "not the report basis" in section
    assert "no bankable resource claim" in section
    assert "Mean wind speed" in section
    assert "Committed basis" in section
    assert "377.3 GWh" in section
    assert "Why the figures differ" in section
    assert '<p class="muted f5-caption"><strong>Non-reliance:</strong>' in section


def test_no_block_means_no_section() -> None:
    html = _render(None)
    assert "Wind Resource Sensitivity" not in html


# ── a fixed reference: the lender case at seed 42 ─────────────────────────────
#
# Pinned so that a swapped low/high case, a wrong-signed haircut, an ignored
# monte_carlo.weibull_uncertainty_pct, a stated seed or draw count that the run did not use,
# or a misplaced P-value fails here (assurance lane on #1854, mutants that the property tests
# above let through). Recompute only on a deliberate change to the cluster or the scenario,
# with the reason in the commit.

_REFERENCE_TORNADO = [
    ("Mean wind speed", "-5%", 396.161, "+5%", 486.546),
    (
        "Power curve",
        "alt:dtu_reference_10mw",
        371.547,
        "oem:iea_reference_10mw",
        442.059,
    ),
    ("Shear exponent", "-0.04", 427.417, "+0.04", 456.790),
    ("Loss stack (relative)", "-20%", 456.436, "+20%", 427.997),
]
_REFERENCE_MC = {"p50": 440.8, "p75": 377.4, "p90": 316.1, "p99": 223.6, "mean": 435.6}


def test_the_lender_case_matches_its_fixed_reference(
    block: AepResourceSensitivityBlock,
) -> None:
    assert block.base_net_aep_gwh == 442.1
    assert [
        (r.driver, r.low_label, round(r.low_gwh, 3), r.high_label, round(r.high_gwh, 3))
        for r in block.tornado
    ] == _REFERENCE_TORNADO
    assert (
        block.mc_p50_gwh,
        block.mc_p75_gwh,
        block.mc_p90_gwh,
        block.mc_p99_gwh,
        block.mc_mean_gwh,
    ) == tuple(_REFERENCE_MC.values())
    assert block.mc_cv == 0.2034
    assert (block.mc_n_samples, block.mc_seed, block.weibull_uncertainty_pct) == (
        2000,
        42,
        10.0,
    )
    assert (block.committed_p50_gwh, block.committed_p90_gwh) == (433.0, 377.3)
    assert (
        "before it the committed basis is about 441.8 GWh, a difference of +0.1%."
        in block.reconciliation[1]
    )
    assert "differs from the committed P90 of 377.3 GWh by -16.2%" in (
        block.reconciliation[2]
    )


def test_the_monte_carlo_spread_follows_the_scenario_uncertainty(
    scenario: Dict[str, Any], block: AepResourceSensitivityBlock
) -> None:
    narrower = dict(scenario)
    narrower["monte_carlo"] = {
        **scenario["monte_carlo"],
        "weibull_uncertainty_pct": 5.0,
    }
    built = build_aep_resource_sensitivity(narrower, _RUN_RESULT)
    assert isinstance(built, AepResourceSensitivityBlock)
    assert built.weibull_uncertainty_pct == 5.0
    assert built.mc_cv < block.mc_cv
    assert built.mc_p90_gwh > block.mc_p90_gwh


def test_the_printed_tables_carry_the_reference_figures(
    block: AepResourceSensitivityBlock,
) -> None:
    html = _render(block)
    section = html.split("Wind Resource Sensitivity &mdash; Net AEP", 1)[1].split(
        "</section>", 1
    )[0]
    section = " ".join(section.split())
    assert (
        '<td>Mean wind speed</td> <td>-5%</td> <td class="num">396.2 GWh</td> '
        '<td>+5%</td> <td class="num">486.5 GWh</td>'
    ) in section
    assert (
        '<tr><td>P75</td><td class="num">377.4 GWh</td><td class="num">&mdash;</td></tr>'
        in section
    )
    assert (
        '<tr><td>P90</td><td class="num">316.1 GWh</td> '
        '<td class="num">377.3 GWh</td></tr>'
    ) in section
    assert "2,000 draws of the Weibull A and k" in section
    assert "10% one-sigma (seed 42)" in section


def test_the_density_correction_needs_both_densities(
    scenario: Dict[str, Any], block: AepResourceSensitivityBlock
) -> None:
    resource = dict(scenario["resource"])
    curve = dict(resource["power_curve"])
    curve.pop("air_density_ref_kgm3", None)
    resource["power_curve"] = curve
    wr = dict(scenario["wind_resource"])
    wr.pop("air_density_ref_kgm3", None)
    site_only = {**scenario, "resource": resource, "wind_resource": wr}
    built = build_aep_resource_sensitivity(site_only, _RUN_RESULT)
    assert isinstance(built, AepResourceSensitivityBlock)
    # The tornado drops its correction on site density alone, so the Monte Carlo and the
    # note do too.
    assert "air-density correction" not in built.reconciliation[0]
    assert built.mc_p50_gwh != block.mc_p50_gwh


# ── domain lane on #1854 at 13f9f23b: F1, F2 and F3 ───────────────────────────


@pytest.mark.parametrize(
    "name",
    ["dutchbay_hybrid_windsolar_2025Q4.yaml", "dutchbay_hybrid_bess_2025Q4.yaml"],
)
def test_a_hybrid_run_is_not_compared_with_its_combined_committed_basis(
    name: str,
) -> None:
    # The committed P50/P90 of a wind+solar run cover both technologies. The wind cluster
    # must not be set beside them as if the gap were the haircut or the uncertainty model.
    hybrid = dict(load_scenario_config(str(_REPO_ROOT / "scenarios" / name)))
    combined = {
        "yield_reconciliation": {
            "implied_net_aep_gwh": 506.9,
            "p90": {"frozen_net_aep_p90_gwh": 443.9},
        }
    }
    built = build_aep_resource_sensitivity(hybrid, combined)
    assert isinstance(built, AepResourceSensitivityBlock), built
    assert built.committed_p50_gwh is None and built.committed_p90_gwh is None
    text = " ".join(built.reconciliation)
    assert "not wind-only" in text and "solar, wind" in text
    assert "differs by" not in text and "haircut" not in text
    assert "506.9" not in text and "443.9" not in text
    assert "Committed basis" not in _render(built)


def test_storage_alone_does_not_make_the_basis_mixed(scenario: Dict[str, Any]) -> None:
    import copy

    with_battery = copy.deepcopy(scenario)
    techs = with_battery.setdefault("generation", {}).setdefault("technologies", {})
    techs["bess_1"] = {"type": "bess", "power_mw": 50.0, "energy_mwh": 200.0}
    built = build_aep_resource_sensitivity(with_battery, _RUN_RESULT)
    assert isinstance(built, AepResourceSensitivityBlock)
    assert built.committed_p50_gwh == 433.0


def test_the_note_works_from_the_committed_figure_the_table_prints(
    scenario: Dict[str, Any],
) -> None:
    # The pipeline carries the unrounded implied P50; the table prints it to one decimal,
    # and the note's arithmetic uses the same printed value.
    unrounded = {
        "yield_reconciliation": {
            "implied_net_aep_gwh": 433.048848,
            "p90": {"frozen_net_aep_p90_gwh": 377.3},
        }
    }
    built = build_aep_resource_sensitivity(scenario, unrounded)
    assert isinstance(built, AepResourceSensitivityBlock)
    assert built.committed_p50_gwh == 433.0
    assert (
        "before it the committed basis is about 441.8 GWh, a difference of +0.1%."
        in built.reconciliation[1]
    )


def test_a_silent_haircut_is_read_as_the_default_the_summary_applies(
    scenario: Dict[str, Any],
) -> None:
    silent = _without(scenario, "resource.uncertainty.p50_haircut_pct")
    built = build_aep_resource_sensitivity(silent, _RUN_RESULT)
    assert isinstance(built, AepResourceSensitivityBlock)
    line = built.reconciliation[1]
    assert "carries a 5% pre-construction over-prediction haircut" in line
    assert "recommended default" in line


_SYNTHETIC_EN206_CSV = """# source,"PMD-004447 Rev A"
# turbine,Envision EN-206/10.5
# air_density_kgm3,1.148
wind_speed_ms,power_kw,thrust_coefficient
3,0,0.80
4,500,0.80
5,1200,0.80
6,2200,0.78
7,3600,0.75
8,5400,0.70
9,7500,0.62
10,9400,0.52
11,10500,0.42
12,10500,0.34
15,10500,0.20
20,10500,0.10
25,10500,0.05
"""


def test_en206_synthetic_aligns_mc_and_alt_density(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Synthetic 1.148 kg/m³ EN-206 curve aligns MC to base and IEA alt arm to 1.225."""
    csv_path = tmp_path / "en206_synthetic.csv"
    csv_path.write_text(_SYNTHETIC_EN206_CSV, encoding="utf-8")
    monkeypatch.setenv("DUTCHBAY_EN206_CURVE_CSV", str(csv_path))
    raw_cfg = dict(load_scenario_config(str(_LENDER_CFG)))
    built = build_aep_resource_sensitivity(raw_cfg, _RUN_RESULT)
    assert isinstance(built, AepResourceSensitivityBlock), built
    assert (
        abs(built.mc_p50_gwh - built.base_net_aep_gwh) / built.base_net_aep_gwh < 0.01
    )
    alt_row = next(r for r in built.tornado if r.driver == "Power curve")
    assert alt_row.low_label == "alt:iea_reference_10mw"
    assert round(alt_row.low_gwh, 3) == 442.059


@pytest.mark.skipif(
    not os.environ.get("DUTCHBAY_EN206_CURVE_CSV"),
    reason="EN-206 curve is external_only in CI",
)
def test_en206_private_extract_parity() -> None:
    """Private EN-206 extract reconciles pre-haircut base, MC P50, and IEA alt arm."""
    raw_cfg = dict(load_scenario_config(str(_LENDER_CFG)))
    en206_run_result: Dict[str, Any] = {
        "yield_reconciliation": {
            "implied_net_aep_gwh": 417.1,
            "p90": {"frozen_net_aep_p90_gwh": 363.2},
        }
    }
    built = build_aep_resource_sensitivity(raw_cfg, en206_run_result)
    assert isinstance(built, AepResourceSensitivityBlock), built
    pre_haircut = 417.1 / 0.98
    assert abs(built.base_net_aep_gwh - pre_haircut) / pre_haircut < 0.005
    assert (
        abs(built.mc_p50_gwh - built.base_net_aep_gwh) / built.base_net_aep_gwh < 0.01
    )
    alt_row = next(r for r in built.tornado if r.driver == "Power curve")
    assert alt_row.low_label == "alt:iea_reference_10mw"
    assert round(alt_row.low_gwh, 3) == 442.059
