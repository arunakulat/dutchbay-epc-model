"""Seeded population reproducibility through the live gateway, with explicit scope."""

from __future__ import annotations

from analytics.bess_synthetic_assessment import assess_synthetic_bess
from tests.finance.test_bess_synthetic_integration import ROOT, inputs


def test_seeded_risk_repeats_and_alternatives_remain_distinct() -> None:
    _, spec = inputs()
    spec = spec.model_copy(update={"trials": 2})
    first, _ = assess_synthetic_bess(spec, ROOT)
    second, _ = assess_synthetic_bess(spec, ROOT)
    assert first["risk"] == second["risk"]
    assert first["risk"]["trial_count"] == 2
    assert first["risk"]["revenue_q05_lkr"] <= first["risk"]["revenue_q50_lkr"]
    sensitivity = {
        row["policy_id"]: row["total_revenue_lkr"]
        for row in first["policy_sensitivity"]
    }
    assert (
        sensitivity["ceb_2025_synthetic_inside"]
        >= sensitivity["ceb_2025_synthetic_outside"]
    )
    assert (
        sensitivity["nso_2026_synthetic_esa"]
        >= sensitivity["nso_2026_synthetic_fixed85"]
    )
