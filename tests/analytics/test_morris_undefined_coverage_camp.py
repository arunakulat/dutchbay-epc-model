"""Source-independent Morris availability and whole-trajectory coverage guards."""

from __future__ import annotations

import math
from typing import Any, Mapping

import pytest

from analytics.sensitivity.global_sa import GlobalSAProblem, run_morris
from finance.irr import irr


def _probe(values: list[float | None]) -> dict[str, Any]:
    """Keep a clean sibling metric beside prescribed missing-row identities."""
    position = 0

    def evaluate(point: Mapping[str, float]) -> Mapping[str, Any]:
        """Use independent linear sensitivity as a clean sibling oracle."""
        nonlocal position
        value = values[position]
        position += 1
        return {"y": value, "clean": 7.0 * point["x"] + point["z"]}

    result = run_morris(
        problem=GlobalSAProblem(names=["x", "z"], bounds=[(0.0, 1.0)] * 2),
        evaluate_fn=evaluate,
        metrics=("y", "clean"),
        n_trajectories=4,
        seed=924,
    )
    assert result["n_runs"] == len(values)
    sibling = result["metrics"]["clean"]
    assert sibling["flat_metric"] is False
    assert sibling["nan_poisoned"] is False
    assert sibling["coverage"]["n_units_dropped"] == 0
    assert sibling["drivers"]["x"]["mu_star"] == pytest.approx(7.0)
    assert sibling["drivers"]["z"]["mu_star"] == pytest.approx(1.0)
    entry: dict[str, Any] = result["metrics"]["y"]
    return entry


def test_all_undefined_is_unavailable_with_coverage() -> None:
    """All undefined rows cannot masquerade as a finite flat metric."""
    entry = _probe([None] * 12)
    assert entry["flat_metric"] is False
    assert entry["nan_poisoned"] is True
    assert entry["ranking"] == []
    assert entry["ranking_available"] is False
    assert entry["coverage"]["n_rows"] == 12
    assert entry["coverage"]["n_nonfinite_rows"] == 12
    assert entry["coverage"]["n_units"] == 4
    assert entry["coverage"]["n_units_dropped"] == 4
    assert entry["coverage"]["n_rows_dropped"] == 12


def test_finite_flat_remains_distinct() -> None:
    """A finite constant remains flat, rather than unavailable."""
    entry = _probe([3.0] * 12)
    assert entry["flat_metric"] is True
    assert entry["nan_poisoned"] is False
    assert entry["ranking_available"] is False
    assert entry["coverage"]["n_nonfinite_rows"] == 0
    assert "masked" not in entry


def test_partly_undefined_finite_flat_keeps_coverage() -> None:
    """One missing row excludes its entire trajectory before finite flatness."""
    entry = _probe([None] + [3.0] * 11)
    assert entry["flat_metric"] is True
    assert entry["nan_poisoned"] is False
    assert entry["coverage"]["n_nonfinite_rows"] == 1
    assert entry["coverage"]["n_rows_dropped"] == 3
    assert entry["coverage"]["n_units_dropped"] == 1
    assert entry["coverage"]["dropped_share"] == 0.25


@pytest.mark.parametrize(
    "values, expected_poisoned, dropped",
    [
        ([None, 3.0, 3.0] * 2 + [3.0] * 6, False, 2),
        ([None, 3.0, 3.0] * 3 + [3.0] * 3, True, 3),
    ],
)
def test_flat_residue_does_not_bypass_existing_poison_threshold(
    values: list[float | None], expected_poisoned: bool, dropped: int
) -> None:
    """Exactly 50% is retained; above 50% remains unavailable, even if flat."""
    entry = _probe(values)
    assert entry["flat_metric"] is not expected_poisoned
    assert entry["nan_poisoned"] is expected_poisoned
    assert entry["coverage"]["n_units_dropped"] == dropped
    assert entry["coverage"]["dropped_share"] == dropped / 4


def test_clean_one_period_irr_sensitivity_matches_closed_form() -> None:
    """IRR([-100, receipt + bonus]) has exact Morris effects 0.6 and 0.1."""

    def evaluate(point: Mapping[str, float]) -> Mapping[str, Any]:
        """Reuse canonical IRR and challenge it with the one-period identity."""
        terminal = point["receipt"] + point["bonus"]
        rate = irr([-100.0, terminal])
        assert rate is not None and math.isclose(
            rate, terminal / 100.0 - 1.0, abs_tol=1e-12
        )
        return {"equity_irr": rate}

    result = run_morris(
        problem=GlobalSAProblem(
            names=["receipt", "bonus"], bounds=[(80.0, 140.0), (0.0, 10.0)]
        ),
        evaluate_fn=evaluate,
        metrics=("equity_irr",),
        n_trajectories=4,
        seed=924,
    )
    entry = result["metrics"]["equity_irr"]
    assert entry["flat_metric"] is False and entry["nan_poisoned"] is False
    assert entry["ranking_available"] is True
    assert entry["ranking"] == ["receipt", "bonus"]
    assert entry["drivers"]["receipt"]["mu_star"] == pytest.approx(0.6)
    assert entry["drivers"]["bonus"]["mu_star"] == pytest.approx(0.1)
    assert entry["drivers"]["receipt"]["sigma"] == pytest.approx(0.0, abs=1e-12)
    assert entry["drivers"]["bonus"]["sigma"] == pytest.approx(0.0, abs=1e-12)
    assert entry["coverage"]["n_nonfinite_rows"] == 0


@pytest.mark.parametrize("n,missing,retained", [(2, 1, 1), (4, 3, 1), (4, 2, 2)])
def test_morris_retained_is_not_analyzed(n: int, missing: int, retained: int) -> None:
    """One surviving trajectory cannot estimate sample dispersion; two can."""
    from scripts.run_global_sensitivity import _rows

    position = 0

    def evaluate(point: Mapping[str, float]) -> Mapping[str, Any]:
        nonlocal position
        index = position
        position += 1
        return {
            "y": (
                None
                if index < missing * 3 and index % 3 == 0
                else 3 * point["x"] + 2 * point["z"]
            )
        }

    result = run_morris(
        problem=GlobalSAProblem(names=["x", "z"], bounds=[(0.0, 1.0)] * 2),
        evaluate_fn=evaluate,
        metrics=("y",),
        n_trajectories=n,
        seed=924,
    )
    block = result["metrics"]["y"]
    assert block["coverage"]["n_retained_trajectories"] == retained
    assert block["coverage"]["n_analyzed_trajectories"] == (
        0 if retained < 2 else retained
    )
    for row in _rows(result):
        assert row["n_retained_trajectories"] == retained
        assert row["n_used_trajectories"] == (0 if retained < 2 else retained)
        assert row["ranking_available"] is (retained >= 2)
        if retained < 2:
            assert row["status"] == "unavailable"
            assert row["mu_star"] is None
            assert row["sigma"] is None
            assert block["ranking"] == []
        else:
            assert math.isfinite(row["sigma"])
            assert row["mu_star"] == pytest.approx(3 if row["driver"] == "x" else 2)


def test_report_does_not_reconstruct_unavailable_ranking() -> None:
    from app.services.report_global_sa import compute_report_global_sa

    result = {
        "method": "morris",
        "metrics": {
            "project_irr": {
                "ranking_available": False,
                "ranking": [],
                "drivers": {"x": {"mu_star": 0.0, "sigma": 0.0}},
            }
        },
    }
    assert compute_report_global_sa({}, runner=lambda *args, **kwargs: result) is None
