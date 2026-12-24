"""The two-driver sensitivity grid for a scenario that declares none of its own (#2698).

A scenario may choose its drivers and ranges in an ``interaction_grid`` block. Most state none,
and used to get no grid. They now take the general ranges in
``config/interaction_grid_defaults.yaml``, around their own figures.

Which of the general drivers count depends on the scenario: one that states its yearly energy
outright, for example, does not calculate from a capacity factor. So each driver is tried on the
scenario itself, and the first two that move the result are used.
"""

from __future__ import annotations

import copy
import dataclasses
import math
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

import yaml

from analytics.contracts_v14 import ParameterRangeConfig, TwoFactorInteractionGrid
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.pipeline_v14_enhanced import PipelineValidationError
from analytics.sensitivity.adapters import iter_param_cases_from_contract
from analytics.sensitivity.engine import (
    _DEFAULT_SENSITIVITY_RUN_CONFIG,
    SensitivityRunConfig,
    _coerce_kpis,
    coherent_overrides,
)
from analytics.sensitivity.interaction import build_two_factor_interaction_grid

GENERAL_GRID_CONFIG = (
    Path(__file__).resolve().parents[2] / "config" / "interaction_grid_defaults.yaml"
)

#: Shown with every grid that uses the general ranges.
GENERAL_RANGES_NOTE = (
    "This scenario declares no ranges of its own. The ranges are general screening ranges "
    "around the scenario's own figures; nobody chose them for this project."
)


def _settings() -> Tuple[List[str], List[Dict[str, Any]]]:
    raw = yaml.safe_load(GENERAL_GRID_CONFIG.read_text(encoding="utf-8"))
    return list(raw["metrics"]), list(raw["drivers"])


def _own_figure(scenario: Mapping[str, Any], dotted_key: str) -> Optional[float]:
    """The scenario's own number at ``dotted_key``; None without one, or when it is zero."""
    node: Any = scenario
    for part in dotted_key.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    if isinstance(node, bool) or not isinstance(node, (int, float)):
        return None
    return float(node) if math.isfinite(node) and node != 0 else None


def general_drivers(scenario: Mapping[str, Any]) -> List[ParameterRangeConfig]:
    """The general drivers that ``scenario`` states, around its own figures."""
    found = []
    for driver in _settings()[1]:
        own = _own_figure(scenario, driver["variable_name"])
        if own is not None:
            found.append(ParameterRangeConfig(base_value=own, **driver))
    return found


def why_not_applicable(scenario: Mapping[str, Any]) -> Optional[str]:
    """Why the general grid cannot apply to ``scenario``, or None when it may.

    Reads the scenario only. Whether its drivers move the result is known once they are run.
    """
    stated = [driver.variable_name for driver in general_drivers(scenario)]
    if len(stated) >= 2:
        return None
    return (
        "the scenario declares no interaction_grid block, and it states fewer than two of the "
        f"general drivers ({', '.join(d['variable_name'] for d in _settings()[1])})"
        f"; it states {', '.join(stated) or 'none'}"
    )


def build_general_interaction_grid(
    scenario: Mapping[str, Any],
    *,
    scenario_path: str,
    run_cfg: SensitivityRunConfig = _DEFAULT_SENSITIVITY_RUN_CONFIG,
) -> TwoFactorInteractionGrid:
    """Build the grid from the general ranges.

    Args:
        scenario: The resolved scenario.
        scenario_path: Its path, kept in the grid's metadata.
        run_cfg: Engine settings.

    Returns:
        The grid, with ``metadata['ranges_note']`` saying that its ranges are general.

    Raises:
        ValueError: Fewer than two drivers move a figure that the scenario gives; the message
            says what happened to each.
    """
    reason = why_not_applicable(scenario)
    if reason is not None:
        raise ValueError(reason)
    config = copy.deepcopy(dict(scenario))

    def kpis(overrides: Mapping[str, Any]) -> Dict[str, Any]:
        full = coherent_overrides(config, overrides) if overrides else {}
        return dict(
            _coerce_kpis(
                evaluate_with_overrides(
                    config_path=None, raw_config=config, overrides=full
                )
            )
        )

    def figure(result: Mapping[str, Any], metric: str) -> Optional[float]:
        value = result.get(metric)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value) if math.isfinite(value) else None

    drivers = general_drivers(scenario)
    base = kpis({})
    swept: Dict[str, List[Dict[str, Any]]] = {}
    tried: List[str] = []
    for metric in _settings()[0]:
        own = figure(base, metric)
        if own is None:
            tried.append(f"{metric}: the scenario gives no number for it")
            continue
        chosen: List[ParameterRangeConfig] = []
        for driver in drivers:
            name = driver.variable_name
            if name not in swept:
                try:
                    swept[name] = [
                        kpis(case) for _, case in iter_param_cases_from_contract(driver)
                    ]
                except (ValueError, PipelineValidationError) as exc:
                    swept[name] = []
                    tried.append(f"{name}: {exc}")
            figures = [figure(result, metric) for result in swept[name]]
            if None in figures or len(set(figures)) < 2:
                tried.append(f"{metric}: {name} does not move it")
                continue
            chosen.append(driver)
            if len(chosen) == 2:
                grid = build_two_factor_interaction_grid(
                    base_config=config,
                    base_config_path=scenario_path,
                    param_a=chosen[0],
                    param_b=chosen[1],
                    metric_key=metric,
                    run_cfg=run_cfg,
                )
                return dataclasses.replace(
                    grid, metadata={**grid.metadata, "ranges_note": GENERAL_RANGES_NOTE}
                )
    raise ValueError(
        "fewer than two of the general drivers move a result of this scenario. "
        + "; ".join(tried)
    )
