import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction as F
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal

import pytest

from analytics.grid.capabilities import shared_bess_ledger
from analytics.grid.capabilities.shared_bess_ledger import (
    Asset,
    ExternalEvent,
    Interval,
    ReserveClaim,
    SettlementTerms,
    add_canonical_lcos_benchmark,
    allocate,
    conserve,
    reconcile_shared_dispatch,
)

if TYPE_CHECKING:
    from analytics.storage_dispatch_contracts import ChronologicalDispatchInput

T = datetime(2026, 1, 1, tzinfo=timezone.utc)
H = timedelta(hours=1)
A = Asset("asset", F(100), F(4, 5), F(1, 10), F(9, 10), F(20), F(20), F(9, 10), F(4, 5))
S = Interval("asset", T, T + H, F(40), F(10), F(0), F(1), F(3), F(2), F(4))
N = Interval("asset", T + H, T + 2 * H, F(48), F(0), F(8), F(2), F(3), F(2), F(4))


def test_independent_exact_energy_oracle() -> None:
    a, b = conserve(A, [S, N])
    assert (a.closing_dc_mwh, a.loss_mwh, b.closing_dc_mwh, b.loss_mwh) == (
        F(48),
        F(2),
        F(36),
        F(4),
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
        replace(S, opening_dc_mwh=float("nan")),  # type: ignore[arg-type]
    ],
)
def test_fail_closed(step: Interval) -> None:
    with pytest.raises(ValueError):
        conserve(A, [step])


def test_discontinuity_and_duplicate() -> None:
    for steps in (
        [S, S],
        [S, replace(N, opening_dc_mwh=F(47))],
        [S, replace(N, start=T + 2 * H, end=T + 3 * H)],
    ):
        with pytest.raises(ValueError):
            conserve(A, steps)


def event() -> ExternalEvent:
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


def test_exact_event_specific_shares_and_currency_separation() -> None:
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


def test_invalid_and_duplicate_events() -> None:
    e = event()
    bad_batches: tuple[list[ExternalEvent], ...] = (
        [e, e],
        [e, replace(e, currency="USD")],
        [replace(e, a_bps=3001)],
        [replace(e, minor_units=True)],
        [replace(e, settlement_date=T)],
        [replace(e, asset_identity="other")],
    )
    for events in bad_batches:
        with pytest.raises(ValueError):
            allocate("asset", events)


def test_duplicate_settlement_under_source_alias() -> None:
    e = event()
    with pytest.raises(ValueError, match="duplicate"):
        allocate("asset", [e, replace(e, source="alternate-meter")])


def hourly_inputs(n: int = 2) -> "ChronologicalDispatchInput":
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


def test_actual_dispatch_settlement_and_reserve_oracle() -> None:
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


def test_full_year_capacity_and_lcos_single_source() -> None:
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


@pytest.mark.parametrize("model", ["energy_tariff", "capacity_charge"])
def test_shared_settlement_refuses_quarter_hour_before_simulation(
    model: Literal["energy_tariff", "capacity_charge"],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from analytics import storage_dispatch
    from analytics.storage_dispatch_contracts import ChronologicalDispatchInput
    from finance import bess_revenue

    raw = hourly_inputs(4).model_dump()
    raw.update(
        sizing={"power_mw": 40.32, "duration_h": 165.0 / 40.32},
        timestamps_utc=[(T + i * timedelta(minutes=15)).isoformat() for i in range(4)],
        step_h=0.25,
        wind_generation_mwh=[0.0] * 4,
        solar_generation_mwh=[0.0] * 4,
        dispatch_instruction_mw=[0.0] * 4,
        poc_limit_mw=[90.0] * 4,
        charge_source=["none"] * 4,
        charge_efficiency=0.92,
        discharge_efficiency=0.92,
        provenance="fictional quarter-hour reserve timebase probe",
    )
    inputs = ChronologicalDispatchInput.from_mapping(raw)
    terms = SettlementTerms("synthetic", "LKR", model, F(0), F(0), F(0), 0, 0)
    reserves = [ReserveClaim(F(20), F(0), F(0))] * 4
    # 18.4 MWh AC reserve exceeds 10.08 MWh PCS energy in a quarter hour.
    assert float(reserves[0].firming_dc_mwh) * inputs.discharge_efficiency > (
        inputs.sizing.power_mw * inputs.step_h
    )

    called: list[str] = []

    def _forbidden(label: str) -> Any:
        def _inner(*_args: object, **_kwargs: object) -> None:
            called.append(label)
            pytest.fail(f"non-hourly settlement must refuse before {label}")

        return _inner

    monkeypatch.setattr(
        storage_dispatch, "simulate_dispatch", _forbidden("simulate_dispatch")
    )
    monkeypatch.setattr(shared_bess_ledger, "allocate", _forbidden("allocate"))
    monkeypatch.setattr(
        bess_revenue, "resolve_bess_specs", _forbidden("resolve_bess_specs")
    )
    with pytest.raises(ValueError, match="shared BESS settlement requires hourly"):
        reconcile_shared_dispatch(
            "",
            inputs,
            reserves,
            terms,
            [],
            capacity_config={} if model == "capacity_charge" else None,
            operating_year=1 if model == "capacity_charge" else None,
        )
    assert called == []


def test_shared_settlement_refuses_bool_step_subclass_and_non_contract_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from analytics import storage_dispatch
    from analytics.storage_dispatch_contracts import ChronologicalDispatchInput
    from finance import bess_revenue

    called: list[str] = []

    def _record(label: str) -> Any:
        def _inner(*_args: object, **_kwargs: object) -> None:
            called.append(label)
            pytest.fail(f"invalid entry input must refuse before {label}")

        return _inner

    monkeypatch.setattr(
        storage_dispatch, "simulate_dispatch", _record("simulate_dispatch")
    )
    monkeypatch.setattr(shared_bess_ledger, "allocate", _record("allocate"))
    monkeypatch.setattr(
        bess_revenue, "resolve_bess_specs", _record("resolve_bess_specs")
    )

    terms = SettlementTerms("synthetic", "LKR", "energy_tariff", F(0), F(0), F(0), 0, 0)
    reserves = [ReserveClaim(F(0), F(0), F(0))] * 2

    for bad_bool in (True, False):
        mutated = hourly_inputs(2)
        object.__setattr__(mutated, "step_h", bad_bool)
        with pytest.raises(ValueError, match="shared BESS settlement requires hourly"):
            reconcile_shared_dispatch("", mutated, reserves, terms, [])

    class _BypassedDispatchInput(ChronologicalDispatchInput):
        def __post_init__(self) -> None:
            return None

    sub = _BypassedDispatchInput(**{**hourly_inputs(2).__dict__, "step_h": True})
    with pytest.raises(ValueError, match="ChronologicalDispatchInput contract"):
        reconcile_shared_dispatch("bess_unit", sub, reserves, terms, [])

    for non_contract in (
        None,
        {"step_h": 1.0},
        SimpleNamespace(step_h=1.0),
        SimpleNamespace(step_h=True),
    ):
        with pytest.raises(ValueError, match="ChronologicalDispatchInput contract"):
            reconcile_shared_dispatch(
                "bess_unit",
                non_contract,  # type: ignore[arg-type]
                reserves,
                terms,
                [],
            )
    assert called == []


def test_shared_bess_emitter_refuses_quarter_hour_dispatch_before_simulation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from analytics import storage_dispatch
    from analytics.evaluation_v14 import evaluated_scenario_config
    from analytics.run_manifest import config_sha256
    from analytics.scenario_loader import load_scenario_config
    from app.reports.shared_bess_emit import run_internal_shared_bess

    cfg_path = "scenarios/ceb_bess_10mw_capacity_charge.yaml"
    cfg = load_scenario_config(cfg_path)
    expected_sha = config_sha256(evaluated_scenario_config(cfg))

    dispatch_payload = hourly_inputs(4).model_dump()
    dispatch_payload.update(
        timestamps_utc=[(T + i * timedelta(minutes=15)).isoformat() for i in range(4)],
        step_h=0.25,
    )
    req_path = tmp_path / "subhourly_request.json"
    req_path.write_text(
        json.dumps(
            {
                "asset_identity": "bess_unit",
                "dispatch": dispatch_payload,
                "reserves": [
                    {
                        "firming_dc_mwh": "0",
                        "frequency_dc_mwh": "0",
                        "absorption_dc_mwh": "0",
                    }
                ]
                * 4,
                "terms": {
                    "source": "declared",
                    "currency": "LKR",
                    "model": "energy_tariff",
                    "export_rate": "45",
                    "grid_charge_rate": "20",
                    "renewable_charge_rate": "10",
                    "revenue_a_bps": 5000,
                    "charge_a_bps": 5000,
                },
                "external_costs": [],
                "operating_year": None,
                "benchmark": None,
            }
        ),
        encoding="utf-8",
    )
    called: list[str] = []

    def _no_sim(*_args: object, **_kwargs: object) -> None:
        called.append("simulate_dispatch")
        pytest.fail("emitter must refuse subhourly request before simulate_dispatch")

    monkeypatch.setattr(storage_dispatch, "simulate_dispatch", _no_sim)
    annexure_dir = tmp_path / "annexures"
    with pytest.raises(ValueError, match="shared BESS settlement requires hourly"):
        run_internal_shared_bess(
            cfg_path,
            str(req_path),
            annexure_dir,
            expected_manifest_config_sha256=expected_sha,
        )
    assert called == []
    assert not annexure_dir.exists()


def test_shared_bess_ledger_validation_guards() -> None:
    from analytics.scenario_loader import load_scenario_config
    from analytics.storage_dispatch_contracts import ChronologicalDispatchInput

    with pytest.raises(ValueError, match="empty ledger"):
        conserve(A, [])
    with pytest.raises(ValueError, match="asset identity required"):
        allocate("   ", [])

    inputs = hourly_inputs(2)
    reserves = [ReserveClaim(F(1), F(1), F(1))] * 2
    terms = SettlementTerms(
        "declared", "LKR", "energy_tariff", F(45), F(20), F(10), 3000, 7000
    )

    with pytest.raises(ValueError, match="settlement basis"):
        reconcile_shared_dispatch("  ", inputs, reserves, terms, [])
    with pytest.raises(ValueError, match="nonnegative rational prices"):
        reconcile_shared_dispatch(
            "bess_unit", inputs, reserves, replace(terms, export_rate=F(-1)), []
        )
    with pytest.raises(ValueError, match="settlement shares"):
        reconcile_shared_dispatch(
            "bess_unit", inputs, reserves, replace(terms, revenue_a_bps=True), []
        )
    with pytest.raises(ValueError, match="cover every hour"):
        reconcile_shared_dispatch("bess_unit", inputs, reserves[:1], terms, [])
    with pytest.raises(ValueError, match="invalid reserve claim"):
        reconcile_shared_dispatch(
            "bess_unit",
            inputs,
            [ReserveClaim(F(-1), F(0), F(0))] * 2,
            terms,
            [],
        )

    outage_raw = inputs.model_dump()
    outage_raw["bess_outage"] = [True, False]
    outage_raw["dispatch_instruction_mw"] = [0.0, 0.0]
    outage_raw["charge_source"] = ["none", "none"]
    outage_inputs = ChronologicalDispatchInput.from_mapping(outage_raw)
    with pytest.raises(ValueError, match="outage"):
        reconcile_shared_dispatch("bess_unit", outage_inputs, reserves, terms, [])

    with pytest.raises(ValueError, match="converter energy budget"):
        reconcile_shared_dispatch(
            "bess_unit",
            inputs,
            [ReserveClaim(F(0), F(0), F(10)), ReserveClaim(F(0), F(0), F(0))],
            terms,
            [],
        )

    tight_poc_raw = inputs.model_dump()
    tight_poc_raw["poc_limit_mw"] = [6.0, 6.0]
    tight_poc_inputs = ChronologicalDispatchInput.from_mapping(tight_poc_raw)
    with pytest.raises(ValueError, match="gross POC budget"):
        reconcile_shared_dispatch(
            "bess_unit",
            tight_poc_inputs,
            [ReserveClaim(F(4), F(0), F(0))] * 2,
            terms,
            [],
        )

    with pytest.raises(ValueError, match="capacity charge requires LKR"):
        reconcile_shared_dispatch(
            "bess_unit",
            inputs,
            reserves,
            replace(terms, model="capacity_charge"),
            [],
            capacity_config={},
            operating_year=1,
        )

    cfg = load_scenario_config("scenarios/ceb_bess_10mw_capacity_charge.yaml")
    receipt = reconcile_shared_dispatch("bess_unit", inputs, reserves, terms, [])
    with pytest.raises(ValueError, match="positive model lifetime"):
        add_canonical_lcos_benchmark(receipt, cfg, wacc=0.1, project_years=0)
    with pytest.raises(ValueError, match="single shared asset"):
        add_canonical_lcos_benchmark(
            {**receipt, "asset_identity": "other_asset"},
            cfg,
            wacc=0.1,
            project_years=15,
        )
    with pytest.raises(ValueError, match="config identity mismatch"):
        add_canonical_lcos_benchmark(
            {**receipt, "capacity_config_sha256": "0" * 64},
            cfg,
            wacc=0.1,
            project_years=15,
        )
