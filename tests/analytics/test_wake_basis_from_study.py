"""A scenario takes its wake loss from the output of the wake study it names.

The figure is not typed into the scenario. A study of another plant is refused, and a
scenario without a study of its own says that its figure is a placeholder.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Dict

import pytest
import yaml

import analytics.aep_reconciliation as basis
from analytics.aep_reconciliation import (
    WakeBasisError,
    fill_figures_from_study,
    reconcile_capacity_factor_with_bankable_aep,
    study_figures,
    with_study_figures,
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
WAKE_PATH = "resource.losses.wake_loss_pct"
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
    fill_figures_from_study(cfg)
    assert cfg["resource"]["losses"] == {
        "availability_pct": 97.0,
        "wake_loss_pct": WAKE[name],
    }


def test_the_figure_follows_the_study(repo: Path) -> None:
    cfg = _plant(repo, "north")
    output = json.loads((repo / "north.json").read_text())
    output["farm"]["wake_pct"] = 6.0
    (repo / "north.json").write_text(json.dumps(output))
    assert study_figures(cfg) == {WAKE_PATH: 6.0}


def test_a_different_stated_figure_is_refused(repo: Path) -> None:
    cfg = _plant(repo, "south")
    cfg["resource"]["losses"]["wake_loss_pct"] = 11.4
    with pytest.raises(WakeBasisError, match="11.4.*gives 11.5"):
        study_figures(cfg)
    # The same check runs on a configuration that arrives without a scenario file.
    with pytest.raises(WakeBasisError, match="must come from the study"):
        reconcile_capacity_factor_with_bankable_aep(cfg)
    cfg["resource"]["losses"]["wake_loss_pct"] = 11.5
    assert study_figures(cfg) == {WAKE_PATH: 11.5}


def test_an_energy_summary_built_on_another_wake_loss_is_refused(repo: Path) -> None:
    cfg = _plant(repo, "north")
    cfg["resource"]["aep_summary_path"] = "energy.json"
    (repo / "energy.json").write_text('{"losses": {"wake_loss_pct": 9.0}}')
    with pytest.raises(WakeBasisError, match="energy.json states"):
        study_figures(cfg)
    (repo / "energy.json").write_text('{"losses": {"wake_loss_pct": 4.25}}')
    assert study_figures(cfg) == {WAKE_PATH: 4.25}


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
        study_figures(cfg)


def _site(root: Path, ids: list[str], rated: float) -> Dict[str, Any]:
    """Write a study that lists each turbine, and return a plant of some of them."""
    p = PLANTS["south"]
    rows = [
        {"name": f"W{i}", "gross": 50.0, "after": 50.0 - 2 * i, "net": 40.0 - 1.6 * i}
        for i in range(1, 7)
    ]
    settings = {
        "wake_study": {
            "turbine": {
                "curve_key": p["curve"],
                "rated_power_mw": rated,
                "rotor_diameter_m": p["rotor"],
                "hub_height_m": p["hub"],
            },
            "resource": {"weibull_a": p["a"], "weibull_k": p["k"]},
            "output_fields": {
                "turbines": "site.rows",
                "id": "name",
                "gross_gwh": "gross",
                "post_wake_gwh": "after",
                "net_gwh": "net",
            },
            "output_decimals": {
                "wake_loss_pct": 2,
                "net_gwh": 4,
                "capacity_factor": 6,
            },
        }
    }
    (root / "site.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    (root / "site.json").write_text(json.dumps({"site": {"rows": rows}}))
    cfg = _plant(root, "south")
    cfg["wake_basis"] = {
        "study_output": "site.json",
        "study_settings": "site.yaml",
        "turbines": ids,
    }
    cfg["resource"]["turbines"]["count"] = len(ids)
    cfg["project"] = {"capacity_mw": rated * len(ids)}
    cfg["generation"] = {"technologies": {"wind": {"capacity_mw": rated * len(ids)}}}
    cfg["interaction_grid"] = {
        "metric": "project_irr",
        "param_a": {"variable_name": "project.capacity_factor", "low_value": 0.3},
        "param_b": {"variable_name": "tariff.lkr_per_kwh", "base_value": 20.0},
    }
    return cfg


@pytest.mark.parametrize(
    ("ids", "wake", "net"),
    [(["W1"], 4.0, 38.4), (["W2", "W5"], 14.0, 68.8)],
)
def test_two_plants_of_one_site_take_their_own_turbines(
    repo: Path, ids: list[str], wake: float, net: float
) -> None:
    cfg = _site(repo, ids, 10.0)
    fill_figures_from_study(cfg)
    factor = round(net / (10.0 * len(ids) * 8.76), 6)
    wind = cfg["generation"]["technologies"]["wind"]
    assert cfg["resource"]["losses"]["wake_loss_pct"] == wake
    assert wind["aep_gwh"] == net
    assert cfg["project"]["capacity_factor"] == wind["capacity_factor"] == factor
    assert cfg["interaction_grid"]["param_a"]["base_value"] == factor
    assert cfg["interaction_grid"]["param_b"]["base_value"] == 20.0
    # Filling twice changes nothing.
    again = copy.deepcopy(cfg)
    fill_figures_from_study(again)
    assert again == cfg


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        ("project.capacity_factor", 0.5, "must come from the study"),
        ("generation.technologies.wind.aep_gwh", 39.0, "must come from the study"),
        ("interaction_grid.param_a.base_value", 0.5, "must come from the study"),
        ("project.capacity_mw", 11.0, "capacity"),
        ("generation.technologies.wind.capacity_mw", 11.0, "capacity"),
        ("resource.turbines.count", 2, "does not describe this plant"),
        ("resource.power_curve.curve_key", "other", "does not describe this plant"),
        ("wake_basis.turbines", ["W9"], "states no"),
        ("wake_basis.turbines", ["W1", "W1"], "each turbine of the plant once"),
        ("wake_basis.turbines", [], "each turbine of the plant once"),
        ("wake_basis.turbines", "W1", "each turbine of the plant once"),
        ("wake_basis.study_settings", "site.json", "does not state its turbine"),
    ],
)
def test_a_turbine_study_that_does_not_fit_is_refused(
    repo: Path, path: str, value: Any, message: str
) -> None:
    cfg = _site(repo, ["W1"], 10.0)
    node = cfg
    *parents, last = path.split(".")
    for key in parents:
        node = node[key]
    node[last] = value
    with pytest.raises(WakeBasisError, match=message):
        study_figures(cfg)


@pytest.mark.parametrize("gone", ["output_fields", "output_decimals"])
def test_settings_that_do_not_say_where_the_figures_are_are_refused(
    repo: Path, gone: str
) -> None:
    cfg = _site(repo, ["W1"], 10.0)
    settings = yaml.safe_load((repo / "site.yaml").read_text())
    del settings["wake_study"][gone]
    (repo / "site.yaml").write_text(yaml.safe_dump(settings))
    with pytest.raises(WakeBasisError, match="do not state the turbine rating"):
        study_figures(cfg)


def test_a_plain_mapping_gets_the_figures_and_a_varied_one_keeps_its_own(
    repo: Path,
) -> None:
    cfg = _site(repo, ["W3"], 10.0)
    before = copy.deepcopy(cfg)
    filled = with_study_figures(cfg)
    assert cfg == before
    assert filled["project"]["capacity_factor"] == round(35.2 / 87.6, 6)
    # A sensitivity run varies the capacity factor of a loaded scenario.
    filled["project"]["capacity_factor"] = 0.1
    filled["generation"]["technologies"]["wind"]["capacity_factor"] = 0.1
    assert with_study_figures(filled) == filled
    # The one-field form is filled too. Without a study nothing changes.
    north = with_study_figures(_plant(repo, "north"))
    assert north["resource"]["losses"]["wake_loss_pct"] == WAKE["north"]
    assert with_study_figures({"a": 1}) == {"a": 1}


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
        fill_figures_from_study(cfg)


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
        study_figures(cfg)


def test_a_placeholder_changes_nothing_and_says_so(
    repo: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _plant(repo, "south")
    cfg["wake_basis"] = {"placeholder": "no study yet", "needs": "a study"}
    cfg["resource"]["losses"]["wake_loss_pct"] = 5.0
    before = copy.deepcopy(cfg)
    fill_figures_from_study(cfg, "south.yaml")
    assert cfg == before
    assert "placeholder: no study yet" in caplog.text


def test_a_scenario_without_the_block_is_unchanged() -> None:
    cfg: Dict[str, Any] = {"project": {"capacity_mw": 1.0}}
    fill_figures_from_study(cfg)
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
    if "turbines" in block:
        assert not re.search(r"(?m)^\s+(capacity_factor|aep_gwh):\s*[\d.]", text)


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
    wake = loaded["resource"]["losses"]["wake_loss_pct"]
    if "wake_loss_field" in block:
        assert wake == study[block["wake_loss_field"]]
        return
    settings = yaml.safe_load((ROOT / block["study_settings"]).read_text())
    named = settings["wake_study"]["output_fields"]
    rows = study
    for key in named["turbines"].split("."):
        rows = rows[key]
    mine = [r for r in rows if r[named["id"]] in block["turbines"]]
    net = sum(r[named["net_gwh"]] for r in mine)
    billed = loaded["project"]["capacity_mw"] * loaded["project"]["capacity_factor"]
    assert billed * 8.76 == pytest.approx(net, rel=2e-6)
    # Gross energy, less the wake and the losses the scenario states, is the net energy.
    kept = 1.0 - wake / 100.0
    for name, pct in loaded["resource"]["losses"].items():
        if name == "availability_pct":
            kept *= pct / 100.0
        elif name != "wake_loss_pct":
            kept *= 1.0 - pct / 100.0
    gross = sum(r[named["gross_gwh"]] for r in mine)
    assert gross * kept == pytest.approx(net, rel=1e-4)


def test_a_study_run_elsewhere_is_the_file_its_settings_record() -> None:
    for path in sorted((ROOT / "conf").glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        if not re.search(r"(?m)^wake_study:", text):
            continue
        recorded = yaml.safe_load(text)["wake_study"]["output_sha256"]
        used = {
            yaml.safe_load(t)["wake_basis"]["study_output"]
            for t in _committed().values()
            if f"study_settings: conf/{path.name}" in t
        }
        assert used, path.name
        for name in used:
            digest = hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            assert digest == recorded, name


def test_the_exempt_scenarios_are_still_pinned() -> None:
    pack = (ROOT / "docs/finance/f5_exit_evidence_1893.json").read_text()
    for name in PINNED_BY_THE_F5_EVIDENCE:
        assert f"scenarios/{name}.yaml" in pack
