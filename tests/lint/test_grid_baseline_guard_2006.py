"""Fail-closed baseline grid.study_enabled guard regression under normal and -O Python (#2006)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = (
    REPO_ROOT / "docs" / "research" / "envision14_wariyapola_2026_11_24" / "tools"
)
SCRIPT_PATH = TOOLS_DIR / "reproduce_grid_screening.py"


def _load_module() -> Any:
    sys.path.insert(0, str(TOOLS_DIR))
    try:
        spec = importlib.util.spec_from_file_location(
            "reproduce_grid_screening_2006", SCRIPT_PATH
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if str(TOOLS_DIR) in sys.path:
            sys.path.remove(str(TOOLS_DIR))


def _write_synthetic_scenario(
    tmp_path: Path, grid_block: Any
) -> tuple[Path, dict[str, Any]]:
    scenario_rel = Path("synthetic_base.yaml")
    payload: dict[str, Any] = {} if grid_block is _OMIT_GRID else {"grid": grid_block}
    (tmp_path / scenario_rel).write_text(yaml.safe_dump(payload), encoding="utf-8")
    cfg = {
        "base_scenario": str(scenario_rel),
        "line": {
            "nominal_kv": 220.0,
            "collector_bus": "SYN_POC",
            "route_km": 10.0,
            "conductor_ac_resistance_25C_ohm_per_km": 0.1,
            "conductors_per_phase_bundle": 2,
            "assumed_single_circuit_reactance_ohm_per_km": 0.27,
        },
        "electrical": {
            "plant_rating_mva_screening_assumption": 140.0,
            "assumed_source_rx": 0.1,
            "assumed_network_thevenin_x_r": 10.0,
            "screening_source_fault_mva": [700.0],
        },
    }
    return tmp_path, cfg


_OMIT_GRID = object()


def _valid_disabled_grid() -> dict[str, Any]:
    return {
        "study_enabled": False,
        "allow_unvalidated_grid": False,
        "poc_voltage_kv": 33.0,
        "plant_rating_mva": 100.0,
        "source_fault_level_mva": 500.0,
        "source_rx": 0.1,
        "connection_r_ohm": 0.1,
        "connection_x_ohm": 0.5,
        "poc": {
            "bus_name": "BASE_POC",
            "nominal_kv": 33.0,
            "plant_rated_mva": 100.0,
        },
        "thevenin": {
            "short_circuit_mva_min": 500.0,
            "short_circuit_mva_max": 900.0,
            "x_r": 10.0,
            "assumption_basis": "screening_estimate",
        },
        "gridcode": {
            "pf_range": [-0.95, 0.95],
        },
    }


def test_calculate_accepts_explicit_false_baseline(tmp_path: Path) -> None:
    mod = _load_module()
    repo, cfg = _write_synthetic_scenario(tmp_path, _valid_disabled_grid())
    result = mod.calculate(cfg, repo)
    assert result["status"] == "ADVISORY_NON_BANKABLE"
    assert len(result["cases"]) == 2
    assert all(c["bankable"] is False for c in result["cases"])


@pytest.mark.parametrize(
    "bad_grid",
    [
        _OMIT_GRID,
        None,
        "not-a-mapping",
        {},
        {**_valid_disabled_grid(), "study_enabled": True},
        {**_valid_disabled_grid(), "study_enabled": 0},
        {**_valid_disabled_grid(), "study_enabled": "false"},
        {**_valid_disabled_grid(), "study_enabled": None},
    ],
)
def test_calculate_refuses_non_false_or_malformed_baseline(
    tmp_path: Path, bad_grid: Any
) -> None:
    mod = _load_module()
    repo, cfg = _write_synthetic_scenario(tmp_path, bad_grid)
    with pytest.raises(ValueError):
        mod.calculate(cfg, repo)


def test_calculate_fails_closed_under_python_dash_O(tmp_path: Path) -> None:
    """Under `python -O`, `assert` is stripped; the runtime guard must still raise ValueError."""
    enabled = _valid_disabled_grid()
    enabled["study_enabled"] = True
    repo, cfg = _write_synthetic_scenario(tmp_path, enabled)
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    probe = (
        "import importlib.util, json, sys\n"
        "from pathlib import Path\n"
        "if __debug__:\n"
        "    sys.exit(3)\n"
        f"sys.path.insert(0, {str(TOOLS_DIR)!r})\n"
        f"spec = importlib.util.spec_from_file_location('rgs', {str(SCRIPT_PATH)!r})\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        f"cfg = json.loads(Path({str(cfg_path)!r}).read_text())\n"
        "try:\n"
        f"    mod.calculate(cfg, Path({str(repo)!r}))\n"
        "except ValueError as exc:\n"
        "    print('GUARD_RAISED:', exc)\n"
        "    sys.exit(0)\n"
        "print('UNEXPECTED_PASS')\n"
        "sys.exit(2)\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-O", "-c", probe],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert "GUARD_RAISED:" in proc.stdout
