"""Independent synthetic ranking oracles; not project evidence."""

from dataclasses import replace

import pytest
from method import (
    Basis,
    Candidate,
    Constraint,
    Disposition,
    Evaluation,
    HeightOption,
    Metrics,
    RankedResult,
    rank_candidates,
)

BASIS = Basis(
    "synthetic-resource", "synthetic-chronology", "synthetic-valuation", "USD"
)
CANDIDATES = tuple(
    Candidate(name, (HeightOption("group", height, "synthetic-tower"),))
    for name, height in (("base", 100.0), ("high", 120.0), ("mid", 110.0))
)


def response(
    candidate: Candidate, status: Disposition = Disposition.PASS
) -> Evaluation:
    # Independent one-period, zero-discount arithmetic oracle only. More energy
    # can lose on cost: 10*10-50=50; 12*10-90=30; 11*10-52=58.
    energy, cost = {"base": (10.0, 50.0), "high": (12.0, 90.0), "mid": (11.0, 52.0)}[
        candidate.candidate_id
    ]
    return Evaluation(
        candidate.candidate_id,
        BASIS,
        (Constraint("clearance", status, "synthetic check", "synthetic-evidence"),),
        Metrics(energy, cost, energy * 10 - cost),
    )


def run(
    evaluations: dict[str, Evaluation], candidates: tuple[Candidate, ...] = CANDIDATES
) -> RankedResult:
    return rank_candidates(
        candidates,
        baseline_id="base",
        group_ids=("group",),
        required_constraints=("clearance",),
        basis=BASIS,
        evaluate=lambda c: evaluations[c.candidate_id],
    )


def records() -> dict[str, Evaluation]:
    return {c.candidate_id: response(c) for c in CANDIDATES}


def test_cost_energy_tradeoff_and_order_invariance() -> None:
    result = run(records(), tuple(reversed(CANDIDATES)))
    assert result.complete
    assert result.best is not None
    assert result.best.candidate_id == "mid"
    assert [e.candidate_id for e in result.ranked] == ["mid", "base", "high"]
    assert result.baseline.candidate_id == "base"


def test_excluded_high_score_and_all_fail() -> None:
    rec = records()
    rec["mid"] = response(CANDIDATES[2], Disposition.FAIL)
    result = run(rec)
    assert result.best is not None and result.best.candidate_id == "base"
    result = run({c.candidate_id: response(c, Disposition.FAIL) for c in CANDIDATES})
    assert result.complete and result.best is None and not result.ranked


def test_blocked_candidate_prevents_best() -> None:
    rec = records()
    rec["high"] = response(CANDIDATES[1], Disposition.BLOCKED)
    result = run(rec)
    assert not result.complete and result.best is None
    assert [e.candidate_id for e in result.ranked] == ["mid", "base"]


def test_tie_deterministic() -> None:
    rec = records()
    rec["mid"] = replace(rec["mid"], metrics=Metrics(11.0, 60.0, 50.0))
    result = run(rec)
    assert result.best is not None and result.best.candidate_id == "base"


@pytest.mark.parametrize("height", [0.0, -1.0, float("nan"), float("inf")])
def test_reject_invalid_height(height: float) -> None:
    invalid = replace(CANDIDATES[0], heights=(HeightOption("group", height, "s"),))
    with pytest.raises(ValueError, match="hub height"):
        run(records(), (invalid, *CANDIDATES[1:]))


def test_reject_duplicate_geometry() -> None:
    invalid = replace(CANDIDATES[1], heights=CANDIDATES[0].heights)
    with pytest.raises(ValueError, match="duplicate candidate height"):
        run(records(), (CANDIDATES[0], invalid))


def test_reject_duplicate_identity_and_missing_groups() -> None:
    with pytest.raises(ValueError, match="candidate IDs"):
        run(records(), (CANDIDATES[0], CANDIDATES[0]))
    invalid = replace(CANDIDATES[1], heights=(HeightOption("other", 120.0, "s"),))
    with pytest.raises(ValueError, match="declared groups"):
        run(records(), (CANDIDATES[0], invalid))


def test_reject_basis_and_identity_mismatch() -> None:
    rec = records()
    rec["base"] = replace(rec["base"], basis=replace(BASIS, currency="LKR"))
    with pytest.raises(ValueError, match="basis mismatch"):
        run(rec)
    rec["base"] = replace(response(CANDIDATES[0]), candidate_id="wrong")
    with pytest.raises(ValueError, match="basis mismatch"):
        run(rec)


def test_reject_missing_constraints_and_metrics() -> None:
    rec = records()
    rec["base"] = replace(rec["base"], constraints=())
    with pytest.raises(ValueError, match="constraint IDs"):
        run(rec)
    rec["base"] = replace(response(CANDIDATES[0]), metrics=None)
    with pytest.raises(ValueError, match="no comparable metrics"):
        run(rec)


@pytest.mark.parametrize("npv", [float("nan"), float("inf"), -float("inf")])
def test_reject_nonfinite_metric(npv: float) -> None:
    rec = records()
    rec["base"] = replace(rec["base"], metrics=Metrics(10.0, 50.0, npv))
    with pytest.raises(ValueError, match="project NPV"):
        run(rec)
