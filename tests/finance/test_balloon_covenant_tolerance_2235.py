"""Synthetic plan-level regression for the structural balloon covenant (#2235).

Inject only the debt-layer output to control the exact USD boundary. The real
planner, funding and balloon resolution run; no authored project is evaluated.
"""

from typing import Any

import pytest

from analytics.core.metrics import calculate_scenario_kpis
from finance.debt import plan


@pytest.mark.parametrize(
    ("balloon", "cap", "expected", "payment"),
    [
        (0.0, 0.0, False, 0.0),
        (0.5, 0.0, False, 0.0),
        (1.0, 0.0, False, 0.0),
        (1.0, 0.005, False, 0.0),
        (1.01, 0.0, True, 1.01),
        (1.01, 0.01, True, 1.01),
        (2.0, 0.02, False, 2.0),
        (2.0, 0.019, True, 2.0),
        (2.0, 0.021, False, 2.0),
    ],
)
def test_structural_covenant_boundary(
    monkeypatch: pytest.MonkeyPatch,
    balloon: float,
    cap: float,
    expected: bool,
    payment: float,
) -> None:
    # USD 80 funded + USD 20 IDC = USD 100 amortizing principal.
    # A zero rate and sufficient post-maturity CFADS clear every material balloon.
    core: dict[str, Any] = {
        "balloon_remaining": balloon,
        "principal_after_idc": {"usd": 100.0},
        "idc_by_tranche": {"usd": 20.0},
        "debt_total": 80.0,
        "total_idc_capitalized": 20.0,
        "timeline_periods": 2,
        "construction_periods": 0,
        "debt_service_total": [100.0 - balloon, 0.0],
        "interest_total": [0.0, 0.0],
        "debt_outstanding": [100.0, balloon],
        "senior_fee_usd": [0.0, 0.0],
        "cfads_extended": [120.0, 10.0],
        "avg_debt_rate": 0.0,
        "audit_status": "SYNTHETIC",
        "dscr_series": [None, None],
    }
    monkeypatch.setattr(plan, "apply_debt_layer", lambda **kwargs: core)
    config = {
        "capex": {"usd_total": 100.0},
        "Financing_Terms": {"balloon_treatment": "cash_sweep", "dsra_months": 0},
        "constraints": {"max_balloon_pct": cap},
    }
    result = plan.plan_debt(annual_rows=[], config=config)
    assert result["balloon_covenant_breach"] is expected
    assert result["balloon_remaining"] == balloon
    assert result["balloon_pct"] == pytest.approx(balloon / 100.0)
    assert result["max_balloon_pct"] == cap
    assert result["balloon_resolution"] == pytest.approx([0.0, payment])
    assert result["balloon_residual"] == 0.0
    assert result["balloon_interest"] == [0.0, 0.0]
    assert result["debt_total"] == 80.0
    assert result["principal_by_tranche"] == {"usd": 100.0}
    assert result["total_idc"] == 20.0
    assert result["debt_service_total"] == [100.0 - balloon, 0.0]
    assert result["audit_status"] == "SYNTHETIC"
    assert result["funding"]["sources_and_uses"]["balanced"] is True
    kpis = calculate_scenario_kpis(discount_rate=0.1, debt_result=result)
    assert kpis["balloon_covenant_breach"] == float(expected)
    assert kpis["balloon_pct"] == pytest.approx(balloon / 100.0)
    assert kpis["balloon_residual"] == 0.0
