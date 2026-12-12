"""Positive and hostile negative controls for R10 covenant replay verification (#2049)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from finance.covenant_replay_verify import (
    EXPECTED_SCHEMA_VERSION,
    CovenantReplayError,
    verify_covenant_replay_file,
    verify_covenant_replay_ledger,
)


def _valid_ledger() -> dict[str, object]:
    return {
        "schema_version": EXPECTED_SCHEMA_VERSION,
        "scenario_id": "dutchbay_lendercase_2025Q4",
        "lockup_dscr_threshold": 1.20,
        "default_dscr_threshold": 1.05,
        "periods": [
            {
                "period_index": 1,
                "cfads_usd": 135.0,
                "debt_service_usd": 100.0,
                "dscr": 1.35,
                "covenant_locked": False,
                "reserve_balance_usd": 50.0,
                "distribution_usd": 35.0,
            },
            {
                "period_index": 2,
                "cfads_usd": 115.0,
                "debt_service_usd": 100.0,
                "dscr": 1.15,
                "covenant_locked": True,
                "reserve_balance_usd": 50.0,
                "distribution_usd": 0.0,
            },
            {
                "period_index": 3,
                "cfads_usd": 100.0,
                "debt_service_usd": 100.0,
                "dscr": 1.00,
                "covenant_locked": True,
                "reserve_balance_usd": 50.0,
                "distribution_usd": 0.0,
            },
            {
                "period_index": 4,
                "cfads_usd": 140.0,
                "debt_service_usd": 0.0,
                "dscr": None,
                "covenant_locked": False,
                "reserve_balance_usd": 0.0,
                "distribution_usd": 140.0,
            },
        ],
        "summary": {
            "period_count": 4,
            "min_dscr": 1.00,
            "lockup_period_count": 2,
            "default_breach_count": 1,
        },
    }


def test_verify_covenant_replay_ledger_and_file_accept_valid_payload(
    tmp_path: Path,
) -> None:
    ledger = _valid_ledger()
    receipt = verify_covenant_replay_ledger(ledger)
    assert receipt.schema_version == EXPECTED_SCHEMA_VERSION
    assert receipt.scenario_id == "dutchbay_lendercase_2025Q4"
    assert receipt.period_count == 4
    assert receipt.min_dscr == pytest.approx(1.00)
    assert receipt.lockup_period_count == 2
    assert receipt.default_breach_count == 1
    assert len(receipt.ledger_sha256) == 64
    assert receipt.lender_covenant_waiver_granted is False
    assert receipt.independent_r3_approved is False

    ledger_path = tmp_path / "r10_ledger.json"
    ledger_path.write_text(json.dumps(ledger), encoding="utf-8")
    file_receipt = verify_covenant_replay_file(ledger_path)
    assert file_receipt == receipt


def test_verify_rejects_distribution_leakage_during_covenant_lockup() -> None:
    ledger = copy.deepcopy(_valid_ledger())
    periods = ledger["periods"]
    assert isinstance(periods, list)
    periods[1]["distribution_usd"] = 5.0
    with pytest.raises(CovenantReplayError, match="leaks positive equity cash"):
        verify_covenant_replay_ledger(ledger)


def test_verify_rejects_missing_lockup_flag_when_dscr_below_threshold() -> None:
    ledger = copy.deepcopy(_valid_ledger())
    periods = ledger["periods"]
    assert isinstance(periods, list)
    periods[1]["covenant_locked"] = False
    with pytest.raises(CovenantReplayError, match="covenant_locked must be True"):
        verify_covenant_replay_ledger(ledger)


def test_verify_rejects_tampered_dscr_and_fabricated_zero_debt_dscr() -> None:
    bad_dscr = copy.deepcopy(_valid_ledger())
    periods = bad_dscr["periods"]
    assert isinstance(periods, list)
    periods[0]["dscr"] = 1.50
    with pytest.raises(CovenantReplayError, match="dscr mismatch"):
        verify_covenant_replay_ledger(bad_dscr)

    bad_zero_ds = copy.deepcopy(_valid_ledger())
    periods2 = bad_zero_ds["periods"]
    assert isinstance(periods2, list)
    periods2[3]["dscr"] = 999.0
    with pytest.raises(CovenantReplayError, match="must be null"):
        verify_covenant_replay_ledger(bad_zero_ds)


def test_verify_rejects_summary_parity_drift() -> None:
    for field, wrong_value in (
        ("min_dscr", 1.15),
        ("lockup_period_count", 1),
        ("default_breach_count", 0),
        ("period_count", 3),
    ):
        ledger = copy.deepcopy(_valid_ledger())
        summary = ledger["summary"]
        assert isinstance(summary, dict)
        summary[field] = wrong_value
        with pytest.raises(CovenantReplayError, match=field):
            verify_covenant_replay_ledger(ledger)


def test_verify_rejects_noncontiguous_or_bool_period_index() -> None:
    bad_gap = copy.deepcopy(_valid_ledger())
    periods = bad_gap["periods"]
    assert isinstance(periods, list)
    periods[1]["period_index"] = 3
    with pytest.raises(CovenantReplayError, match="contiguous"):
        verify_covenant_replay_ledger(bad_gap)

    bad_bool = copy.deepcopy(_valid_ledger())
    periods2 = bad_bool["periods"]
    assert isinstance(periods2, list)
    periods2[0]["period_index"] = True
    with pytest.raises(CovenantReplayError, match="must be an int"):
        verify_covenant_replay_ledger(bad_bool)


def test_verify_file_rejects_symlink_duplicate_keys_and_nonfinite_json(
    tmp_path: Path,
) -> None:
    real_file = tmp_path / "real.json"
    real_file.write_text(json.dumps(_valid_ledger()), encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(real_file)
    with pytest.raises(CovenantReplayError, match="Refused to open"):
        verify_covenant_replay_file(link)

    dup_file = tmp_path / "dup.json"
    dup_file.write_text(
        '{"schema_version": "r10-covenant-replay-v1", "schema_version": "r10-covenant-replay-v1"}',
        encoding="utf-8",
    )
    with pytest.raises(CovenantReplayError, match="Duplicate JSON key"):
        verify_covenant_replay_file(dup_file)

    nan_file = tmp_path / "nan.json"
    nan_file.write_text(
        '{"schema_version": "r10-covenant-replay-v1", "lockup_dscr_threshold": NaN}',
        encoding="utf-8",
    )
    with pytest.raises(CovenantReplayError, match="Non-finite JSON constant"):
        verify_covenant_replay_file(nan_file)
