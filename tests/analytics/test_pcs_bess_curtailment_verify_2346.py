"""Tests for chronological PCS-limited BESS curtailment qualification (#2346)."""

from __future__ import annotations

import math

import pytest

from analytics.grid.pcs_bess_curtailment_verify import (
    BESSPCSDispatchSpec,
    PCSCurtailmentQualificationError,
    compare_headroom_only_vs_pcs,
    qualify_chronological_pcs_curtailment,
)


def _probe_spec(
    *,
    pcs_charge_mw: float = 40.32,
    pcs_discharge_mw: float = 40.32,
    nominal_energy_mwh: float = 200.0,
    charge_efficiency: float = 1.0,
    discharge_efficiency: float = 1.0,
    soh: float = 1.0,
    soc_min_frac: float = 0.10,
    soc_max_frac: float = 0.90,
    initial_soc_frac: float = 0.10,
    electrical_connection: str = "ac_coupled_poc",
    rated_power_evidence_ref: str = "synthetic-probe-2346-pcs-spec",
) -> BESSPCSDispatchSpec:
    return BESSPCSDispatchSpec(
        pcs_charge_mw=pcs_charge_mw,
        pcs_discharge_mw=pcs_discharge_mw,
        nominal_energy_mwh=nominal_energy_mwh,
        charge_efficiency=charge_efficiency,
        discharge_efficiency=discharge_efficiency,
        soh=soh,
        soc_min_frac=soc_min_frac,
        soc_max_frac=soc_max_frac,
        initial_soc_frac=initial_soc_frac,
        electrical_connection=electrical_connection,
        rated_power_evidence_ref=rated_power_evidence_ref,
    )


def test_issue_2346_synthetic_15min_probe_40p32_and_50p4_mw_pcs() -> None:
    """Reproduces #2346: 147 MW gen, 90 MW cap, 15-min step -> 14.25 MWh surplus."""
    gen_mwh = [
        147.0 * 0.25
    ]  # 36.75 MWh; cap = 90 * 0.25 = 22.5 MWh -> 14.25 MWh surplus
    instr_mwh = [0.0]

    cmp_40 = compare_headroom_only_vs_pcs(
        generation_mwh=gen_mwh,
        export_cap_mw=90.0,
        grid_instructed_mwh=instr_mwh,
        timestep_hours=0.25,
        bess_spec=_probe_spec(pcs_charge_mw=40.32, pcs_discharge_mw=40.32),
    )
    assert cmp_40.pcs_report.self_curtailed_pre_bess_mwh == pytest.approx(14.25)
    assert cmp_40.pcs_qualified_absorbed_mwh == pytest.approx(10.08)
    assert cmp_40.pcs_report.net_self_curtailed_energy_mwh == pytest.approx(4.17)
    assert cmp_40.headroom_only_absorbed_mwh == pytest.approx(14.25)
    assert cmp_40.over_absorption_delta_mwh == pytest.approx(4.17)
    assert cmp_40.exceeds_pcs_ceiling is True
    assert cmp_40.pcs_report.pcs_binding_steps == 1
    assert cmp_40.finance_reliance_granted is False
    assert cmp_40.independent_r3_approved is False
    assert cmp_40.pcs_report.m3_closure_granted is False
    assert cmp_40.pcs_report.synthetic_probe_only is True

    cmp_50 = compare_headroom_only_vs_pcs(
        generation_mwh=gen_mwh,
        export_cap_mw=90.0,
        grid_instructed_mwh=instr_mwh,
        timestep_hours=0.25,
        bess_spec=_probe_spec(pcs_charge_mw=50.4, pcs_discharge_mw=50.4),
    )
    assert cmp_50.pcs_qualified_absorbed_mwh == pytest.approx(12.60)
    assert cmp_50.pcs_report.net_self_curtailed_energy_mwh == pytest.approx(1.65)
    assert cmp_50.over_absorption_delta_mwh == pytest.approx(1.65)
    assert cmp_50.exceeds_pcs_ceiling is True


def test_full_soc_blocks_absorption_and_preserves_conservation() -> None:
    report = qualify_chronological_pcs_curtailment(
        generation_mwh=[36.75],
        export_cap_mw=90.0,
        grid_instructed_mwh=[0.0],
        timestep_hours=0.25,
        bess_spec=_probe_spec(initial_soc_frac=0.90),
    )
    assert report.bess_absorbed_energy_mwh == pytest.approx(0.0)
    assert report.net_self_curtailed_energy_mwh == pytest.approx(14.25)
    assert report.soc_binding_steps == 1
    assert report.energy_conserved is True


def test_repeated_steps_with_efficiency_soh_discharge_and_deemed_paid_separation() -> (
    None
):
    spec = _probe_spec(
        pcs_charge_mw=40.0,
        pcs_discharge_mw=20.0,
        nominal_energy_mwh=50.0,
        charge_efficiency=0.90,
        discharge_efficiency=0.90,
        soh=0.90,  # usable = 45 MWh; window [4.5, 40.5] MWh; init = 31.5 MWh
        soc_min_frac=0.10,
        soc_max_frac=0.90,
        initial_soc_frac=0.70,
    )
    # Step 0: surplus 15 MWh, PCS cap 10 MWh, DC headroom 9 MWh -> AC headroom 10 MWh -> absorbs 10 MWh (fills to 40.5)
    # Step 1: surplus 15 MWh, SoC full -> absorbs 0 MWh, net self = 15 MWh
    # Step 2: gen 10 MWh (below 22.5 cap), operator instructs 5 MWh deemed-paid + scheduled 4 MWh discharge
    report = qualify_chronological_pcs_curtailment(
        generation_mwh=[37.5, 37.5, 10.0],
        export_cap_mw=90.0,
        grid_instructed_mwh=[0.0, 0.0, 5.0],
        timestep_hours=0.25,
        bess_spec=spec,
        discharge_schedule_mwh=[0.0, 0.0, 4.0],
    )
    assert report.steps[0].bess_absorbed_mwh == pytest.approx(10.0)
    assert report.steps[0].soc_after_mwh == pytest.approx(40.5)
    assert report.steps[1].bess_absorbed_mwh == pytest.approx(0.0)
    assert report.steps[1].net_self_curtailed_mwh == pytest.approx(15.0)
    assert report.steps[2].deemed_paid_mwh == pytest.approx(5.0)
    assert report.steps[2].bess_discharged_ac_mwh == pytest.approx(4.0)
    assert report.final_soc_mwh == pytest.approx(40.5 - 4.0 / 0.90)
    assert report.deemed_paid_energy_mwh == pytest.approx(5.0)
    assert (
        report.bess_absorbed_energy_mwh + report.net_self_curtailed_energy_mwh
        == pytest.approx(report.self_curtailed_pre_bess_mwh)
    )


def test_hostile_negative_controls_fail_closed() -> None:
    with pytest.raises(
        PCSCurtailmentQualificationError, match="rated_power_evidence_ref"
    ):
        _probe_spec(rated_power_evidence_ref="   ")

    with pytest.raises(PCSCurtailmentQualificationError, match="pcs_charge_mw"):
        _probe_spec(pcs_charge_mw=0.0)

    with pytest.raises(PCSCurtailmentQualificationError, match="electrical_connection"):
        _probe_spec(electrical_connection="unknown_bus")

    with pytest.raises(PCSCurtailmentQualificationError, match="double-counting"):
        qualify_chronological_pcs_curtailment(
            generation_mwh=[36.75],
            export_cap_mw=90.0,
            grid_instructed_mwh=[0.0],
            timestep_hours=0.25,
            bess_spec=_probe_spec(),
            discharge_schedule_mwh=[1.0],
        )

    with pytest.raises(PCSCurtailmentQualificationError, match="finite"):
        qualify_chronological_pcs_curtailment(
            generation_mwh=[math.nan],
            export_cap_mw=90.0,
            grid_instructed_mwh=[0.0],
            timestep_hours=0.25,
            bess_spec=_probe_spec(),
        )

    with pytest.raises(PCSCurtailmentQualificationError, match="not bool"):
        qualify_chronological_pcs_curtailment(
            generation_mwh=[True],
            export_cap_mw=90.0,
            grid_instructed_mwh=[0.0],
            timestep_hours=0.25,
            bess_spec=_probe_spec(),
        )
