"""Synthetic receipt controls; not a calibrated or executed joint MC population."""

import hashlib
import json
from copy import deepcopy
from dataclasses import replace
from typing import Any

import numpy as np
import pytest
from joint_risk_method import Candidate, Expected, screen, verify_receipt

from analytics.run_identity import F5_NON_RELIANCE_NOTICE


def digest(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


def sign(payload: dict[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "receipt_sha256"}
    value = hashlib.sha256(
        json.dumps(
            body, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()
    payload["receipt_sha256"] = value
    return value


def fixture(label: str = "base", safer: bool = False) -> Candidate:
    # Independent planted outcomes: A-only, B-only, both, neither.
    # The near-floor value tests canonical noise tolerance.
    a = [1.0, 1.4, 1.0, 1.3 - 1e-15]
    b = [1.4, 1.0, 1.0, 1.4]
    if safer:
        a = [1.4, 1.4, 1.0, 1.4]
        b = [1.4, 1.4, 1.0, 1.4]
    pairs = tuple(
        (digest(f"{label}:a:{i}"), digest(f"{label}:b:{i}")) for i in range(4)
    )
    scenarios = (digest(label + ":a"), digest(label + ":b"))
    schedules = (digest(label + ":sa"), digest(label + ":sb"))
    weakest = [min(x / 1.3, y / 1.3) for x, y in zip(a, b, strict=True)]
    counts = {
        "n": 4,
        "a": 1 if safer else 2,
        "b": 1 if safer else 2,
        "union": 1 if safer else 3,
        "intersection": 1,
    }
    payload: dict[str, Any] = {
        "schema": "joint-spv-committed-v1",
        "basis": "committed_model_usd_equivalent",
        "population_identity": digest(label + ":pop"),
        "source": "synthetic",
        "scenario_digests": scenarios,
        "schedule_digests": schedules,
        "floors": (1.3, 1.3),
        "counts": counts,
        "empirical_probabilities": {k: v / 4 for k, v in counts.items() if k != "n"},
        "weakest_normalized_dscr_quantiles": {
            str(q): float(np.quantile(weakest, q)) for q in (0.05, 0.1, 0.5)
        },
        "downside_basis": "minimum_entity_dscr_over_own_floor_not_pooled_cashflow",
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "rows": [
            {
                "index": i,
                "a_trial_identity": ids[0],
                "b_trial_identity": ids[1],
                "a_min_dscr": x,
                "b_min_dscr": y,
                "weakest_normalized_dscr": z,
            }
            for i, (ids, x, y, z) in enumerate(zip(pairs, a, b, weakest, strict=True))
        ],
    }
    expected = Expected(
        payload["population_identity"],
        scenarios,
        schedules,
        sign(payload),
        pairs,
        (1.3, 1.3),
    )
    return Candidate(
        label,
        "synthetic-valuation",
        digest("common-realizations"),
        "pass",
        "synthetic-engineering",
        100.0 if not safer else 80.0,
        "synthetic-consolidated-npv",
        expected,
        payload,
    )


def run(
    candidates: tuple[Candidate, ...],
    ceiling: float = 1.0,
    ids: tuple[str, ...] | None = None,
) -> Any:
    return screen(
        candidates,
        expected_candidates=ids or tuple(c.candidate_id for c in candidates),
        valuation_basis="synthetic-valuation",
        realization_basis=digest("common-realizations"),
        trial_count=4,
        floors=(1.3, 1.3),
        max_union_fraction=ceiling,
    )


def test_paired_counts_and_risk_constrained_frontier() -> None:
    base, safe = fixture(), fixture("safer", True)
    result = run((base, safe))
    assert result.scores[0].risk.a == 2
    assert result.scores[0].risk.b == 2
    assert result.scores[0].risk.union == 3
    assert result.scores[0].risk.intersection == 1
    assert result.frontier == ("base", "safer") and result.best == "base"
    constrained = run((base, safe), 0.5)
    assert constrained.best == "safer" and constrained.rejected == ("base",)
    assert run((base, safe), 0.1).best is None


def test_blocked_case_withholds_best() -> None:
    result = run((fixture(), replace(fixture("pending"), engineering_status="blocked")))
    assert result.best is None and not result.complete


@pytest.mark.parametrize(
    "key",
    [
        "basis",
        "population_identity",
        "scenario_digests",
        "schedule_digests",
        "non_reliance_notice",
    ],
)
def test_altered_basis_refused_even_if_resigned(key: str) -> None:
    c = fixture()
    assert c.expected is not None and c.receipt is not None
    data = deepcopy(dict(c.receipt))
    data[key] = (
        "wrong"
        if key not in ("scenario_digests", "schedule_digests")
        else ("wrong", "wrong")
    )
    with pytest.raises(ValueError, match="basis or identity"):
        verify_receipt(data, replace(c.expected, receipt=sign(data)))


@pytest.mark.parametrize(
    "mutation, message",
    [
        ("drop", "coverage"),
        ("swap", "identity or order"),
        ("count", "count"),
        ("probability", "probability"),
        ("headroom", "headroom"),
        ("quantile", "quantile"),
    ],
)
def test_resigned_false_receipt_refused(mutation: str, message: str) -> None:
    c = fixture()
    assert c.expected is not None and c.receipt is not None
    data = deepcopy(dict(c.receipt))
    if mutation == "drop":
        data["rows"].pop()
    elif mutation == "swap":
        data["rows"][0]["b_trial_identity"], data["rows"][1]["b_trial_identity"] = (
            data["rows"][1]["b_trial_identity"],
            data["rows"][0]["b_trial_identity"],
        )
    elif mutation == "count":
        data["counts"]["union"] = 0
    elif mutation == "probability":
        data["empirical_probabilities"]["union"] = 0.1
    elif mutation == "headroom":
        data["rows"][0]["weakest_normalized_dscr"] = 2.0
    else:
        data["weakest_normalized_dscr_quantiles"]["0.05"] = 2.0
    with pytest.raises(ValueError, match=message):
        verify_receipt(data, replace(c.expected, receipt=sign(data)))


def test_original_digest_and_missing_population_refused() -> None:
    c = fixture()
    assert c.expected is not None and c.receipt is not None
    data = deepcopy(dict(c.receipt))
    data["source"] = "altered"
    with pytest.raises(ValueError, match="digest"):
        verify_receipt(data, c.expected)
    with pytest.raises(ValueError, match="population"):
        run((c,), ids=("base", "missing"))
    with pytest.raises(ValueError, match="incomparable"):
        run((c, replace(fixture("other"), realization_basis=digest("other"))))
    with pytest.raises(ValueError, match="consolidated NPV"):
        run((replace(c, consolidated_npv_usd=None),))


def test_receipt_required_and_engineering_failure_excluded() -> None:
    c = fixture()
    with pytest.raises(ValueError, match="missing committed"):
        run((replace(c, receipt=None),))
    r = run((replace(c, engineering_status="fail", receipt=None),))
    assert r.complete and r.best is None and r.rejected == ("base",)
