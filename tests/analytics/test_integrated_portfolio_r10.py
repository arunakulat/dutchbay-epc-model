"""R10 actual canonical integration and independent operating cashflow controls."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from fractions import Fraction as F

import numpy as np
import pytest

from analytics.feasibility_report_contract.assessment_scope import (
    resolved_config_sha256,
)
from analytics.grid.capabilities.shared_bess_ledger import (
    ReserveClaim,
    SettlementTerms,
    reconcile_shared_dispatch,
)
from analytics.mc.integrated_portfolio import (
    admit_shared_operating,
    evaluate_integrated_portfolio,
    project_paired_cohort,
)
from analytics.mc.joint_population import Binding, Driver, Field, bind_population
from analytics.mc.risk_constrained_debt import Constraint, GearingAlternative
from analytics.scenario_loader import load_scenario_config
from analytics.storage_dispatch_contracts import ChronologicalDispatchInput
from tests.analytics.test_shared_bess_ledger_2021 import hourly_inputs


def actual_receipt():
    n = 8760
    data = hourly_inputs(n).model_dump()
    start = datetime(2027, 1, 1, tzinfo=timezone.utc)
    data["timestamps_utc"] = [
        (start + timedelta(hours=i)).isoformat() for i in range(n)
    ]
    data["wind_generation_mwh"] = [0.0] * n
    data["solar_generation_mwh"] = [0.0] * n
    data["charge_source"] = ["grid" if i % 2 == 0 else "none" for i in range(n)]
    inputs = ChronologicalDispatchInput.from_mapping(data)
    return reconcile_shared_dispatch(
        "external_storage",
        inputs,
        [ReserveClaim(F(1), F(1), F(1))] * n,
        SettlementTerms(
            "synthetic", "LKR", "energy_tariff", F(45), F(10), F(0), 3000, 7000
        ),
        [],
    )


def test_actual_integrated_r03_r06_and_population_projection():
    cfg = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    receipt = actual_receipt()
    digest = resolved_config_sha256(cfg)
    columns = (
        Driver("fx", "shared", "fraction", "realized", "synthetic"),
        Driver("cf", "shared", "fraction", "realized", "synthetic"),
    )
    bindings = tuple(
        Binding(
            e, digest, (("fx.annual_depr", "fx"), ("project.capacity_factor", "cf"))
        )
        for e in ("A", "B")
    )
    fields = tuple(
        Field(e, k, "fraction", lower, upper)
        for e in ("A", "B")
        for k, lower, upper in (
            ("fx.annual_depr", 0.02, 0.10),
            ("project.capacity_factor", 0.29, 0.37),
        )
    )
    pop = bind_population(
        np.asarray([[0.04, 0.33], [0.06, 0.35], [0.08, 0.31]]),
        columns,
        bindings,
        source="declared synthetic exact matrix",
    )
    cohort = project_paired_cohort(pop, "A")
    assert cohort.sampling_design == "declared_realizations"
    assert tuple(r.identity for r in cohort.rows) == tuple(
        t.identity for t in pop.trials("A")
    )
    assert tuple(r.drivers for r in cohort.rows) == tuple(
        tuple(v for _, v in t.overrides) for t in pop.trials("A")
    )
    allocations = admit_shared_operating(
        [receipt], cfg, cfg, calendar_years=[2027], declared_nonoverlap=True
    )
    assert sum(v[0].revenue_lkr for v in allocations.values()) == 394200000
    assert sum(v[0].cost_lkr for v in allocations.values()) == 219000000
    assert allocations["A"][0].revenue_lkr - allocations["A"][0].cost_lkr == -35040000
    assert allocations["B"][0].revenue_lkr - allocations["B"][0].cost_lkr == 210240000
    result = evaluate_integrated_portfolio(
        pop,
        cfg,
        cfg,
        fields,
        [receipt],
        calendar_years=[2027],
        declared_nonoverlap=True,
        alternatives=(
            GearingAlternative("lower", 0.15),
            GearingAlternative("base", 0.7),
        ),
        constraint_a=Constraint(1.3, F(1)),
        floor_b=1.3,
    )
    p = result["paired"]
    debt = result["debt_search"]
    assert result["population_identity"] == pop.identity == p["population_identity"]
    assert (
        result["entity_a_cohort_digest"] == cohort.identity() == debt["cohort_digest"]
    )
    actual = next(c for c in debt["candidates"] if c["key"] == "base")
    for a, b in zip(actual["observations"], p["rows"], strict=True):
        assert a["trial_identity"] == b["a_trial_identity"]
        assert a["minimum_dscr"] == pytest.approx(b["a_min_dscr"], abs=1e-12)
    assert p["counts"]["n"] == 3
    assert p["operating_adjustments_digests"][0] == debt["operating_adjustments_digest"]
    assert result["settlement_receipts"] == [receipt["receipt_sha256"]]
    # Admission guards: no fabricated independent sample or ambiguous cashflow allocation.
    with pytest.raises(ValueError, match="identity"):
        project_paired_cohort(replace(pop, identity="0" * 64), "A")
    with pytest.raises(ValueError, match="nonoverlap"):
        admit_shared_operating(
            [receipt], cfg, cfg, calendar_years=[2027], declared_nonoverlap=False
        )
    with pytest.raises(ValueError, match="unique"):
        admit_shared_operating(
            [receipt, receipt],
            cfg,
            cfg,
            calendar_years=[2027, 2027],
            declared_nonoverlap=True,
        )
    with pytest.raises(ValueError, match="invalid or infeasible"):
        admit_shared_operating(
            [{**receipt, "feasible": False}],
            cfg,
            cfg,
            calendar_years=[2027],
            declared_nonoverlap=True,
        )
