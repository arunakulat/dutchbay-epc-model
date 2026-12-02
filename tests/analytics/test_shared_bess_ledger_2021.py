from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction as F

import pytest

from analytics.grid.capabilities.shared_bess_ledger import (
    Asset,
    ExternalEvent,
    Interval,
    allocate,
    conserve,
)

T = datetime(2026, 1, 1, tzinfo=timezone.utc)
H = timedelta(hours=1)
A = Asset("asset", F(100), F(4, 5), F(1, 10), F(9, 10), F(20), F(20), F(9, 10), F(4, 5))
S = Interval("asset", T, T + H, F(40), F(10), F(0), F(1), F(3), F(2), F(4))
N = Interval("asset", T + H, T + 2 * H, F(48), F(0), F(8), F(2), F(3), F(2), F(4))


def test_independent_exact_energy_oracle():
    a, b = conserve(A, [S, N])
    assert (a.closing_dc_mwh, a.loss_mwh, b.closing_dc_mwh, b.loss_mwh) == (
        48,
        2,
        36,
        4,
    )
    assert (
        S.opening_dc_mwh + S.charge_ac_mwh + N.charge_ac_mwh
        == b.closing_dc_mwh
        + S.discharge_ac_mwh
        + N.discharge_ac_mwh
        + a.loss_mwh
        + b.loss_mwh
    )


@pytest.mark.parametrize(
    "step",
    [
        replace(S, firming_dc_mwh=F(34)),
        replace(S, charge_ac_mwh=F(20), absorption_dc_mwh=F(10)),
        replace(S, discharge_ac_mwh=F(1)),
        replace(S, auxiliary_dc_mwh=F(100)),
        replace(S, end=T),
        replace(S, asset_identity="other"),
        replace(S, start=T.replace(tzinfo=None)),
        replace(S, charge_ac_mwh=F(-1)),
        replace(S, opening_dc_mwh=float("nan")),
    ],
)
def test_fail_closed(step):
    with pytest.raises(ValueError):
        conserve(A, [step])


def test_discontinuity_and_duplicate():
    for steps in (
        [S, S],
        [S, replace(N, opening_dc_mwh=F(47))],
        [S, replace(N, start=T + 2 * H, end=T + 3 * H)],
    ):
        with pytest.raises(ValueError):
            conserve(A, steps)


def event():
    return ExternalEvent(
        "asset",
        "meter",
        "invoice-1",
        date(2026, 1, 1),
        "LKR",
        "revenue",
        101,
        3000,
        7000,
    )


def test_exact_event_specific_shares_and_currency_separation():
    e = event()
    other = replace(
        e,
        settlement_identity="invoice-2",
        currency="USD",
        kind="capex",
        minor_units=31,
        a_bps=8000,
        b_bps=2000,
    )
    first, second = allocate("asset", [e, other])
    assert (first.a_minor_units, first.b_minor_units) == (F(303, 10), F(707, 10))
    assert (second.a_minor_units, second.b_minor_units) == (F(124, 5), F(31, 5))
    assert first.event.currency != second.event.currency
    assert all(
        x.a_minor_units + x.b_minor_units == x.event.minor_units
        for x in (first, second)
    )


def test_invalid_and_duplicate_events():
    e = event()
    for events in (
        [e, e],
        [e, replace(e, currency="USD")],
        [replace(e, a_bps=3001)],
        [replace(e, minor_units=True)],
        [replace(e, settlement_date=T)],
        [replace(e, asset_identity="other")],
    ):
        with pytest.raises(ValueError):
            allocate("asset", events)


def test_duplicate_settlement_under_source_alias():
    e = event()
    with pytest.raises(ValueError, match="duplicate"):
        allocate("asset", [e, replace(e, source="alternate-meter")])


def hourly_inputs(n=2):
    from analytics.storage_dispatch_contracts import ChronologicalDispatchInput

    return ChronologicalDispatchInput.from_mapping(
        {
            "sizing": {"power_mw": 10, "duration_h": 4},
            "timestamps_utc": [(T + i * H).isoformat() for i in range(n)],
            "step_h": 1,
            "wind_generation_mwh": [6 if i % 2 == 0 else 0 for i in range(n)],
            "solar_generation_mwh": [4 if i % 2 == 0 else 0 for i in range(n)],
            "dispatch_instruction_mw": [-5 if i % 2 == 0 else 2 for i in range(n)],
            "poc_limit_mw": [20] * n,
            "wind_outage": [False] * n,
            "solar_outage": [False] * n,
            "bess_outage": [False] * n,
            "poc_outage": [False] * n,
            "charge_source": ["renewable" if i % 2 == 0 else "none" for i in range(n)],
            "charge_efficiency": 0.8,
            "discharge_efficiency": 0.5,
            "soh_fraction": 1,
            "minimum_soc_fraction": 0,
            "maximum_soc_fraction": 1,
            "initial_soc_fraction": 0.5,
            "final_soc_fraction": 0.5,
            "poc_flow_basis": "gross_sum",
            "allocation_policy": "charge_then_generation_then_discharge",
            "tariff_terms": "synthetic",
            "ld_terms": "not admitted",
            "provenance": "synthetic periodic dispatch",
        }
    )


def test_actual_dispatch_settlement_and_reserve_oracle():
    from analytics.grid.capabilities.shared_bess_ledger import (
        ReserveClaim,
        SettlementTerms,
        reconcile_shared_dispatch,
    )

    inputs = hourly_inputs()
    reserves = [ReserveClaim(F(1), F(1), F(1))] * 2
    terms = SettlementTerms(
        "declared", "LKR", "energy_tariff", F(45), F(20), F(10), 3000, 7000
    )
    costs = [replace(event(), asset_identity="bess_unit", kind="opex", minor_units=101)]
    r = reconcile_shared_dispatch("bess_unit", inputs, reserves, terms, costs)
    assert r["feasible"]
    assert {k: float(F(v)) for k, v in r["energy"].items()} == pytest.approx(
        {
            "opening_dc_mwh": F(20),
            "closing_dc_mwh": F(20),
            "charge_ac_mwh": F(5),
            "discharge_ac_mwh": F(2),
            "grid_charge_mwh": F(0),
            "renewable_charge_mwh": F(5),
            "loss_mwh": F(3),
            "residual_mwh": F(0),
        },
        abs=1e-8,
    )
    assert r["currency_totals"]["LKR"]["external_net_minor"] == 3999899
    for e in r["settlements"]:
        assert e["a_settled_minor"] + e["b_settled_minor"] == e["minor_units"]
        assert F(e["a_exact_minor"]) + F(e["b_exact_minor"]) == e["minor_units"]
    with pytest.raises(ValueError, match="overlapping"):
        reconcile_shared_dispatch(
            "bess_unit", inputs, [ReserveClaim(F(21), F(0), F(0))] * 2, terms, []
        )
    with pytest.raises(ValueError, match="cannot duplicate"):
        reconcile_shared_dispatch(
            "bess_unit", inputs, reserves, terms, [replace(costs[0], kind="revenue")]
        )
    with pytest.raises(ValueError, match="cannot also"):
        reconcile_shared_dispatch(
            "bess_unit", inputs, reserves, terms, [], capacity_config={}
        )
    with pytest.raises(ValueError, match="full UTC"):
        reconcile_shared_dispatch(
            "bess_unit",
            inputs,
            reserves,
            replace(terms, model="capacity_charge", export_rate=F(0)),
            [],
            capacity_config={},
            operating_year=1,
        )


def test_full_year_capacity_and_lcos_single_source():
    from analytics.grid.capabilities.shared_bess_ledger import (
        ReserveClaim,
        SettlementTerms,
        add_canonical_lcos_benchmark,
        reconcile_shared_dispatch,
    )
    from analytics.scenario_loader import load_scenario_config
    from finance.bess_lcos import compute_lcos_suite
    from finance.bess_revenue import bess_revenue_lkr_for_year, resolve_bess_specs

    inputs = hourly_inputs(8760)
    cfg = load_scenario_config("scenarios/ceb_bess_10mw_capacity_charge.yaml")
    terms = SettlementTerms(
        "declared", "LKR", "capacity_charge", F(0), F(20), F(0), 3000, 7000
    )
    r = reconcile_shared_dispatch(
        "bess_unit",
        inputs,
        [ReserveClaim(F(1), F(1), F(1))] * 8760,
        terms,
        [],
        capacity_config=cfg,
        operating_year=1,
    )
    assert r["hours"] == 8760 and r["feasible"]
    assert F(r["energy"]["discharge_ac_mwh"]) == 8760
    assert F(r["energy"]["charge_ac_mwh"]) == 21900
    assert float(F(r["energy"]["loss_mwh"])) == pytest.approx(13140, abs=1e-8)
    assert abs(float(F(r["energy"]["residual_mwh"]))) < 1e-8
    expected = 1752500 * 10 * 12 * 100
    assert (
        r["settlements"][0]["minor_units"]
        == expected
        == round(bess_revenue_lkr_for_year(resolve_bess_specs(cfg), 0) * 100)
    )
    assert r["currency_totals"]["LKR"]["external_net_minor"] == expected
    with_benchmark = add_canonical_lcos_benchmark(r, cfg, wacc=0.1, project_years=15)
    assert (
        with_benchmark["canonical_lcos_benchmark"]["result"]
        == compute_lcos_suite(cfg, wacc=0.1, project_years=15)[0].as_dict()
    )
    assert with_benchmark["currency_totals"] == r["currency_totals"]
