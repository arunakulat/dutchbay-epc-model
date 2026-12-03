"""Actual PyWake hourly oracles and fail-closed integration boundaries."""

from dataclasses import dataclass, replace

import pytest

from analytics.contracts_v14 import require_canonical_wind_measurement
from wind_resource.layout_optimizer import HourlyWakeResult, score_hourly_layout


@dataclass(frozen=True)
class Turbine:
    turbine_id: str
    owner_id: str
    x_m: float
    y_m: float
    hub_height_m: float
    rotor_diameter_m: float = 80.0
    curve_id: str = "fixture"
    wind_speed_ms: tuple[float, ...] = (0, 3, 8, 12, 25, 26)
    power_kw: tuple[float, ...] = (0, 0, 800, 1600, 1600, 0)
    thrust_coefficient: tuple[float, ...] = (0, 0, 0.8, 0.8, 0.1, 0)


@dataclass(frozen=True)
class Height:
    height_m: float
    direction_record_id: str
    physical_ms: tuple[float, ...]
    power_equivalent_ms: tuple[float, ...]
    direction_deg: tuple[float, ...]


@dataclass(frozen=True)
class Chronology:
    reference_id: str = "ref"
    mast_id: str = "mast"
    correction_id: str = "corr"
    utc_seconds: tuple[int, ...] = (0, 3600, 7200, 10800)
    density_kgm3: tuple[float, ...] = (1.25, 1.25, 1.0, 1.25)
    curve_density_kgm3: float = 1.25
    turbulence_intensity: tuple[float, ...] = (0.1, 0.12, 0.1, 0.12)
    heights: tuple[Height, ...] = (
        Height(
            100,
            "d100",
            (8.0, 9.0, 8.0, 9.0),
            (8.0, 9.0, 8 * (0.8 ** (1 / 3)), 9.0),
            (270.0, 90.0, 270.0, 90.0),
        ),
        Height(
            120,
            "d120",
            (10.0, 11.0, 10.0, 11.0),
            (10.0, 11.0, 10 * (0.8 ** (1 / 3)), 11.0),
            (270.0, 90.0, 270.0, 90.0),
        ),
    )
    canonical_finance_eligible: bool = False


A = Turbine("a", "owner-a", 0.0, 0.0, 100.0)
B = Turbine("b", "owner-b", 500.0, 0.0, 120.0)
C = Chronology()


def run(
    turbines: tuple[Turbine, ...] = (A, B), chronology: Chronology = C, batch: int = 2
) -> HourlyWakeResult:
    return score_hourly_layout(
        turbines=turbines,
        chronology=chronology,
        coordinate_basis_id="fixture-planar",
        batch_hours=batch,
    )


def test_reciprocal_wake_direction_and_mixed_height() -> None:
    r = run()
    a, b = r.turbines
    assert a.physical_waked_ms[0] == pytest.approx(8.0)
    assert b.physical_waked_ms[0] < 10.0
    assert b.physical_waked_ms[1] == pytest.approx(11.0)
    assert a.physical_waked_ms[1] < 9.0
    assert a.gross_power_kw[0] == pytest.approx(800.0)
    assert b.gross_power_kw[0] == pytest.approx(1200.0)
    assert r.utc_seconds == C.utc_seconds
    assert r.total.gross_kwh == pytest.approx(
        sum(t.energy.gross_kwh for t in r.turbines)
    )
    assert r.total.waked_kwh == pytest.approx(sum(e.waked_kwh for _, e in r.owners))
    assert r.canonical_finance_eligible is False
    with pytest.raises(ValueError, match="canonical"):
        require_canonical_wind_measurement(r)


def test_single_turbine_density_once_independent_linear_oracle() -> None:
    r = run((A,))
    a = r.turbines[0]
    assert a.physical_waked_ms == pytest.approx(C.heights[0].physical_ms)
    expected = (800.0, 1000.0, 800 * (8 * (0.8 ** (1 / 3)) - 3) / 5, 1000.0)
    assert a.gross_power_kw == pytest.approx(expected)
    assert a.waked_power_kw == pytest.approx(expected)
    assert a.energy.gross_kwh == pytest.approx(sum(expected))


def test_batch_and_turbine_order_invariance() -> None:
    a = run(batch=1)
    b = run(batch=4)
    c = run((B, A), batch=2)
    for r in (b, c):
        assert r.total.waked_kwh == pytest.approx(a.total.waked_kwh)
        for row in r.turbines:
            expected = next(t for t in a.turbines if t.turbine_id == row.turbine_id)
            assert row.waked_power_kw == pytest.approx(expected.waked_power_kw)


@pytest.mark.parametrize(
    "chronology, message",
    [
        (replace(C, utc_seconds=(0, 3600, 7200, 14400)), "chronology"),
        (replace(C, canonical_finance_eligible=True), "noncanonical"),
        (replace(C, heights=C.heights[:1]), "height coverage"),
        (
            replace(
                C,
                heights=(
                    C.heights[0],
                    replace(C.heights[1], direction_deg=(271.0, 90.0, 270.0, 90.0)),
                ),
            ),
            "veer",
        ),
        (
            replace(
                C,
                heights=(
                    C.heights[0],
                    replace(C.heights[1], power_equivalent_ms=(10.0, 11.0, 10.0, 11.0)),
                ),
            ),
            "density-equivalent",
        ),
        (replace(C, turbulence_intensity=(0.1, 0.1, 0.1, 1.0)), "turbulence"),
    ],
)
def test_invalid_resource(chronology: Chronology, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        run(chronology=chronology)


@pytest.mark.parametrize(
    "turbines, message",
    [
        ((A, A), "duplicate physical"),
        ((A, replace(B, x_m=0.0)), "duplicate turbine coordinates"),
        ((A, replace(B, hub_height_m=30.0)), "geometry"),
        ((A, replace(B, power_kw=(0, 0, 900, 1600, 1600, 0))), "curve identity"),
        (
            (A, replace(B, thrust_coefficient=(0, 0, 0.8, 0.8, 0.1, 0.1))),
            "zero-endpoint",
        ),
    ],
)
def test_invalid_fleet(turbines: tuple[Turbine, ...], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        run(turbines)


def test_batch_requires_explicit_positive_integer() -> None:
    with pytest.raises(ValueError, match="batch_hours"):
        run(batch=0)


def test_density_changes_curve_lookup_not_physical_wake() -> None:
    r = run()
    # Same physical speed, direction and TI in hours zero and two;
    # only density changes. Physical wake must not change.
    for t in r.turbines:
        assert t.physical_waked_ms[0] == pytest.approx(t.physical_waked_ms[2])
        assert t.waked_power_kw[0] > t.waked_power_kw[2]


def test_exact_ti_changes_wake_without_changing_gross() -> None:
    changed = replace(C, turbulence_intensity=(0.2, 0.12, 0.1, 0.12))
    baseline, altered = run(), run(chronology=changed)
    assert altered.total.gross_kwh == baseline.total.gross_kwh
    assert altered.turbines[1].physical_waked_ms[0] != pytest.approx(
        baseline.turbines[1].physical_waked_ms[0]
    )
    for old, new in zip(baseline.turbines, altered.turbines, strict=True):
        assert new.physical_waked_ms[1:] == pytest.approx(old.physical_waked_ms[1:])


def test_all_calm_hours_no_annualization() -> None:
    calm = replace(
        C,
        heights=tuple(
            replace(row, physical_ms=(0.0,) * 4, power_equivalent_ms=(0.0,) * 4)
            for row in C.heights
        ),
    )
    out = run(chronology=calm)
    assert out.utc_seconds == C.utc_seconds
    assert out.total.gross_kwh == out.total.waked_kwh == 0.0
