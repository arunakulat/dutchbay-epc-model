"""Actual PyWake hourly oracles and fail-closed integration boundaries."""

import math
from dataclasses import dataclass, replace
from datetime import datetime, timezone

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


def _with_directions(
    low: tuple[float, ...], high: tuple[float, ...], base: Chronology = C
) -> Chronology:
    return replace(
        base,
        heights=(
            replace(base.heights[0], direction_deg=low),
            replace(base.heights[1], direction_deg=high),
        ),
    )


def _oracle(turbines: tuple[Turbine, ...], chronology: Chronology) -> list[list[float]]:
    """Waked speeds worked out from the published equations, without PyWake.

    Bastankhah and Porte-Agel (2014): sigma = k x + epsilon D, with epsilon from the thrust
    and the centre deficit from momentum theory. Wakes add up linearly, each scaled by its
    source's own waked speed. Each wake follows the wind at its source's hub height. The
    speeds are found by repeating the sum until it settles, so no turbine order is needed.
    """
    heights = {h.height_m: h for h in chronology.heights}
    rows = [heights[t.hub_height_m] for t in turbines]
    out = []
    for hour, ti in enumerate(chronology.turbulence_intensity):
        k = 0.38 * ti + 0.004  # Niayifar and Porte-Agel (2016), rounded
        speeds = [row.physical_ms[hour] for row in rows]
        for _ in range(len(turbines) + 1):
            deficits = [0.0] * len(turbines)
            for i, source in enumerate(turbines):
                ct = _interpolate(
                    speeds[i], source.wind_speed_ms, source.thrust_coefficient
                )
                root = math.sqrt(1 - ct)
                epsilon = 0.2 * math.sqrt(0.5 * (1 + root) / root)
                bearing = math.radians(rows[i].direction_deg[hour])
                for j, target in enumerate(turbines):
                    dx, dy = target.x_m - source.x_m, target.y_m - source.y_m
                    down = -dx * math.sin(bearing) - dy * math.cos(bearing)
                    if i == j or down <= 0:
                        continue
                    side = dx * math.cos(bearing) - dy * math.sin(bearing)
                    rise = target.hub_height_m - source.hub_height_m
                    sigma = k * down + epsilon * source.rotor_diameter_m
                    spread = ct * source.rotor_diameter_m**2 / (8 * sigma**2)
                    centre = 1 - math.sqrt(1 - min(spread, 1.0))
                    deficits[j] += (
                        speeds[i]
                        * centre
                        * math.exp(-(side**2 + rise**2) / (2 * sigma**2))
                    )
            speeds = [
                row.physical_ms[hour] - d for row, d in zip(rows, deficits, strict=True)
            ]
        out.append(speeds)
    return out


def _interpolate(x: float, xs: tuple[float, ...], ys: tuple[float, ...]) -> float:
    for x0, x1, y0, y1 in zip(xs, xs[1:], ys, ys[1:], strict=False):
        if x0 <= x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    raise AssertionError("outside the curve")


_FARM = (
    A,
    B,
    Turbine("c", "owner-a", 950.0, 60.0, 100.0),
    Turbine("d", "owner-b", 480.0, 420.0, 120.0, rotor_diameter_m=100.0),
    Turbine("e", "owner-a", 1400.0, -90.0, 120.0),
)


@pytest.mark.parametrize(
    "low, high",
    [
        ((270.0, 90.0, 270.0, 90.0), (270.0, 90.0, 270.0, 90.0)),
        ((270.0, 90.0, 265.0, 95.0), (278.0, 82.0, 280.0, 101.0)),
        ((359.0, 1.0, 180.0, 225.0), (4.0, 355.0, 188.0, 215.0)),
        ((250.0, 90.0, 270.0, 300.0), (262.0, 90.0, 276.0, 310.0)),
    ],
    ids=["common", "along the row", "across north", "mixed hours"],
)
def test_waked_speeds_match_an_independent_calculation(
    low: tuple[float, ...], high: tuple[float, ...]
) -> None:
    chronology = _with_directions(low, high)
    result = run(_FARM, chronology, batch=3)
    expected = _oracle(_FARM, chronology)
    for hour, speeds in enumerate(expected):
        assert [t.physical_waked_ms[hour] for t in result.turbines] == pytest.approx(
            speeds, rel=1e-9
        )
    assert any(
        t.physical_waked_ms[0] < h - 0.1
        for t, h in zip(result.turbines, (8.0, 10.0, 8.0, 10.0, 10.0), strict=True)
    )


def test_each_wake_follows_the_wind_at_its_source_height() -> None:
    """Only the low upstream turbine's wind decides where its wake goes."""
    common = run().turbines[1].physical_waked_ms[0]
    high_turned = run(
        chronology=_with_directions((270.0, 90.0, 270.0, 90.0), (285.0, 90.0) * 2)
    )
    assert high_turned.turbines[1].physical_waked_ms[0] == pytest.approx(common)
    low_turned = run(
        chronology=_with_directions((285.0, 90.0) * 2, (270.0, 90.0, 270.0, 90.0))
    )
    assert low_turned.turbines[1].physical_waked_ms[0] > common + 0.1
    # Free-stream energy does not depend on direction.
    assert high_turned.total.gross_kwh == run().total.gross_kwh
    assert high_turned.turbines[0].direction_deg == (270.0, 90.0, 270.0, 90.0)
    assert high_turned.turbines[1].direction_deg == (285.0, 90.0, 285.0, 90.0)


def test_common_hours_are_exactly_as_before_beside_hours_with_veer() -> None:
    plain = run(_FARM)
    mixed = run(
        _FARM, _with_directions((270.0, 90.0, 270.0, 90.0), (270.0, 97.0, 270.0, 90.0))
    )
    for before, after in zip(plain.turbines, mixed.turbines, strict=True):
        for hour in (0, 2, 3):
            assert after.physical_waked_ms[hour] == before.physical_waked_ms[hour]
    assert mixed.turbines[0].physical_waked_ms[1] != pytest.approx(
        plain.turbines[0].physical_waked_ms[1]
    )


@pytest.mark.parametrize("batch", [1, 4])
@pytest.mark.parametrize("bad", [1, 3])
def test_a_refused_hour_is_named_with_its_turbines(bad: int, batch: int) -> None:
    low, high = [270.0] * 4, [270.0] * 4
    high[bad] = 90.0  # opposite winds in this hour only
    when = datetime.fromtimestamp(C.utc_seconds[bad], tz=timezone.utc)
    with pytest.raises(ValueError, match="no single downwind order") as refused:
        run(chronology=_with_directions(tuple(low), tuple(high)), batch=batch)
    assert f"at {when:%Y-%m-%d %H:%M} UTC" in str(refused.value)
    assert repr(A.turbine_id) in str(refused.value)
    assert repr(B.turbine_id) in str(refused.value)


def test_veer_is_batch_and_turbine_order_invariant() -> None:
    chronology = _with_directions(
        (265.0, 88.0, 272.0, 95.0), (275.0, 97.0, 262.0, 85.0)
    )
    whole = {t.turbine_id: t for t in run(_FARM, chronology, batch=4).turbines}
    for r in (run(_FARM, chronology, batch=1), run(_FARM[::-1], chronology)):
        for t in r.turbines:
            assert t.physical_waked_ms == pytest.approx(
                whole[t.turbine_id].physical_waked_ms, rel=1e-12
            )


def test_an_hour_with_no_single_downwind_order_is_refused() -> None:
    """Opposite winds at the two heights put each turbine in the other's wake."""
    with pytest.raises(ValueError, match="no single downwind order"):
        run(chronology=_with_directions((270.0, 90.0, 270.0, 90.0), (90.0, 90.0) * 2))
    # Beside each other, the same winds carry no wake to either turbine.
    side_by_side = (A, replace(B, x_m=0.0, y_m=500.0))
    r = run(
        side_by_side,
        _with_directions((270.0, 90.0, 270.0, 90.0), (90.0, 90.0) * 2),
    )
    assert r.turbines[0].physical_waked_ms[0] == pytest.approx(8.0)
