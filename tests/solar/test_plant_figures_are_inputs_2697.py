"""The solar plant's figures are the project's own, or named shared defaults (ARCH-01, #2697).

The producer held an array tilt, an azimuth, a DC/AC ratio, a loss, a site climate, a module
temperature coefficient and an inverter efficiency in its code. A scenario that left one out
got it without a word, and azimuth 180 turns a plant south of the equator away from the sun.
"""

from __future__ import annotations

import copy
import logging
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

pytest.importorskip("pvlib")

from analytics.scenario_loader import load_scenario_config  # noqa: E402
from app.reports import solar_assessment  # noqa: E402
from solar_resource import pv_producer  # noqa: E402
from solar_resource.pv_bess_dispatch import hourly_pv  # noqa: E402
from solar_resource.pv_producer import (  # noqa: E402
    SolarResourceConfig,
    compute_solar_aep,
    shared_plant_figures,
)

REPO = Path(__file__).resolve().parents[2]
SHARED = ("gamma_pdc_per_c", "inverter_eff_nom")

#: Two sites, one of them south of the equator, where the array faces north.
RAJASTHAN: Dict[str, Any] = dict(
    latitude=27.5,
    longitude=71.9,
    timezone="Asia/Kolkata",
    altitude_m=220.0,
    annual_ghi_kwh_m2=1950.0,
    dc_capacity_mw=120.0,
    tilt_deg=25.0,
    azimuth_deg=180.0,
    dc_ac_ratio=1.35,
    system_loss_pct=11.0,
    ambient_temp_c=27.0,
    wind_speed_ms=2.5,
    gamma_pdc_per_c=-0.0029,
    inverter_eff_nom=0.985,
)
NORTHERN_CAPE: Dict[str, Any] = dict(
    latitude=-28.4,
    longitude=21.2,
    timezone="Africa/Johannesburg",
    altitude_m=850.0,
    annual_ghi_kwh_m2=2250.0,
    dc_capacity_mw=75.0,
    tilt_deg=27.0,
    azimuth_deg=0.0,
    dc_ac_ratio=1.25,
    losses={"soiling_pct": 3.0, "other_pct": 8.0},
    ambient_temp_c=20.0,
    wind_speed_ms=3.5,
    gamma_pdc_per_c=-0.0034,
    inverter_eff_nom=0.98,
)
SITES = pytest.mark.parametrize(
    "site", [RAJASTHAN, NORTHERN_CAPE], ids=["rajasthan", "northern_cape"]
)


def _scenario(site: Dict[str, Any], *without: str) -> Dict[str, Any]:
    block = {k: v for k, v in site.items() if k not in without}
    return {"resource": {"solar": block}}


@SITES
@pytest.mark.parametrize("name", ["tilt_deg", "azimuth_deg", "dc_ac_ratio"])
def test_an_array_figure_that_is_not_stated_is_refused(
    site: Dict[str, Any], name: str
) -> None:
    with pytest.raises(KeyError, match=name):
        SolarResourceConfig.from_scenario(_scenario(site, name))


@SITES
def test_an_energy_run_names_every_site_figure_it_lacks(site: Dict[str, Any]) -> None:
    lacking = SolarResourceConfig.from_scenario(
        _scenario(site, "system_loss_pct", "losses", "ambient_temp_c", "wind_speed_ms")
    )
    with pytest.raises(ValueError) as refused:
        compute_solar_aep(lacking)
    for name in ("system_loss_pct", "ambient_temp_c", "wind_speed_ms"):
        assert name in str(refused.value)


def test_an_hourly_weather_file_needs_no_annual_climate() -> None:
    block = {
        **_scenario(RAJASTHAN, "ambient_temp_c", "wind_speed_ms")["resource"]["solar"],
        "tmy_path": TMY,
    }
    config = SolarResourceConfig.from_scenario({"resource": {"solar": block}})
    assert compute_solar_aep(config).annual_energy_gwh > 0


TMY = "inputs/solar_tmy/kalpitiya_pvgis_tmy_8.27N_79.75E.csv"


@pytest.mark.parametrize("without", [(), SHARED], ids=["stated", "shared"])
def test_the_hourly_battery_chain_uses_the_same_figures(
    without: tuple[str, ...], caplog: pytest.LogCaptureFixture
) -> None:
    block = {**_scenario(RAJASTHAN, *without)["resource"]["solar"], "tmy_path": TMY}
    config = SolarResourceConfig.from_scenario({"resource": {"solar": block}})
    annual = compute_solar_aep(config).annual_energy_gwh
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        hourly = hourly_pv(config).annual_mwh / 1000.0
    assert hourly == pytest.approx(annual, rel=1e-9)
    assert ("shared defaults" in caplog.text) is bool(without)


def test_the_hourly_battery_chain_refuses_a_plant_without_losses() -> None:
    block = {**_scenario(RAJASTHAN, "system_loss_pct")["resource"]["solar"]}
    block["tmy_path"] = TMY
    config = SolarResourceConfig.from_scenario({"resource": {"solar": block}})
    with pytest.raises(ValueError, match="system_loss_pct"):
        hourly_pv(config)


@SITES
def test_a_run_names_each_shared_figure_and_uses_the_scenarios_own(
    site: Dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        own = compute_solar_aep(SolarResourceConfig.from_scenario(_scenario(site)))
    assert own.figures_from_shared_defaults == ()
    assert "shared defaults" not in caplog.text

    with caplog.at_level(logging.WARNING):
        shared = compute_solar_aep(
            SolarResourceConfig.from_scenario(_scenario(site, *SHARED))
        )
    assert shared.figures_from_shared_defaults == SHARED
    assert "does not state gamma_pdc_per_c, inverter_eff_nom:" in caplog.text
    # The stated module and inverter are both better than the shared ones.
    assert shared.annual_energy_gwh < own.annual_energy_gwh

    partly = compute_solar_aep(
        SolarResourceConfig.from_scenario(_scenario(site, "inverter_eff_nom"))
    )
    assert partly.figures_from_shared_defaults == ("inverter_eff_nom",)
    assert shared.annual_energy_gwh < partly.annual_energy_gwh < own.annual_energy_gwh


def test_the_former_azimuth_turned_a_southern_plant_from_the_sun() -> None:
    north = compute_solar_aep(SolarResourceConfig(**NORTHERN_CAPE))
    former = compute_solar_aep(
        SolarResourceConfig(**{**NORTHERN_CAPE, "azimuth_deg": 180.0})
    )
    assert former.annual_energy_gwh < 0.85 * north.annual_energy_gwh


def _settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    data = yaml.safe_load((REPO / "config" / "defaults.yaml").read_text())
    change(data["defaults"]["solar_resource"])
    path = tmp_path / "defaults.yaml"
    path.write_text(yaml.safe_dump(data))
    monkeypatch.setattr(pv_producer, "_DEFAULTS_PATH", path)


def test_the_shared_figures_come_from_the_settings_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert shared_plant_figures() == {
        "gamma_pdc_per_c": -0.0035,
        "inverter_eff_nom": 0.96,
    }
    config = SolarResourceConfig.from_scenario(_scenario(RAJASTHAN, *SHARED))
    before = compute_solar_aep(config).annual_energy_gwh
    _settings(
        tmp_path,
        monkeypatch,
        lambda solar: solar["plant_figures"].update(inverter_eff_nom=0.90),
    )
    assert compute_solar_aep(config).annual_energy_gwh < before


@pytest.mark.parametrize(
    "spoil",
    [
        lambda solar: solar.pop("plant_figures"),
        lambda solar: solar["plant_figures"].pop("gamma_pdc_per_c"),
        lambda solar: solar["plant_figures"].update(other=1.0),
        lambda solar: solar["plant_figures"].update(gamma_pdc_per_c="low"),
        lambda solar: solar["plant_figures"].update(gamma_pdc_per_c=float("nan")),
    ],
    ids=["absent", "missing", "unknown", "text", "nan"],
)
def test_a_faulty_settings_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spoil: Any
) -> None:
    _settings(tmp_path, monkeypatch, spoil)
    with pytest.raises(ValueError, match="plant_figures"):
        shared_plant_figures()


def test_the_assessment_report_says_which_figures_are_shared() -> None:
    path = REPO / "scenarios" / "dutchbay_solar_only_2025Q4.yaml"
    cfg = copy.deepcopy(dict(load_scenario_config(str(path))))

    def points(figures: Dict[str, float]) -> Any:
        cfg["resource"]["solar"].update(figures)
        results = {
            "scenario_name": "a plant",
            "scenario_path": "a_plant.yaml",
            "not_run": [],
            "resource": solar_assessment._resource(cfg),
        }
        document = solar_assessment.as_dbpl_document(results, {}, issue_date="today")
        site = next(
            s for s in document["sections"] if s["heading"] == "Site and solar resource"
        )
        return site.get("points")

    assert "gamma_pdc_per_c or inverter_eff_nom" in points({})[0]
    assert points({"gamma_pdc_per_c": -0.003, "inverter_eff_nom": 0.98}) is None
