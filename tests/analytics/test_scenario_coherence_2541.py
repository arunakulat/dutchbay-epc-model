"""Read-only scenario coherence checks (#2541, Role A; REAL-YAML-first #2541/7810629302)."""

import copy
import json
from pathlib import Path

import pytest
import yaml

from analytics.scenario_coherence import (
    HOLD,
    NOT_APPLICABLE,
    PASS,
    RULES_PATH,
    CoherenceRulesError,
    EvaluatedConfigError,
    check_scenario_coherence,
    coherence_report,
    load_rules,
)
from scripts import scenario_coherence as cli

ROOT = Path(__file__).resolve().parents[2]
LENDER = ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"

# A coherent synthetic scenario: 14 x 10 MW = 140 MW, totals match per-kW figures,
# components sum to totals, the MC ranges contain their bases and AEP matches CF.
GOOD = {
    "project": {"capacity_mw": 140.0, "capacity_factor": 0.3},
    "turbine": {"n_turbines": 14, "rated_power_mw": 10.0},
    "capex": {"usd_total": 175_000_000, "capex_per_kw_usd": 1250.0},
    "opex": {
        "usd_per_year": 3_500_000,
        "opex_per_kw_yr_usd": 25.0,
        "breakdown": {"om": 2_000_000, "insurance": 1_000_000, "other": 500_000},
    },
    "generation": {
        "technologies": {
            "wind": {"capex_usd": 140_000_000},
            "bess": {"capex_usd": 35_000_000},
        }
    },
    "monte_carlo": {
        "parameters": [
            {"name": "capex.usd_total", "low": 150_000_000, "high": 200_000_000},
            {"name": "project.capacity_factor", "low": 0.25, "high": 0.35},
        ]
    },
    "expected_results": {"net_aep_p50_gwh": 367.92},
}


def _by_check(results):
    return {r.check: r for r in results}


def _bad(path, value):
    cfg = copy.deepcopy(GOOD)
    node = cfg
    *head, last = path.split(".")
    for part in head:
        node = node[part]
    node[last] = value
    return cfg


def test_coherent_scenario_passes_every_check():
    report = coherence_report(GOOD)
    assert report["status"] == PASS
    # GOOD's technologies carry no capacity_mw, so technology_capacity does not apply.
    assert report["counts"] == {PASS: 8, HOLD: 0, NOT_APPLICABLE: 1}
    assert report["edits_scenario"] is False


@pytest.mark.parametrize(
    "path, value, check, fragment",
    [
        ("project.capacity_mw", 130.0, "nameplate", "14 x 10.0 MW"),
        ("capex.capex_per_kw_usd", 1000.0, "capex_per_kw", "total / capacity"),
        ("opex.opex_per_kw_yr_usd", 16.8, "opex_per_kw", "total / capacity"),
        ("opex.usd_per_year", 3_600_000, "opex_breakdown", "not allocated"),
        ("capex.usd_total", 140_000_000, "capex_components", "not allocated"),
        ("expected_results.net_aep_p50_gwh", 400.0, "aep_capacity_factor", "8760 h"),
    ],
)
def test_each_mismatch_holds_with_its_fields(path, value, check, fragment):
    results = _by_check(check_scenario_coherence(_bad(path, value)))
    assert results[check].status == HOLD
    assert fragment in results[check].detail
    assert path in results[check].fields


def _hybrid():
    cfg = copy.deepcopy(GOOD)
    cfg["project"]["capacity_mw"] = 190.0
    cfg["capex"]["capex_per_kw_usd"] = 175_000_000 / 190_000
    cfg["opex"]["opex_per_kw_yr_usd"] = 3_500_000 / 190_000
    cfg["project"]["capacity_factor"] = 367.92 / (190 * 8.76)
    techs = cfg["generation"]["technologies"]
    techs["wind"]["capacity_mw"] = 140.0
    techs["solar"] = {"capacity_mw": 50.0, "capex_usd": 0}
    techs["bess"].update(type="bess", power_mw=50.0)
    return cfg


def test_hybrid_checks_turbines_against_the_wind_technology():
    results = _by_check(check_scenario_coherence(_hybrid()))
    assert results["nameplate"].status == PASS
    assert results["nameplate"].fields[0] == (
        "generation.technologies.wind.capacity_mw"
    )
    assert results["technology_capacity"].status == PASS
    assert results["technology_capacity"].values["technologies_mw"] == {
        "wind": 140.0,
        "solar": 50.0,
    }
    cfg = _hybrid()
    cfg["generation"]["technologies"]["wind"]["capacity_mw"] = 148.9
    cfg["project"]["capacity_mw"] = 198.9
    results = _by_check(check_scenario_coherence(cfg))
    assert results["nameplate"].status == HOLD
    assert results["technology_capacity"].status == PASS
    cfg["project"]["capacity_mw"] = 190.0
    tech = _by_check(check_scenario_coherence(cfg))["technology_capacity"]
    assert tech.status == HOLD and "sum to 198.9000 MW" in tech.detail


def test_base_outside_its_monte_carlo_range_holds():
    cfg = _bad("capex.usd_total", 140_000_000)
    r = _by_check(check_scenario_coherence(cfg))["mc_range[capex.usd_total]"]
    assert r.status == HOLD and "outside" in r.detail
    assert r.values == {
        "base": 140_000_000.0,
        "low": 150_000_000.0,
        "high": 200_000_000.0,
    }


def test_missing_or_non_numeric_fields_are_not_applicable_never_filled():
    cfg = copy.deepcopy(GOOD)
    del cfg["turbine"]
    cfg["opex"]["breakdown"]["other"] = "tbc"
    cfg["monte_carlo"]["parameters"].append({"name": "nope.value", "low": 0, "high": 1})
    cfg["expected_results"]["net_aep_p50_gwh"] = True
    results = _by_check(check_scenario_coherence(cfg))
    for check in (
        "nameplate",
        "opex_breakdown",
        "mc_range[nope.value]",
        "aep_capacity_factor",
    ):
        assert results[check].status == NOT_APPLICABLE
    assert "turbine" not in cfg  # nothing was filled in


def test_scale_mismatch_is_caught():
    # OPEX recorded in thousands while its breakdown is in dollars.
    cfg = _bad("opex.usd_per_year", 3_500)
    results = _by_check(check_scenario_coherence(cfg))
    assert results["opex_breakdown"].status == HOLD
    assert results["opex_per_kw"].status == HOLD


def test_empty_sections_and_unnamed_parameters_are_not_applicable():
    cfg = {"generation": {"technologies": {}}, "opex": {"breakdown": {}}}
    cfg["monte_carlo"] = {"parameters": [{"low": 0, "high": 1}]}
    results = _by_check(check_scenario_coherence(cfg))
    assert results["capex_components"].status == NOT_APPLICABLE
    assert results["opex_breakdown"].status == NOT_APPLICABLE
    assert results["mc_range[0]"].status == NOT_APPLICABLE
    assert _by_check(check_scenario_coherence({}))["mc_range"].status == NOT_APPLICABLE


def test_tolerances_come_from_the_rules_file(tmp_path):
    rules = load_rules()
    assert set(rules) == {"nameplate_rel", "per_kw_rel", "breakdown_rel", "aep_cf_rel"}
    loose = dict(rules, per_kw_rel=0.9)
    cfg = _bad("opex.opex_per_kw_yr_usd", 16.8)
    assert _by_check(check_scenario_coherence(cfg, loose))["opex_per_kw"].status == PASS
    raw = yaml.safe_load(RULES_PATH.read_text())
    for bad in (
        {**raw, "version": 2},
        {**raw, "tolerances": {"nameplate_rel": 0.1}},
        {**raw, "tolerances": {**raw["tolerances"], "per_kw_rel": 1.5}},
        {**raw, "tolerances": {**raw["tolerances"], "per_kw_rel": True}},
    ):
        f = tmp_path / "rules.yaml"
        f.write_text(yaml.safe_dump(bad))
        with pytest.raises(CoherenceRulesError):
            load_rules(f)


def test_non_mapping_scenario_is_refused():
    with pytest.raises(TypeError):
        check_scenario_coherence(["not", "a", "mapping"])


def test_stated_price_year_figures_are_compared_and_evaluated_config_refused():
    # #1899: with a declared price basis, total, per-kW, components and the MC range are
    # all stated at the price year, so they are compared as stated.
    raw = copy.deepcopy(GOOD)
    raw["capex"]["price_basis"] = {"price_year": 2025, "escalation_pct": 3.0}
    assert coherence_report(raw)["status"] == PASS
    evaluated = copy.deepcopy(GOOD)
    evaluated["capex"]["price_basis_applied"] = {"factor": 1.1}
    with pytest.raises(EvaluatedConfigError, match="raw scenario YAML"):
        check_scenario_coherence(evaluated)


def test_committed_lender_case_is_coherent():
    report = coherence_report(yaml.safe_load(LENDER.read_text()))
    assert report["status"] == PASS, [
        c for c in report["checks"] if c["status"] == HOLD
    ]


def test_cli_reports_and_sets_the_exit_code(tmp_path, capsys):
    good = tmp_path / "good.yaml"
    good.write_text(yaml.safe_dump(GOOD))
    out = tmp_path / "r.json"
    assert cli.main([str(good), "--out", str(out)]) == 0
    report = json.loads(out.read_text())
    assert report["status"] == PASS and len(report["scenario"]["sha256"]) == 64
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(_bad("project.capacity_mw", 130.0)))
    assert cli.main([str(bad)]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == HOLD
    listy = tmp_path / "list.yaml"
    listy.write_text("- 1\n- 2\n")
    assert cli.main([str(listy)]) == 2
    assert cli.main([str(tmp_path / "missing.yaml")]) == 2
