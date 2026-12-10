"""Scenario input form over the evidence-bound scenario builder (#2295 slice 5)."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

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
    assert set(funding.choices) == {"build_from_cfads", "cash_at_close"}
    sub = _example()
    _entry(sub, "Financing_Terms.dsra.funding_form")["value"] = "cash_at_close"
    built = build_from_submission(sub).scenario
    assert built["Financing_Terms"]["dsra"]["funding_form"] == "cash_at_close"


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
                value="letter_of_credit"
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
