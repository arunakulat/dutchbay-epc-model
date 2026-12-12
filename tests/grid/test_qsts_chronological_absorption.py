"""Canonical QSTS adapter, independent physical oracles and fail-closed admission."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from analytics.grid.curtailment_qsts import run_qsts_curtailment, split_curtailment
from analytics.grid.qsts_chronological_absorption import (
    ChronologicalAbsorptionSettings,
    ChronologicalCurtailmentShareResult,
)
from analytics.storage_sizing import BessSizing


@pytest.fixture
def settings():
    return ChronologicalAbsorptionSettings(
        sizing=BessSizing(10.0, 4.0, 40.0),
        timestamps_utc=tuple(
            datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=15 * i)
            for i in range(3)
        ),
        wind_available_mwh=(18.0, 18.0, 0.0),
        solar_available_mwh=(12.0, 12.0, 0.0),
        bess_outage=(False, True, False),
        charge_efficiency=0.8,
        discharge_efficiency=0.9,
        soh_fraction=0.5,
        minimum_soc_fraction=0.0,
        maximum_soc_fraction=1.0,
        initial_soc_fraction=0.5,
        final_soc_fraction=0.5,
        provenance="Fictional AC availability only",
    )


def run(settings, **overrides):
    kw = dict(
        generation_mwh=[30.0, 30.0, 0.0],
        grid_instructed_mwh=[5.0, 30.0, 0.0],
        export_cap_mw=80.0,
        timestep_hours=0.25,
        feeder_source="fictional",
        chronological_bess=settings,
    )
    return split_curtailment(**{**kw, **overrides})


def test_interval_custody_and_limits(settings):
    r = run(settings)
    assert (
        isinstance(r, ChronologicalCurtailmentShareResult) and r.absorption is not None
    )
    assert (
        r.gross_energy_mwh == 60
        and r.deemed_paid_energy_mwh == 25
        and r.self_curtailed_pre_bess_mwh == 20
    )
    assert r.bess_absorbed_energy_mwh == pytest.approx(
        2.5
    ) and r.self_curtailed_energy_mwh == pytest.approx(17.5)
    assert r.absorption.operator_curtailed_mwh == (5.0, 20.0, 0.0)
    assert r.absorption.operator_requested_mwh == (5.0, 30.0, 0.0)
    rows = r.absorption.ledger.steps
    assert rows[0].wind_to_bess_mwh == pytest.approx(1.5)
    assert rows[0].solar_to_bess_mwh == pytest.approx(1.0)
    assert rows[0].soc_end_mwh == pytest.approx(12.0)
    assert rows[1].soc_end_mwh == pytest.approx(12.0)
    assert rows[1].wind_to_bess_mwh + rows[1].solar_to_bess_mwh == 0
    assert sum(x.wind_to_poc_mwh + x.solar_to_poc_mwh for x in rows) == pytest.approx(
        15.0
    )
    assert r.bankable is False and r.canonical_finance_eligible is False
    assert (
        json.loads(json.dumps(r.model_dump(), allow_nan=False))["absorption"]["ledger"][
            "schema"
        ]
        == "dutchbay.chronological_dispatch.v2"
    )


@pytest.mark.parametrize("soc,expected", [(1.0, 0.0), (0.99, 0.25), (0.5, 2.5)])
def test_state_of_charge_limits(settings, soc, expected):
    r = run(replace(settings, initial_soc_fraction=soc))
    assert r.bess_absorbed_energy_mwh == pytest.approx(expected)


@pytest.mark.parametrize(
    "bad",
    [
        dict(wind_available_mwh=(17.0, 18.0, 0.0)),
        dict(bess_outage=(False,)),
        dict(charge_efficiency=0.0),
        dict(initial_soc_fraction=2.0),
        dict(timestamps_utc=()),
    ],
)
def test_bad_inputs_fail_closed(settings, bad):
    with pytest.raises(ValueError):
        run(replace(settings, **bad))


def test_reject_dual_model_and_finance(settings):
    with pytest.raises(ValueError, match="Choose"):
        run(settings, bess_grid={})
    with pytest.raises(ValueError, match="not qualified"):
        run(settings, canonical_finance_eligible=True)
    with pytest.raises(ValueError, match="not qualified"):
        run(None, bess_grid={}, canonical_finance_eligible=True)
    with pytest.raises(ValueError, match="not qualified"):
        run_qsts_curtailment(
            {
                "grid": {
                    "qsts": {
                        "enabled": True,
                        "finance_wiring": {
                            "enabled": True,
                            "mode": "canonical",
                            "canonical_eligible": True,
                        },
                    }
                }
            },
            chronological_bess=settings,
        )


def test_existing_entry_and_default_off(settings, tmp_path):
    feeder = tmp_path / "fixture.dss"
    feeder.write_text("! precomputed test fixture")
    cfg = {
        "grid": {
            "qsts": {
                "enabled": True,
                "input_kind": "test_fixture",
                "feeder_model_path": str(feeder),
                "export_cap_mw": 80.0,
            }
        }
    }
    kw = dict(
        generation_mwh=[30.0, 30.0, 0.0],
        grid_instructed_mwh=[5.0, 30.0, 0.0],
        timestep_hours=0.25,
    )
    r = run_qsts_curtailment(cfg, chronological_bess=settings, **kw)
    assert (
        isinstance(r, ChronologicalCurtailmentShareResult)
        and r.generated_input
        and not r.canonical_finance_eligible
    )
    assert r.solver_converged_all_steps is None
    assert not run_qsts_curtailment({}, chronological_bess=settings, **kw).ran
    legacy = run_qsts_curtailment(cfg, **kw)
    assert (
        "absorption" not in legacy.model_dump() and legacy.bess_absorbed_energy_mwh == 0
    )


def test_receipt_cannot_be_detached_from_physical_accounting(settings):
    r = run(settings)
    assert (
        isinstance(r, ChronologicalCurtailmentShareResult) and r.absorption is not None
    )
    with pytest.raises(ValueError, match="operator allocation"):
        replace(r.absorption, operator_curtailed_mwh=(0.0, 20.0, 0.0))
    with pytest.raises(ValueError, match="bess_absorbed_energy_mwh"):
        replace(r, bess_absorbed_energy_mwh=10.0)
    with pytest.raises(ValueError, match="nonbankable"):
        replace(r, bankable=True)
    assert r.model_dump()["absorption"]["elapsed_hours"] == 0.75
    assert r.model_dump()["absorption"]["self_shed_hours"] == 0.5
    assert "not proven payment" in r.notes


def test_reference_year_cannot_override_explicit_settings(settings):
    with pytest.raises(ValueError, match="reference_year"):
        run(settings, reference_year=10)
