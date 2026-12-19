"""Scenario deletion planning (#2541)."""

from analytics.scenario_lifecycle import plan_scenario_deletion

LENDER = "dutchbay_lendercase_2025Q4.yaml"
INTEGRATED = "dutchbay_blue_whale_integrated_wind_bess_2026.yaml"


def test_plan_skips_protected_scenarios():
    stale = "dutchbay_optimistic_2025Q4.yaml"
    plan = plan_scenario_deletion([LENDER, INTEGRATED, "example_a.yaml", stale])
    assert LENDER in plan.protected_skip
    assert INTEGRATED in plan.protected_skip
    assert "example_a.yaml" in plan.protected_skip
    assert plan.scenario_files == (stale,)


def test_plan_emits_approval_token():
    plan = plan_scenario_deletion(["dutchbay_optimistic_2025Q4.yaml"])
    assert plan.approval_token.startswith("DELETE-")
    assert len(plan.approval_token) > len("DELETE-")
