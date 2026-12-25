"""Scenario input form over the evidence-bound scenario builder (#2295 slice 5)."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.pipeline_v14_enhanced import PipelineValidationError
from analytics.scenario_builder import ScenarioBuilderError
from analytics.scenario_form import (
    CATALOG_PATH,
    FORM_SCHEMA_VERSION,
    ScenarioFormError,
    build_from_submission,
    example_submission,
    load_form_catalog,
    render_form_html,
)
from analytics.schema_guard import ConfigValidationError
from finance.equity_distribution_v14_hydra import resolve_mmra_terms
from scripts.scenario_form import main

CATALOG = load_form_catalog()
NS = "synth_form_50mw"


def _example(technology: str = "wind") -> Dict[str, Any]:
    return example_submission(
        CATALOG, project_namespace=NS, country="LK", technology=technology
    )


def _entry(sub: Dict[str, Any], path: str) -> Dict[str, Any]:
    return next(e for e in sub["fields"] if e["path"] == path)


@pytest.mark.parametrize("technology", CATALOG.technology_ids())
def test_examples_alone_build_a_strictly_valid_scenario(technology: str) -> None:
    artifact = build_from_submission(_example(technology))
    scenario = artifact.scenario
    assert scenario["project"]["jurisdiction"] == "Sri Lanka"
    for f in CATALOG.fields:
        if not f.offered_for(technology):
            continue
        if f.default_status == "unknown":
            assert f.path in artifact.unknown_paths, f.path
            continue
        node: Any = scenario
        for part in f.path.split("."):
            node = node[part]
        assert node == f.example_for(technology), f.path
    assert artifact.evidence_manifest["input_schema_version"] == FORM_SCHEMA_VERSION


def test_technology_template_changes_the_examples() -> None:
    wind = build_from_submission(_example("wind")).scenario["project"]
    solar = build_from_submission(_example("solar")).scenario["project"]
    assert wind["capacity_factor_pct"] != solar["capacity_factor_pct"]


def test_held_lender_terms_are_form_inputs() -> None:
    paths = {f.path: f for f in CATALOG.fields}
    funding = paths["Financing_Terms.dsra.funding_form"]
    assert funding.kind == "choice" and funding.tracker == "#1399"
    assert set(funding.choices) == {
        "build_from_cfads",
        "cash_at_close",
        "letter_of_credit",
    }
    lc_fee = paths["Financing_Terms.dsra.lc_fee_pct"]
    assert lc_fee.default_status == "unknown" and lc_fee.tracker == "#1399"

    sub = _example()
    _entry(sub, "Financing_Terms.dsra.funding_form")["value"] = "cash_at_close"
    built = build_from_submission(sub).scenario
    assert built["Financing_Terms"]["dsra"]["funding_form"] == "cash_at_close"
    assert "lc_fee_pct" not in built["Financing_Terms"]["dsra"]

    sub_lc = _example()
    _entry(sub_lc, "Financing_Terms.dsra.funding_form")["value"] = "letter_of_credit"
    lc_entry = _entry(sub_lc, "Financing_Terms.dsra.lc_fee_pct")
    lc_entry["value"] = 0.015
    lc_entry["status"] = "assumption"
    built_lc = build_from_submission(sub_lc).scenario
    assert built_lc["Financing_Terms"]["dsra"]["funding_form"] == "letter_of_credit"
    assert built_lc["Financing_Terms"]["dsra"]["lc_fee_pct"] == pytest.approx(0.015)

    from finance.debt.dsra_terms import resolve_dsra_lc_fee_rate

    assert resolve_dsra_lc_fee_rate(built_lc) == (
        pytest.approx(0.015),
        "Financing_Terms.dsra.lc_fee_pct",
    )

    # Hostile: letter_of_credit without lc_fee_pct is refused by the DSRA resolver.
    sub_missing_fee = _example()
    _entry(sub_missing_fee, "Financing_Terms.dsra.funding_form")[
        "value"
    ] = "letter_of_credit"
    built_missing = build_from_submission(sub_missing_fee).scenario
    with pytest.raises(ValueError, match="lc_fee_pct"):
        resolve_dsra_lc_fee_rate(built_missing)

    # Hostile: lc_fee_pct with non-LC funding form is refused by the DSRA resolver.
    sub_extra_fee = _example()
    fee_only = _entry(sub_extra_fee, "Financing_Terms.dsra.lc_fee_pct")
    fee_only["value"] = 0.015
    fee_only["status"] = "assumption"
    built_extra = build_from_submission(sub_extra_fee).scenario
    with pytest.raises(ValueError, match="letter_of_credit"):
        resolve_dsra_lc_fee_rate(built_extra)


def test_every_field_has_help_label_unit_and_a_synthetic_example() -> None:
    for f in CATALOG.fields:
        assert f.label and f.help and f.unit, f.path
        assert f.example is not None, f.path
    # Examples must not name a real project (the builder's contamination check).
    text = CATALOG_PATH.read_text(encoding="utf-8").lower()
    body = text.split("version: 1", 1)[1]
    for token in ("dutchbay", "dutch bay", "kalpitiya", "mannar", "blue whale"):
        assert token not in body


def test_evidenced_value_needs_its_source() -> None:
    sub = _example()
    entry = _entry(sub, "project.capacity_mw")
    entry["status"] = "measured_evidenced"
    with pytest.raises(ScenarioBuilderError, match="source_span"):
        build_from_submission(sub)
    entry["source_span"] = "synth_brief.md#L3"
    entry["as_of"] = "2026-12-01"
    manifest = build_from_submission(sub).evidence_manifest
    rec = next(f for f in manifest["fields"] if f["path"] == "project.capacity_mw")
    assert rec["status"] == "measured_evidenced"
    assert rec["source_span"] == "synth_brief.md#L3"


def test_unknown_value_is_left_out_and_reported() -> None:
    sub = _example()
    entry = _entry(sub, "risk.haircut_pct")
    entry["status"], entry["value"] = "unknown", None
    artifact = build_from_submission(sub)
    assert "risk.haircut_pct" in artifact.unknown_paths
    assert "haircut_pct" not in artifact.scenario.get("risk", {})


@pytest.mark.parametrize(
    "mutate, match",
    [
        (lambda s: s.update(form_schema_version="0"), "form_schema_version"),
        (lambda s: s.update(country="XX"), "country"),
        (lambda s: s.update(technology="tidal"), "technology"),
        (lambda s: s["fields"].append({"path": "x.y", "status": "assumption"}), "x.y"),
        (lambda s: s["fields"].append(copy.deepcopy(s["fields"][0])), "twice"),
        (lambda s: s["fields"][0].update(status="guess"), "status"),
        (lambda s: s["fields"][0].update(value="fifty"), "number"),
        (
            lambda s: _entry(s, "Financing_Terms.dsra.funding_form").update(
                value="gold_bars"
            ),
            "one of",
        ),
        (lambda s: _entry(s, "project.life_years").update(value=20.5), "whole"),
    ],
)
def test_malformed_submission_is_refused(mutate: Any, match: str) -> None:
    sub = _example()
    mutate(sub)
    with pytest.raises(ScenarioFormError, match=match):
        build_from_submission(sub)


def test_units_come_from_the_catalog_not_the_submission() -> None:
    sub = _example()
    _entry(sub, "project.capacity_mw")["unit"] = "kW"
    manifest = build_from_submission(sub).evidence_manifest
    rec = next(f for f in manifest["fields"] if f["path"] == "project.capacity_mw")
    assert rec["unit"] == "MW"


def test_the_page_warns_where_a_filled_in_value_is_not_used() -> None:
    """The build leaves out an unknown input even when it has a value, so the page says so."""
    submission = _example()
    entry = next(f for f in submission["fields"] if f["status"] == "unknown")
    assert entry["value"] is not None
    assert entry["path"] in build_from_submission(submission).unknown_paths
    page = render_form_html(CATALOG)
    assert '<p class="unused" id="unused" hidden>' in page
    update = re.search(r"function update\(\)\{(.*?)\n", page)
    assert update is not None and "warnUnused()" in update.group(1)


def test_html_is_self_contained_and_carries_every_field() -> None:
    page = render_form_html(CATALOG)
    assert page.startswith("<!DOCTYPE html>")
    assert not re.search(r"""(src|href)=["']https?:""", page)
    data = re.search(
        r'<script type="application/json" id="catalog">(.*?)</script>', page, re.S
    )
    assert data is not None
    payload = json.loads(data.group(1))
    assert [f["path"] for f in payload["fields"]] == [f.path for f in CATALOG.fields]
    assert payload["form_schema_version"] == FORM_SCHEMA_VERSION
    for c in CATALOG.countries:
        assert f'value="{c["code"]}"' in page
    for t in CATALOG.technology_ids():
        assert f'value="{t}"' in page


def test_catalog_text_cannot_break_out_of_the_script(tmp_path: Path) -> None:
    raw = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    raw["fields"][0]["help"] = "</script><script>alert(1)</script>"
    path = tmp_path / "catalog.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    page = render_form_html(load_form_catalog(path))
    assert "</script><script>alert(1)" not in page


@pytest.mark.parametrize(
    "mutate, match",
    [
        (lambda c: c["fields"].append(dict(c["fields"][0])), "duplicate"),
        (lambda c: c["fields"][0].update(kind="slider"), "kind"),
        (lambda c: c["fields"][0].update(section="nowhere"), "section"),
        (lambda c: c["fields"][0].update(example="big"), "number"),
        (lambda c: c["fields"][0].update(technologies=["tidal"]), "technology"),
        (lambda c: c["fields"][0].update(path="project.jurisdiction"), "country"),
        (lambda c: c["fields"][0].pop("help"), "help"),
    ],
)
def test_malformed_catalog_is_refused(tmp_path: Path, mutate: Any, match: str) -> None:
    raw = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    mutate(raw)
    path = tmp_path / "catalog.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ScenarioFormError, match=match):
        load_form_catalog(path)


def test_cli_renders_and_builds(tmp_path: Path) -> None:
    html_path = tmp_path / "form.html"
    assert main(["render", "--out", str(html_path)]) == 0
    assert "Scenario input form" in html_path.read_text(encoding="utf-8")
    sub_path = tmp_path / "s.json"
    sub_path.write_text(json.dumps(_example("solar")), encoding="utf-8")
    assert main(["build", str(sub_path), "--out-dir", str(tmp_path / "out")]) == 0
    draft = yaml.safe_load((tmp_path / "out" / f"{NS}.draft.yaml").read_text())
    assert draft["project"]["jurisdiction"] == "Sri Lanka"


@pytest.mark.parametrize("bad", [float("inf"), float("nan")])
def test_non_finite_values_are_refused(bad: float) -> None:
    sub = _example()
    _entry(sub, "project.life_years")["value"] = bad
    with pytest.raises(ScenarioFormError, match="whole number"):
        build_from_submission(sub)
    sub = _example()
    _entry(sub, "project.capacity_mw")["value"] = bad
    with pytest.raises(ScenarioFormError, match="finite"):
        build_from_submission(sub)


def test_jurisdiction_in_any_case_is_refused_in_the_catalog(tmp_path: Path) -> None:
    raw = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    raw["fields"][0]["path"] = "Project.Jurisdiction"
    path = tmp_path / "catalog.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ScenarioFormError, match="country"):
        load_form_catalog(path)


# --------------------------------------------------------------------------------------
# Landed held terms (#2295 T7 LKR tranche, #1400 slice 2a lock-up tests)
# --------------------------------------------------------------------------------------

_LANDED_TERM_DEFAULTS = {
    "Financing_Terms.tranche_currency.LKR.denomination": "USD",
    "Financing_Terms.tranche_currency.LKR.repayment_currency": "USD",
    "equity_distribution.lockup_tests": ["historical"],
    "equity_distribution.lockup_cure_periods": 1,
}


def test_landed_held_terms_are_form_inputs_with_default_examples() -> None:
    # The examples are the engine's defaults, so a form left on its examples models
    # these terms exactly as before they existed.
    paths = {f.path: f for f in CATALOG.fields}
    for path, default in _LANDED_TERM_DEFAULTS.items():
        assert paths[path].example == default, path
        assert paths[path].tracker in ("#2295", "#1400"), path
    assert paths["equity_distribution.lockup_tests"].kind == "choice_list"
    assert set(paths["equity_distribution.lockup_tests"].choices) == {
        "historical",
        "forward",
    }
    assert "Financing_Terms.rates.lkr_nominal" in paths


def test_lkr_tranche_and_lockup_terms_reach_the_scenario() -> None:
    sub = _example()
    _entry(sub, "Financing_Terms.tranche_currency.LKR.denomination")["value"] = "LKR"
    _entry(sub, "Financing_Terms.tranche_currency.LKR.repayment_currency")[
        "value"
    ] = "LKR"
    _entry(sub, "equity_distribution.lockup_tests")["value"] = ["historical", "forward"]
    _entry(sub, "equity_distribution.lockup_cure_periods")["value"] = 2
    built = build_from_submission(sub).scenario
    assert built["Financing_Terms"]["tranche_currency"] == {
        "LKR": {"denomination": "LKR", "repayment_currency": "LKR"}
    }
    assert built["equity_distribution"] == {
        "lockup_tests": ["historical", "forward"],
        "lockup_cure_periods": 2,
    }


@pytest.mark.parametrize(
    "value, match",
    [
        ([], "non-empty list"),
        ("historical", "non-empty list"),
        (["monthly"], "not one of"),
        (["forward", "forward"], "repeats"),
    ],
)
def test_choice_list_is_checked_against_its_choices(value: Any, match: str) -> None:
    sub = _example()
    _entry(sub, "equity_distribution.lockup_tests")["value"] = value
    with pytest.raises(ScenarioFormError, match=match):
        build_from_submission(sub)


@pytest.mark.parametrize(
    "path, value, match",
    [
        (
            "Financing_Terms.tranche_currency.LKR.repayment_currency",
            "LKR",
            "USD repaid in LKR is not modelled",
        ),
        ("equity_distribution.lockup_cure_periods", 0, "from 1 to 10"),
        ("equity_distribution.lockup_cure_periods", 11, "from 1 to 10"),
    ],
)
def test_engine_preflight_refuses_unmodelled_terms(
    path: str, value: Any, match: str
) -> None:
    sub = _example()
    _entry(sub, path)["value"] = value
    with pytest.raises(ConfigValidationError, match=match):
        build_from_submission(sub)


def test_choices_without_a_choice_kind_are_refused(tmp_path: Path) -> None:
    raw = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    for item in raw["fields"]:
        if item["path"] == "equity_distribution.lockup_cure_periods":
            item["choices"] = [1, 2]
    bad = tmp_path / "catalog.yaml"
    bad.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ScenarioFormError, match="choice_list"):
        load_form_catalog(bad)


# --------------------------------------------------------------------------------------
# Grid block (#872, #873, #1075 slice 4): utility_provided needs its cited source
# --------------------------------------------------------------------------------------

_EVIDENCE = "grid.thevenin.evidence."


def _utility_grid(sub: Dict[str, Any], *, cite: bool) -> Dict[str, Any]:
    _entry(sub, "grid.thevenin.assumption_basis")["value"] = "utility_provided"
    _entry(sub, "grid.allow_unvalidated_grid")["value"] = False
    if cite:
        for key in ("source_reference", "source_sha256"):
            _entry(sub, _EVIDENCE + key)["status"] = "assumption"
    return sub


def test_grid_examples_are_an_off_screening_estimate() -> None:
    built = build_from_submission(_example())
    grid = built.scenario["grid"]
    assert grid["study_enabled"] is False
    assert grid["thevenin"]["assumption_basis"] == "screening_estimate"
    assert grid["allow_unvalidated_grid"] is True
    assert "evidence" not in grid["thevenin"]
    paths = {f.path: f for f in CATALOG.fields}
    for key in ("source_reference", "source_sha256"):
        assert paths[_EVIDENCE + key].default_status == "unknown"


def test_utility_provided_fault_level_needs_its_cited_source() -> None:
    with pytest.raises(
        ConfigValidationError, match="grid.thevenin.evidence is required"
    ):
        build_from_submission(_utility_grid(_example(), cite=False))
    built = build_from_submission(_utility_grid(_example(), cite=True)).scenario
    evidence = built["grid"]["thevenin"]["evidence"]
    assert evidence["source_reference"].startswith("Synthetic")
    assert len(evidence["source_sha256"]) == 64


def test_utility_provided_refuses_a_malformed_digest() -> None:
    sub = _utility_grid(_example(), cite=True)
    _entry(sub, _EVIDENCE + "source_sha256")["value"] = "ABC"
    with pytest.raises(ConfigValidationError, match="source_sha256"):
        build_from_submission(sub)


def test_screening_estimate_without_the_opt_in_is_refused() -> None:
    sub = _example()
    _entry(sub, "grid.allow_unvalidated_grid")["value"] = False
    with pytest.raises(ConfigValidationError, match="allow_unvalidated_grid"):
        build_from_submission(sub)


def test_bad_default_status_is_refused(tmp_path: Path) -> None:
    raw = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    raw["fields"][0]["default_status"] = "measured_evidenced"
    bad = tmp_path / "catalog.yaml"
    bad.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ScenarioFormError, match="default_status"):
        load_form_catalog(bad)


_MMRA_YEARS = "Financing_Terms.reserves.mmra.funding_years"
_MMRA_EVENTS = "Financing_Terms.reserves.mmra.events"
_FACILITIES = "Financing_Terms.facilities.facilities"
_FACILITIES_ON = "Financing_Terms.facilities.enabled"


def _filled(*paths: str) -> Dict[str, Any]:
    """The example form with these optional inputs filled in with their examples."""
    sub = _example()
    for path in paths:
        _entry(sub, path)["status"] = "assumption"
    return sub


def _with_reserve() -> Dict[str, Any]:
    sub = _filled(_MMRA_YEARS, _MMRA_EVENTS)
    _entry(sub, "Financing_Terms.balloon_treatment")["value"] = "amortize"
    return sub


def _run(scenario: Dict[str, Any]) -> Any:
    return evaluate_with_overrides(raw_config=scenario, return_full_result=True)


def test_maintenance_reserve_from_the_form_changes_the_equity_cash() -> None:
    plain = build_from_submission(_example()).scenario
    assert "reserves" not in plain["Financing_Terms"] or (
        "mmra" not in plain["Financing_Terms"]["reserves"]
    )
    built = build_from_submission(_with_reserve()).scenario
    assert resolve_mmra_terms(built)[:2] == (((6, 400000.0), (11, 600000.0)), 2)

    without = _run(plain)["equity_distribution"]["annual_distributions"]
    rows = _run(built)["equity_distribution"]["annual_distributions"]
    spend = {i: r["mmra_spend_usd"] for i, r in enumerate(rows, 1)}
    assert {y: v for y, v in spend.items() if v} == {6: 400000.0, 11: 600000.0}
    assert not any(r.get("mmra_spend_usd") for r in without)


def test_a_reserve_the_run_would_refuse_is_refused_when_the_form_is_built() -> None:
    with pytest.raises(ConfigValidationError, match="cash_sweep, which is the default"):
        build_from_submission(_filled(_MMRA_YEARS, _MMRA_EVENTS))


@pytest.mark.parametrize("path", [_MMRA_YEARS, _MMRA_EVENTS])
def test_half_a_maintenance_reserve_is_refused(path: str) -> None:
    with pytest.raises(ConfigValidationError, match="reserves.mmra"):
        build_from_submission(_filled(path))


def test_listed_facilities_are_a_record_that_changes_no_result() -> None:
    plain = build_from_submission(_example()).scenario
    built = build_from_submission(_filled(_FACILITIES)).scenario
    block = built["Financing_Terms"]["facilities"]
    assert block["enabled"] is False
    assert [f["facility_id"] for f in block["facilities"]] == ["senior-a"]
    assert _run(built)["kpis"] == _run(plain)["kpis"]


def test_facilities_the_model_would_not_use_are_refused() -> None:
    switched_on = _filled(_FACILITIES)
    _entry(switched_on, _FACILITIES_ON)["value"] = True
    with pytest.raises(ConfigValidationError, match="does not use this list"):
        build_from_submission(switched_on)
    unstated = _filled(_FACILITIES)
    _entry(unstated, _FACILITIES_ON)["status"] = "unknown"
    with pytest.raises(ConfigValidationError, match="does not state enabled"):
        build_from_submission(unstated)


@pytest.mark.parametrize(
    "value, match",
    [
        ([], "non-empty list of rows"),
        ("6: 400000", "non-empty list of rows"),
        ([6], "must state exactly"),
        ([{"operating_year": 6}], "must state exactly"),
        ([{"operating_year": 6, "amount_usd": 1.0, "x": 1}], "must state exactly"),
        ([{"operating_year": 6.5, "amount_usd": 1.0}], r"\[0\].operating_year"),
        ([{"operating_year": 6, "amount_usd": None}], r"\[0\].amount_usd"),
    ],
)
def test_record_list_rows_are_checked(value: Any, match: str) -> None:
    sub = _with_reserve()
    _entry(sub, _MMRA_EVENTS)["value"] = value
    with pytest.raises(ScenarioFormError, match=match):
        build_from_submission(sub)


@pytest.mark.parametrize(
    "columns, match",
    [
        (None, "columns go with"),
        ({"a": 1}, "must be a list"),
        (["a"], "must be a mapping"),
        ([{"path": "a", "label": "A", "kind": "bool"}], "kind must be one of"),
        ([{"path": "a", "label": "A", "kind": "choice"}], "choices go with"),
        ([{"path": "a", "label": "A", "kind": "text"}] * 2, "duplicate path"),
    ],
)
def test_malformed_record_columns_are_refused(
    tmp_path: Path, columns: Any, match: str
) -> None:
    raw = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    next(f for f in raw["fields"] if f["path"] == _MMRA_EVENTS)["columns"] = columns
    path = tmp_path / "catalog.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ScenarioFormError, match=match):
        load_form_catalog(path)


def test_a_battery_alone_cannot_be_given_a_capacity_factor() -> None:
    """It generates nothing, but with a tariff the engine sold energy for it."""
    sub = _example("bess")
    _entry(sub, "project.capacity_factor_pct").update(value=30.0, status="assumption")
    with pytest.raises(ScenarioFormError, match="must be 0 for a battery alone"):
        build_from_submission(sub)


def _run_plants(technology: str, **changes: Any) -> Dict[str, Any]:
    """Results of the example scenario with some battery or plant inputs changed."""
    sub = _example(technology)
    for path, value in changes.items():
        entry = _entry(sub, "generation.technologies." + path.replace("__", "."))
        entry.update(value=value, status="assumption")
    scenario = build_from_submission(sub).scenario
    return evaluate_with_overrides(raw_config=scenario, overrides={})


def test_the_form_offers_every_mix_of_the_three_technologies() -> None:
    parts = {frozenset(t.split("_")) for t in CATALOG.technology_ids()}
    kinds = ("wind", "solar", "bess")
    mixes = {
        frozenset(k for i, k in enumerate(kinds) if n >> i & 1)
        for n in range(1, 2 ** len(kinds))
    }
    assert parts == mixes


@pytest.mark.parametrize("technology", CATALOG.technology_ids())
def test_every_example_runs_with_the_plants_it_names(technology: str) -> None:
    """Each example gives results, and the scenario holds only the chosen plants (#2698)."""
    scenario = build_from_submission(_example(technology)).scenario
    plants = scenario.get("generation", {}).get("technologies", {})
    named = {"battery" if t == "bess" else t for t in technology.split("_")}
    assert set(plants) == (named if technology not in ("wind", "solar") else set())
    assert _run_plants(technology)["project_irr"] is not None


@pytest.mark.parametrize(
    "technology", [t for t in CATALOG.technology_ids() if "bess" in t]
)
def test_the_battery_earns_by_the_model_chosen(technology: str) -> None:
    charge = _run_plants(technology)["project_npv"]
    unpaid = _run_plants(
        technology, battery__revenue__capacity_charge_lkr_per_mw_month=0.0
    )["project_npv"]
    energy = {
        "battery__revenue__model": "energy_tariff",
        "battery__revenue__tariff_lkr_per_kwh": 45.0,
    }
    paid = _run_plants(technology, **energy)["project_npv"]
    unused = _run_plants(
        technology,
        **energy,
        battery__revenue__capacity_charge_lkr_per_mw_month=9000000.0,
    )["project_npv"]
    assert charge > unpaid and paid > unpaid
    assert paid == unused  # the charge does not count once energy is what is paid


@pytest.mark.parametrize(
    "technology, changes, message",
    [
        ("bess", {"battery__energy_mwh": 100.0}, "does not reconcile"),
        ("bess", {"battery__revenue__model": "energy_tariff"}, "tariff_lkr_per_kwh"),
        ("bess", {"battery__revenue__contract_years": 18}, "project life"),
        ("bess", {"battery__power_mw": 24.0, "battery__energy_mwh": 96.0}, "not equal"),
        ("solar_bess", {"battery__capex_usd": 5e8}, "cannot exceed"),
        ("wind_solar", {"wind__capacity_mw": 10.0}, "does not equal"),
        # Same energy as the project, but 130 MW of plants in an 80 MW project.
        (
            "wind_solar_bess",
            {"wind__capacity_mw": 100.0, "wind__capacity_factor": 0.17},
            "130 MW does not equal project.capacity_mw = 80 MW",
        ),
        ("wind_bess", {"wind__capacity_factor": 0.5}, "does not reconcile"),
    ],
)
def test_inputs_that_contradict_each_other_are_refused(
    technology: str, changes: Dict[str, Any], message: str
) -> None:
    refusals = (ConfigValidationError, PipelineValidationError, ScenarioFormError)
    with pytest.raises(refusals, match=message):
        _run_plants(technology, **changes)


@pytest.mark.parametrize("path", ["wind.capacity_mw", "battery.power_mw"])
def test_a_plant_left_unknown_is_refused(path: str) -> None:
    technology = "bess" if path.startswith("battery") else "wind_solar"
    sub = _example(technology)
    _entry(sub, f"generation.technologies.{path}")["status"] = "unknown"
    with pytest.raises(ScenarioFormError, match="is needed for technology"):
        build_from_submission(sub)


@pytest.mark.parametrize("technology", CATALOG.technology_ids())
def test_a_battery_project_says_its_returns_can_be_an_upper_limit(
    technology: str, tmp_path: Path
) -> None:
    """The model books no cost for charging, so the draft and its manifest say so (#2698)."""
    artifact = build_from_submission(_example(technology))
    draft, _ = artifact.write_bundle(tmp_path)
    text = draft.read_text(encoding="utf-8")
    notes = artifact.evidence_manifest.get("reader_notes", [])
    if "bess" not in technology:
        assert not notes and not text.startswith("#")
        return
    assert len(notes) == 1 and "upper limit" in notes[0]
    assert text.startswith(f"# NOTE: {notes[0]}\n")
    assert yaml.safe_load(text) == artifact.scenario
    assert (
        "upper limit"
        in CATALOG.field("generation.technologies.battery.revenue.model").help
    )


@pytest.mark.parametrize(
    "notes, match",
    [
        ("text", "must be a list"),
        (["text"], "must be a mapping"),
        ([{"text": "x"}], "known kinds"),
        ([{"text": "x", "technologies": ["tidal"]}], "known kinds"),
        ([{"text": " ", "technologies": ["bess"]}], "non-empty"),
    ],
)
def test_malformed_reader_notes_are_refused(
    tmp_path: Path, notes: Any, match: str
) -> None:
    raw = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    raw["reader_notes"] = notes
    path = tmp_path / "catalog.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ScenarioFormError, match=match):
        load_form_catalog(path)
