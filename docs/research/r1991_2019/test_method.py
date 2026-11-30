import hashlib
from dataclasses import replace

import pytest

from docs.research.r1991_2019.method import (
    Candidate,
    Trial,
    iid_upper_bound,
    population,
    select,
    validate_frozen,
)

ROWS = tuple(Trial(str(i), (float(i),)) for i in range(4))


def c(
    key: str, debt: float, dscr: list[float], rows: tuple[Trial, ...] = ROWS
) -> Candidate:
    return Candidate(
        key,
        debt,
        hashlib.sha256(f"{key}:{debt}".encode()).hexdigest(),
        population(rows),
        tuple((r.identity, v) for r, v in zip(rows, dscr, strict=True)),
        0,
    )


def test_exhaustive_oracle() -> None:
    options = [
        c(str(d), d, [x / d for x in (60, 90, 120, 150)]) for d in (40, 60, 80, 100)
    ]
    best, scores = select(ROWS, options, 1.3, 0.25)
    assert best is not None and best.candidate.debt == 60
    assert [s.probability for s in scores] == [0, 0.25, 0.5, 0.75]


def test_nonmonotone_and_infeasible() -> None:
    best, _ = select(
        ROWS,
        [c("a", 40, [1.1] * 4), c("b", 60, [1.5] * 4), c("c", 80, [1.2] * 4)],
        1.3,
        0,
    )
    assert best is not None and best.candidate.key == "b"
    assert select(ROWS, [c("a", 40, [1.1] * 4)], 1.3, 0)[0] is None


@pytest.mark.parametrize(
    "fault", ["toy", "missing", "order", "digest", "nan", "duplicate"]
)
def test_invalid_cohort(fault: str) -> None:
    a = c("a", 40, [1.5] * 4)
    bad = {
        "toy": replace(a, toy_count=1),
        "missing": replace(a, observations=a.observations[:-1]),
        "order": replace(a, observations=a.observations[::-1]),
        "digest": replace(a, cohort_digest="bad"),
        "nan": replace(a, observations=(("0", float("nan")), *a.observations[1:])),
        "duplicate": a,
    }[fault]
    with pytest.raises(ValueError):
        select(ROWS, [bad, a] if fault == "duplicate" else [bad], 1.3, 0.25)


def test_holdout_not_empirical_probability() -> None:
    a = c("a", 40, [1.3 - 1e-15] * 4)
    h = tuple(Trial(f"h{i}", (i + 0.25,)) for i in range(20))
    b = c("a", 40, [1.4] * 20, h)
    score, upper, ok = validate_frozen(
        ROWS,
        a,
        h,
        b,
        floor=1.3,
        cap=0.1,
        confidence=0.95,
        sampling_design="declared_iid_holdout",
    )
    assert score.probability == 0
    assert upper == pytest.approx(1 - 0.05 ** (1 / 20))
    assert not ok
    assert iid_upper_bound(20, 20, 0.95) == 1


@pytest.mark.parametrize("fault", ["qmc", "overlap", "changed_schedule", "same_values"])
def test_holdout_refusal(fault: str) -> None:
    a = c("a", 40, [1.4] * 4)
    h = tuple(Trial(f"h{i}", (i + 0.25,)) for i in range(4))
    if fault == "overlap":
        h = ROWS
    if fault == "same_values":
        h = tuple(Trial(f"h{i}", r.drivers) for i, r in enumerate(ROWS))
    b = c("a", 40, [1.4] * 4, h)
    if fault == "changed_schedule":
        b = replace(b, schedule_digest="b" * 64)
    with pytest.raises(ValueError):
        validate_frozen(
            ROWS,
            a,
            h,
            b,
            floor=1.3,
            cap=0.1,
            confidence=0.95,
            sampling_design="sobol" if fault == "qmc" else "declared_iid_holdout",
        )
