"""Independent complete-year screening arithmetic and admission refusals."""

from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime

import pytest

from analytics.contracts_v14 import require_canonical_wind_measurement
from analytics.wind.losses_model import default_loss_taxonomy
from wind_resource.aep_summary import (
    ChronologicalYieldScreen,
    ScreeningLossPolicy,
    ScreeningUncertaintyPolicy,
    build_chronological_yield_screen,
)
from wind_resource.bankable_aep import UncertaintyBudget


@dataclass(frozen=True)
class Energy:
    gross_kwh: float
    waked_kwh: float


@dataclass(frozen=True)
class Turbine:
    turbine_id: str
    owner_id: str
    gross_power_kw: tuple[float, ...]
    waked_power_kw: tuple[float, ...]
    energy: Energy


@dataclass(frozen=True)
class Wake:
    reference_id: str
    mast_id: str
    correction_id: str
    coordinate_basis_id: str
    utc_seconds: tuple[int, ...]
    turbines: tuple[Turbine, ...]
    owners: tuple[tuple[str, Energy], ...]
    total: Energy
    canonical_finance_eligible: bool = False


YEARS = (2023, 2024)
HOURS = (8760, 8784)
N = sum(HOURS)
START = int(datetime(2023, 1, 1, tzinfo=UTC).timestamp())
TIMES = tuple(range(START, START + 3600 * N, 3600))
A = Turbine("a", "A", (100.0,) * N, (80.0,) * N, Energy(100.0 * N, 80.0 * N))
B = Turbine("b", "B", (200.0,) * N, (160.0,) * N, Energy(200.0 * N, 160.0 * N))
W = Wake(
    "ref",
    "mast",
    "corr",
    "plane",
    TIMES,
    (A, B),
    (("A", A.energy), ("B", B.energy)),
    Energy(300.0 * N, 240.0 * N),
)
TAX = default_loss_taxonomy()
LOSS = {
    k: 100.0 if v == "uptime" else 0.0 for k, v in TAX.items() if k != "wake_loss_pct"
}
LA = ScreeningLossPolicy(
    "loss-a", {**LOSS, "availability_pct": 90.0, "electrical_loss_pct": 10.0}
)
LB = ScreeningLossPolicy("loss-b", {**LOSS, "availability_pct": 95.0})
SIGMAS = {f.name: 0.0 for f in fields(UncertaintyBudget)}
UA = ScreeningUncertaintyPolicy(
    "sigma-a", {**SIGMAS, "interannual_variability_pct": 10.0}, 0.0, 0.0
)
UB = ScreeningUncertaintyPolicy(
    "sigma-b", {**SIGMAS, "interannual_variability_pct": 20.0}, 0.0, 0.0
)
UP = ScreeningUncertaintyPolicy(
    "sigma-portfolio", {**SIGMAS, "interannual_variability_pct": 5.0}, 2.0, 0.0
)


def run(
    w: Wake = W,
    years: tuple[int, ...] = YEARS,
    losses: dict[str, ScreeningLossPolicy] | None = None,
    uncertainty: dict[str, ScreeningUncertaintyPolicy] | None = None,
    portfolio: ScreeningUncertaintyPolicy = UP,
    expected: dict[str, str] | None = None,
    life: int = 4,
) -> ChronologicalYieldScreen:
    return build_chronological_yield_screen(
        wake=w,
        expected_turbine_owners={"a": "A", "b": "B"} if expected is None else expected,
        expected_years=years,
        owner_losses={"A": LA, "B": LB} if losses is None else losses,
        owner_uncertainty={"A": UA, "B": UB} if uncertainty is None else uncertainty,
        portfolio_uncertainty=portfolio,
        life_years=life,
    )


def test_complete_year_leap_and_independent_portfolio_oracle() -> None:
    r = run()
    a, b = dict(r.owners).values()
    for i, h in enumerate(HOURS):
        assert a.annual[i].hours == h
        assert a.annual[i].gross_gwh == pytest.approx(100 * h / 1e6)
        assert a.annual[i].waked_gwh == pytest.approx(80 * h / 1e6)
        assert a.annual[i].net_before_haircut_gwh == pytest.approx(
            80 * h * 0.9 * 0.9 / 1e6
        )
        assert b.annual[i].net_before_haircut_gwh == pytest.approx(160 * h * 0.95 / 1e6)
        assert r.portfolio.annual[i].net_before_haircut_gwh == pytest.approx(
            (80 * 0.9 * 0.9 + 160 * 0.95) * h / 1e6
        )
    mean = (80 * 0.81 + 160 * 0.95) * (sum(HOURS) / 2) / 1e6
    assert r.portfolio.mean_annual_net_before_haircut_gwh == pytest.approx(mean)
    p = r.portfolio.illustrative_exceedance
    assert p.p50_gwh == pytest.approx(mean * 0.98)
    assert p.sigma_1yr_pct == pytest.approx(5.0)
    assert p.sigma_life_pct == pytest.approx(2.5)
    assert p.p90_life_gwh == pytest.approx(
        mean * 0.98 * (1 - 1.28155 * 0.025), rel=1e-5
    )
    assert p.p90_1yr_gwh != pytest.approx(
        a.illustrative_exceedance.p90_1yr_gwh + b.illustrative_exceedance.p90_1yr_gwh
    )
    assert r.evidence_status == "LABELLED_FIXTURE"
    with pytest.raises(ValueError, match="canonical"):
        require_canonical_wind_measurement(r)


@pytest.mark.parametrize(
    "w,match",
    [
        (replace(W, utc_seconds=TIMES[:-1]), "calendar year"),
        (replace(W, utc_seconds=TIMES[:2] + (TIMES[1],) + TIMES[3:]), "calendar year"),
        (replace(W, utc_seconds=TIMES + (TIMES[-1] + 3600,)), "extra UTC"),
        (replace(W, turbines=(A,)), "population"),
        (replace(W, turbines=(A, replace(B, owner_id="A"))), "population"),
        (
            replace(W, turbines=(A, replace(B, energy=Energy(1.0, 2.0)))),
            "turbine period",
        ),
        (
            replace(
                W,
                turbines=(
                    A,
                    replace(B, waked_power_kw=(float("nan"),) + B.waked_power_kw[1:]),
                ),
            ),
            "hourly power",
        ),
        (replace(W, owners=(("A", A.energy), ("B", Energy(0.0, 0.0)))), "owner period"),
        (replace(W, total=Energy(0.0, 0.0)), "portfolio period"),
        (replace(W, canonical_finance_eligible=True), "noncanonical"),
    ],
)
def test_reject_inconsistent_wake(w: Wake, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        run(w=w)


def test_reject_partial_calendar_and_policy() -> None:
    with pytest.raises(ValueError, match="consecutive"):
        run(years=(2023, 2025))
    with pytest.raises(ValueError, match="coverage"):
        run(losses={"A": LA})
    with pytest.raises(ValueError, match="non-wake taxonomy"):
        run(
            losses={
                "A": replace(LA, percentages={**LA.percentages, "wake_loss_pct": 3.0}),
                "B": LB,
            }
        )
    with pytest.raises(ValueError, match="non-wake taxonomy"):
        run(losses={"A": replace(LA, percentages={}), "B": LB})
    with pytest.raises(ValueError, match="percentage"):
        run(
            losses={
                "A": replace(
                    LA, percentages={**LA.percentages, "availability_pct": True}
                ),
                "B": LB,
            }
        )
    with pytest.raises(ValueError, match="uncertainty budget"):
        run(portfolio=replace(UP, category_sigma_pct={}))
    with pytest.raises(ValueError, match="uncertainty budget"):
        run(portfolio=replace(UP, correlation=1.2))
    with pytest.raises(ValueError, match="project life"):
        run(life=0)
    with pytest.raises(ValueError, match="negative"):
        run(
            portfolio=replace(
                UP, category_sigma_pct={**SIGMAS, "wind_measurement_pct": 1000.0}
            )
        )
