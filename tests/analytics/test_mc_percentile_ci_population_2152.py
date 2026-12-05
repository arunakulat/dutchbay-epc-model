"""R02: confidence diagnostics use the same population as their reported statistic."""

from __future__ import annotations

import json
import math
from typing import Any

import numpy as np
import pytest

from analytics.mc.convergence import percentile_ci_diagnostic


def _independent_ranks(n: int, q: float) -> tuple[int | None, int | None]:
    mass = [math.comb(n, k) * q**k * (1 - q) ** (n - k) for k in range(n + 1)]
    lower = max(k for k in range(n + 1) if math.fsum(mass[:k]) <= 0.025)
    upper = min(k for k in range(1, n + 2) if math.fsum(mass[k:]) <= 0.025)
    return lower or None, upper if upper <= n else None


@pytest.mark.parametrize("metric", ["project_irr", "equity_irr"])
def test_ranked_irr_point_and_order_statistic_population(metric: str) -> None:
    finite = np.linspace(0.01, 0.20, 120).tolist()
    values = [None] * 80 + finite
    entry = percentile_ci_diagnostic({metric: values}, percentiles=[10, 90, 95])[metric]
    assert entry["n"] == entry["defined_count"] == 120
    assert entry["total_count"] == entry["percentile_population_count"] == 200
    assert entry["excluded_count"] == 80
    assert entry["percentile_basis"] == "excluded_trials_ranked_worst"
    assert entry["percentile_direction"] == "raw"
    for p in (90, 95):
        level = entry["percentiles"][str(p)]
        # Independent full-ranking linear interpolation, using original ordered input.
        position = p / 100 * 199 - 80
        lo = math.floor(position)
        hi = math.ceil(position)
        expected = finite[lo] + (position - lo) * (finite[hi] - finite[lo])
        assert level["point"] == pytest.approx(expected)
        rank_lo, rank_hi = _independent_ranks(200, p / 100)
        assert rank_lo is not None
        assert level["rank_lower"] == rank_lo
        assert level["ci_lower"] == pytest.approx(finite[rank_lo - 81])
        if rank_hi is not None:
            assert level["rank_upper"] == rank_hi
            assert level["ci_upper"] == pytest.approx(finite[rank_hi - 81])
            assert level["ci_lower"] <= level["point"] <= level["ci_upper"]
        else:
            assert level["rank_upper"] is None and level["ci_upper"] is None
    low = entry["percentiles"]["10"]
    assert low["point"] is None and low["ci_lower"] is None and low["ci_upper"] is None
    assert (
        percentile_ci_diagnostic(
            {metric: list(reversed(values))}, percentiles=[10, 90, 95]
        )[metric]
        == entry
    )
    json.dumps(entry, allow_nan=False)


def test_crossing_excluded_rank_keeps_unknown_bound() -> None:
    entry = percentile_ci_diagnostic(
        {"equity_irr": [None] * 40 + list(range(60))}, percentiles=[40]
    )["equity_irr"]["percentiles"]["40"]
    assert entry["point"] is None
    lo, hi = _independent_ranks(100, 0.4)
    assert hi is not None
    assert entry["rank_lower"] == lo and entry["ci_lower"] is None
    assert entry["rank_upper"] == hi and entry["ci_upper"] == hi - 41


def test_non_irr_and_all_defined_numeric_parity() -> None:
    finite = np.linspace(0.1, 0.9, 100).tolist()
    values = [None] * 20 + finite
    for metric, raw, total in (
        ("project_npv", values, 120),
        ("project_irr", finite, 100),
    ):
        entry = percentile_ci_diagnostic({metric: raw})[metric]
        assert entry["percentile_basis"] == "defined_trials"
        assert entry["n"] == entry["percentile_population_count"] == 100
        assert entry["total_count"] == total
        assert entry["excluded_count"] == total - 100
        assert entry["percentile_direction"] == "raw"
        for p in (90, 95):
            assert entry["percentiles"][str(p)]["point"] == pytest.approx(
                float(np.percentile(finite, p))
            )


def test_conditional_breach_ci_discloses_full_population_identification_bounds() -> (
    None
):
    values = [1.1] * 13 + [1.5] * 24 + [None] * 3
    entry = percentile_ci_diagnostic(
        {"dscr_min": values}, breach_thresholds={"dscr_min": 1.30}
    )["dscr_min"]
    b = entry["breach_probability_ci"]
    assert b["basis"] == "defined_trials"
    assert (
        b["total_count"] == 40 and b["defined_count"] == 37 and b["excluded_count"] == 3
    )
    assert b["n_breaches"] == 13 and b["point"] == pytest.approx(13 / 37)
    assert b["ci_lower"] <= b["point"] <= b["ci_upper"]
    assert b["all_trial_empirical_bounds"] == {"lower": 13 / 40, "upper": 16 / 40}
    clean = percentile_ci_diagnostic(
        {"dscr_min": values[:37]}, breach_thresholds={"dscr_min": 1.30}
    )["dscr_min"]["breach_probability_ci"]
    assert clean["all_trial_empirical_bounds"] == {"lower": 13 / 37, "upper": 13 / 37}
    json.dumps(entry, allow_nan=False)


def test_ambiguous_metric_key_is_not_coerced() -> None:
    class Alias:
        def __str__(self) -> str:
            return "project_irr"

    trial_data: Any = {Alias(): [None] * 40 + list(range(60))}
    with pytest.raises(ValueError, match="metric"):
        percentile_ci_diagnostic(trial_data)


def test_boolean_observations_do_not_become_returns_or_breaches() -> None:
    result = percentile_ci_diagnostic(
        {
            "project_irr": [True] * 40 + list(range(60)),
            "dscr_min": [False] * 10 + [1.5] * 40,
        },
        breach_thresholds={"dscr_min": 1.3},
    )
    irr = result["project_irr"]
    assert irr["defined_count"] == 60
    assert irr["excluded_count"] == 40
    assert irr["percentile_population_count"] == 100
    assert irr["percentiles"]["90"]["point"] == pytest.approx(49.1)
    breach = result["dscr_min"]["breach_probability_ci"]
    assert breach["defined_count"] == 40
    assert breach["n_breaches"] == 0
    assert breach["all_trial_empirical_bounds"] == {"lower": 0.0, "upper": 0.2}


@pytest.mark.parametrize(
    "bad_z", [False, True, 0.0, -0.5, -5.0, math.nan, math.inf, -math.inf, 1e308]
)
def test_invalid_z_fails_even_without_percentiles(bad_z: float) -> None:
    with pytest.raises(ValueError, match="z"):
        percentile_ci_diagnostic({}, z=bad_z, percentiles=[])
    with pytest.raises(ValueError, match="z"):
        percentile_ci_diagnostic({"dscr_min": [1.5] * 100}, z=bad_z)


@pytest.mark.parametrize(
    "bad_threshold", [False, True, math.nan, math.inf, -math.inf, "1.3", None]
)
def test_invalid_threshold_fails_before_omission(bad_threshold: Any) -> None:
    for values in ([0.5] * 40, [0.5]):
        with pytest.raises(ValueError, match="breach_thresholds"):
            percentile_ci_diagnostic(
                {"dscr_min": values},
                breach_thresholds={"dscr_min": bad_threshold},
            )


def test_rank_boundary_with_numeric_point_and_unavailable_lower_bound() -> None:
    level = percentile_ci_diagnostic(
        {"equity_irr": [None] * 40 + list(range(60))}, percentiles=[45]
    )["equity_irr"]["percentiles"]["45"]
    assert level["point"] == pytest.approx(4.55)
    lo, hi = _independent_ranks(100, 0.45)
    assert hi is not None
    assert level["rank_lower"] == lo and level["ci_lower"] is None
    assert level["rank_upper"] == hi and level["ci_upper"] == hi - 41


def test_ranked_irr_unplaceable_upper_bound() -> None:
    level = percentile_ci_diagnostic(
        {"equity_irr": [None] * 10 + list(range(40))}, percentiles=[95]
    )["equity_irr"]["percentiles"]["95"]
    assert level["point"] == pytest.approx(36.55)
    lo, hi = _independent_ranks(50, 0.95)
    assert lo is not None and hi is None
    assert level["rank_lower"] == lo and level["ci_lower"] == lo - 11
    assert level["rank_upper"] is None and level["ci_upper"] is None


def test_exclusions_zero_and_minimum_defined_population() -> None:
    values = [None, math.nan, math.inf, -math.inf] + [0.0] * 40
    entry = percentile_ci_diagnostic({"project_irr": values})["project_irr"]
    assert entry["defined_count"] == 40
    assert entry["excluded_count"] == 4
    assert entry["percentiles"]["90"]["point"] == 0.0
    assert percentile_ci_diagnostic({"project_irr": [None] * 30 + [0.0] * 29}) == {}
    json.dumps(entry, allow_nan=False)


def test_floor_pin_with_exclusions_does_not_fabricate_breaches() -> None:
    floor = 1.3
    values = (
        [floor] * 30
        + [math.nextafter(floor, 0.0)] * 3
        + [0.5] * 4
        + [None, math.nan, True]
    )
    breach = percentile_ci_diagnostic(
        {"dscr_min": values}, breach_thresholds={"dscr_min": floor}
    )["dscr_min"]["breach_probability_ci"]
    assert breach["defined_count"] == 37
    assert breach["total_count"] == 40
    assert breach["n_breaches"] == 4
    assert breach["point"] == pytest.approx(4 / 37)
    assert breach["all_trial_empirical_bounds"] == {"lower": 4 / 40, "upper": 7 / 40}


@pytest.mark.parametrize(
    "bad_levels",
    [(99.5,), (True,), ("5",), (0,), (100,), (150,), (-5,), (), "95", (5, None)],
)
def test_malformed_percentile_levels_refused_not_coerced(bad_levels: Any) -> None:
    """Advisory (#2153 assurance): levels were int()-coerced or silently dropped."""
    trials = {"dscr_min": [1.0 + 0.01 * i for i in range(40)]}
    with pytest.raises(ValueError, match="percentile"):
        percentile_ci_diagnostic(trials, percentiles=bad_levels)


@pytest.mark.parametrize("bad_min_n", [0, -3, 2.5, True, "30", None])
def test_malformed_min_n_refused(bad_min_n: Any) -> None:
    with pytest.raises(ValueError, match="min_n"):
        percentile_ci_diagnostic({"dscr_min": [1.0] * 40}, min_n=bad_min_n)


def test_numpy_integer_levels_and_duplicates_accepted() -> None:
    trials = {"dscr_min": [1.0 + 0.01 * i for i in range(40)]}
    out = percentile_ci_diagnostic(trials, percentiles=(np.int64(5), 5, 95))
    assert sorted(out["dscr_min"]["percentiles"], key=int) == ["5", "95"]


@pytest.mark.parametrize(
    "bad_vector",
    ["1.2" * 40, b"1.2" * 40, {"a": 1.0}, np.ones((40, 2)), [[1.0], [2.0]] * 20],
)
def test_non_vector_trial_values_refused_not_iterated(bad_vector: Any) -> None:
    """C2153-01: a str vector was iterated per character and digits counted."""
    from analytics.mc.convergence import convergence_diagnostic

    with pytest.raises(ValueError, match="one-dimensional"):
        percentile_ci_diagnostic({"dscr_min": bad_vector})
    with pytest.raises(ValueError, match="one-dimensional"):
        convergence_diagnostic({"dscr_min": bad_vector})


@pytest.mark.parametrize(
    ("kwargs", "name"),
    [
        ({"min_n": "30"}, "min_n"),
        ({"min_n": True}, "min_n"),
        ({"min_n": 2.5}, "min_n"),
        ({"max_checkpoints": "12"}, "max_checkpoints"),
        ({"max_checkpoints": 0}, "max_checkpoints"),
        ({"max_checkpoints": 2.5}, "max_checkpoints"),
    ],
)
def test_convergence_counts_refused_not_coerced(kwargs: Any, name: str) -> None:
    """C2153-04: convergence_diagnostic int()-coerced its counts."""
    from analytics.mc.convergence import convergence_diagnostic

    with pytest.raises(ValueError, match=name):
        convergence_diagnostic({"dscr_min": [1.0] * 40}, **kwargs)


def test_numpy_integer_counts_accepted_consistently() -> None:
    """C2153-05: NumPy integers accepted for min_n as for percentile levels."""
    from analytics.mc.convergence import convergence_diagnostic

    trials = {"dscr_min": [1.0 + 0.01 * i for i in range(40)]}
    assert percentile_ci_diagnostic(trials, min_n=np.int64(30))["dscr_min"]
    assert convergence_diagnostic(
        trials, min_n=np.int64(30), max_checkpoints=np.int64(5)
    )["dscr_min"]
