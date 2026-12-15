"""Synthetic quarter-hour balanced-cycle regression; not project evidence."""

from dataclasses import replace
from fractions import Fraction as F

import pytest

from analytics.storage_dispatch import simulate_dispatch
from analytics.storage_dispatch_contracts import ChronologicalDispatchInput
from tests.contracts.test_storage_dispatch_contracts import raw_envelope


@pytest.mark.parametrize("power,energy", [(F("40.32"), F(165)), (F("50.4"), F(175))])
@pytest.mark.parametrize("eta", [F("0.85"), F("0.92")])
@pytest.mark.parametrize("soh", [F("0.8"), F(1)])
def test_balanced_quarter_hour_cycles(power: F, energy: F, eta: F, soh: F) -> None:
    charge = power / 4
    stored = charge * eta
    delivered = stored * eta
    initial = energy * soh / 2
    generation = F("36.75")
    export = F("22.5")
    raw = raw_envelope()
    raw.update(
        sizing={"power_mw": float(power), "duration_h": float(energy / power)},
        timestamps_utc=[
            f"2026-01-01T00:{minute:02d}:00Z" for minute in (0, 15, 30, 45)
        ],
        step_h=0.25,
        wind_generation_mwh=[float(generation), 0.0] * 2,
        solar_generation_mwh=[0.0] * 4,
        dispatch_instruction_mw=[-float(power), float(delivered * 4)] * 2,
        poc_limit_mw=[90.0] * 4,
        wind_outage=[False] * 4,
        solar_outage=[False] * 4,
        bess_outage=[False] * 4,
        poc_outage=[False] * 4,
        charge_source=["renewable", "none"] * 2,
        charge_efficiency=float(eta),
        discharge_efficiency=float(eta),
        soh_fraction=float(soh),
        minimum_soc_fraction=0.1,
        maximum_soc_fraction=0.9,
        initial_soc_fraction=0.5,
        final_soc_fraction=0.5,
    )
    cfg = ChronologicalDispatchInput.from_mapping(raw)
    result = simulate_dispatch(cfg)
    assert result.feasible
    assert result.model_dump()["bankable"] is False
    assert result.model_dump()["input_sha256"] == cfg.sha256
    for index, row in enumerate(result.steps):
        charging = index % 2 == 0
        assert row.soc_start_mwh == pytest.approx(
            float(initial if charging else initial + stored)
        )
        assert row.soc_end_mwh == pytest.approx(
            float(initial + stored if charging else initial)
        )
        assert row.wind_to_bess_mwh == pytest.approx(float(charge if charging else 0))
        assert row.bess_to_poc_mwh == pytest.approx(float(0 if charging else delivered))
        assert row.charge_loss_mwh == pytest.approx(
            float(charge - stored if charging else 0)
        )
        assert row.discharge_loss_mwh == pytest.approx(
            float(0 if charging else stored - delivered)
        )
        assert row.wind_to_poc_mwh == pytest.approx(float(export if charging else 0))
        assert row.wind_curtailed_mwh == pytest.approx(
            float(generation - charge - export if charging else 0)
        )
        assert row.grid_to_bess_mwh == row.solar_to_bess_mwh == 0
        assert row.unmet_charge_mwh == pytest.approx(0)
        assert row.unmet_discharge_mwh == pytest.approx(0)
    for field in ("soc_end_mwh", "charge_loss_mwh", "wind_curtailed_mwh"):
        corrupted = replace(
            result.steps[0], **{field: getattr(result.steps[0], field) + 0.1}
        )
        with pytest.raises(ValueError):
            replace(result, steps=(corrupted, *result.steps[1:]))
