"""A scenario takes its wake loss from the output of the wake study it names.

The figure is not typed into the scenario. A study of another plant is refused, and a
scenario without a study of its own says that its figure is a placeholder.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Callable, Dict

import pytest
import yaml

import analytics.aep_reconciliation as basis
from analytics.aep_reconciliation import (
    WakeBasisError,
    fill_wake_loss_from_study,
    reconcile_capacity_factor_with_bankable_aep,
    wake_loss_from_study,
)
from analytics.scenario_loader import load_scenario_config

ROOT = Path(__file__).resolve().parents[2]

#: The F-5 evidence pack pins these files byte for byte, so they cannot name a study yet.
PINNED_BY_THE_F5_EVIDENCE = {
    "dutchbay_lendercase_2025Q4",
    "dutchbay_hybrid_bess_2025Q4",
}
#: Two unrelated plants, so that nothing here depends on one project.
PLANTS = {
    "north": {"curve": "curve_a", "rotor": 120, "hub": 100, "a": 7.5, "k": 2.1, "n": 3},
    "south": {"curve": "curve_b", "rotor": 200, "hub": 155, "a": 9.1, "k": 3.0, "n": 8},
}
WAKE = {"north": 4.25, "south": 11.5}


def _committed() -> Dict[str, str]:
    return {
        p.stem: p.read_text(encoding="utf-8")
        for p in sorted((ROOT / "scenarios").glob("*.yaml"))
    }


def _plant(root: Path, name: str) -> Dict[str, Any]:
    """Write one plant's study to ``root`` and return the scenario that names it."""
    p = PLANTS[name]
    settings = {
        "wake_rebaseline": {
            "turbine": {
                "curve_key": p["curve"],
                "rotor_diameter_m": p["rotor"],
                "hub_height_m": p["hub"],
            },
            "resource": {"weibull_a": p["a"], "weibull_k": p["k"]},
        }
    }
    roles = ["counted"] * p["n"] + ["external_waker"]
    output = {
        "config": f"{name}.yaml",
        "farm": {"wake_pct": WAKE[name]},
        "layout": [{"id": f"P{i}", "role": r} for i, r in enumerate(roles)],
    }
    (root / f"{name}.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    (root / f"{name}.json").write_text(json.dumps(output), encoding="utf-8")
    return {
        "wake_basis": {
            "study_output": f"{name}.json",
            "wake_loss_field": "farm.wake_pct",
        },
        "wind_resource": {"weibull_a": p["a"], "weibull_k": p["k"]},
        "resource": {
            "power_curve": {"curve_key": p["curve"]},
            "turbines": {
                "count": p["n"],
                "rotor_diameter_m": p["rotor"],
                "hub_height_m": p["hub"],
            },
            "losses": {"availability_pct": 97.0},
        },
    }


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(basis, "_REPO_ROOT", tmp_path.resolve())
    return tmp_path


@pytest.mark.parametrize("name", sorted(PLANTS))
def test_the_figure_is_read_from_the_study(repo: Path, name: str) -> None:
    cfg = _plant(repo, name)
    fill_wake_loss_from_study(cfg)
    assert cfg["resource"]["losses"] == {
        "availability_pct": 97.0,
        "wake_loss_pct": WAKE[name],
    }


def test_the_figure_follows_the_study(repo: Path) -> None:
    cfg = _plant(repo, "north")
    output = json.loads((repo / "north.json").read_text())
    output["farm"]["wake_pct"] = 6.0
    (repo / "north.json").write_text(json.dumps(output))
    assert wake_loss_from_study(cfg) == 6.0


def test_a_different_stated_figure_is_refused(repo: Path) -> None:
    cfg = _plant(repo, "south")
    cfg["resource"]["losses"]["wake_loss_pct"] = 11.4
    with pytest.raises(WakeBasisError, match="11.4.*gives 11.5"):
        wake_loss_from_study(cfg)
    # The same check runs on a configuration that arrives without a scenario file.
    with pytest.raises(WakeBasisError, match="must come from the study"):
        reconcile_capacity_factor_with_bankable_aep(cfg)
    cfg["resource"]["losses"]["wake_loss_pct"] = 11.5
    assert wake_loss_from_study(cfg) == 11.5


def test_an_energy_summary_built_on_another_wake_loss_is_refused(repo: Path) -> None:
    cfg = _plant(repo, "north")
    cfg["resource"]["aep_summary_path"] = "energy.json"
    (repo / "energy.json").write_text('{"losses": {"wake_loss_pct": 9.0}}')
    with pytest.raises(WakeBasisError, match="energy.json states"):
        wake_loss_from_study(cfg)
    (repo / "energy.json").write_text('{"losses": {"wake_loss_pct": 4.25}}')
    assert wake_loss_from_study(cfg) == 4.25


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("resource", "power_curve", "curve_key"), "another_turbine"),
        (("resource", "turbines", "rotor_diameter_m"), 121),
        (("resource", "turbines", "hub_height_m"), 110),
        (("resource", "turbines", "count"), 4),
        (("wind_resource", "weibull_a"), 7.6),
        (("wind_resource", "weibull_k"), 2.2),
        (("wind_resource", "weibull_k"), None),
    ],
)
def test_a_study_of_another_plant_is_refused(
    repo: Path, path: tuple[str, ...], value: Any
) -> None:
    cfg = _plant(repo, "north")
    node = cfg
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    with pytest.raises(WakeBasisError, match=re.escape(".".join(path))):
        wake_loss_from_study(cfg)


def _set(key: str, value: Any) -> Callable[[Dict[str, Any]], None]:
    return lambda cfg: cfg["wake_basis"].__setitem__(key, value)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_set("wake_loss_pct", 4.25), "must state either"),
        (_set("study_output", ""), "must state either"),
        (_set("wake_loss_field", 3), "must state either"),
        (_set("wake_loss_field", "farm"), "states no number"),
        (_set("study_output", "missing.json"), "cannot be read"),
        (_set("study_output", "../outside.json"), "inside the repository"),
        (_set("study_output", "/etc/hosts"), "inside the repository"),
        (lambda cfg: cfg.update(wake_basis="north.json"), "must state either"),
        (lambda cfg: cfg["resource"].pop("losses"), "must be a mapping"),
    ],
)
def test_a_block_that_cannot_be_used_is_refused(
    repo: Path, change: Callable[[Dict[str, Any]], None], message: str
) -> None:
    cfg = _plant(repo, "north")
    change(cfg)
    with pytest.raises(WakeBasisError, match=message):
        fill_wake_loss_from_study(cfg)


@pytest.mark.parametrize(
    ("file", "text", "message"),
    [
        ("north.json", "[]", "is not a mapping"),
        ("north.json", "{", "cannot be read"),
        ("north.json", '{"layout": []}', "must name a file"),
        ("north.yaml", "other: 1", "does not state its turbine"),
    ],
)
def test_a_study_that_cannot_be_checked_is_refused(
    repo: Path, file: str, text: str, message: str
) -> None:
    cfg = _plant(repo, "north")
    (repo / file).write_text(text)
    with pytest.raises(WakeBasisError, match=message):
        wake_loss_from_study(cfg)


def test_a_placeholder_changes_nothing_and_says_so(
    repo: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _plant(repo, "south")
    cfg["wake_basis"] = {"placeholder": "no study yet", "needs": "a study"}
    cfg["resource"]["losses"]["wake_loss_pct"] = 5.0
    before = copy.deepcopy(cfg)
    fill_wake_loss_from_study(cfg, "south.yaml")
    assert cfg == before
    assert "placeholder: no study yet" in caplog.text


def test_a_scenario_without_the_block_is_unchanged() -> None:
    cfg: Dict[str, Any] = {"project": {"capacity_mw": 1.0}}
    fill_wake_loss_from_study(cfg)
    assert cfg == {"project": {"capacity_mw": 1.0}}


def _states_a_wake_figure(text: str) -> bool:
    return bool(
        re.search(r"(?m)^\s+wake_loss(_pct)?:\s*[\d.]", text)
        or re.search(r"[\d.]+% (array )?wake", text)
    )


@pytest.mark.parametrize("name", sorted(_committed()))
def test_every_typed_in_wake_figure_is_labelled(name: str) -> None:
    text = _committed()[name]
    if not _states_a_wake_figure(text) or name in PINNED_BY_THE_F5_EVIDENCE:
        return
    block = yaml.safe_load(text).get("wake_basis")
    assert block, f"{name} types in a wake figure without naming a study"
    if "study_output" in block:
        assert not re.search(r"(?m)^\s+wake_loss_pct:\s*[\d.]", text), name


@pytest.mark.parametrize(
    "name", sorted(n for n, t in _committed().items() if "\nwake_basis:" in t)
)
def test_committed_scenarios_load_with_the_study_figure(name: str) -> None:
    loaded = load_scenario_config(ROOT / "scenarios" / f"{name}.yaml")
    block = loaded["wake_basis"]
    if "study_output" not in block:
        assert block["placeholder"] and block["needs"]
        return
    study = json.loads((ROOT / block["study_output"]).read_text(encoding="utf-8"))
    assert loaded["resource"]["losses"]["wake_loss_pct"] == (
        study[block["wake_loss_field"]]
    )


def test_the_exempt_scenarios_are_still_pinned() -> None:
    pack = (ROOT / "docs/finance/f5_exit_evidence_1893.json").read_text()
    for name in PINNED_BY_THE_F5_EVIDENCE:
        assert f"scenarios/{name}.yaml" in pack
