"""The solver works at the frequency of each circuit's source (#2761)."""

from __future__ import annotations

import math
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.grid.curtailment_qsts import QSTSConvergenceError, _solve_qsts
from analytics.grid.synthetic_feeder_placeholder import (
    SyntheticFeederPlaceholderConfig,
    VerifiedSyntheticFeederPackage,
    generate_synthetic_feeder_placeholder,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "conf" / "synthetic_feeder_placeholder.yaml"
GENERATOR = "synthetic923_poc_generator"


def _raw() -> dict[str, Any]:
    raw = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


@pytest.fixture()
def dss() -> Any:
    """The solver, set to 60 Hz first: a setting left by another circuit hides the fault."""
    module = pytest.importorskip("opendssdirect")
    module.Basic.ClearAll()
    module.Text.Command("New Circuit.probe")
    module.Text.Command("Set DefaultBaseFrequency=60")
    return module


def _frequency(dss: Any) -> float:
    dss.Basic.ClearAll()
    dss.Text.Command("New Circuit.probe")
    dss.Text.Command("get DefaultBaseFrequency")
    return float(dss.Text.Result())


@pytest.fixture()
def package(tmp_path: Path) -> VerifiedSyntheticFeederPackage:
    pytest.importorskip("opendssdirect")
    return generate_synthetic_feeder_placeholder(
        SyntheticFeederPlaceholderConfig.from_mapping(_raw()),
        repo_root=ROOT,
        output_dir_override=tmp_path / "package",
    )


def _solve(master: Path, output_mw: list[float]) -> Any:
    monitoring = {
        "voltage_min_pu": 0.9,
        "voltage_max_pu": 1.1,
        "thermal_limit_pct_norm": 100.0,
    }
    return _solve_qsts(
        {"qsts": {"generator_name": GENERATOR, "execution_monitoring": monitoring}},
        feeder_path=str(master),
        timestep_hours=1.0,
        generation_profile_mw=output_mw,
    )[2]


def _connection_voltage(raw: dict[str, Any], output_mw: float) -> float:
    """Voltage at the plant, by hand: a stiff source behind three impedances in series.

    With V at the plant, output P at unity power factor and R + jX in per unit,
    the source voltage of 1 satisfies 1 = (V - R*P/V)**2 + (X*P/V)**2.
    """
    electrical = raw["electrical"]
    scenario = yaml.safe_load(
        (ROOT / raw["source"]["scenario"]["path"]).read_text(encoding="utf-8")
    )
    grid = scenario["grid"]
    base_mva = 100.0
    source_z = base_mva / grid["source_fault_level_mva"]
    source_x = source_z / math.hypot(1.0, grid["source_rx"])
    per_unit = base_mva / electrical["transformer_mva"] / 100.0
    line = (
        electrical["connection_length_km"]
        * base_mva
        / float(grid["poc_voltage_kv"]) ** 2
    )
    r = (
        source_x * grid["source_rx"]
        + 2 * electrical["transformer_r_pct_per_winding"] * per_unit
        + grid["connection_r_ohm"] * line
    )
    x = (
        source_x
        + electrical["transformer_xhl_pct"] * per_unit
        + grid["connection_x_ohm"] * line
    )
    p = output_mw / base_mva
    # V**4 - (1 + 2RP) V**2 + (R**2 + X**2) P**2 = 0; the larger root is the real state.
    middle = 1.0 + 2.0 * r * p
    return math.sqrt((middle + math.sqrt(middle**2 - 4.0 * (r**2 + x**2) * p**2)) / 2.0)


@pytest.mark.grid
@pytest.mark.parametrize("output_mw", [100.0, 159.6])
def test_loaded_voltage_agrees_with_a_hand_calculation(
    dss: Any, package: VerifiedSyntheticFeederPackage, output_mw: float
) -> None:
    telemetry = _solve(package.master_path, [output_mw])
    expected = _connection_voltage(_raw(), output_mw)
    assert expected < 0.999
    dss.Text.Command(f'Redirect "{package.master_path}"')
    dss.Generators.First()
    dss.Generators.kW(output_mw * 1000.0)
    dss.Solution.Solve()
    dss.Circuit.SetActiveBus("synthetic923_poc_33kv")
    assert dss.Bus.puVmagAngle()[0] == pytest.approx(expected, abs=1e-4)
    assert telemetry.observed_voltage_min_pu < 1.0


@pytest.mark.grid
def test_generation_and_a_solve_leave_the_solvers_frequency_alone(
    dss: Any, package: VerifiedSyntheticFeederPackage
) -> None:
    assert _frequency(dss) == 60.0
    _solve(package.master_path, [0.0, 50.0])
    assert _frequency(dss) == 60.0


@pytest.mark.grid
def test_a_failed_solve_also_leaves_the_frequency_alone(
    dss: Any, package: VerifiedSyntheticFeederPackage
) -> None:
    with pytest.raises(ValueError):
        _solve(package.master_path, [])
    assert _frequency(dss) == 60.0


@pytest.mark.grid
def test_a_converged_solve_with_no_voltage_is_refused(
    dss: Any, package: VerifiedSyntheticFeederPackage
) -> None:
    text = package.master_path.read_text(encoding="utf-8")
    broken = package.master_path.with_name("Dead.dss")
    broken.write_text(
        "\n".join(
            line for line in text.splitlines() if "DefaultBaseFrequency" not in line
        ),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="every voltage is zero"):
        _solve(broken, [100.0])


@pytest.mark.grid
def test_at_one_kilometre_the_made_up_connection_cannot_carry_the_plant(
    dss: Any, package: VerifiedSyntheticFeederPackage
) -> None:
    """Why the made-up connection is 0.1 km long."""
    line = package.master_path.with_name("Connection.dss")
    text = line.read_text(encoding="utf-8")
    assert "length=0.100000" in text
    line.write_text(
        text.replace("length=0.100000", "length=1.000000"), encoding="utf-8"
    )
    with pytest.raises(QSTSConvergenceError):
        _solve(package.master_path, [60.0, 80.0, 100.0, 120.0, 159.6])
    raw = _raw()
    raw["electrical"]["connection_length_km"] = 1.0
    assert _connection_voltage(raw, 75.0) > 0.0
    with pytest.raises(ValueError, match="math domain|nonnegative"):
        _connection_voltage(raw, 90.0)  # no voltage satisfies the equation


_CIRCUIT_PARAM_HINT = re.compile(
    r"(?i)\b(?:basekv|bus1|pu|phases|mvasc3|isc3|r1|x1|angle|frequency)\s*="
)


def _circuits_without_a_base_frequency(text: str) -> list[str]:
    """Circuits that omit DefaultBaseFrequency (with frequency= or omitting both)."""
    found = []
    told = False
    # A source file may join adjacent string literals, so read a circuit to its end.
    for part in re.split(r"(?i)(?=New Circuit\.|DefaultBaseFrequency\s*=)", text):
        if part.lower().startswith("defaultbasefrequency"):
            told = True
        elif part.lower().startswith("new circuit."):
            command = re.split(r"(?i)New (?!Circuit)", part)[0]
            has_freq = bool(re.search(r"(?i)\bfrequency\s*=", command))
            if not told and (has_freq or _CIRCUIT_PARAM_HINT.search(command)):
                found.append(command.split()[1])
    return found


def _circuits_omitting_frequency_and_base(text: str) -> list[str]:
    """Circuits declaring New Circuit that omit BOTH DefaultBaseFrequency and frequency=."""
    found = []
    told = False
    for part in re.split(r"(?i)(?=New Circuit\.|DefaultBaseFrequency\s*=)", text):
        if part.lower().startswith("defaultbasefrequency"):
            told = True
        elif part.lower().startswith("new circuit."):
            command = re.split(r"(?i)New (?!Circuit)", part)[0]
            has_freq = bool(re.search(r"(?i)\bfrequency\s*=", command))
            if not told and not has_freq and _CIRCUIT_PARAM_HINT.search(command):
                found.append(command.split()[1])
    return found


def test_no_other_circuit_in_the_repository_has_the_fault() -> None:
    listed = subprocess.run(
        ["git", "grep", "-liE", "New Circuit\\.", "--", "*.py", "*.dss", "*.yaml"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    here = Path(__file__).relative_to(ROOT).as_posix()
    faulty = {
        name: circuits
        for name in listed
        if name != here
        and (
            circuits := _circuits_without_a_base_frequency(
                (ROOT / name).read_text(encoding="utf-8")
            )
        )
    }
    assert "analytics/grid/synthetic_feeder_placeholder.py" in listed
    assert faulty == {}


def test_the_repository_check_sees_the_fault() -> None:
    circuit = "New Circuit.a bus1=b basekv=220 frequency=50\nNew Line.l bus1=b"
    assert _circuits_without_a_base_frequency(circuit) == ["Circuit.a"]
    assert (
        _circuits_without_a_base_frequency(f"Set DefaultBaseFrequency=50\n{circuit}")
        == []
    )


def test_circuit_omitting_both_default_base_frequency_and_frequency_is_caught() -> None:
    omits_both = "New Circuit.a bus1=b basekv=220\nNew Line.l bus1=b"
    with_default = f"Set DefaultBaseFrequency=50\n{omits_both}"
    with_freq = "New Circuit.a bus1=b basekv=220 frequency=50\nNew Line.l bus1=b"

    assert _circuits_without_a_base_frequency(omits_both) == ["Circuit.a"]
    assert _circuits_without_a_base_frequency(with_default) == []

    assert _circuits_omitting_frequency_and_base(omits_both) == ["Circuit.a"]
    assert _circuits_omitting_frequency_and_base(with_default) == []
    assert _circuits_omitting_frequency_and_base(with_freq) == []
