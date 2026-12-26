"""A turbine's speeds, hub height and site turbulence are inputs (ARCH-01, #2697).

The wind modules gave every curve without a stated cut-out 25 m/s, and assumed hub heights of
100 and 150 m and a turbulence of 10%. Mullikulam's turbine stops at 22.5 m/s.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any, Callable, List

import pytest
import yaml

from analytics.wind.aep_tornado import run_aep_tornado, tornado_ranges
from wind_resource.bankable_aep import gross_aep_weibull
from wind_resource.era5_fetcher import ERA5Fetcher
from wind_resource.layout_optimizer import optimize_layout
from wind_resource.power_curve_sourcing import (
    PowerCurve,
    add_curve_to_store,
    fetch_oedb_power_curve,
    from_wasp_wtg,
    manual_power_curve,
    validate_power_curve,
)

#: Two turbines: one holds its power to 22.5 m/s, the other ends with a zero knot at 28 m/s.
WS_A: List[float] = [2.5, 3.0, 6.0, 12.0, 22.5]
KW_A: List[float] = [0.0, 0.0, 900.0, 5000.0, 5000.0]
WS_B: List[float] = [0.0, 3.5, 7.0, 11.0, 27.0, 28.0, 30.0]
KW_B: List[float] = [0.0, 0.0, 2500.0, 10000.0, 10000.0, 0.0, 0.0]


@pytest.mark.parametrize(
    ("call", "names"),
    [
        (PowerCurve, ("cut_in_ms", "cut_out_ms")),
        (gross_aep_weibull, ("cut_in_ms", "cut_out_ms")),
        (fetch_oedb_power_curve, ("hub_height_m",)),
        (ERA5Fetcher.extrapolate_to_hub_height, ("hub_height",)),
        (optimize_layout, ("turbulence_intensity",)),
    ],
)
def test_the_code_assumes_no_turbine_figure(
    call: Callable[..., Any], names: tuple[str, ...]
) -> None:
    parameters = inspect.signature(call).parameters
    assert all(parameters[name].default is inspect.Parameter.empty for name in names)


@pytest.mark.parametrize(
    ("ws", "power", "speeds"),
    [(WS_A, KW_A, (3.0, 22.5)), (WS_B, KW_B, (3.5, 28.0))],
    ids=["holds to 22.5", "zero at 28"],
)
def test_a_curve_without_stated_speeds_is_read_from_its_points(
    tmp_path: Path, ws: List[float], power: List[float], speeds: tuple[float, float]
) -> None:
    curve = manual_power_curve("own", "M", "m", max(power), ws, power)
    assert (curve.cut_in_ms, curve.cut_out_ms) == speeds
    assert validate_power_curve(curve) == []
    store = tmp_path / "curves.yaml"
    add_curve_to_store(curve, store_path=store)
    entry = yaml.safe_load(store.read_text())["own"]
    assert (entry["cut_in"], entry["cut_out"]) == speeds
    assert entry["provenance"]["read_from_points"] == ["cut_in_ms", "cut_out_ms"]


def test_stated_speeds_take_precedence_one_by_one() -> None:
    both = manual_power_curve(
        "k", "M", "m", 5000, WS_A, KW_A, cut_in_ms=2.8, cut_out_ms=20.0
    )
    assert (both.cut_in_ms, both.cut_out_ms) == (2.8, 20.0)
    assert "read_from_points" not in both.provenance
    one = manual_power_curve("k", "M", "m", 5000, WS_A, KW_A, cut_out_ms=20.0)
    assert (one.cut_in_ms, one.cut_out_ms) == (3.0, 20.0)
    assert one.provenance["read_from_points"] == ["cut_in_ms"]


def test_a_wasp_file_without_a_strategy_is_read_from_its_points(tmp_path: Path) -> None:
    points = "".join(
        f'<DataPoint WindSpeed="{w}" PowerOutput="{p * 1000}"/>'
        for w, p in zip(WS_A, KW_A, strict=True)
    )
    path = tmp_path / "own.wtg"
    path.write_text(
        '<WindTurbineGenerator Description="M" RotorDiameter="150">'
        f'<PerformanceTable AirDensity="1.225"><DataTable>{points}</DataTable>'
        "</PerformanceTable></WindTurbineGenerator>"
    )
    curve = from_wasp_wtg(path, manufacturer="M")
    assert (curve.cut_in_ms, curve.cut_out_ms) == (3.0, 22.5)
    assert curve.provenance["read_from_points"] == ["cut_in_ms", "cut_out_ms"]


@pytest.mark.parametrize(
    ("ws", "power", "text"),
    [([], [], "no points"), ([3.0, 4.0, 5.0], [0.0, 0.0, 0.0], "gives no power")],
)
def test_a_curve_that_shows_no_speed_is_refused(
    ws: List[float], power: List[float], text: str
) -> None:
    with pytest.raises(ValueError, match=text):
        manual_power_curve("k", "M", "m", 5000, ws, power)


def test_the_tornado_refuses_a_project_without_a_hub_height() -> None:
    with pytest.raises(ValueError, match="hub_height_m"):
        run_aep_tornado(
            weibull_a=8.0,
            weibull_k=2.2,
            losses={"wake_loss_pct": 5.0},
            n_turbines=5,
            cfg=tornado_ranges({})[0],
        )
