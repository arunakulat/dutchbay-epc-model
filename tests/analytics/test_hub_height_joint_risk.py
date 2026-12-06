"""Independent-oracle and negative-control tests for CAMP-03E joint risk.

Covers ``analytics.hub_height_joint_risk``:
- Exact canonical SHA-256 receipt verification and tamper detection
- Independent individual/union/intersection breach & headroom-quantile oracles
  (proving union breach is NOT substituted with pooled DSCR)
- Explicit COMMITTED_DEBT vs. RESIZED_DEBT refusal
- Shared WBS allocation conservation & strict zero-uncontracted-storage-revenue guard
- Engineering FAIL/BLOCKED optimum gating, risk-ceiling exclusion, and Pareto frontier
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import replace
from typing import Any

import numpy as np
import pytest

from analytics.hub_height_joint_risk import (
    DebtRegime,
    ExpectedJointRiskBinding,
    JointRiskCandidateSpec,
    SharedBessDispatchReceipt,
    canonical_receipt_sha256,
    screen_joint_risk_candidates,
    verify_joint_risk_receipt,
    verify_shared_bess_dispatch,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE


def _sha(tag: str) -> str:
    return hashlib.sha256(tag.encode("utf-8")).hexdigest()


VALUATION_BASIS = "COMMON_WACC_10PCT_2026Q4"
SHARED_REALIZATION = _sha("shared_realization_seed_42")
FLOORS = (1.15, 1.20)
WBS = _sha("shared_wbs_v1")


def _bess_receipt(
    *,
    contracted_only: bool = True,
    uncontracted_usd: float = 0.0,
    shares: tuple[tuple[str, float], ...] = (("SPV_A", 0.5), ("SPV_B", 0.5)),
    wbs: str | None = None,
) -> SharedBessDispatchReceipt:
    draft = SharedBessDispatchReceipt(
        shared_wbs_sha256=wbs or WBS,
        capital_allocation_shares=shares,
        pcs_mw=40.0,
        usable_dc_mwh=120.0,
        contracted_revenue_only=contracted_only,
        uncontracted_storage_revenue_usd=uncontracted_usd,
        soc_bounds_verified=True,
        degradation_accounted=True,
        dispatch_evidence_id="EV_BESS_DISPATCH_01",
        receipt_sha256="0" * 64,
    )
    return replace(draft, receipt_sha256=canonical_receipt_sha256(draft.to_dict()))


def _build_receipt_and_binding(
    tag: str,
    dscr_pairs: tuple[tuple[float, float], ...],
    *,
    floors: tuple[float, float] = FLOORS,
    debt_regime: str = DebtRegime.COMMITTED_DEBT.value,
) -> tuple[dict[str, Any], ExpectedJointRiskBinding]:
    trial_ids = tuple(
        (_sha(f"{tag}:a:{i}"), _sha(f"{tag}:b:{i}")) for i in range(len(dscr_pairs))
    )
    floor_a, floor_b = floors
    rows = []
    a_flags = []
    b_flags = []
    weakest = []
    for (ta, tb), (da, db) in zip(trial_ids, dscr_pairs, strict=True):
        hw = min(da / floor_a, db / floor_b)
        rows.append(
            {
                "trial_a_id": ta,
                "trial_b_id": tb,
                "dscr_a": da,
                "dscr_b": db,
                "weakest_normalized_dscr": hw,
            }
        )
        a_flags.append(da < floor_a)
        b_flags.append(db < floor_b)
        weakest.append(hw)

    n = len(dscr_pairs)
    ca = sum(a_flags)
    cb = sum(b_flags)
    cu = sum(a or b for a, b in zip(a_flags, b_flags, strict=True))
    ci = sum(a and b for a, b in zip(a_flags, b_flags, strict=True))

    body: dict[str, Any] = {
        "debt_regime": debt_regime,
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "population_sha256": _sha(f"{tag}:pop"),
        "scenario_sha256_pair": [_sha(f"{tag}:scen_a"), _sha(f"{tag}:scen_b")],
        "committed_schedule_sha256_pair": [
            _sha(f"{tag}:sched_a"),
            _sha(f"{tag}:sched_b"),
        ],
        "shared_realization_sha256": SHARED_REALIZATION,
        "spv_realization_sha256_pair": [_sha(f"{tag}:real_a"), _sha(f"{tag}:real_b")],
        "operating_adjustment_sha256_pair": [
            _sha(f"{tag}:opadj_a"),
            _sha(f"{tag}:opadj_b"),
        ],
        "paired_trials": rows,
        "counts": {"n": n, "a": ca, "b": cb, "union": cu, "intersection": ci},
        "empirical_probabilities": {
            "a": ca / n,
            "b": cb / n,
            "union": cu / n,
            "intersection": ci / n,
        },
        "weakest_normalized_dscr_quantiles": {
            str(q): float(np.quantile(np.array(weakest), q)) for q in (0.05, 0.1, 0.5)
        },
    }
    digest = canonical_receipt_sha256(body)
    body["receipt_sha256"] = digest

    binding = ExpectedJointRiskBinding(
        population_sha256=body["population_sha256"],
        scenario_sha256_pair=tuple(body["scenario_sha256_pair"]),
        committed_schedule_sha256_pair=tuple(body["committed_schedule_sha256_pair"]),
        shared_realization_sha256=SHARED_REALIZATION,
        spv_realization_sha256_pair=tuple(body["spv_realization_sha256_pair"]),
        operating_adjustment_sha256_pair=tuple(
            body["operating_adjustment_sha256_pair"]
        ),
        receipt_sha256=digest,
        paired_trial_ids=trial_ids,
        covenant_floors=floors,
        shared_wbs_sha256=WBS,
        shared_dispatch_receipt_sha256=_bess_receipt().receipt_sha256,
        debt_regime=DebtRegime.COMMITTED_DEBT,
    )
    return body, binding


BINDING = _build_receipt_and_binding(
    "base", ((1.30, 1.35), (1.28, 1.32), (1.31, 1.33), (1.29, 1.34))
)[1]


def test_independent_joint_breach_oracle_distinguishes_union_from_pooled_dscr() -> None:
    """Union breach detects single-SPV breaches that a pooled average DSCR would mask."""
    # Trial 0: SPV A breaches (1.05 < 1.15), SPV B very high (1.80) -> avg 1.425 >> floor!
    # Trial 1: SPV B breaches (1.10 < 1.20), SPV A high (1.60)
    # Trial 2: Both breach (1.00, 1.05)
    # Trial 3: Neither breaches (1.35, 1.40)
    pairs = ((1.05, 1.80), (1.60, 1.10), (1.00, 1.05), (1.35, 1.40))
    receipt, binding = _build_receipt_and_binding("pooled_mask", pairs)

    risk = verify_joint_risk_receipt(receipt, binding)
    assert risk.n == 4
    assert risk.breach_a == 2
    assert risk.breach_b == 2
    assert risk.breach_union == 3
    assert risk.breach_intersection == 1
    assert risk.union_fraction == pytest.approx(0.75)
    assert risk.intersection_fraction == pytest.approx(0.25)


def test_refuses_resized_debt_tampered_digest_and_missing_f5_notice() -> None:
    """Committed covenant verification refuses resized debt, tampering, and missing F-5."""
    pairs = ((1.30, 1.35), (1.25, 1.30))
    receipt_resized, binding = _build_receipt_and_binding(
        "resized", pairs, debt_regime=DebtRegime.RESIZED_DEBT.value
    )
    with pytest.raises(ValueError, match="committed_debt"):
        verify_joint_risk_receipt(receipt_resized, binding)

    receipt_ok, binding_ok = _build_receipt_and_binding("tamper", pairs)
    tampered = deepcopy(receipt_ok)
    tampered["paired_trials"][0]["dscr_a"] = 1.99
    with pytest.raises(ValueError, match="receipt_sha256 mismatch"):
        verify_joint_risk_receipt(tampered, binding_ok)

    no_f5 = deepcopy(receipt_ok)
    no_f5["non_reliance_notice"] = "cleared"
    with pytest.raises(ValueError, match="F5_NON_RELIANCE_NOTICE"):
        verify_joint_risk_receipt(no_f5, binding_ok)


def _verify(receipt: SharedBessDispatchReceipt) -> None:
    """Verify against a binding that carries this receipt's own digest."""
    verify_shared_bess_dispatch(
        receipt, replace(BINDING, shared_dispatch_receipt_sha256=receipt.receipt_sha256)
    )


def test_shared_bess_refuses_uncontracted_revenue_and_bad_allocations() -> None:
    """Strict enforcement of zero uncontracted storage revenue and unit WBS allocation."""
    _verify(_bess_receipt())

    with pytest.raises(ValueError, match="uncontracted storage revenue is prohibited"):
        _verify(_bess_receipt(contracted_only=False))

    with pytest.raises(
        ValueError, match="uncontracted_storage_revenue_usd must be zero"
    ):
        _verify(_bess_receipt(uncontracted_usd=100_000.0))

    with pytest.raises(ValueError, match="must sum to 1.0"):
        _verify(_bess_receipt(shares=(("SPV_A", 0.6), ("SPV_B", 0.6))))


def test_screen_pareto_frontier_ceiling_and_blocked_optimum_gating() -> None:
    """Pareto selects nondominated (NPV, union) set; BLOCKED withholds best."""
    # C_BASE: union = 0.0 (0/4), NPV = 10M
    r_base, b_base = _build_receipt_and_binding(
        "base", ((1.30, 1.35), (1.28, 1.32), (1.31, 1.33), (1.29, 1.34))
    )
    # C_TALL: union = 0.25 (1/4), NPV = 15M (tradeoff: higher NPV, slightly higher risk)
    r_tall, b_tall = _build_receipt_and_binding(
        "tall", ((1.10, 1.35), (1.28, 1.32), (1.31, 1.33), (1.29, 1.34))
    )
    # C_RISKY: union = 0.75 (3/4 > 0.50 ceiling), NPV = 20M -> rejected by ceiling
    r_risky, b_risky = _build_receipt_and_binding(
        "risky", ((1.05, 1.35), (1.30, 1.10), (1.05, 1.10), (1.30, 1.35))
    )

    c_base = JointRiskCandidateSpec(
        candidate_id="C_BASE",
        valuation_basis=VALUATION_BASIS,
        shared_realization_sha256=SHARED_REALIZATION,
        engineering_status="pass",
        engineering_evidence_id="EV_BASE",
        consolidated_npv_usd=10_000_000.0,
        npv_evidence_id="EV_NPV_BASE",
        expected_binding=b_base,
        receipt=r_base,
        shared_bess_receipt=_bess_receipt(),
    )
    c_tall = JointRiskCandidateSpec(
        candidate_id="C_TALL",
        valuation_basis=VALUATION_BASIS,
        shared_realization_sha256=SHARED_REALIZATION,
        engineering_status="pass",
        engineering_evidence_id="EV_TALL",
        consolidated_npv_usd=15_000_000.0,
        npv_evidence_id="EV_NPV_TALL",
        expected_binding=b_tall,
        receipt=r_tall,
        shared_bess_receipt=_bess_receipt(),
    )
    c_risky = JointRiskCandidateSpec(
        candidate_id="C_RISKY",
        valuation_basis=VALUATION_BASIS,
        shared_realization_sha256=SHARED_REALIZATION,
        engineering_status="pass",
        engineering_evidence_id="EV_RISKY",
        consolidated_npv_usd=20_000_000.0,
        npv_evidence_id="EV_NPV_RISKY",
        expected_binding=b_risky,
        receipt=r_risky,
        shared_bess_receipt=_bess_receipt(),
    )
    c_blocked = JointRiskCandidateSpec(
        candidate_id="C_BLOCKED",
        valuation_basis=VALUATION_BASIS,
        shared_realization_sha256=SHARED_REALIZATION,
        engineering_status="blocked",
        engineering_evidence_id="EV_BLOCKED",
    )

    complete_report = screen_joint_risk_candidates(
        candidates=(c_base, c_tall, c_risky),
        expected_candidates=("C_BASE", "C_TALL", "C_RISKY"),
        valuation_basis=VALUATION_BASIS,
        shared_realization_sha256=SHARED_REALIZATION,
        trial_count=4,
        covenant_floors=FLOORS,
        max_union_fraction=0.50,
    )
    assert complete_report.complete is True
    assert complete_report.rejected == ("C_RISKY",)
    assert complete_report.frontier == ("C_TALL", "C_BASE")
    assert complete_report.best == "C_TALL"
    assert complete_report.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert complete_report.finance_eligible is False

    blocked_report = screen_joint_risk_candidates(
        candidates=(c_base, c_tall, c_blocked),
        expected_candidates=("C_BASE", "C_TALL", "C_BLOCKED"),
        valuation_basis=VALUATION_BASIS,
        shared_realization_sha256=SHARED_REALIZATION,
        trial_count=4,
        covenant_floors=FLOORS,
        max_union_fraction=0.50,
    )
    assert blocked_report.complete is False
    assert blocked_report.best is None
    assert blocked_report.blocked == ("C_BLOCKED",)

    # Deterministic JSON round-trip
    payload = json.loads(json.dumps(blocked_report.to_dict()))
    assert payload["best"] is None
    assert payload["evidence_grade"] == "SCREENING_ONLY"

    # Heterogeneous valuation basis refused
    with pytest.raises(ValueError, match="incomparable valuation_basis"):
        screen_joint_risk_candidates(
            candidates=(c_base, replace(c_tall, valuation_basis="OTHER_WACC")),
            expected_candidates=("C_BASE", "C_TALL"),
            valuation_basis=VALUATION_BASIS,
            shared_realization_sha256=SHARED_REALIZATION,
            trial_count=4,
            covenant_floors=FLOORS,
            max_union_fraction=0.50,
        )


def test_shared_bess_refuses_mismatched_wbs_digest_and_forged_receipt() -> None:
    """A well-formed receipt must match the independently bound WBS and digest."""
    with pytest.raises(ValueError, match="shared_wbs_sha256 mismatch"):
        verify_shared_bess_dispatch(_bess_receipt(wbs=_sha("unrelated_wbs")), BINDING)

    forged = replace(_bess_receipt(), pcs_mw=41.0)
    with pytest.raises(ValueError, match="dispatch receipt_sha256 mismatch"):
        verify_shared_bess_dispatch(forged, BINDING)

    restamped = replace(_bess_receipt(), receipt_sha256=_sha("some other digest"))
    with pytest.raises(ValueError, match="dispatch receipt_sha256 mismatch"):
        verify_shared_bess_dispatch(restamped, BINDING)
