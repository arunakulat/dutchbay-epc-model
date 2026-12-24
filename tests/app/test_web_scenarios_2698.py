"""The web form serves every scenario with that scenario's own figures (#2698 item 2)."""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any, Iterator

import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import ValidationError

from analytics.scenario_loader import load_scenario_config
from app.api.main import app
from app.models.inputs import (
    BASE_SCENARIOS_CONFIG,
    WindFarmInputs,
    scenario_form_values,
    scenario_labels,
    variant_scenario_paths,
    variants_with_parameter_ranges,
)
from app.web.auth_cookie import require_web_user

REPO = Path(__file__).resolve().parents[2]
VARIANTS = variant_scenario_paths()
BATTERY = "ceb_bess_10mw_capacity_charge"


@pytest.fixture()
def client() -> Iterator[TestClient]:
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
