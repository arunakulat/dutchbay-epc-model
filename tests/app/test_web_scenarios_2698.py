"""The web form serves every scenario with that scenario's own figures (#2698 item 2)."""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any, Iterator

import pytest
import yaml
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from analytics.scenario_loader import load_scenario_config
from app.api.main import app, build_case_surface, run_case, run_case_workbook
from app.jobs.models import JobRecord, JobState, WindJobRequest
from app.jobs.runner import new_queued_record, run_wind_job
from app.jobs.store import InMemoryJobStore
from app.models.inputs import (
    _FORM_FIELD_PATHS,
    BASE_SCENARIOS_CONFIG,
    WindFarmInputs,
    scenario_form_values,
    scenario_labels,
    variant_scenario_paths,
    variants_with_parameter_ranges,
)
from app.services.form_edits import edits_without_effect
from app.services.pipeline_service import run_finance_case
from app.web.auth_cookie import require_web_user

REPO = Path(__file__).resolve().parents[2]
VARIANTS = variant_scenario_paths()
_LOSSES = {
    "wake_loss_pct": 7.0,
    "availability_pct": 97.0,
    "electrical_loss_pct": 2.0,
    "curtailment_pct": 2.0,
    "other_pct": 1.0,
}
BATTERY = "ceb_bess_10mw_capacity_charge"


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("DUTCHBAY_SCENARIO_OWNER", "tester")
    app.dependency_overrides[require_web_user] = lambda: "tester"
    yield TestClient(app)
    app.dependency_overrides.pop(require_web_user)


def _inputs(page: str) -> dict[str, str]:
    """The figures that the page's form would send."""
    form = page[page.index('id="wizard-form"') :]
    found = {}
    for tag in re.findall(r"<input\b[^>]*>", form):
        name = re.search(r'\bname="([^"]+)"', tag)
        value = re.search(r'\bvalue="([^"]*)"', tag)
        if name and value and value[1] and not name[1].startswith("evidence_"):
            found[name[1]] = html.unescape(value[1])
    return found


def test_every_committed_scenario_is_offered_or_has_a_reason() -> None:
    listed = yaml.safe_load((REPO / BASE_SCENARIOS_CONFIG).read_text(encoding="utf-8"))
    left_out = listed["not_offered"]
    offered = set(VARIANTS.values())
    committed = {
        path.relative_to(REPO).as_posix()
        for path in (REPO / "scenarios").glob("*.yaml")
    }
    assert offered | set(left_out) == committed
    assert not offered & set(left_out)
    assert all(str(reason).strip() for reason in left_out.values())


@pytest.mark.parametrize("variant", VARIANTS)
def test_an_unchanged_form_is_the_scenario_itself(
    variant: str, client: TestClient
) -> None:
    page = client.get("/wizard", params={"scenario_variant": variant})
    assert page.status_code == 200
    sent = _inputs(page.text)
    assert sent["scenario_variant"] == variant
    built = WindFarmInputs.model_validate(sent).to_scenario_config()
    own = dict(load_scenario_config(str(REPO / VARIANTS[variant])))
    assert built == own


def test_the_page_opens_with_no_projects_figures(client: TestClient) -> None:
    page = client.get("/wizard").text
    assert 'id="wizard-form"' not in page
    for variant, label in scenario_labels().items():
        assert f'<option value="{variant}">{html.escape(label)}</option>' in page


def test_an_unknown_scenario_is_refused(client: TestClient) -> None:
    page = client.get("/wizard", params={"scenario_variant": "<b>x</b>"})
    assert page.status_code == 404
    assert "<b>x</b>" not in page.text
    with pytest.raises(ValidationError, match="unknown scenario"):
        WindFarmInputs(**{**_own(BATTERY), "scenario_variant": "nope"})


def _own(variant: str) -> dict[str, Any]:
    return {"scenario_variant": variant, **scenario_form_values(variant)}


def test_a_request_must_name_its_scenario() -> None:
    values = _own("lendercase")
    del values["scenario_variant"]
    with pytest.raises(ValidationError, match="scenario_variant"):
        WindFarmInputs(**values)


def test_only_a_scenario_without_a_tariff_may_leave_it_out() -> None:
    battery = WindFarmInputs(**_own(BATTERY))
    assert battery.ppa_price_lkr_per_kwh is None
    assert "lkr_per_kwh" not in battery.to_overrides()["tariff"]
    for variant in ("lendercase", "blue_whale_wind_lot5b_2026"):
        values = _own(variant)
        del values["ppa_price_lkr_per_kwh"]
        with pytest.raises(ValidationError, match="ppa_price_lkr_per_kwh is required"):
            WindFarmInputs(**values)


def test_the_plants_capacity_is_not_written_as_the_turbines() -> None:
    """A hybrid's form capacity includes its solar part."""
    values = {**_own("dutchbay_hybrid_windsolar_2025Q4"), "capacity_mw": 200.0}
    built = WindFarmInputs(**values).to_scenario_config()
    own = load_scenario_config(str(REPO / VARIANTS["dutchbay_hybrid_windsolar_2025Q4"]))
    assert built["project"]["capacity_mw"] == 200.0
    assert built["turbine"] == own["turbine"]


def test_scenarios_of_several_projects_have_parameter_ranges() -> None:
    found = variants_with_parameter_ranges()
    assert {"lendercase", "blue_whale_wind_lot5b_2026"} <= set(found)
    assert "mullikulam_2x50mw_mannar" in found
    assert "basecase" not in found


#: One changed value per form field: each is valid for the form and unlike the scenario's own.
def _changed(field: str, own: Any) -> Any:
    if field == "capacity_factor":
        return own * 0.8
    return own + 1 if isinstance(own, int) else own * 1.1


_GIVEN = {
    "capacity_factor": 0.3,
    "cod_year": 2031,
    "num_turbines": 5,
    "hub_height_m": 100.0,
    "ppa_price_lkr_per_kwh": 40.0,
}


@pytest.mark.parametrize("variant", VARIANTS)
def test_an_edited_figure_moves_the_result_or_is_refused(variant: str) -> None:
    """No figure is printed in the report and left out of the calculation."""
    own = run_finance_case(load_scenario_config(str(REPO / VARIANTS[variant])))["kpis"]
    values = _own(variant)
    figures = [f for f in _FORM_FIELD_PATHS if f not in ("site_name", "location")]
    moved = set()
    for field in figures:
        if field not in values:
            with pytest.raises(ValidationError, match=f"has no {field}"):
                WindFarmInputs(**{**values, field: _GIVEN[field]})
            continue
        edited = {**values, field: _changed(field, values[field])}
        try:
            kpis = run_case(WindFarmInputs(**edited)).kpis
        except HTTPException as refused:
            assert refused.status_code == 400
            continue
        assert any(value != own.get(key) for key, value in kpis.items()), field
        moved.add(field)
    # The refusals are not a way to pass: the main figures still work on every scenario.
    assert {"project_life_years", "opex_annual_usd"} <= moved


@pytest.mark.parametrize(
    ("variant", "field", "value", "reason"),
    [
        # The battery is added to the wind block, so the engine itself refuses this one.
        ("blue_whale_wind_lot5b_2026", "capacity_factor", 0.2, "would have no effect"),
        ("nso250_ltl_unit_base", "capacity_mw", 20.0, "capacity_mw: a new value"),
        (
            "mullikulam_2x50mw_mannar",
            "hub_height_m",
            120.0,
            "hub_height_m: a new value",
        ),
    ],
)
def test_every_web_route_refuses_a_figure_the_scenario_does_not_use(
    variant: str, field: str, value: float, reason: str, client: TestClient
) -> None:
    inputs = WindFarmInputs(**{**_own(variant), field: value})
    for route in (run_case, run_case_workbook, build_case_surface):
        with pytest.raises(HTTPException, match=reason):
            route(inputs)


def test_a_battery_cannot_be_given_energy_revenue() -> None:
    sold = {"ppa_price_lkr_per_kwh": 40.0, "capacity_factor": 0.3}
    with pytest.raises(
        ValidationError, match="has no capacity_factor, ppa_price_lkr_per_kwh"
    ):
        WindFarmInputs(**{**_own("nso250_ltl_unit_base"), **sold})


def test_edits_that_only_matter_together_are_kept() -> None:
    """Capacity alone breaks the committed energy; with its factor it does not."""
    values = _own("lendercase")
    pair = {
        "capacity_mw": values["capacity_mw"] * 1.25,
        "capacity_factor": values["capacity_factor"] / 1.25,
    }
    inputs = WindFarmInputs(**{**values, **pair})
    assert set(inputs.edited_fields()) == set(pair)

    def run(other: WindFarmInputs) -> dict[str, Any]:
        if len(other.edited_fields()) == 1:
            raise ValueError("inconsistent energy")
        return {"kpis": {"project_irr": 0.1}}

    assert edits_without_effect(inputs, run(inputs), run) == []


def test_an_override_equal_to_the_scenarios_own_is_no_edit() -> None:
    path = REPO / VARIANTS["lendercase"]
    terms = load_scenario_config(str(path))["Financing_Terms"]
    held = {k: terms[k] for k in ("debt_ratio", "target_dscr") if terms.get(k)}
    assert WindFarmInputs(**_own("lendercase"), **held).edited_fields() == {}


@pytest.mark.parametrize(
    ("variant", "edit", "share_of_own_capacity", "reason"),
    [
        ("blue_whale_wind_lot5b_2026", {"fx_start_lkr_per_usd": 400.0}, 1.0, "400"),
        ("lendercase", {"fx_start_lkr_per_usd": 400.0}, 1.0, "400"),
    ],
)
def test_a_refused_wind_job_gives_the_engines_reason(
    variant: str, edit: dict[str, float], share_of_own_capacity: float, reason: str
) -> None:
    """The job shows what the direct form shows, not only that it failed."""
    values = {**_own(variant), **edit}
    scenario = load_scenario_config(str(REPO / VARIANTS[variant]))
    own_losses = (scenario.get("resource") or {}).get("losses")
    request = WindJobRequest(
        inputs=WindFarmInputs(**values),
        site_lat=8.3,
        site_lon=79.7,
        turbine_model="iea_reference_10mw",
        num_turbines=15,
        hub_height_m=119.0,
        losses=None if own_losses else _LOSSES,
    )
    capacity = values["capacity_mw"] * share_of_own_capacity
    export = {
        "scenario": "P75",
        "annual_generation_mwh": capacity * 8760 * 0.35,
        "capacity_factor_percent": 35.0,
        "revenue_annual_usd": 1.0,
        "revenue_cumulative_usd": 1.0,
        "project_capacity_mw": capacity,
        "num_turbines": 15,
        "rated_capacity_per_turbine_kw": capacity / 15 * 1000,
        "ppa_years": values["ppa_term_years"],
        "tariff_lkr_per_kwh": values["ppa_price_lkr_per_kwh"],
        "exchange_rate_lkr_usd": values["fx_start_lkr_per_usd"],
    }
    store = InMemoryJobStore()
    store.create(JobRecord(**new_queued_record("j", now="t", owner="u")))
    run_wind_job("j", request, store, assessment_fn=lambda *_: export)
    record = store.get("j")
    assert record is not None and record.state is JobState.FAILED
    assert (record.error or "").startswith("Invalid scenario: ")
    assert reason in (record.error or "")
