"""The remaining single-scenario tools take a scenario by name (#2698).

Items 16, 19, 20 and 21 of the review.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf
from omegaconf.errors import MissingMandatoryValue

from analytics.gis import gis_export
from scripts import validate_pysam_offline

ROOT = Path(__file__).resolve().parents[2]
PROJECTS = ("blue_whale_wind_lot5b_2026", "mullikulam_2x50mw_mannar")


# 16: the synthetic report has no scenario of its own
def test_the_synthetic_report_needs_a_named_scenario() -> None:
    settings = OmegaConf.load(ROOT / "conf" / "synthetic_qsts_finance_report.yaml")
    with pytest.raises(MissingMandatoryValue, match="scenario.path"):
        OmegaConf.to_container(settings, resolve=True, throw_on_missing=True)


# 19: the study kit says that it is a record
def test_the_study_kit_says_it_is_a_record() -> None:
    text = (ROOT / "feasibility_reproduce" / "README.md").read_text("utf-8")
    assert "record of one published study, not a tool for other projects" in text


# 20: the offline PySAM check reads the scenario it is given
@pytest.mark.parametrize(
    ("name", "capacity", "degradation"),
    [(PROJECTS[0], 9.5, 0.005), (PROJECTS[1], 56.0, 0.005)],
)
def test_the_pysam_check_uses_the_named_scenario(
    name: str,
    capacity: float,
    degradation: float,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: dict[str, Any] = {}

    class Runner:
        def __init__(self, resource: str, capacity_mw: float) -> None:
            seen["capacity"] = capacity_mw

        def get_annual_profile(self, degradation: float, years: int) -> list[float]:
            seen.update(degradation=degradation, years=years)
            factor = yaml.safe_load(scenario.read_text("utf-8"))["project"][
                "capacity_factor"
            ]
            return validate_pysam_offline.legacy_aep_profile(
                seen["capacity"], factor, degradation, years
            )

    fake = types.ModuleType("analytics.pysam_sandbox")
    fake.PYSAM_AVAILABLE, fake.PySAMRunner = True, Runner  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "analytics.pysam_sandbox", fake)
    scenario = ROOT / "scenarios" / f"{name}.yaml"
    resource = tmp_path / "site.srw"
    resource.write_text("made up", "utf-8")
    monkeypatch.setattr(sys, "argv", ["x", str(scenario), str(resource)])
    with pytest.raises(SystemExit) as stopped:
        validate_pysam_offline.main()
    assert stopped.value.code == 0
    assert seen == {
        "capacity": capacity,
        "degradation": pytest.approx(degradation),
        "years": 20,
    }
    assert "Mean Deviation: 0.00%" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["x", "absent.yaml", str(resource)])
    with pytest.raises(SystemExit) as stopped:
        validate_pysam_offline.main()
    assert stopped.value.code == 2
    monkeypatch.setattr(sys, "argv", ["x", str(resource)])
    with pytest.raises(SystemExit) as stopped:
        validate_pysam_offline.main()
    assert stopped.value.code == 2


# 21: map settings may live in any scenario
def test_a_scenario_can_carry_its_own_map_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = {"center_lat": 9.0, "center_lon": 80.0}
    scenario = tmp_path / "another_project.yaml"
    scenario.write_text(yaml.safe_dump({"project": {}, "gis": settings}), "utf-8")
    seen: list[Any] = []
    monkeypatch.setattr(gis_export, "run_gis_export", lambda cfg: seen.append(cfg))
    monkeypatch.setenv("GIS_EXPORT_CONFIG", str(scenario))
    gis_export.main()
    assert seen == [settings]
