"""The energy uncertainty figures are inputs: the scenario's own, or named shared defaults.

ARCH-01 (#2697): the wind and solar one-sigma figures behind every P75 and P90 stood in the
code, and no committed scenario stated them. They now stand in ``config/defaults.yaml``. A
scenario's own figure takes precedence one by one, and a run names each shared one it used.
"""

from __future__ import annotations

import copy
import logging
from dataclasses import MISSING, fields
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest
import yaml

from analytics.core import exceedance as core
from analytics.scenario_loader import load_scenario_config
from solar_resource.exceedance import (
    SolarUncertaintyBudget,
    exceedance_levels_solar,
    solar_sigmas_from_shared_defaults,
    solar_uncertainty_from_config,
)
from wind_resource.aep_summary import build_aep_summary_from_config
from wind_resource.bankable_aep import (
    UncertaintyBudget,
    budget_from_mapping,
    exceedance_levels,
    sigmas_from_shared_defaults,
)

REPO = Path(__file__).resolve().parents[2]
WIND = tuple(f.name for f in fields(UncertaintyBudget))
SOLAR = tuple(f.name for f in fields(SolarUncertaintyBudget))
#: Two projects with different turbines, sites and stated haircuts.
PROJECTS = ("kalpitiya_lendercase_160m_fitted.yaml", "mullikulam_2x50mw_mannar.yaml")


@pytest.fixture(autouse=True)
def _read_afresh() -> Iterator[None]:
    core._read_sigma_defaults.cache_clear()
    yield
    core._read_sigma_defaults.cache_clear()


def _settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    data = yaml.safe_load((REPO / "config" / "defaults.yaml").read_text())
    change(data["defaults"])
    path = tmp_path / "defaults.yaml"
    path.write_text(yaml.safe_dump(data))
    monkeypatch.setattr(core, "_DEFAULTS_PATH", path)


def _scenario(name: str) -> Dict[str, Any]:
    cfg = copy.deepcopy(dict(load_scenario_config(str(REPO / "scenarios" / name))))
    curve = cfg["resource"]["power_curve"]
    # The private curves are not in the repository; the public reference machine is.
    curve.update(
        curve_key="iea_reference_10mw",
        source_id="IEA_REFERENCE_10MW_198_PC",
        source_type="REFERENCE",
        air_density_ref_kgm3=1.225,
    )
    curve.pop("external_only", None)
    curve.pop("derived_from", None)
    return cfg


@pytest.mark.parametrize("budget", [UncertaintyBudget, SolarUncertaintyBudget])
def test_the_code_holds_no_figure(budget: Any) -> None:
    assert all(f.default is MISSING for f in fields(budget))
    with pytest.raises(TypeError, match=fields(budget)[0].name):
        budget()


def test_the_shared_figures_are_those_the_code_held() -> None:
    wind = UncertaintyBudget.shared_defaults()
    solar = SolarUncertaintyBudget.shared_defaults()
    assert wind == UncertaintyBudget(4.5, 4.0, 3.0, 2.5, 5.0, 3.0, 4.0)
    assert solar == SolarUncertaintyBudget(3.0, 4.0, 2.5, 4.0, 2.0, 2.0, 1.5, 1.0)


def test_the_settings_file_moves_the_wind_and_the_solar_p90(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def p90s() -> tuple[float, float]:
        wind = exceedance_levels(100.0, budget_from_mapping({}), life_years=20)
        budget, _, _, _ = solar_uncertainty_from_config(None)
        solar = exceedance_levels_solar(100.0, budget, life_years=20)
        return wind.p90_1yr_gwh, solar.p90_1yr_gwh

    before = p90s()

    def widen(defaults: Dict[str, Any]) -> None:
        defaults["wind_resource"]["uncertainty_sigma_pct"]["long_term_pct"] = 9.0
        defaults["solar_resource"]["uncertainty_sigma_pct"]["ghi_dataset_pct"] = 9.0

    _settings(tmp_path, monkeypatch, widen)
    after = p90s()
    assert after[0] < before[0] and after[1] < before[1]


@pytest.mark.parametrize("resource", ["wind_resource", "solar_resource"])
@pytest.mark.parametrize("fault", ["missing", "unknown", "negative", "text", "none"])
def test_a_faulty_settings_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resource: str, fault: str
) -> None:
    names = WIND if resource == "wind_resource" else SOLAR

    def spoil(defaults: Dict[str, Any]) -> None:
        block = defaults[resource]["uncertainty_sigma_pct"]
        if fault == "missing":
            del block[names[0]]
        elif fault == "unknown":
            block["other_pct"] = 1.0
        elif fault == "negative":
            block[names[0]] = -1.0
        elif fault == "text":
            block[names[0]] = "four"
        else:
            del defaults[resource]["uncertainty_sigma_pct"]

    _settings(tmp_path, monkeypatch, spoil)
    with pytest.raises(ValueError, match=f"{resource}.uncertainty_sigma_pct"):
        core.shared_sigma_defaults(resource, names)


@pytest.mark.parametrize("name", PROJECTS)
def test_a_wind_run_names_each_shared_figure(
    name: str, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _scenario(name)
    with caplog.at_level(logging.WARNING):
        shared = build_aep_summary_from_config(cfg)
    assert shared["uncertainty"]["sigmas_from_shared_defaults"] == sorted(WIND)
    assert "shared defaults of config/defaults.yaml" in caplog.text

    caplog.clear()
    own = {**{n: 1.0 for n in WIND}, **(cfg["resource"].get("uncertainty") or {})}
    del own["wake_model_pct"]
    cfg["resource"]["uncertainty"] = own
    partly = build_aep_summary_from_config(cfg)
    assert partly["uncertainty"]["sigmas_from_shared_defaults"] == ["wake_model_pct"]
    assert (
        partly["exceedance"]["net_aep_p90_1yr_gwh"]
        > shared["exceedance"]["net_aep_p90_1yr_gwh"]
    )

    caplog.clear()
    own["wake_model_pct"] = 1.0
    with caplog.at_level(logging.WARNING):
        stated = build_aep_summary_from_config(cfg)
    assert stated["uncertainty"]["sigmas_from_shared_defaults"] == []
    assert "shared defaults" not in caplog.text


def test_a_scenarios_own_figure_replaces_one_shared_figure() -> None:
    wind = budget_from_mapping({"wake_model_pct": 1.0, "p50_haircut_pct": 2.0})
    assert wind.wake_model_pct == 1.0 and wind.long_term_pct == 4.0
    assert sigmas_from_shared_defaults({"wake_model_pct": 1.0}) == sorted(
        set(WIND) - {"wake_model_pct"}
    )
    solar, _, _, _ = solar_uncertainty_from_config({"soiling_pct": 6.0})
    assert solar.soiling_pct == 6.0 and solar.ghi_dataset_pct == 4.0
    assert solar_sigmas_from_shared_defaults({"soiling_pct": 6.0}) == sorted(
        set(SOLAR) - {"soiling_pct"}
    )
    assert solar_sigmas_from_shared_defaults({n: 1.0 for n in SOLAR}) == []


def test_a_solar_run_names_each_shared_figure(caplog: pytest.LogCaptureFixture) -> None:
    pytest.importorskip("pvlib")
    from solar_resource.pv_producer import SolarResourceConfig, compute_solar_aep

    scenario: Dict[str, Any] = {
        "project": {"life_years": 25},
        "resource": {
            "solar": {
                "latitude": 28.0,
                "longitude": 73.0,
                "timezone": "Asia/Kolkata",
                "annual_ghi_kwh_m2": 1950.0,
                "dc_capacity_mw": 20.0,
                "tilt_deg": 25.0,
                "azimuth_deg": 180.0,
                "dc_ac_ratio": 1.3,
                "system_loss_pct": 11.0,
                "ambient_temp_c": 27.0,
                "wind_speed_ms": 2.5,
                "gamma_pdc_per_c": -0.0029,
                "inverter_eff_nom": 0.985,
                "uncertainty": {n: 1.0 for n in SOLAR if n != "soiling_pct"},
            }
        },
    }
    with caplog.at_level(logging.WARNING):
        compute_solar_aep(
            SolarResourceConfig.from_scenario(scenario), emit_exceedance=True
        )
    assert "does not state soiling_pct:" in caplog.text
    caplog.clear()
    scenario["resource"]["solar"]["uncertainty"]["soiling_pct"] = 1.0
    with caplog.at_level(logging.WARNING):
        compute_solar_aep(
            SolarResourceConfig.from_scenario(scenario), emit_exceedance=True
        )
    assert "shared defaults" not in caplog.text
