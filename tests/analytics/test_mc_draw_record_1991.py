"""A Monte Carlo run records its draws, and they can be repeated (#1991 R10)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pytest

import analytics.mc.engine as engine_mod
from analytics.contracts_v14 import MonteCarloResult
from analytics.mc.draw_record import STEPS, DrawMismatchError, check_draws
from analytics.mc.engine import MonteCarloEngine, run_monte_carlo_analysis
from analytics.scenario_loader import load_scenario_config

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"
PROJECTS = ["dutchbay_lendercase_2025Q4", "blue_whale_wind_lot5b_2026"]
TRIALS = 8


def _config(name: str) -> dict[str, Any]:
    return dict(load_scenario_config(str(SCENARIOS / f"{name}.yaml")))


@pytest.fixture(autouse=True)
def _cheap_trials(monkeypatch: pytest.MonkeyPatch) -> None:
    """The draws do not depend on what a trial returns, so no finance case is run."""
    monkeypatch.setattr(
        engine_mod, "evaluate_with_overrides", lambda **_: {"project_irr": 0.1}
    )


def _run(config: Mapping[str, Any], **kwargs: Any) -> MonteCarloResult:
    return run_monte_carlo_analysis(
        base_config=_plain(config), n_trials=TRIALS, **kwargs
    )


def _plain(config: Mapping[str, Any]) -> dict[str, Any]:
    """The scenario without the debt stress, which needs a real finance case."""
    own = copy.deepcopy(dict(config))
    own["monte_carlo"] = {**own["monte_carlo"], "fixed_debt_stress": False}
    return own


@pytest.mark.parametrize("name", PROJECTS)
def test_a_run_can_be_repeated_from_its_record(name: str) -> None:
    config = _config(name)
    metadata = _run(config).metadata
    assert tuple(metadata["draws"]) == STEPS
    assert _run(config).metadata["draws"] == metadata["draws"]
    kept = {key: metadata[key] for key in ("run_meta", "draws")}
    check_draws(_plain(config), json.loads(json.dumps(kept)))  # as read from a file


@pytest.mark.parametrize("name", PROJECTS)
def test_another_seed_draws_something_else(name: str) -> None:
    config = _config(name)
    first, second = _run(config, seed=1).metadata, _run(config, seed=2).metadata
    assert all(first["draws"][step] != second["draws"][step] for step in STEPS)
    with pytest.raises(DrawMismatchError, match="'generated'"):
        check_draws(_plain(config), {**first, "draws": second["draws"]})


@pytest.mark.parametrize("name", PROJECTS)
def test_another_scenario_is_refused(name: str) -> None:
    config = _config(name)
    metadata = _run(config).metadata
    changed = _plain(config)
    changed["project"] = {**changed["project"], "name": "another"}
    with pytest.raises(DrawMismatchError, match="config_hash"):
        check_draws(changed, metadata)


@pytest.mark.parametrize("step", STEPS)
def test_a_change_at_one_step_is_named(
    step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each transform is altered in turn; the check names that step, not a later one."""
    config = _config("dutchbay_lendercase_2025Q4")
    config["monte_carlo"] = {
        **config["monte_carlo"],
        "parameters": [
            {
                "name": "capex.usd_total",
                "distribution": "triangular",
                "low": 0.9 * config["capex"]["usd_total"],
                "high": 1.2 * config["capex"]["usd_total"],
            },
            {"name": "fx.start_lkr_per_usd", "distribution": "fx_calibrated"},
        ],
    }
    metadata = _run(config).metadata
    check_draws(_plain(config), metadata)

    def shifted(name: str, owner: Any = MonteCarloEngine) -> None:
        original = getattr(owner, name)

        def _altered(self: MonteCarloEngine, overrides: Any, *rest: Any) -> Any:
            out = original(self, overrides, *rest)
            out["altered"] = 1.0
            return out

        monkeypatch.setattr(owner, name, _altered)

    if step == "generated":
        original = engine_mod.generate_lhs_samples
        monkeypatch.setattr(
            engine_mod,
            "generate_lhs_samples",
            lambda **kwargs: np.nextafter(original(**kwargs), 1.0),
        )
    elif step == "correlated":
        original_draw = MonteCarloEngine._correlate
        monkeypatch.setattr(
            MonteCarloEngine,
            "_correlate",
            lambda self, samples: original_draw(self, samples)[::-1],
        )
    elif step == "shaped":
        shifted("_apply_distribution_shapes")
    elif step == "linked":
        shifted("_apply_cf_coupling")
    elif step == "exchange_rate":
        shifted("_apply_fx_calibration")
    else:
        original_fade = engine_mod.apply_degradation_if_enabled
        monkeypatch.setattr(
            engine_mod,
            "apply_degradation_if_enabled",
            lambda **kwargs: {**original_fade(**kwargs), "altered": 1.0},
        )
    with pytest.raises(DrawMismatchError, match=f"the step '{step}' on"):
        check_draws(_plain(config), metadata)


@pytest.mark.parametrize("missing", ["draws", "run_meta"])
def test_a_run_without_a_record_is_refused(missing: str) -> None:
    config = _config("dutchbay_lendercase_2025Q4")
    metadata = {**_run(config).metadata}
    del metadata[missing]
    with pytest.raises(DrawMismatchError, match="record"):
        check_draws(_plain(config), metadata)
