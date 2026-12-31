#!/usr/bin/env python3
"""Hydra CLI: simulate one scenario battery in SimSES and write its ageing profile.

Reads ``conf/simses_profile.yaml`` and prints one JSON object (CLI-01, CLI-03). The written
``dutchbay.bess_profile.v1`` file is a screening profile; a scenario uses it only by naming it
in ``storage_options.technology.battery.capacity_curve.profile_path``.

Usage::

    .venv/bin/python scripts/run_simses_profile_v14.py \\
        scenario=scenarios/<file>.yaml option=<id> output=config/bess_profiles/<name>.yaml
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import hydra
import yaml
from omegaconf import DictConfig, OmegaConf

from analytics.storage_simses_adapter import export_bess_profile_yaml
from analytics.storage_simses_runner import (
    SimsesRunSettings,
    battery_from_scenario,
    run_simses_profile,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def run(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Validate the arguments, simulate, and write the profile when SimSES is available."""
    for name in ("scenario", "option", "output"):
        if not raw.get(name):
            raise ValueError(f"{name}=<value> is required")
    settings = SimsesRunSettings(**raw["settings"])
    scenario = yaml.safe_load(
        (REPO_ROOT / str(raw["scenario"])).read_text(encoding="utf-8")
    )
    if not isinstance(scenario, dict):
        raise ValueError(f"scenario {raw['scenario']} must be a YAML mapping")
    option = str(raw["option"])
    target = REPO_ROOT / str(raw["output"])
    availability, summary = run_simses_profile(
        settings,
        battery_from_scenario(scenario, option),
        profile_id=f"{Path(str(raw['scenario'])).stem}__{option}__{settings.ageing}",
    )
    result: Dict[str, Any] = {"simses": availability.model_dump(mode="json")}
    if summary is None:
        return result | {"written": None}
    export_bess_profile_yaml(summary, target)
    return result | {
        "written": str(raw["output"]),
        "raw_ac_rte": summary.raw_ac_rte,
        "soh_curve": list(summary.soh_curve),
    }


@hydra.main(version_base="1.3", config_path="../conf", config_name="simses_profile")
def main(cfg: DictConfig) -> None:
    """Run the simulation and print its result."""
    container = OmegaConf.to_container(cfg, resolve=False)
    if not isinstance(container, dict):
        raise TypeError("expected the Hydra config to be a mapping")
    # Unresolved on purpose: a value may not read the environment or another key.
    if "${" in json.dumps(container):
        raise ValueError("the settings may not contain ${...} references")
    print(
        json.dumps(
            run({str(k): v for k, v in container.items()}),
            sort_keys=True,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
