"""Canonical joint Monte Carlo risk, committed-schedule & shared BESS consumer (CAMP-03E).

Promotes research reference #2083 into a production-facing, typed, fail-loud
consumer of paired SPV joint-population and committed-debt-schedule receipts,
while remaining 100% path-disjoint from upstream producer drafts (#2038–#2057).

Key invariants:
1. Independently bound SHA-256 identities for population, SPV scenarios, paired
   trials, committed debt schedules, shared/SPV realizations, and operating
   adjustments — verified against the canonical serialized receipt digest.
2. Explicit distinction between ``COMMITTED_DEBT`` and ``RESIZED_DEBT``;
   committed covenant verification refuses resized-debt receipts.
3. Calculates individual, union, and intersection covenant-breach probabilities
   via :func:`analytics.core.covenant_breach.prob_breach` and weakest normalized
   DSCR headroom quantiles — never substituting a pooled DSCR.
4. Enforces shared-WBS capital allocation conservation and constrained BESS
   dispatch boundaries with strict refusal of uncontracted storage revenue.
5. Ranks comparable feasible candidates on a common consolidated NPV valuation
   basis against joint union breach risk via
   :func:`analytics.sensitivity.optimizer.pareto_frontier`, preserving
   ``F5_NON_RELIANCE_NOTICE`` and engineering ``FAIL``/``BLOCKED`` gating.

All outputs remain ``SCREENING_ONLY`` and finance-ineligible.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from math import isclose, isfinite
from typing import Any, Literal

import numpy as np

from analytics.core.covenant_breach import prob_breach
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.sensitivity.optimizer import ObjectiveSpec, ParetoPoint, pareto_frontier


class DebtRegime(str, Enum):
    """Explicit debt sizing regime separating committed vs. resized debt."""

    COMMITTED_DEBT = "committed_debt"
    RESIZED_DEBT = "resized_debt"


@dataclass(frozen=True)
class SharedBessDispatchReceipt:
    """Constrained shared-infrastructure & BESS dispatch validation record."""

    shared_wbs_sha256: str
    capital_allocation_shares: tuple[tuple[str, float], ...]
    pcs_mw: float
    usable_dc_mwh: float
    contracted_revenue_only: bool
    uncontracted_storage_revenue_usd: float
    soc_bounds_verified: bool
    degradation_accounted: bool
    dispatch_evidence_id: str
    receipt_sha256: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "shared_wbs_sha256": self.shared_wbs_sha256,
            "capital_allocation_shares": [
                {"owner_id": owner, "share": share}
                for owner, share in self.capital_allocation_shares
            ],
            "pcs_mw": self.pcs_mw,
            "usable_dc_mwh": self.usable_dc_mwh,
            "contracted_revenue_only": self.contracted_revenue_only,
            "uncontracted_storage_revenue_usd": self.uncontracted_storage_revenue_usd,
            "soc_bounds_verified": self.soc_bounds_verified,
            "degradation_accounted": self.degradation_accounted,
            "dispatch_evidence_id": self.dispatch_evidence_id,
            "receipt_sha256": self.receipt_sha256,
        }


@dataclass(frozen=True)
class ExpectedJointRiskBinding:
    """Independently bound identities for one candidate's paired MC evaluation."""

    population_sha256: str
    scenario_sha256_pair: tuple[str, str]
    committed_schedule_sha256_pair: tuple[str, str]
    shared_realization_sha256: str
    spv_realization_sha256_pair: tuple[str, str]
    operating_adjustment_sha256_pair: tuple[str, str]
    receipt_sha256: str
    paired_trial_ids: tuple[tuple[str, str], ...]
    covenant_floors: tuple[float, float]
    shared_wbs_sha256: str
    shared_dispatch_receipt_sha256: str
    debt_regime: DebtRegime = DebtRegime.COMMITTED_DEBT


@dataclass(frozen=True)
class JointRiskCandidateSpec:
    """One candidate entering the joint-risk & shared-BESS screening gate."""

    candidate_id: str
    valuation_basis: str
    shared_realization_sha256: str
    engineering_status: Literal["pass", "fail", "blocked"]
    engineering_evidence_id: str
    consolidated_npv_usd: float | None = None
    npv_evidence_id: str | None = None
    expected_binding: ExpectedJointRiskBinding | None = None
    receipt: Mapping[str, Any] | None = None
    shared_bess_receipt: SharedBessDispatchReceipt | None = None


@dataclass(frozen=True)
class JointCovenantRisk:
    """Verified individual, union, and intersection covenant-breach counts."""

    n: int
    breach_a: int
    breach_b: int
    breach_union: int
    breach_intersection: int
    weakest_headroom_quantiles: tuple[tuple[str, float], ...]

    @property
    def prob_a(self) -> float:
        """Empirical individual breach probability for SPV A."""
        return self.breach_a / self.n

    @property
    def prob_b(self) -> float:
        """Empirical individual breach probability for SPV B."""
        return self.breach_b / self.n

    @property
    def union_fraction(self) -> float:
        """Empirical joint union breach probability P(A or B)."""
        return self.breach_union / self.n

    @property
    def intersection_fraction(self) -> float:
        """Empirical joint intersection breach probability P(A and B)."""
        return self.breach_intersection / self.n

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "n": self.n,
            "breach_a": self.breach_a,
            "breach_b": self.breach_b,
            "breach_union": self.breach_union,
            "breach_intersection": self.breach_intersection,
            "prob_a": self.prob_a,
            "prob_b": self.prob_b,
            "union_fraction": self.union_fraction,
            "intersection_fraction": self.intersection_fraction,
            "weakest_headroom_quantiles": dict(self.weakest_headroom_quantiles),
        }


@dataclass(frozen=True)
class JointRiskCandidateScore:
    """Verified consolidated NPV and joint covenant-risk score for one candidate."""

    candidate_id: str
    consolidated_npv_usd: float
    risk: JointCovenantRisk
    receipt_sha256: str
    shared_wbs_sha256: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "candidate_id": self.candidate_id,
            "consolidated_npv_usd": self.consolidated_npv_usd,
            "receipt_sha256": self.receipt_sha256,
            "shared_wbs_sha256": self.shared_wbs_sha256,
            "risk": self.risk.to_dict(),
        }


@dataclass(frozen=True)
class JointRiskScreeningReport:
    """Common-basis consolidated NPV vs. joint covenant-breach Pareto screen."""

    valuation_basis: str
    shared_realization_sha256: str
    scores: tuple[JointRiskCandidateScore, ...]
    rejected: tuple[str, ...]
    blocked: tuple[str, ...]
    frontier: tuple[str, ...]
    best: str | None
    complete: bool
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    finance_eligible: bool = False
    evidence_grade: str = "SCREENING_ONLY"

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "valuation_basis": self.valuation_basis,
            "shared_realization_sha256": self.shared_realization_sha256,
            "scores": [s.to_dict() for s in self.scores],
            "rejected": list(self.rejected),
            "blocked": list(self.blocked),
            "frontier": list(self.frontier),
            "best": self.best,
            "complete": self.complete,
            "non_reliance_notice": self.non_reliance_notice,
            "finance_eligible": self.finance_eligible,
            "evidence_grade": self.evidence_grade,
        }


def _require_id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing {label}")
    return value


def _require_digest(value: Any, label: str = "digest") -> str:
    text = _require_id(value, label)
    if len(text) != 64 or any(c not in "0123456789abcdef" for c in text):
        raise ValueError(f"invalid SHA-256 {label}")
    return text


def _require_number(value: Any, label: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
    ):
        raise ValueError(f"invalid {label}")
    return float(value)


def _require_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"missing {label}")
    return value


def _require_close(value: Any, expected: float, label: str) -> None:
    if not isclose(
        _require_number(value, label), expected, rel_tol=1e-10, abs_tol=1e-12
    ):
        raise ValueError(f"{label} mismatch")


def canonical_receipt_sha256(body: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 digest of a receipt body (excluding receipt_sha256)."""
    payload = {k: v for k, v in body.items() if k != "receipt_sha256"}
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verify_shared_bess_dispatch(
    receipt: SharedBessDispatchReceipt, expected: ExpectedJointRiskBinding
) -> None:
    """Validate shared WBS allocation conservation and constrained BESS boundaries.

    Explicitly enforces zero uncontracted storage revenue and verified SoC /
    degradation constraints. The receipt's ``shared_wbs_sha256`` must equal the
    independently bound ``expected.shared_wbs_sha256``, and its own canonical
    digest must equal both its stated and the bound dispatch-receipt digest.
    """
    _require_digest(receipt.shared_wbs_sha256, "shared_wbs_sha256")
    _require_digest(expected.shared_wbs_sha256, "expected shared_wbs_sha256")
    if receipt.shared_wbs_sha256 != expected.shared_wbs_sha256:
        raise ValueError("shared_wbs_sha256 mismatch")
    _require_digest(receipt.receipt_sha256, "dispatch receipt_sha256")
    _require_digest(
        expected.shared_dispatch_receipt_sha256, "expected dispatch receipt_sha256"
    )
    if (
        receipt.receipt_sha256 != expected.shared_dispatch_receipt_sha256
        or receipt.receipt_sha256 != canonical_receipt_sha256(receipt.to_dict())
    ):
        raise ValueError("dispatch receipt_sha256 mismatch")
    _require_id(receipt.dispatch_evidence_id, "dispatch_evidence_id")
    if _require_number(receipt.pcs_mw, "pcs_mw") <= 0.0:
        raise ValueError("pcs_mw must be strictly positive")
    if _require_number(receipt.usable_dc_mwh, "usable_dc_mwh") <= 0.0:
        raise ValueError("usable_dc_mwh must be strictly positive")
    if receipt.contracted_revenue_only is not True:
        raise ValueError("uncontracted storage revenue is prohibited")
    if not isclose(
        _require_number(
            receipt.uncontracted_storage_revenue_usd, "uncontracted_storage_revenue_usd"
        ),
        0.0,
        abs_tol=1e-12,
    ):
        raise ValueError("uncontracted_storage_revenue_usd must be zero")
    if receipt.soc_bounds_verified is not True:
        raise ValueError("BESS SoC bounds must be verified")
    if receipt.degradation_accounted is not True:
        raise ValueError("BESS degradation must be explicitly accounted")
    if not receipt.capital_allocation_shares:
        raise ValueError("capital_allocation_shares must be non-empty")

    seen_owners: set[str] = set()
    total_share = 0.0
    for owner_id, share in receipt.capital_allocation_shares:
        _require_id(owner_id, "capital_allocation owner_id")
        if owner_id in seen_owners:
            raise ValueError(f"duplicate capital allocation owner: {owner_id!r}")
        s = _require_number(share, "capital_allocation share")
        if not 0.0 < s <= 1.0:
            raise ValueError(f"invalid capital allocation share for {owner_id!r}")
        seen_owners.add(owner_id)
        total_share += s
    if not isclose(total_share, 1.0, rel_tol=1e-10, abs_tol=1e-10):
        raise ValueError(
            f"shared WBS capital_allocation_shares must sum to 1.0; got {total_share}"
        )


def verify_joint_risk_receipt(
    receipt: Mapping[str, Any], expected: ExpectedJointRiskBinding
) -> JointCovenantRisk:
    """Verify a serialized paired-trial committed-debt receipt against bound identities.

    Refuses resized debt, digest mismatches, missing F-5 notice, duplicate or
    reordered trials, and recomputes individual, union, and intersection breach
    counts via :func:`analytics.core.covenant_breach.prob_breach`. Headroom
    quantiles are recomputed with NumPy's default ``linear`` interpolation
    method; a receipt produced with any other quantile method will be refused.
    """
    if expected.debt_regime is not DebtRegime.COMMITTED_DEBT:
        raise ValueError(
            "committed covenant verification requires COMMITTED_DEBT regime"
        )
    if receipt.get("debt_regime") != DebtRegime.COMMITTED_DEBT.value:
        raise ValueError(
            "receipt debt_regime must be committed_debt (not resized_debt)"
        )
    if receipt.get("non_reliance_notice") != F5_NON_RELIANCE_NOTICE:
        raise ValueError("receipt missing canonical F5_NON_RELIANCE_NOTICE")

    for label, digest in (
        ("population_sha256", expected.population_sha256),
        ("receipt_sha256", expected.receipt_sha256),
        ("shared_realization_sha256", expected.shared_realization_sha256),
        ("scenario_a_sha256", expected.scenario_sha256_pair[0]),
        ("scenario_b_sha256", expected.scenario_sha256_pair[1]),
        ("schedule_a_sha256", expected.committed_schedule_sha256_pair[0]),
        ("schedule_b_sha256", expected.committed_schedule_sha256_pair[1]),
        ("spv_realization_a_sha256", expected.spv_realization_sha256_pair[0]),
        ("spv_realization_b_sha256", expected.spv_realization_sha256_pair[1]),
        ("operating_adjustment_a_sha256", expected.operating_adjustment_sha256_pair[0]),
        ("operating_adjustment_b_sha256", expected.operating_adjustment_sha256_pair[1]),
    ):
        _require_digest(digest, label)

    if (
        len(expected.covenant_floors) != 2
        or not all(
            _require_number(f, "covenant floor") > 0.0 for f in expected.covenant_floors
        )
        or not expected.paired_trial_ids
        or any(len(pair) != 2 for pair in expected.paired_trial_ids)
    ):
        raise ValueError("invalid expected paired trial identities or covenant floors")

    flat_ids = tuple(
        _require_digest(tid, "trial_id")
        for pair in expected.paired_trial_ids
        for tid in pair
    )
    if len(set(flat_ids)) != len(flat_ids):
        raise ValueError("duplicate expected trial identity")

    actual_hash = _require_digest(
        receipt.get("receipt_sha256"), "receipt.receipt_sha256"
    )
    computed_hash = canonical_receipt_sha256(receipt)
    if actual_hash != expected.receipt_sha256 or actual_hash != computed_hash:
        raise ValueError("receipt_sha256 mismatch")

    if receipt.get("population_sha256") != expected.population_sha256:
        raise ValueError("population_sha256 mismatch")
    if tuple(receipt.get("scenario_sha256_pair", ())) != expected.scenario_sha256_pair:
        raise ValueError("scenario_sha256_pair mismatch")
    if (
        tuple(receipt.get("committed_schedule_sha256_pair", ()))
        != expected.committed_schedule_sha256_pair
    ):
        raise ValueError("committed_schedule_sha256_pair mismatch")
    if receipt.get("shared_realization_sha256") != expected.shared_realization_sha256:
        raise ValueError("shared_realization_sha256 mismatch")
    if (
        tuple(receipt.get("spv_realization_sha256_pair", ()))
        != expected.spv_realization_sha256_pair
    ):
        raise ValueError("spv_realization_sha256_pair mismatch")
    if (
        tuple(receipt.get("operating_adjustment_sha256_pair", ()))
        != expected.operating_adjustment_sha256_pair
    ):
        raise ValueError("operating_adjustment_sha256_pair mismatch")

    rows = receipt.get("paired_trials")
    if not isinstance(rows, (list, tuple)) or len(rows) != len(
        expected.paired_trial_ids
    ):
        raise ValueError("paired_trials coverage mismatch")

    floor_a, floor_b = expected.covenant_floors
    xs: list[float] = []
    ys: list[float] = []
    for row_raw, exp_pair in zip(rows, expected.paired_trial_ids, strict=True):
        row = _require_mapping(row_raw, "paired trial row")
        if (row.get("trial_a_id"), row.get("trial_b_id")) != exp_pair:
            raise ValueError("paired trial identity or order mismatch")
        dscr_a = _require_number(row.get("dscr_a"), "dscr_a")
        dscr_b = _require_number(row.get("dscr_b"), "dscr_b")
        headroom = min(dscr_a / floor_a, dscr_b / floor_b)
        _require_close(
            row.get("weakest_normalized_dscr"), headroom, "normalized headroom"
        )
        xs.append(dscr_a)
        ys.append(dscr_b)

    # Canonical individual, union, and intersection breach calculation (never pooled DSCR)
    a_flags = tuple(bool(prob_breach(np.array([v]), floor_a)) for v in xs)
    b_flags = tuple(bool(prob_breach(np.array([v]), floor_b)) for v in ys)
    breach_a = sum(a_flags)
    breach_b = sum(b_flags)
    breach_union = sum(a or b for a, b in zip(a_flags, b_flags, strict=True))
    breach_inter = sum(a and b for a, b in zip(a_flags, b_flags, strict=True))
    n = len(rows)

    counts = _require_mapping(receipt.get("counts"), "counts")
    probs = _require_mapping(
        receipt.get("empirical_probabilities"), "empirical_probabilities"
    )
    for key, val in (
        ("n", n),
        ("a", breach_a),
        ("b", breach_b),
        ("union", breach_union),
        ("intersection", breach_inter),
    ):
        if type(counts.get(key)) is not int or counts[key] != val:
            raise ValueError(f"paired count mismatch for {key!r}")
        if key != "n":
            _require_close(probs.get(key), val / n, f"empirical probability {key!r}")

    weakest = np.minimum(np.array(xs) / floor_a, np.array(ys) / floor_b)
    quantiles_raw = _require_mapping(
        receipt.get("weakest_normalized_dscr_quantiles"),
        "weakest_normalized_dscr_quantiles",
    )
    verified_quantiles: list[tuple[str, float]] = []
    for q in (0.05, 0.1, 0.5):
        q_val = float(np.quantile(weakest, q))
        _require_close(quantiles_raw.get(str(q)), q_val, f"headroom quantile {q}")
        verified_quantiles.append((str(q), q_val))

    return JointCovenantRisk(
        n=n,
        breach_a=breach_a,
        breach_b=breach_b,
        breach_union=breach_union,
        breach_intersection=breach_inter,
        weakest_headroom_quantiles=tuple(verified_quantiles),
    )


def screen_joint_risk_candidates(
    *,
    candidates: tuple[JointRiskCandidateSpec, ...],
    expected_candidates: tuple[str, ...],
    valuation_basis: str,
    shared_realization_sha256: str,
    trial_count: int,
    covenant_floors: tuple[float, float],
    max_union_fraction: float,
) -> JointRiskScreeningReport:
    """Screen a finite candidate set on consolidated NPV vs. joint covenant union risk.

    Engineering ``FAIL`` excludes a candidate; any ``BLOCKED`` candidate withholds
    optimum designation (``best = None``, ``complete = False``).
    """
    _require_id(valuation_basis, "valuation_basis")
    _require_digest(shared_realization_sha256, "shared_realization_sha256")
    ids = tuple(_require_id(c.candidate_id, "candidate_id") for c in candidates)
    if (
        not expected_candidates
        or len(set(expected_candidates)) != len(expected_candidates)
        or len(set(ids)) != len(ids)
        or set(ids) != set(expected_candidates)
    ):
        raise ValueError("incomplete or duplicate candidate population")
    if type(trial_count) is not int or trial_count <= 0:
        raise ValueError("invalid trial_count")
    if len(covenant_floors) != 2 or not all(
        _require_number(f, "covenant_floor") > 0.0 for f in covenant_floors
    ):
        raise ValueError("invalid covenant_floors")
    if not 0.0 <= _require_number(max_union_fraction, "max_union_fraction") <= 1.0:
        raise ValueError("invalid max_union_fraction")

    scores: list[JointRiskCandidateScore] = []
    rejected: list[str] = []
    blocked: list[str] = []

    for c in sorted(candidates, key=lambda item: item.candidate_id):
        if (c.valuation_basis, c.shared_realization_sha256) != (
            valuation_basis,
            shared_realization_sha256,
        ):
            raise ValueError(
                "incomparable valuation_basis or shared_realization_sha256"
            )
        _require_id(c.engineering_evidence_id, "engineering_evidence_id")
        if c.engineering_status == "fail":
            rejected.append(c.candidate_id)
            continue
        if c.engineering_status == "blocked":
            blocked.append(c.candidate_id)
            continue
        if c.engineering_status != "pass":
            raise ValueError("invalid engineering_status")

        if c.expected_binding is None or c.receipt is None:
            raise ValueError(
                "missing committed paired-risk receipt or expected binding"
            )
        if c.shared_bess_receipt is None:
            raise ValueError("missing shared BESS dispatch receipt")
        if (
            len(c.expected_binding.paired_trial_ids) != trial_count
            or c.expected_binding.covenant_floors != covenant_floors
            or c.expected_binding.shared_realization_sha256 != shared_realization_sha256
        ):
            raise ValueError(
                "incomparable trial coverage, floors, or shared realization"
            )

        verify_shared_bess_dispatch(c.shared_bess_receipt, c.expected_binding)
        risk = verify_joint_risk_receipt(c.receipt, c.expected_binding)
        npv = _require_number(c.consolidated_npv_usd, "consolidated_npv_usd")
        _require_id(c.npv_evidence_id, "npv_evidence_id")

        score = JointRiskCandidateScore(
            candidate_id=c.candidate_id,
            consolidated_npv_usd=npv,
            risk=risk,
            receipt_sha256=c.expected_binding.receipt_sha256,
            shared_wbs_sha256=c.shared_bess_receipt.shared_wbs_sha256,
        )
        scores.append(score)
        if risk.union_fraction > max_union_fraction:
            rejected.append(c.candidate_id)

    eligible = [s for s in scores if s.candidate_id not in rejected]
    points = [
        ParetoPoint(
            s.candidate_id,
            {},
            {"npv": s.consolidated_npv_usd, "union": s.risk.union_fraction},
            {},
        )
        for s in eligible
    ]
    frontier = pareto_frontier(
        points, (ObjectiveSpec("npv", "max"), ObjectiveSpec("union", "min"))
    )
    ordered_frontier = tuple(
        p.label
        for p in sorted(
            frontier,
            key=lambda p: (-p.objectives["npv"], p.objectives["union"], p.label),
        )
    )
    complete = len(blocked) == 0
    return JointRiskScreeningReport(
        valuation_basis=valuation_basis,
        shared_realization_sha256=shared_realization_sha256,
        scores=tuple(scores),
        rejected=tuple(sorted(rejected)),
        blocked=tuple(sorted(blocked)),
        frontier=ordered_frontier,
        best=ordered_frontier[0] if ordered_frontier and complete else None,
        complete=complete,
        non_reliance_notice=F5_NON_RELIANCE_NOTICE,
        finance_eligible=False,
        evidence_grade="SCREENING_ONLY",
    )


__all__ = [
    "DebtRegime",
    "ExpectedJointRiskBinding",
    "JointCovenantRisk",
    "JointRiskCandidateScore",
    "JointRiskCandidateSpec",
    "JointRiskScreeningReport",
    "SharedBessDispatchReceipt",
    "canonical_receipt_sha256",
    "screen_joint_risk_candidates",
    "verify_joint_risk_receipt",
    "verify_shared_bess_dispatch",
]
