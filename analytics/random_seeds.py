"""Random seeds for the sampling runs, from YAML (GWTF ARCH-01, #2697).

A seed picks which random draw a run makes. It is not a project fact, but a run can only be
repeated when its seed is known, so it is declared and never filled in by the code. A
scenario declares its own as ``monte_carlo.seed``, read from the same block that the engine
reads. ``config/mc/seeds.yaml`` holds the seed of a run whose scenario declares none, and of
the runs that never follow the scenario's Monte Carlo block: it says which.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import yaml

from analytics.mc.covenant import resolve_mc_section

SEEDS_PATH = Path(__file__).resolve().parents[1] / "config" / "mc" / "seeds.yaml"
SEEDS_SCHEMA = "dutchbay.mc.seeds.v1"
_PURPOSES = (
    "monte_carlo",
    "scenario_evaluation",
    "command_line",
    "pareto_search",
    "global_sensitivity",
    "wind_aep",
    "capex",
)


def checked_seed(value: Any, where: str) -> int:
    """The seed as declared, or a refusal that names where it was declared."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(
            f"{where} must be a whole number of zero or more, got {value!r}"
        )
    return int(value)


def load_seeds(path: Path = SEEDS_PATH) -> dict[str, int]:
    """Load the governed seeds, fail-closed.

    Every purpose in ``_PURPOSES`` (and no other) must have a whole-number ``value`` and a
    non-empty ``source``.
    """
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping) or raw.get("schema") != SEEDS_SCHEMA:
        raise ValueError(f"{path}: schema must be {SEEDS_SCHEMA}")
    block = raw.get("seeds")
    if not isinstance(block, Mapping) or set(block) != set(_PURPOSES):
        raise ValueError(f"{path}: seeds must hold exactly {list(_PURPOSES)}")
    seeds: dict[str, int] = {}
    for purpose in _PURPOSES:
        entry = block[purpose]
        if not isinstance(entry, Mapping):
            raise ValueError(f"{path}: seeds.{purpose} must have a value and a source")
        seeds[purpose] = checked_seed(
            entry.get("value"), f"{path}: seeds.{purpose}.value"
        )
        if not str(entry.get("source") or "").strip():
            raise ValueError(f"{path}: seeds.{purpose}.source must name its source")
    return seeds


SEEDS = load_seeds()


def scenario_seed(config: Mapping[str, Any], purpose: str) -> int:
    """The scenario's ``monte_carlo.seed``, or the governed seed for this purpose.

    Raises:
        ValueError: The scenario declares a seed that is not a whole number of zero or more,
            or two Monte Carlo blocks.
    """
    declared = resolve_mc_section(config).get("seed")
    if declared is None:
        return SEEDS[purpose]
    return checked_seed(declared, "monte_carlo.seed")
