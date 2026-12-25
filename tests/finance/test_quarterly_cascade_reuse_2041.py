"""The gearing solve builds the monthly cascade once, and that changes no number (#2041).

Quarterly sculpting reads a monthly split of the annual rows. Every trial gearing used to
build it again. That is safe to share only if the split does not depend on the gearing.
These tests pin that on scenarios of different technologies, and pin the whole debt result
against a run in which every trial builds its own.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable

import pytest

from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.pipeline_v14_enhanced import run_v14_pipeline_enhanced
from analytics.scenario_loader import load_scenario_config
from finance import quarterly_sculpting_v14
from finance.cashflow_v14 import build_annual_rows
from finance.debt.helpers import _config_at_debt_ratio
from finance.debt.layer import apply_debt_layer
from finance.quarterly_sculpting_v14 import sculpting_cascade
from tests._debt_seams import wrap_everywhere

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"
NAMES = [
    "dutchbay_lendercase_2025Q4.yaml",
    "blue_whale_solar_bess_lot5b_2026.yaml",
    "mullikulam_2x50mw_mannar.yaml",
    "dutchbay_solar_only_2025Q4.yaml",
]


def _sculpting(name: str) -> dict[str, Any]:
    """The committed scenario with quarterly sculpting switched on."""
    config = copy.deepcopy(dict(load_scenario_config(str(SCENARIOS / name))))
    config["cashflow"] = {
        **(config.get("cashflow") or {}),
        "monthly": {"quarterly_sculpting": {"enabled": True}},
    }
    return config


@pytest.mark.parametrize("name", NAMES)
def test_the_cascade_does_not_depend_on_the_gearing(name: str) -> None:
    config = evaluated_scenario_config(_sculpting(name))
    rows = build_annual_rows(config)
    expected = sculpting_cascade(config, rows)
    for ratio in (0.05, 0.5, 0.95):
        assert sculpting_cascade(_config_at_debt_ratio(config, ratio), rows) == expected


@pytest.mark.parametrize("name", NAMES[:2])
def test_sharing_it_gives_the_same_debt_result(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    trials: list[bool] = []
    built: list[int] = []
    build: Callable[..., Any] = sculpting_cascade

    def counted_build(*args: Any) -> Any:
        built.append(1)
        return build(*args)

    monkeypatch.setattr(quarterly_sculpting_v14, "sculpting_cascade", counted_build)
    shared = run_v14_pipeline_enhanced(config=_sculpting(name))
    shared_builds = len(built)
    built.clear()

    def each_trial_builds_its_own(*args: Any, **kwargs: Any) -> Any:
        trials.append(kwargs.pop("cascade_source", None) is not None)
        return apply_debt_layer(*args, **kwargs)

    assert wrap_everywhere(monkeypatch, apply_debt_layer, each_trial_builds_its_own)
    own = run_v14_pipeline_enhanced(config=_sculpting(name))

    assert shared["debt_result"] == own["debt_result"]
    assert shared["kpis"] == own["kpis"]
    assert sum(trials) > 1 and len(built) == len(trials)
    assert shared_builds < len(built)
