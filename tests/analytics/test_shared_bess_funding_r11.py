"""Source-independent funded portfolio and native dated-settlement oracles."""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction as F

import numpy as np
import pytest

from analytics.feasibility_report_contract.assessment_scope import (
    resolved_config_sha256,
)
from analytics.grid.capabilities.shared_bess_ledger import (
    ExternalEvent,
    ReserveClaim,
    SettlementTerms,
    reconcile_shared_dispatch,
)
from analytics.mc.integrated_portfolio import (
    admit_shared_operating,
    evaluate_integrated_portfolio,
)
from analytics.mc.joint_population import Binding, Driver, Field, bind_population
from analytics.mc.risk_constrained_debt import (
    Constraint,
    GearingAlternative,
    NativeAlternative,
)
from analytics.scenario_loader import load_scenario_config
from analytics.storage_dispatch_contracts import ChronologicalDispatchInput
from finance.debt.committed_schedule import (
    NativeCalendarPeriod,
    NativeEventKey,
    NativeFinancingSchedule,
    NativePayment,
    NativeTranche,
)
from finance.shared_bess_funding import (
    SettlementFX,
    SharedCapitalPlan,
    allocate_capital,
    canonical_funding_delta,
)
from tests.analytics.test_shared_bess_ledger_2021 import hourly_inputs


def config():
    c = load_scenario_config("scenarios/good_unit_test.yaml")
    c["project"]["cod_year"] = 2027
    c["project"]["capacity_factor"] = 0.4
    c["project"].pop("capacity_factor_pct")
    return c


def plan():
    close = SettlementFX(date(2025, 1, 1), F(300), "synthetic close quote")
    return SharedCapitalPlan(
        "shared",
        close,
        (
            ExternalEvent(
                "shared",
                "synthetic",
                "capex-usd",
                close.day,
                "USD",
                "capex",
                100000000,
                4000,
                6000,
            ),
            ExternalEvent(
                "shared",
                "synthetic",
                "capex-lkr",
                close.day,
                "LKR",
                "capex",
                3000000000,
                4000,
                6000,
            ),
        ),
        "synthetic capital and common tax life",
        True,
        20,
    )


def usd_receipt():
    n = 8760
    data = hourly_inputs(n).model_dump()
    start = datetime(2027, 1, 1, tzinfo=timezone.utc)
    data["timestamps_utc"] = [
        (start + timedelta(hours=i)).isoformat() for i in range(n)
    ]
    data["wind_generation_mwh"] = [0.0] * n
    data["solar_generation_mwh"] = [0.0] * n
    data["charge_source"] = ["grid" if i % 2 == 0 else "none" for i in range(n)]
    return reconcile_shared_dispatch(
        "shared",
        ChronologicalDispatchInput.from_mapping(data),
        [ReserveClaim(F(1), F(1), F(1))] * n,
        SettlementTerms(
            "synthetic", "USD", "energy_tariff", F(15, 100), F(3, 100), F(0), 3000, 7000
        ),
        [
            ExternalEvent(
                "shared",
                "synthetic",
                "opex-lkr",
                date(2027, 6, 1),
                "LKR",
                "opex",
                400000000,
                5000,
                5000,
            )
        ],
    )


def native_schedule():
    periods = tuple(
        NativeCalendarPeriod(i, date(2027 + i, 1, 1), date(2027 + i, 12, 31), i + 1)
        for i in range(20)
    )
    keys = (
        NativeEventKey(0, date(2027, 3, 15), "U"),
        NativeEventKey(0, date(2027, 9, 15), "L"),
        NativeEventKey(1, date(2028, 2, 15), "U"),
    )
    payments = (
        NativePayment(keys[0], 100000, 1000000, 5000, 0, 0, 0),
        NativePayment(keys[1], 20000000, 300000000, 300000, 0, 0, 0),
        NativePayment(keys[2], 80000, 900000, 3000, 0, 0, 0),
    )
    return NativeAlternative(
        "declared whole SPV native schedule",
        NativeFinancingSchedule(
            periods,
            (
                NativeTranche("U", "USD", "synthetic"),
                NativeTranche("L", "LKR", "synthetic"),
            ),
            keys,
            payments,
            "synthetic",
        ),
        date(2025, 1, 1),
        300.0,
        (("U", 1900000.0), ("L", 300000000.0)),
    )


def test_close_capital_and_canonical_funding():
    cfg = config()
    p = plan()
    ca, cb, receipt = allocate_capital(p, cfg, cfg)
    assert cfg["capex"]["usd_total"] == 60000000
    assert ca["capex"]["usd_total"] == 60440000
    assert cb["capex"]["usd_total"] == 60660000
    assert F(receipt["allocation_lkr_minor"]["total"]) == 33000000000
    for derived, delta in ((ca, 440000), (cb, 660000)):
        f = canonical_funding_delta(cfg, derived)
        assert f["uses_delta_usd"]["capex_usd"] == pytest.approx(delta)
        assert sum(f["uses_delta_usd"].values()) == pytest.approx(
            sum(f["sources_delta_usd"].values())
        )
        assert f["depreciation_delta_lkr"] == pytest.approx([delta * 300 / 20] * 20)
    with pytest.raises(ValueError, match="duplicate"):
        allocate_capital(replace(p, events=(p.events[0], p.events[0])), cfg, cfg)
    with pytest.raises(ValueError, match="close"):
        allocate_capital(
            replace(
                p, events=(replace(p.events[0], settlement_date=date(2025, 2, 1)),)
            ),
            cfg,
            cfg,
        )
    with pytest.raises(ValueError, match="nonoverlap"):
        allocate_capital(replace(p, declared_nonoverlap=False), cfg, cfg)
    with pytest.raises(ValueError, match="tax life"):
        allocate_capital(replace(p, depreciation_years=10), cfg, cfg)
    with pytest.raises(ValueError, match="unencumbered"):
        allocate_capital(
            p, load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml"), cfg
        )


def test_actual_funded_and_native_joint_replay():
    cfg = config()
    receipt = usd_receipt()
    p = plan()
    q = SettlementFX(date(2027, 12, 31), F(320), "declared settlement spot")
    adj = admit_shared_operating(
        [receipt],
        cfg,
        cfg,
        calendar_years=[2027],
        declared_nonoverlap=True,
        settlement_fx=[q],
    )
    # Independently calculate dollars and exact domestic cash conversion.
    assert sum(x[0].revenue_lkr for x in adj.values()) == 1314000 * 320
    assert sum(x[0].cost_lkr for x in adj.values()) == 657000 * 320 + 4000000
    assert adj["A"][0].revenue_lkr == 394200 * 320
    assert adj["A"][0].cost_lkr == 459900 * 320 + 2000000
    with pytest.raises(ValueError, match="exactly cover"):
        admit_shared_operating(
            [receipt], cfg, cfg, calendar_years=[2027], declared_nonoverlap=True
        )
    with pytest.raises(ValueError, match="duplicate"):
        admit_shared_operating(
            [receipt],
            cfg,
            cfg,
            calendar_years=[2027],
            declared_nonoverlap=True,
            settlement_fx=[q, q],
        )
    digest = resolved_config_sha256(cfg)
    columns = (
        Driver("cf", "shared", "fraction", "realized", "synthetic"),
        Driver("fx", "shared", "fraction", "realized", "synthetic"),
    )
    bindings = tuple(
        Binding(
            e, digest, (("project.capacity_factor", "cf"), ("fx.annual_depr", "fx"))
        )
        for e in ("A", "B")
    )
    fields = tuple(
        Field(e, k, "fraction", lo, hi)
        for e in ("A", "B")
        for k, lo, hi in (
            ("project.capacity_factor", 0.3, 0.5),
            ("fx.annual_depr", 0.01, 0.09),
        )
    )
    pop = bind_population(
        np.asarray([[0.35, 0.03], [0.45, 0.07]]),
        columns,
        bindings,
        source="synthetic exact paired rows",
    )
    native = native_schedule()
    fx_by_trial = {
        e: {
            t.identity: (
                SettlementFX(date(2027, 3, 15), F(310 + t.index * 20), "synthetic"),
                SettlementFX(date(2028, 2, 15), F(350 + t.index * 20), "synthetic"),
            )
            for t in pop.trials(e)
        }
        for e in ("A", "B")
    }
    result = evaluate_integrated_portfolio(
        pop,
        cfg,
        cfg,
        fields,
        [receipt],
        calendar_years=[2027],
        declared_nonoverlap=True,
        alternatives=(
            GearingAlternative("lower", 0.3),
            GearingAlternative("base", 0.7),
        ),
        constraint_a=Constraint(1.25, F(1)),
        floor_b=1.25,
        settlement_fx=[q],
        capital_plan=p,
        native_schedules={"A": native, "B": native},
        native_fx_by_trial=fx_by_trial,
    )
    assert (
        result["parent_population_identity"]
        == pop.identity
        != result["population_identity"]
    )
    assert result["native_pair"]["population_identity"] == result["population_identity"]
    assert result["native_pair"]["counts"]["n"] == 2
    paired = result["paired"]
    debt = result["debt_search"]
    base = next(c for c in debt["candidates"] if c["key"] == "base")
    for a, b in zip(base["observations"], paired["rows"], strict=True):
        assert a["trial_identity"] == b["a_trial_identity"]
        assert a["minimum_dscr"] == pytest.approx(b["a_min_dscr"], abs=1e-12)
    for entity in ("A", "B"):
        for i, row in enumerate(
            result["native_pair"]["entities"][entity]["observations"]
        ):
            first = row["replay"]["periods"][0]
            rate = 310 + 20 * i
            assert first["deductible_interest_lkr"] == 100000 * rate + 20000000
            assert first["service_lkr"] == 1100000 * rate + 320000000
            assert first["fee_lkr"] == 5000 * rate + 300000
            assert first["dscr"] == pytest.approx(
                (first["pre_fee_cfads_lkr"] - first["fee_lkr"]) / first["service_lkr"]
            )
            assert (
                row["trial_identity"]
                == paired["rows"][i][entity.lower() + "_trial_identity"]
            )
