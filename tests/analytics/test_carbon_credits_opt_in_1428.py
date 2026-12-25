"""Carbon credits as an opt-in, advisory result for any scenario (#1428)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf

import analytics.carbon_credits as carbon
from analytics.carbon_credits import (
    INPUTS,
    CarbonCreditsError,
    carbon_credits_result,
    load_availability_register,
)
from analytics.scenario_form import (
    build_from_submission,
    example_submission,
    load_form_catalog,
)
from analytics.schema_guard import ConfigValidationError, validate_config_for_v14
from finance.carbon_credits_v14 import (
    CarbonCreditConfigError,
    resolve_carbon_credit_contract,
)
from run_full_pipeline_v14 import cli

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = sorted((ROOT / "scenarios").glob("*.yaml"))
#: Three projects, three technologies.
PROJECTS = (
    "dutchbay_lendercase_2025Q4.yaml",
    "ceb_solar_bess_nightpeak_10mw.yaml",
    "ceb_bess_10mw_capacity_charge.yaml",
)
BUILD_ONLY = "kolonnawa_epc_100mw.yaml"
VALUES: dict[str, Any] = {
    "registry_name": "Example Registry",
    "methodology_id": "EX-GRID-RENEWABLE",
    "methodology_version": "example-1.0",
    "crediting_years": 4,
    "gross_eligible_tco2e_per_year": 50_000,
    "deduction_pct": 10,
    "rejection_rate_pct": 5,
    "issuance_delay_years": 1,
    "price_usd_per_tco2e": 8,
    "issuance_cost_usd_per_tco2e": 1.5,
    "tax_rate_pct": 30,
    "revenue_share_pct": 5,
}


def _config(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "scenarios" / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _block(**changes: Any) -> dict[str, Any]:
    return {"enabled": True, "evidence_status": "placeholder"} | VALUES | changes


@pytest.fixture
def credits_available(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A synthetic register: the committed one makes no country available."""
    _use_register("available", tmp_path, monkeypatch)


def _use_register(availability: str, folder: Path, patch: pytest.MonkeyPatch) -> None:
    data = yaml.safe_load(carbon.REGISTER_PATH.read_text(encoding="utf-8"))
    data["jurisdictions"][0] |= {"availability": availability, "finding": "Made up."}
    path = folder / f"{availability}.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    register = load_availability_register(path)
    patch.setattr(carbon, "load_availability_register", lambda: register)


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda path: path.stem)
def test_every_committed_scenario_leaves_it_off(path: Path) -> None:
    documents = yaml.safe_load_all(path.read_text(encoding="utf-8"))
    for config in filter(None, documents):
        assert carbon.CONFIG_KEY not in config
        assert carbon_credits_result(config) is None
        switched_off = config | {"carbon_credits": {"enabled": False}}
        assert carbon_credits_result(switched_off) is None


def test_the_committed_register_makes_no_country_available() -> None:
    """A change here needs an official source that shows credits can be sold."""
    register = load_availability_register()
    assert {e.jurisdiction_code: e.availability for e in register.jurisdictions} == {
        "LK": "unconfirmed"
    }
    with pytest.raises(CarbonCreditsError, match="unconfirmed in LK.*significant"):
        carbon_credits_result(_config(PROJECTS[0]) | {"carbon_credits": _block()})


@pytest.mark.parametrize("availability", ["unconfirmed", "not_available"])
def test_it_is_refused_where_credits_are_not_available(
    availability: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_register(availability, tmp_path, monkeypatch)
    says = availability.replace("_", " ")
    for name in PROJECTS:
        with pytest.raises(CarbonCreditsError, match=f"{says} in LK"):
            carbon_credits_result(_config(name) | {"carbon_credits": _block()})


@pytest.mark.usefixtures("credits_available")
def test_it_is_refused_without_a_known_jurisdiction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(PROJECTS[0]) | {"carbon_credits": _block()}
    config["project"]["jurisdiction"] = "Atlantis"
    with pytest.raises(CarbonCreditsError, match="'Atlantis' names no jurisdiction"):
        carbon_credits_result(config)
    del config["project"]["jurisdiction"]
    with pytest.raises(CarbonCreditsError, match="declares no project.jurisdiction"):
        carbon_credits_result(config)

    data = yaml.safe_load(carbon.REGISTER_PATH.read_text(encoding="utf-8"))
    data["jurisdictions"][0]["jurisdiction_code"] = "ZZ"
    path = tmp_path / "other.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    register = load_availability_register(path)
    monkeypatch.setattr(carbon, "load_availability_register", lambda: register)
    with pytest.raises(CarbonCreditsError, match="no entry for jurisdiction LK"):
        carbon_credits_result(_config(PROJECTS[0]) | {"carbon_credits": _block()})


def _stated_life(path: Path) -> int | None:
    """The life a scenario states in project.life_years, read without the engine."""
    documents = list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
    if len(documents) != 1 or not isinstance(documents[0], dict):
        return None
    project = documents[0].get("project")
    return project.get("life_years") if isinstance(project, dict) else None


LIVES = {path.name: life for path in SCENARIOS if (life := _stated_life(path))}


@pytest.mark.usefixtures("credits_available")
@pytest.mark.parametrize("name", LIVES)
def test_no_scenario_credits_more_years_than_its_life(name: str) -> None:
    """Some scenarios state their life only in project.life_years."""
    config, life = _config(name), LIVES[name]
    config["project"]["jurisdiction"] = "Sri Lanka"
    result = carbon_credits_result(
        config | {"carbon_credits": _block(crediting_years=life)}
    )
    assert result is not None and len(result["years"]) == life
    with pytest.raises(CarbonCreditsError, match=f"longer than the project's {life} "):
        carbon_credits_result(
            config | {"carbon_credits": _block(crediting_years=life + 1)}
        )


def test_the_life_is_checked_on_scenarios_that_state_it_differently() -> None:
    without = {
        n for n in LIVES if "project_life_years" not in _config(n).get("returns", {})
    }
    assert {"example_a.yaml", "good_unit_test.yaml"} <= without < set(LIVES)


@pytest.mark.usefixtures("credits_available")
def test_it_is_refused_when_the_scenario_has_no_life() -> None:
    config = {
        "project": {"jurisdiction": "Sri Lanka"},
        "carbon_credits": _block(),
    }
    with pytest.raises(CarbonCreditsError, match="cannot be checked against the proj"):
        carbon_credits_result(config)


@pytest.mark.usefixtures("credits_available")
@pytest.mark.parametrize("name", PROJECTS)
def test_the_amounts_match_a_hand_calculation(name: str) -> None:
    """50,000 t less 10% and then 5% is 42,750 t; four years, the first one empty."""
    result = carbon_credits_result(_config(name) | {"carbon_credits": _block()})
    assert result is not None
    assert [row["issued_tco2e"] for row in result["years"]] == pytest.approx(
        [0, 42_750, 42_750, 42_750]
    )
    # A year: 342,000 of sales, 64,125 of cost, 83,362.50 of tax, 9,725.625 of share.
    assert result["years"][1] == pytest.approx(
        {
            "year": 2,
            "estimated_tco2e": 50_000,
            "issued_tco2e": 42_750,
            "sold_tco2e": 42_750,
            "gross_revenue_usd": 342_000,
            "issuance_cost_usd": 64_125,
            "tax_usd": 83_362.5,
            "revenue_share_usd": 9_725.625,
            "net_revenue_usd": 184_786.875,
        }
    )
    assert result["totals"] == pytest.approx(
        {
            "estimated_tco2e": 200_000,
            "issued_tco2e": 128_250,
            "sold_tco2e": 128_250,
            "gross_revenue_usd": 1_026_000,
            "issuance_cost_usd": 192_375,
            "tax_usd": 250_087.5,
            "revenue_share_usd": 29_176.875,
            "net_revenue_usd": 554_360.625,
        }
    )
    assert result["status"] == "advisory"
    for claim in (
        "included_in_canonical_kpis",
        "covenant_eligible",
        "finance_eligible",
    ):
        assert result[claim] is False


@pytest.mark.usefixtures("credits_available")
def test_it_shows_which_inputs_are_placeholders() -> None:
    config = _config(PROJECTS[0])
    result = carbon_credits_result(config | {"carbon_credits": _block()})
    assert result is not None
    assert result["placeholder_inputs"] == list(INPUTS)
    assert result["uses_placeholders"] is True

    statuses = dict.fromkeys(INPUTS, "documented") | {"price_usd_per_tco2e": "estimate"}
    given = _block(evidence_status=statuses, sources="Study SYN-1, 1 June 2026")
    result = carbon_credits_result(config | {"carbon_credits": given})
    assert result is not None
    assert (result["placeholder_inputs"], result["uses_placeholders"]) == ([], False)
    assert result["inputs"]["price_usd_per_tco2e"] == {
        "value": 8,
        "status": "estimate",
        "source": "Study SYN-1, 1 June 2026",
    }
    # Documents a scenario names are listed. They are never accepted here (#2679).
    assert result["inputs_accepted"] is False


@pytest.mark.usefixtures("credits_available")
def test_a_named_document_leaves_the_evidence_open() -> None:
    config = _config(PROJECTS[0])
    result = carbon_credits_result(config | {"carbon_credits": _block()})
    assert result is not None
    triggers = [row["trigger"] for row in result["open_evidence"]]
    assert triggers == ["named_project", "programme_or_standard", "legal_revenue_right"]

    named = {t: {"reference": "Letter 1", "sha256": "a" * 64} for t in triggers}
    result = carbon_credits_result(config | {"carbon_credits": _block(evidence=named)})
    assert result is not None
    assert [row["trigger"] for row in result["open_evidence"]] == triggers
    assert all("approv" in row["why_open"].lower() for row in result["open_evidence"])


@pytest.mark.usefixtures("credits_available")
@pytest.mark.parametrize("name", list(INPUTS))
def test_no_input_is_assumed(name: str) -> None:
    config = _config(PROJECTS[0])
    block = _block()
    del block[name]
    with pytest.raises(CarbonCreditsError, match=f"needs a value for {name};"):
        carbon_credits_result(config | {"carbon_credits": block})
    with pytest.raises(CarbonCreditsError, match=f"needs a value for {name};"):
        carbon_credits_result(config | {"carbon_credits": _block(**{name: None})})


@pytest.mark.parametrize("name", list(INPUTS.values()))
def test_the_contract_itself_assumes_no_input(name: str) -> None:
    raw = {INPUTS[given]: value for given, value in VALUES.items()} | {"enabled": True}
    assert resolve_carbon_credit_contract(raw).enabled is True
    del raw[name]
    with pytest.raises(CarbonCreditConfigError, match=name):
        resolve_carbon_credit_contract(raw)


@pytest.mark.usefixtures("credits_available")
@pytest.mark.parametrize(
    ("block", "says"),
    [
        (True, "must be a mapping"),
        ({}, "enabled must be true or false"),
        ({"enabled": "yes"}, "enabled must be true or false"),
        ({"enabled": False, "price": 1}, "does not read: price"),
        (_block(evidence_status=None), "one status for every input"),
        (_block(evidence_status={"tax_rate_pct": "estimate"}), "one status for every"),
        (_block(evidence_status="accepted"), "must be one of placeholder, estimate"),
        (_block(evidence_status="estimate"), "must say where these come from"),
        (_block(sources=3), "sources must be"),
        (_block(sources={"price": "x"}), "sources must be"),
        (_block(sources={"tax_rate_pct": " "}), "name each source in words"),
        (_block(evidence={"other": {}}), "evidence may name only"),
        (_block(evidence={"named_project": True}), "needs exactly a reference"),
        (
            _block(evidence={"named_project": {"reference": "x", "sha256": "A" * 64}}),
            "lowercase sha256",
        ),
        (_block(crediting_years=0), "crediting_years must be at least 1"),
        (_block(crediting_years=1.5), "crediting_years must be an integer"),
        (_block(crediting_years=21), "longer than the project's 20 years"),
        (_block(deduction_pct=101), "deduction_pct must be in"),
        (_block(price_usd_per_tco2e=-1), "price_usd_per_tco2e must be >= 0"),
        (_block(registry_name=" "), "registry_name must be a non-empty string"),
    ],
)
def test_a_faulty_block_is_refused(block: Any, says: str) -> None:
    with pytest.raises(CarbonCreditsError, match=says):
        carbon_credits_result(_config(PROJECTS[0]) | {"carbon_credits": block})


@pytest.mark.usefixtures("credits_available")
def test_a_scenario_that_only_builds_has_nothing_to_credit() -> None:
    with pytest.raises(CarbonCreditsError, match="only builds a plant"):
        carbon_credits_result(_config(BUILD_ONLY) | {"carbon_credits": _block()})


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (lambda d: d.update(schema_id="other"), "schema_id"),
        (lambda d: d["jurisdictions"].append(d["jurisdictions"][0]), "may appear once"),
        (lambda d: d["jurisdictions"][0].update(availability="yes"), "availability"),
        (lambda d: d["jurisdictions"][0].update(sources=[]), "sources"),
        (lambda d: d["jurisdictions"][0].pop("checked_on"), "checked_on"),
        (lambda d: d["jurisdictions"][0]["sources"][0].update(url="x"), "url"),
    ],
)
def test_a_faulty_register_is_refused(
    change: Callable[[dict[str, Any]], Any], says: str, tmp_path: Path
) -> None:
    data = yaml.safe_load(carbon.REGISTER_PATH.read_text(encoding="utf-8"))
    change(data)
    path = tmp_path / "register.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ValueError, match=says):
        load_availability_register(path)


def test_the_validator_gives_the_same_refusal() -> None:
    config = _config(PROJECTS[0]) | {"carbon_credits": _block()}
    with pytest.raises(ConfigValidationError, match="unconfirmed in LK"):
        validate_config_for_v14(config, "test", None)


@pytest.mark.parametrize("technology", load_form_catalog().technology_ids())
def test_the_form_offers_every_input_and_leaves_it_off(
    technology: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = load_form_catalog()
    paths = {f.path for f in catalog.fields if f.section == "carbon"}
    asked = {"enabled", "evidence_status", "sources", *INPUTS}
    assert paths == {f"carbon_credits.{name}" for name in asked}
    form = example_submission(
        catalog, project_namespace="made_up", country="LK", technology=technology
    )
    assert "carbon_credits" not in build_from_submission(form).scenario

    for entry in form["fields"]:
        if entry["path"] in paths:
            entry["status"] = "assumption"
            entry["value"] = catalog.field(entry["path"]).example_for(technology)
            if entry["path"] == "carbon_credits.enabled":
                entry["value"] = True
    with pytest.raises(ValueError, match="unconfirmed in LK"):
        build_from_submission(form)
    _use_register("available", tmp_path, monkeypatch)
    scenario = build_from_submission(form).scenario
    result = carbon_credits_result(scenario)
    assert result is not None and result["placeholder_inputs"] == list(INPUTS)


def _run(config: dict[str, Any], folder: Path, capsys: Any) -> dict[str, Any]:
    path = folder / "scenario.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    settings = {
        "config": str(path),
        "export_dir": str(folder / "out"),
        "write_artifacts": False,
        "emit_all": False,
    }
    capsys.readouterr()
    cli.__wrapped__(OmegaConf.create(settings))
    text = capsys.readouterr().out
    found = json.loads(text[text.index("{\n") :])
    assert isinstance(found, dict)
    return found


@pytest.mark.usefixtures("credits_available")
@pytest.mark.parametrize(
    "name", ["good_unit_test.yaml", "ceb_bess_10mw_capacity_charge.yaml"]
)
def test_the_main_command_adds_the_block_and_keeps_every_result(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _config(name)
    plain = _run(config, tmp_path, capsys)
    listed = _run(config | {"carbon_credits": _block()}, tmp_path, capsys)
    assert "carbon_credits" not in plain
    assert listed.pop("carbon_credits")["totals"]["sold_tco2e"] == pytest.approx(
        128_250
    )
    assert "kpis" in plain and set(plain) == set(listed)
    for key in ("kpis", "annual_rows", "debt_result"):
        assert plain.get(key) == listed.get(key)


def test_the_main_command_refuses_before_anything_is_computed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _config("good_unit_test.yaml") | {"carbon_credits": _block()}
    with pytest.raises(SystemExit):
        _run(config, tmp_path, capsys)
    assert not (tmp_path / "out").exists()
