"""Every figure typed into the form changes the result or is refused by name."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest
from fastapi.testclient import TestClient

import app.api.main as api_main
from app.api.auth import create_access_token
from app.models.inputs import (
    _ALL_TECH_SPECIFIC_FIELDS,
    NoOwnScenarioError,
    ProjectInputs,
    default_variant_for,
)
from app.reports.report_orchestration import (
    ORDINARY_REPORT_SENSITIVITY_PROFILE,
    ReportSensitivityBundle,
    compute_report_sensitivity,
)

SECRET = "form-edits-test-secret-0123456789abcdefghij"
BATTERY = "ceb_bess_10mw_capacity_charge"
SOLAR = "dutchbay_solar_only_2025Q4"
HYBRID = "blue_whale_hybrid_lot5b_2026"
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    def quick(scenario: Dict[str, Any]) -> ReportSensitivityBundle:
        return compute_report_sensitivity(
            scenario,
            profile=ORDINARY_REPORT_SENSITIVITY_PROFILE,
            tornado_computer=lambda _scenario: None,
            morris_computer=lambda _scenario, **_kwargs: None,
            pawn_computer=lambda _scenario, **_kwargs: None,
        )

    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", SECRET)
    monkeypatch.setenv("DUTCHBAY_SCENARIO_OWNER", "alice")
    monkeypatch.setattr(api_main, "compute_report_sensitivity", quick)
    token = create_access_token("alice", secret=SECRET)
    yield TestClient(api_main.app, headers={"Authorization": f"Bearer {token}"})


def _post(client: TestClient, **fields: Any) -> Any:
    return client.post("/v1/cases/surface", json=fields)


@pytest.mark.parametrize(
    ("fields", "named"),
    [
        ({"technology": "bess", "bess_energy_mwh": 60.0}, ["bess_energy_mwh"]),
        (
            {"technology": "bess", "bess_power_mw": 20.0, "bess_energy_mwh": 60.0},
            ["bess_energy_mwh"],
        ),
        ({"technology": "solar", "solar_dc_ac_ratio": 1.85}, ["solar_dc_ac_ratio"]),
        (
            {"technology": "hybrid", "bess_power_mw": 9.0, "bess_energy_mwh": 28.8},
            ["bess_power_mw"],
        ),
        ({"technology": "hybrid", "solar_dc_ac_ratio": 1.85}, ["solar_dc_ac_ratio"]),
    ],
)
def test_a_figure_that_changes_nothing_is_refused_by_name(
    client: TestClient, fields: Dict[str, Any], named: List[str]
) -> None:
    answer = _post(client, **fields)
    assert answer.status_code == 400, answer.text
    assert all(name in answer.text for name in named)
    assert "does not change the result" in answer.text


@pytest.mark.parametrize(
    "fields",
    [
        # Paid for its power: the energy follows, or stays as it was.
        {"technology": "bess", "bess_power_mw": 20.0, "bess_energy_mwh": 80.0},
        {"technology": "bess", "bess_power_mw": 20.0, "bess_energy_mwh": 40.0},
        # Paid for its energy: the power follows, or stays as it was.
        {"technology": "hybrid", "bess_power_mw": 6.0, "bess_energy_mwh": 28.8},
        {"technology": "hybrid", "bess_power_mw": 5.0, "bess_energy_mwh": 20.0},
    ],
)
def test_the_battery_figure_that_only_follows_is_no_edit(
    client: TestClient, fields: Dict[str, Any]
) -> None:
    answer = _post(client, **fields)
    assert answer.status_code == 200, answer.text


@pytest.mark.parametrize("variant", [BATTERY, SOLAR, HYBRID])
def test_no_technology_field_is_left_out_of_the_check(variant: str) -> None:
    """A new technology field must join the check, whatever the scenario states."""
    inputs = ProjectInputs(technology="wind", scenario_variant=variant)
    allowed = sorted(_ALL_TECH_SPECIFIC_FIELDS)
    filled = inputs.model_copy(update={field: 0.123 for field in allowed})
    assert set(allowed) <= set(filled.edited_fields())


@pytest.mark.parametrize("variant", [BATTERY, SOLAR, HYBRID])
def test_the_scenarios_own_figures_are_no_edits(variant: str) -> None:
    technology = {BATTERY: "bess", SOLAR: "solar", HYBRID: "hybrid"}[variant]
    plain = ProjectInputs(technology=technology, scenario_variant=variant)
    scenario = plain.to_scenario_config()
    blocks = scenario["generation"]["technologies"]
    own: Dict[str, Any] = {}
    if isinstance(blocks.get("solar"), dict):
        own["solar_capacity_mw"] = blocks["solar"]["capacity_mw"]
        own["solar_capacity_factor"] = blocks["solar"]["capacity_factor"]
        ratio = ((scenario.get("resource") or {}).get("solar") or {}).get("dc_ac_ratio")
        if ratio is not None:
            own["solar_dc_ac_ratio"] = ratio
    battery = blocks.get("bess_unit") or blocks.get("bess_1")
    if battery:
        own["bess_power_mw"] = battery["power_mw"]
        own["bess_energy_mwh"] = battery["energy_mwh"]
    assert own
    inputs = ProjectInputs(technology=technology, scenario_variant=variant, **own)
    assert inputs.edited_fields() == {}


@pytest.mark.parametrize("jurisdiction", ["LK", "NP"])
def test_mini_hydro_never_runs_on_another_plants_scenario(
    client: TestClient, jurisdiction: str
) -> None:
    head_and_flow = {"hydro_gross_head_m": 100.0, "hydro_design_flow_m3s": 5.0}
    for extra in ({}, head_and_flow):
        answer = _post(
            client, technology="mini_hydro", jurisdiction=jurisdiction, **extra
        )
        assert answer.status_code == 422, answer.text
        assert "no mini_hydro scenario of its own" in answer.text
    for wind_farm in ("lendercase", "basecase"):
        answer = _post(
            client,
            technology="mini_hydro",
            jurisdiction=jurisdiction,
            scenario_variant=wind_farm,
            **head_and_flow,
        )
        assert answer.status_code == 422, answer.text
        # Nepal is told first that the wind farm is another country's.
        if jurisdiction == "LK":
            assert "needs a mini hydro base scenario" in answer.text
    with pytest.raises(NoOwnScenarioError):
        default_variant_for("mini_hydro", jurisdiction)


def test_mini_hydro_figures_count_on_a_hydro_scenario(client: TestClient) -> None:
    place = {"technology": "mini_hydro", "jurisdiction": "BT"}
    head_and_flow = {"hydro_gross_head_m": 100.0, "hydro_design_flow_m3s": 5.0}
    values = set()
    for extra in ({}, head_and_flow, {**head_and_flow, "hydro_efficiency": 0.95}):
        answer = client.post("/v1/cases", json={**place, **extra})
        assert answer.status_code == 200, answer.text
        values.add(answer.json()["kpis"]["project_npv"])
    assert len(values) == 3
    # The efficiency alone sizes nothing, so it is refused by name.
    alone = _post(client, **place, hydro_efficiency=0.95)
    assert alone.status_code == 400, alone.text
    assert "hydro_efficiency" in alone.text


def test_the_wizard_begins_a_new_scenario_for_mini_hydro(client: TestClient) -> None:
    from app.web.auth_cookie import COOKIE_NAME

    client.cookies.set(COOKIE_NAME, create_access_token("alice", secret=SECRET))
    page = client.get(
        "/wizard", params={"technology": "mini_hydro"}, follow_redirects=False
    )
    assert page.status_code == 303
    assert page.headers["location"] == (
        "/wizard/new-scenario?jurisdiction=LK&technology=mini_hydro"
    )
