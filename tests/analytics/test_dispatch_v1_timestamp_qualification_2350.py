"""Reproduction and strict qualification tests for hourly-v1 timestamps (#2350)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from analytics.storage_dispatch import simulate_dispatch
from analytics.storage_dispatch_contracts import (
    ChronologicalDispatchInput,
    DispatchStep,
)
from analytics.storage_dispatch_qualification import (
    DispatchTimestampQualificationError,
    qualify_dispatch_ledger,
    qualify_raw_mapping_timestamps,
    qualify_utc_timestamp,
)
from analytics.storage_sizing import BessSizing


class _SpoofedDatetime(datetime):
    """Hostile datetime subclass whose isoformat() diverges from canonical UTC replay."""

    def isoformat(self, sep: str = "T", timespec: str = "auto") -> str:
        return "2026-01-01T00:00:00+00:00#forged"


def _base_mapping(timestamps: list[Any]) -> dict[str, Any]:
    n = len(timestamps)
    return {
        "sizing": {"power_mw": 10.0, "duration_h": 2.0, "energy_mwh": 20.0},
        "timestamps_utc": timestamps,
        "step_h": 1.0,
        "wind_generation_mwh": [12.0] * n,
        "solar_generation_mwh": [0.0] * n,
        "dispatch_instruction_mw": [-2.0] + [2.0] * (n - 1),
        "poc_limit_mw": [25.0] * n,
        "wind_outage": [False] * n,
        "solar_outage": [False] * n,
        "bess_outage": [False] * n,
        "poc_outage": [False] * n,
        "charge_source": ["renewable"] + ["none"] * (n - 1),
        "charge_efficiency": 0.9,
        "discharge_efficiency": 0.9,
        "soh_fraction": 1.0,
        "minimum_soc_fraction": 0.1,
        "maximum_soc_fraction": 0.9,
        "initial_soc_fraction": 0.5,
        "final_soc_fraction": 0.5,
        "poc_flow_basis": "gross_sum",
        "allocation_policy": "charge_then_generation_then_discharge",
        "tariff_terms": "synthetic-test-tariff-provenance",
        "ld_terms": "synthetic-test-ld-provenance",
        "provenance": "synthetic-2350-qualification",
    }


def test_legitimate_v1_receipt_qualifies_and_replays_identically() -> None:
    raw = _base_mapping(
        [
            "2026-01-01T00:00:00.123456Z",
            "2026-01-01T01:00:00.123456+00:00",
        ]
    )
    qualified_ts = qualify_raw_mapping_timestamps(raw)
    assert len(qualified_ts) == 2

    inputs = ChronologicalDispatchInput.from_mapping(raw)
    ledger = simulate_dispatch(inputs)
    receipt = qualify_dispatch_ledger(ledger)

    assert receipt.receipt_version == "dutchbay.chronological_dispatch.v1"
    assert receipt.input_sha256 == inputs.sha256
    assert receipt.replayed_input_sha256 == inputs.sha256
    assert receipt.step_count == 2
    assert receipt.first_timestamp_utc == "2026-01-01T00:00:00.123456Z"
    assert receipt.last_timestamp_utc == "2026-01-01T01:00:00.123456Z"
    assert receipt.bankable is False
    assert receipt.retroactive_blessing is False


@pytest.mark.parametrize(
    "bad_iso",
    [
        "2026-01-01T00:00:00.1234567Z",
        "2026-01-01T00:00:00.123456789Z",
        "2026-01-01T00:00:00+00:00:00.1",
        "2026-01-01T00:00:00-00:00",
        "2026-01-01T00:00:00",
        "2026-01-01T05:30:00+05:30",
    ],
)
def test_submicrosecond_and_noncanonical_iso_offsets_rejected(bad_iso: str) -> None:
    with pytest.raises(DispatchTimestampQualificationError):
        qualify_utc_timestamp(bad_iso)


def test_reproduces_base_submicrosecond_truncation_and_strict_boundary_catches_it() -> (
    None
):
    # Reproduce inherited base behavior: Python 3.12 fromisoformat silently truncates nanoseconds.
    raw = _base_mapping(
        [
            "2026-01-01T00:00:00.123456789Z",
            "2026-01-01T01:00:00.123456789Z",
        ]
    )
    with pytest.raises(ValueError, match="sub-microsecond precision"):
        ChronologicalDispatchInput.from_mapping(raw)

    # Strict #2350 qualification fails closed on sub-microsecond truncation.
    with pytest.raises(
        DispatchTimestampQualificationError, match="microsecond precision"
    ):
        qualify_raw_mapping_timestamps(raw)


def test_reproduces_base_datetime_subclass_and_strict_boundary_rejects_it() -> None:
    spoofed_0 = _SpoofedDatetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    spoofed_1 = _SpoofedDatetime(2026, 1, 1, 1, 0, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="datetime subtype"):
        ChronologicalDispatchInput(
            sizing=BessSizing(power_mw=10.0, duration_h=2.0, energy_mwh=20.0),
            timestamps_utc=(spoofed_0, spoofed_1),
            step_h=1.0,
            wind_generation_mwh=(12.0, 12.0),
            solar_generation_mwh=(0.0, 0.0),
            dispatch_instruction_mw=(-2.0, 2.0),
            poc_limit_mw=(25.0, 25.0),
            wind_outage=(False, False),
            solar_outage=(False, False),
            bess_outage=(False, False),
            poc_outage=(False, False),
            charge_source=("renewable", "none"),
            charge_efficiency=0.9,
            discharge_efficiency=0.9,
            soh_fraction=1.0,
            minimum_soc_fraction=0.1,
            maximum_soc_fraction=0.9,
            initial_soc_fraction=0.5,
            final_soc_fraction=0.5,
            poc_flow_basis="gross_sum",
            allocation_policy="charge_then_generation_then_discharge",
            tariff_terms="synthetic-test-tariff-provenance",
            ld_terms="synthetic-test-ld-provenance",
            provenance="synthetic-2350-subclass-repro",
        )


def test_forged_dispatch_step_timestamp_rejected() -> None:
    # Base DispatchStep accepts a string timestamp via _utc(), and accepts a datetime subclass.
    with pytest.raises(ValueError, match="UTC datetimes"):
        DispatchStep(
            timestamp_utc="2026-01-01T00:00:00Z",  # type: ignore[arg-type]
            wind_outage_mwh=0.0,
            solar_outage_mwh=0.0,
            wind_to_bess_mwh=0.0,
            solar_to_bess_mwh=0.0,
            grid_to_bess_mwh=0.0,
            wind_to_poc_mwh=0.0,
            solar_to_poc_mwh=0.0,
            bess_to_poc_mwh=0.0,
            wind_curtailed_mwh=0.0,
            solar_curtailed_mwh=0.0,
            charge_loss_mwh=0.0,
            discharge_loss_mwh=0.0,
            soc_start_mwh=10.0,
            soc_end_mwh=10.0,
            unmet_charge_mwh=0.0,
            unmet_discharge_mwh=0.0,
        )

    with pytest.raises(ValueError, match="datetime subtype"):
        DispatchStep(
            timestamp_utc=_SpoofedDatetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
            wind_outage_mwh=0.0,
            solar_outage_mwh=0.0,
            wind_to_bess_mwh=0.0,
            solar_to_bess_mwh=0.0,
            grid_to_bess_mwh=0.0,
            wind_to_poc_mwh=0.0,
            solar_to_poc_mwh=0.0,
            bess_to_poc_mwh=0.0,
            wind_curtailed_mwh=0.0,
            solar_curtailed_mwh=0.0,
            charge_loss_mwh=0.0,
            discharge_loss_mwh=0.0,
            soc_start_mwh=10.0,
            soc_end_mwh=10.0,
            unmet_charge_mwh=0.0,
            unmet_discharge_mwh=0.0,
        )


def test_qualification_error_paths_and_boundaries() -> None:
    from datetime import timedelta

    from analytics.storage_dispatch_qualification import (
        DispatchTimestampQualificationError,
        qualify_dispatch_input,
        qualify_dispatch_ledger,
        qualify_dispatch_step,
        qualify_raw_mapping_timestamps,
        qualify_utc_timestamp,
    )

    with pytest.raises(DispatchTimestampQualificationError, match="valid calendar UTC"):
        qualify_utc_timestamp("2026-02-30T00:00:00Z")

    with pytest.raises(DispatchTimestampQualificationError, match="exact datetime"):
        qualify_utc_timestamp(_SpoofedDatetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc))

    with pytest.raises(DispatchTimestampQualificationError, match="exact UTC offset 0"):
        qualify_utc_timestamp(
            datetime(2026, 1, 1, 0, 0, tzinfo=timezone(timedelta(hours=5)))
        )

    with pytest.raises(DispatchTimestampQualificationError, match="must be a mapping"):
        qualify_raw_mapping_timestamps(["not-a-mapping"])  # type: ignore[arg-type]

    with pytest.raises(DispatchTimestampQualificationError, match="non-empty sequence"):
        qualify_raw_mapping_timestamps({"timestamps_utc": []})

    with pytest.raises(
        DispatchTimestampQualificationError, match="strictly consecutive hourly UTC"
    ):
        qualify_raw_mapping_timestamps(
            {
                "timestamps_utc": [
                    "2026-01-01T00:00:00Z",
                    "2026-01-01T02:00:00Z",
                ]
            }
        )

    with pytest.raises(
        DispatchTimestampQualificationError, match="exact ChronologicalDispatchInput"
    ):
        qualify_dispatch_input(object())  # type: ignore[arg-type]

    with pytest.raises(DispatchTimestampQualificationError, match="exact DispatchStep"):
        qualify_dispatch_step(object())  # type: ignore[arg-type]

    with pytest.raises(
        DispatchTimestampQualificationError, match="exact DispatchLedger"
    ):
        qualify_dispatch_ledger(object())  # type: ignore[arg-type]

    step = DispatchStep(
        timestamp_utc=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
        wind_outage_mwh=0.0,
        solar_outage_mwh=0.0,
        wind_to_bess_mwh=0.0,
        solar_to_bess_mwh=0.0,
        grid_to_bess_mwh=0.0,
        wind_to_poc_mwh=0.0,
        solar_to_poc_mwh=0.0,
        bess_to_poc_mwh=0.0,
        wind_curtailed_mwh=0.0,
        solar_curtailed_mwh=0.0,
        charge_loss_mwh=0.0,
        discharge_loss_mwh=0.0,
        soc_start_mwh=10.0,
        soc_end_mwh=10.0,
        unmet_charge_mwh=0.0,
        unmet_discharge_mwh=0.0,
    )
    with pytest.raises(
        DispatchTimestampQualificationError, match="timestamp_utc mismatch"
    ):
        qualify_dispatch_step(
            step,
            expected_timestamp_utc=datetime(2026, 1, 1, 1, 0, tzinfo=timezone.utc),
        )
