"""Canonical QSTS adapter, independent physical oracles and fail-closed admission."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from analytics.grid.curtailment_qsts import run_qsts_curtailment, split_curtailment
from analytics.grid.qsts_chronological_absorption import (
    ChronologicalAbsorptionSettings,
    ChronologicalCurtailmentShareResult,
    build_absorption_receipt,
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


def test_configured_operator_schedule_and_timestep(settings, tmp_path):
    feeder = tmp_path / "fixture.dss"
    feeder.write_text("! fixture")
    cfg = {
        "grid": {
            "qsts": {
                "enabled": True,
                "input_kind": "test_fixture",
                "feeder_model_path": str(feeder),
                "export_cap_mw": 80.0,
                "timestep_hours": 0.25,
                "grid_instructed_profile_mw": [20.0, 120.0, 0.0],
            }
        }
    }
    r = run_qsts_curtailment(
        cfg, generation_mwh=[30.0, 30.0, 0.0], chronological_bess=settings
    )
    assert (
        isinstance(r, ChronologicalCurtailmentShareResult) and r.absorption is not None
    )
    assert r.absorption.operator_curtailed_mwh == (5.0, 20.0, 0.0)
    assert r.deemed_paid_energy_mwh == 25
    assert r.method == "precomputed_chronological_absorption"
    assert "feeder solve not established" in r.provenance
    assert "not proven payment" in r.provenance
    with pytest.raises(ValueError, match="configured schedule"):
        run_qsts_curtailment(
            cfg,
            generation_mwh=[30.0, 30.0, 0.0],
            grid_instructed_mwh=[0.0, 0.0, 0.0],
            chronological_bess=settings,
        )
    with pytest.raises(ValueError, match="timestep_hours conflicts"):
        run_qsts_curtailment(
            cfg,
            generation_mwh=[30.0, 30.0, 0.0],
            timestep_hours=1.0,
            chronological_bess=settings,
        )


def test_ordered_receipt_substitution_refuses_same_totals(settings):
    r = run(settings)
    assert (
        isinstance(r, ChronologicalCurtailmentShareResult) and r.absorption is not None
    )
    # Permute otherwise identical gross intervals and requests. Same totals,
    # but distinct accepted chronology, including original request magnitude.
    other = run(settings, grid_instructed_mwh=[30.0, 5.0, 0.0])
    assert (
        isinstance(other, ChronologicalCurtailmentShareResult)
        and other.absorption is not None
    )
    assert other.deemed_paid_energy_mwh == r.deemed_paid_energy_mwh
    assert other.bess_absorbed_energy_mwh == r.bess_absorbed_energy_mwh
    assert (
        other.absorption.model_dump()["receipt_sha256"]
        != r.absorption.model_dump()["receipt_sha256"]
    )
    with pytest.raises(ValueError, match="source binding"):
        replace(r, absorption=other.absorption)
    for field, value in (("hours_self_curtailed", 999), ("hours_total", True)):
        with pytest.raises(ValueError, match="timestep count"):
            replace(r, **{field: value})
    with pytest.raises(ValueError, match="provenance"):
        replace(r, provenance="Solved and paid")
    # Source metadata changes must invalidate the original binding too.
    with pytest.raises(ValueError, match="source binding"):
        replace(r, feeder_source="different feeder")


def test_canonical_replay_rejects_conservative_but_wrong_ledger(settings):
    r = run(settings)
    assert (
        isinstance(r, ChronologicalCurtailmentShareResult) and r.absorption is not None
    )
    receipt = r.absorption
    ledger = receipt.ledger
    row = ledger.steps[0]
    # This replacement satisfies energy conservation and all physical upper
    # bounds but deliberately chooses no charging under the charge-first policy.
    wrong = replace(
        row,
        wind_to_bess_mwh=0.0,
        solar_to_bess_mwh=0.0,
        wind_curtailed_mwh=row.wind_curtailed_mwh + row.wind_to_bess_mwh,
        solar_curtailed_mwh=row.solar_curtailed_mwh + row.solar_to_bess_mwh,
        soc_end_mwh=row.soc_start_mwh,
        charge_loss_mwh=0.0,
        unmet_charge_mwh=row.unmet_charge_mwh
        + row.wind_to_bess_mwh
        + row.solar_to_bess_mwh,
    )
    later = tuple(
        replace(x, soc_start_mwh=row.soc_start_mwh, soc_end_mwh=row.soc_start_mwh)
        for x in ledger.steps[1:]
    )
    substitute = replace(ledger, steps=(wrong, *later))
    with pytest.raises(ValueError, match="canonical dispatch replay"):
        replace(receipt, ledger=substitute)
    # Standalone serialization must not trust a previously constructed object.
    object.__setattr__(receipt, "operator_curtailed_mwh", (0.0, 20.0, 0.0))
    with pytest.raises(ValueError, match="operator allocation"):
        receipt.model_dump()


@pytest.mark.parametrize(
    "pcs,absorbed,residual", [(40.32, 10.08, 4.17), (50.4, 12.6, 1.65)]
)
def test_147mw_boundary_preserves_predecessor_oracle(settings, pcs, absorbed, residual):
    spec = replace(
        settings,
        sizing=BessSizing(60.0, 200 / 60, 200.0),
        timestamps_utc=settings.timestamps_utc[:1],
        wind_available_mwh=(36.75,),
        solar_available_mwh=(0.0,),
        bess_outage=(False,),
        soh_fraction=1.0,
        charge_efficiency=1.0,
        initial_soc_fraction=0.1,
        pcs_charge_mw=pcs,
        pcs_discharge_mw=40.0,
        rated_power_evidence_ref="fictional rating",
    )
    r = run(spec, generation_mwh=[36.75], grid_instructed_mwh=[0.0], export_cap_mw=90.0)
    assert (
        isinstance(r, ChronologicalCurtailmentShareResult) and r.absorption is not None
    )
    assert r.self_curtailed_pre_bess_mwh == pytest.approx(14.25)
    assert r.bess_absorbed_energy_mwh == pytest.approx(absorbed)
    assert r.self_curtailed_energy_mwh == pytest.approx(residual)
    assert r.absorption.model_dump()[
        "unmet_original_self_shed_charge_mwh"
    ] == pytest.approx([residual])
    legacy = run(
        None,
        generation_mwh=[36.75],
        grid_instructed_mwh=[0.0],
        export_cap_mw=90.0,
        bess_grid={
            "type": "bess",
            "energy_mwh": 200.0,
            "soh_fraction": 1.0,
            "min_soc": 0.1,
            "max_soc": 0.9,
            "soc_fraction": 0.1,
        },
    )
    assert legacy.bess_absorbed_energy_mwh == pytest.approx(14.25)


def test_synthetic_directional_discharge_and_poc_headroom(settings):
    spec = replace(
        settings,
        sizing=BessSizing(40.0, 1.25, 50.0),
        wind_available_mwh=(37.5, 37.5, 10.0),
        solar_available_mwh=(0.0, 0.0, 0.0),
        bess_outage=(False, False, False),
        charge_efficiency=0.9,
        discharge_efficiency=0.9,
        soh_fraction=0.9,
        minimum_soc_fraction=0.1,
        maximum_soc_fraction=0.9,
        initial_soc_fraction=0.7,
        final_soc_fraction=0.7,
        pcs_charge_mw=40.0,
        pcs_discharge_mw=20.0,
        rated_power_evidence_ref="synthetic",
    )
    args = dict(
        generation_mwh=[37.5, 37.5, 10.0],
        grid_instructed_mwh=[0.0, 0.0, 5.0],
        export_cap_mw=90.0,
        timestep_hours=0.25,
        settings=spec,
    )
    r = build_absorption_receipt(
        **args, synthetic_discharge_schedule_mwh=[0.0, 0.0, 4.0]
    )
    rows = r.ledger.steps
    assert rows[0].wind_to_bess_mwh == pytest.approx(10.0)
    assert rows[0].soc_end_mwh == pytest.approx(40.5)
    assert rows[1].wind_to_bess_mwh == pytest.approx(0.0)
    assert rows[2].bess_to_poc_mwh == pytest.approx(4.0)
    assert rows[2].soc_end_mwh == pytest.approx(40.5 - 4.0 / 0.9)
    r = build_absorption_receipt(
        **{**args, "export_cap_mw": 48.0},
        synthetic_discharge_schedule_mwh=[0.0, 0.0, 10.0],
    )
    # Gross generation 10, cap 12, instruction 5: operator reduction may not
    # be undone by discharge. Remaining permissible headroom is 2 MWh.
    assert r.ledger.steps[2].bess_to_poc_mwh == pytest.approx(2.0)
    assert r.model_dump()["unmet_original_discharge_mwh"] == pytest.approx(
        [0.0, 0.0, 8.0]
    )
    with pytest.raises(ValueError, match="Simultaneous"):
        build_absorption_receipt(
            **args, synthetic_discharge_schedule_mwh=[1.0, 0.0, 0.0]
        )


@pytest.mark.parametrize(
    "bad",
    [
        {"pcs_charge_mw": 1.0},
        {"pcs_charge_mw": 1.0, "pcs_discharge_mw": 1.0},
        {
            "pcs_charge_mw": True,
            "pcs_discharge_mw": 1.0,
            "rated_power_evidence_ref": "x",
        },
        {
            "pcs_charge_mw": 11.0,
            "pcs_discharge_mw": 1.0,
            "rated_power_evidence_ref": "x",
        },
        {"electrical_connection": "dc_coupled_behind_inverter"},
        {"rated_power_evidence_ref": " "},
    ],
)
def test_bad_directional_ratings(settings, bad):
    with pytest.raises(ValueError):
        run(replace(settings, **bad))


def test_manifest_bound_chronology_and_telemetry(settings, tmp_path):
    from tests.grid.test_qsts_mode_evidence_binding import _write_evidence_package

    cfg, _, _, pin, _ = _write_evidence_package(
        tmp_path,
        generation_mw=[120.0, 120.0, 0.0],
        instructed_mw=[20.0, 120.0, 0.0],
        export_cap_mw=80.0,
        timestep_hours=0.25,
    )
    cfg["grid"]["qsts"]["finance_wiring"]["canonical_eligible"] = False
    r = run_qsts_curtailment(
        cfg, generation_mwh=[30.0, 30.0, 0.0], chronological_bess=settings
    )
    assert (
        isinstance(r, ChronologicalCurtailmentShareResult) and r.absorption is not None
    )
    assert r.qsts_run_manifest is not None and r.evidence_manifest_sha256 == pin
    assert r.absorption.operator_requested_mwh == (5.0, 30.0, 0.0)
    assert "feeder solve not established" in r.provenance
    assert (
        json.loads(json.dumps(r.model_dump(), allow_nan=False))[
            "absorption_binding_sha256"
        ]
        == r.absorption_binding_sha256
    )
    alternate = run(settings, grid_instructed_mwh=[30.0, 5.0, 0.0])
    assert (
        isinstance(alternate, ChronologicalCurtailmentShareResult)
        and alternate.absorption is not None
    )
    with pytest.raises(ValueError, match="source binding"):
        replace(r, absorption=alternate.absorption)
    with pytest.raises(ValueError, match="first mismatch"):
        run_qsts_curtailment(
            cfg,
            generation_mwh=[30.0, 30.0, 0.0],
            grid_instructed_mwh=[30.0, 5.0, 0.0],
            chronological_bess=settings,
        )
    with pytest.raises(ValueError, match="Precomputed operator override"):
        run_qsts_curtailment(
            cfg, grid_instructed_mwh=[5.0, 30.0, 0.0], chronological_bess=settings
        )
