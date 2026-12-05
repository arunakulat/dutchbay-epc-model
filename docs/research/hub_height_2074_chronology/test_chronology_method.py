"""Synthetic independent arithmetic and admission refusal controls."""

from dataclasses import fields, replace

import pytest
from chronology_method import (
    ChronologyDiagnostic,
    HeightInputs,
    HourlySpeed,
    diagnostic_exceedance,
    reconcile,
)

from analytics.contracts_v14 import require_canonical_wind_measurement
from wind_resource.bankable_aep import UncertaintyBudget

TIMES = tuple(i * 3600 for i in range(72))
REF = HourlySpeed("ref-fixture", 100.0, TIMES, tuple(4.0 + i % 12 for i in range(72)))
MAST = HourlySpeed(
    "mast-fixture",
    100.0,
    TIMES[12:60],
    tuple(1.2 * v + 0.5 for v in REF.speed_ms[12:60]),
)
CORR = HeightInputs("correction-fixture", TIMES, (0.5,) * 72, (1.0,) * 72, 1.25)


def run(
    ref: HourlySpeed = REF,
    mast: HourlySpeed = MAST,
    corr: HeightInputs = CORR,
    heights: tuple[float, ...] = (100.0, 144.0),
    allow: bool = True,
) -> ChronologyDiagnostic:
    return reconcile(
        reference=ref,
        mast=mast,
        corrections=corr,
        candidate_heights_m=heights,
        method="variance_ratio",
        min_concurrent=24,
        allow_below_bankable=allow,
    )


def test_exact_affine_overlap_height_and_density_oracle() -> None:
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
    assert not r.canonical_finance_eligible
    with pytest.raises(ValueError, match="canonical"):
        require_canonical_wind_measurement(r)


def test_short_campaign_requires_explicit_opt_in() -> None:
    with pytest.raises(ValueError, match="disclosure floor"):
        run(allow=False)


@pytest.mark.parametrize(
    "mast, message",
    [
        (replace(MAST, height_m=90.0), "height mismatch"),
        (
            replace(MAST, utc_seconds=MAST.utc_seconds[:-1] + (MAST.utc_seconds[-2],)),
            "gaps",
        ),
        (
            replace(MAST, utc_seconds=tuple(t + 3600 * 100 for t in MAST.utc_seconds)),
            "contained",
        ),
        (replace(MAST, speed_ms=(float("nan"),) + MAST.speed_ms[1:]), "wind speed"),
    ],
)
def test_bad_mast(mast: HourlySpeed, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        run(mast=mast)


def test_corrections_timestamp_and_density_refused() -> None:
    with pytest.raises(ValueError, match="chronology"):
        run(corr=replace(CORR, utc_seconds=tuple(t + 3600 for t in TIMES)))
    with pytest.raises(ValueError, match="density"):
        run(corr=replace(CORR, density_kgm3=(0.0,) * 72))


def test_varying_hourly_shear() -> None:
    r = run(corr=replace(CORR, shear_alpha=(0.0, 0.5) * 36))
    assert r.heights[0].physical_ms[0] == pytest.approx(r.heights[1].physical_ms[0])
    assert r.heights[1].physical_ms[1] == pytest.approx(
        1.2 * r.heights[0].physical_ms[1]
    )


def test_duplicate_height() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        run(heights=(100.0, 100.0))


def budget() -> dict[str, float]:
    return {
        f.name: (10.0 if f.name == "interannual_variability_pct" else 0.0)
        for f in fields(UncertaintyBudget)
    }


def test_uncertainty_horizon_independent_oracle() -> None:
    r = diagnostic_exceedance(
        annual_net_before_haircut_gwh=100.0,
        category_sigma_pct=budget(),
        life_years=4,
        haircut_pct=10.0,
        correlation=0.0,
    )
    assert r.p50_gwh == pytest.approx(90.0)
    assert r.sigma_1yr_pct == pytest.approx(10.0)
    assert r.sigma_life_pct == pytest.approx(5.0)
    assert r.p90_1yr_gwh == pytest.approx(90 * (1 - 1.28155 * 0.1), abs=0.002)
    assert r.p90_life_gwh == pytest.approx(90 * (1 - 1.28155 * 0.05), abs=0.002)


def test_no_silent_budget_defaults() -> None:
    with pytest.raises(ValueError, match="complete"):
        diagnostic_exceedance(
            annual_net_before_haircut_gwh=100.0,
            category_sigma_pct={},
            life_years=4,
            haircut_pct=0.0,
            correlation=0.0,
        )
