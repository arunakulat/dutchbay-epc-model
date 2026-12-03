"""Production MCP chronology with independent synthetic oracles, no source admission."""

from dataclasses import replace

import pytest

from analytics.contracts_v14 import require_canonical_wind_measurement
from wind_resource.mcp import (
    ChronologyDiagnostic,
    HeightInputs,
    HourlyDirection,
    HourlySpeed,
    reconcile_hourly_heights,
)

TIMES = tuple(i * 3600 for i in range(72))
REF = HourlySpeed("ref-fixture", 100.0, TIMES, tuple(4.0 + i % 12 for i in range(72)))
MAST = HourlySpeed(
    "mast-fixture",
    100.0,
    TIMES[12:60],
    tuple(1.2 * v + 0.5 for v in REF.speed_ms[12:60]),
)
CORR = HeightInputs(
    "correction-fixture", TIMES, (0.5,) * 72, (1.0,) * 72, 1.25, (0.08, 0.12) * 36
)
DIRECTIONS = (
    HourlyDirection("d100", 100.0, TIMES, (359.0, 0.0) * 36),
    HourlyDirection("d144", 144.0, TIMES, (4.0, 5.0) * 36),
)


def run(
    ref: HourlySpeed = REF,
    mast: HourlySpeed = MAST,
    corr: HeightInputs = CORR,
    directions: tuple[HourlyDirection, ...] = DIRECTIONS,
    heights: tuple[float, ...] = (100.0, 144.0),
    allow: bool = True,
    min_concurrent: int = 24,
) -> ChronologyDiagnostic:
    return reconcile_hourly_heights(
        reference=ref,
        mast=mast,
        corrections=corr,
        directions=directions,
        candidate_heights_m=heights,
        method="variance_ratio",
        min_concurrent=min_concurrent,
        allow_below_bankable=allow,
    )


def test_affine_overlap_shear_density_and_direction_oracle() -> None:
    r = run()
    assert r.transfer.slope == pytest.approx(1.2)
    assert r.transfer.intercept == pytest.approx(0.5)
    assert r.transfer.n_concurrent == 48
    assert r.utc_seconds == TIMES
    assert r.heights[0].physical_ms == pytest.approx(
        [1.2 * v + 0.5 for v in REF.speed_ms]
    )
    assert r.heights[1].physical_ms == pytest.approx(
        [1.2 * v for v in r.heights[0].physical_ms]
    )
    assert r.heights[1].power_equivalent_ms == pytest.approx(
        [v * (1 / 1.25) ** (1 / 3) for v in r.heights[1].physical_ms]
    )
    assert r.heights[0].direction_deg == DIRECTIONS[0].direction_deg
    assert r.heights[1].direction_record_id == "d144"
    assert r.heights[1].direction_deg == DIRECTIONS[1].direction_deg
    assert r.turbulence_intensity == CORR.turbulence_intensity
    assert r.density_kgm3 == CORR.density_kgm3
    assert not r.canonical_finance_eligible
    with pytest.raises(ValueError, match="canonical"):
        require_canonical_wind_measurement(r)


def test_short_campaign_and_statistical_floor() -> None:
    with pytest.raises(ValueError, match="disclosure floor"):
        run(allow=False)
    with pytest.raises(ValueError, match="statistical floor"):
        run(min_concurrent=2)


@pytest.mark.parametrize(
    "mast, message",
    [
        (replace(MAST, height_m=90.0), "height mismatch"),
        (
            replace(MAST, utc_seconds=MAST.utc_seconds[:-1] + (MAST.utc_seconds[-2],)),
            "gaps",
        ),
        (
            replace(MAST, utc_seconds=tuple(t + 360000 for t in MAST.utc_seconds)),
            "contained",
        ),
        (replace(MAST, speed_ms=(float("nan"),) + MAST.speed_ms[1:]), "wind speed"),
        (replace(MAST, speed_ms=(True,) + MAST.speed_ms[1:]), "wind speed"),
        (replace(MAST, record_id=REF.record_id), "identities"),
    ],
)
def test_invalid_mast(mast: HourlySpeed, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        run(mast=mast)


@pytest.mark.parametrize(
    "corr, message",
    [
        (replace(CORR, utc_seconds=tuple(t + 3600 for t in TIMES)), "chronology"),
        (replace(CORR, density_kgm3=(0.0,) * 72), "density"),
        (replace(CORR, turbulence_intensity=(1.0,) * 72), "turbulence"),
        (replace(CORR, shear_alpha=(float("inf"),) * 72), "shear"),
    ],
)
def test_invalid_correction(corr: HeightInputs, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        run(corr=corr)


@pytest.mark.parametrize(
    "directions, message",
    [
        (DIRECTIONS[:1], "coverage"),
        (
            (DIRECTIONS[0], replace(DIRECTIONS[1], height_m=100.0)),
            "duplicate direction height",
        ),
        (
            (DIRECTIONS[0], replace(DIRECTIONS[1], record_id="d100")),
            "duplicate direction record",
        ),
        (
            (
                DIRECTIONS[0],
                replace(DIRECTIONS[1], utc_seconds=tuple(t + 3600 for t in TIMES)),
            ),
            "chronology",
        ),
        (
            (DIRECTIONS[0], replace(DIRECTIONS[1], direction_deg=(360.0,) * 72)),
            "meteorological",
        ),
        (
            (DIRECTIONS[0], replace(DIRECTIONS[1], direction_deg=(float("nan"),) * 72)),
            "meteorological",
        ),
    ],
)
def test_invalid_direction(
    directions: tuple[HourlyDirection, ...], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        run(directions=directions)


def test_height_and_density_change_independently() -> None:
    r = run(
        corr=replace(CORR, shear_alpha=(0.0, 0.5) * 36, density_kgm3=(1.25, 1.0) * 36)
    )
    assert r.heights[0].physical_ms[0] == pytest.approx(r.heights[1].physical_ms[0])
    assert r.heights[1].physical_ms[1] == pytest.approx(
        1.2 * r.heights[0].physical_ms[1]
    )
    assert r.heights[1].power_equivalent_ms[0] == r.heights[1].physical_ms[0]
    assert r.heights[1].power_equivalent_ms[1] < r.heights[1].physical_ms[1]


def test_duplicate_height() -> None:
    with pytest.raises(ValueError, match="duplicate candidate"):
        run(heights=(100.0, 100.0))
