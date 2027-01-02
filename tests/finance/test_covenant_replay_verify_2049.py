"""Positive and hostile negative controls for R10 covenant replay verification (#2049)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.scenario_loader import load_scenario_config
from finance.covenant_replay_verify import (
    EXPECTED_SCHEMA_VERSION,
    CovenantReplayError,
    verify_covenant_replay_file,
    verify_covenant_replay_ledger,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _valid_ledger() -> dict[str, object]:
    return {
        "schema_version": EXPECTED_SCHEMA_VERSION,
        "scenario_id": "dutchbay_lendercase_2025Q4",
        "lockup_dscr_threshold": 1.20,
        "default_dscr_threshold": 1.05,
        "opening_reserve_balance_usd": 50.0,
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


def test_verify_ledger_rejects_malformed_top_level_and_type_boundaries() -> None:
    with pytest.raises(CovenantReplayError, match="payload must be a mapping"):
        verify_covenant_replay_ledger(["bad"])  # type: ignore[arg-type]

    bad_schema = copy.deepcopy(_valid_ledger())
    bad_schema["schema_version"] = "wrong-v0"
    with pytest.raises(CovenantReplayError, match="schema_version must be"):
        verify_covenant_replay_ledger(bad_schema)

    bad_scenario = copy.deepcopy(_valid_ledger())
    bad_scenario["scenario_id"] = "   "
    with pytest.raises(CovenantReplayError, match="non-empty string"):
        verify_covenant_replay_ledger(bad_scenario)

    bad_lockup = copy.deepcopy(_valid_ledger())
    bad_lockup["lockup_dscr_threshold"] = 0.0
    with pytest.raises(CovenantReplayError, match="strictly positive"):
        verify_covenant_replay_ledger(bad_lockup)

    bad_default = copy.deepcopy(_valid_ledger())
    bad_default["default_dscr_threshold"] = 1.50
    with pytest.raises(CovenantReplayError, match="cannot exceed"):
        verify_covenant_replay_ledger(bad_default)

    empty_periods = copy.deepcopy(_valid_ledger())
    empty_periods["periods"] = []
    with pytest.raises(CovenantReplayError, match="non-empty list"):
        verify_covenant_replay_ledger(empty_periods)

    bad_row = copy.deepcopy(_valid_ledger())
    bad_row["periods"] = ["not-a-mapping"]
    with pytest.raises(CovenantReplayError, match="must be a mapping"):
        verify_covenant_replay_ledger(bad_row)

    bad_summary = copy.deepcopy(_valid_ledger())
    bad_summary["summary"] = ["not-a-mapping"]
    with pytest.raises(CovenantReplayError, match="summary must be a mapping"):
        verify_covenant_replay_ledger(bad_summary)


def test_verify_period_numeric_and_zero_debt_service_boundaries() -> None:
    bad_idx = copy.deepcopy(_valid_ledger())
    bad_idx["periods"][0]["period_index"] = 0  # type: ignore[index]
    with pytest.raises(CovenantReplayError, match=">= 1"):
        verify_covenant_replay_ledger(bad_idx)

    bad_flag = copy.deepcopy(_valid_ledger())
    bad_flag["periods"][0]["covenant_locked"] = "false"  # type: ignore[index]
    with pytest.raises(CovenantReplayError, match="must be a bool"):
        verify_covenant_replay_ledger(bad_flag)

    bad_num_type = copy.deepcopy(_valid_ledger())
    bad_num_type["periods"][0]["cfads_usd"] = True  # type: ignore[index]
    with pytest.raises(CovenantReplayError, match="finite number"):
        verify_covenant_replay_ledger(bad_num_type)

    bad_overflow = copy.deepcopy(_valid_ledger())
    bad_overflow["periods"][0]["cfads_usd"] = 10**400  # type: ignore[index]
    with pytest.raises(CovenantReplayError, match="overflows float"):
        verify_covenant_replay_ledger(bad_overflow)

    bad_inf = copy.deepcopy(_valid_ledger())
    bad_inf["periods"][0]["cfads_usd"] = float("inf")  # type: ignore[index]
    with pytest.raises(CovenantReplayError, match="must be finite"):
        verify_covenant_replay_ledger(bad_inf)

    bad_neg_ds = copy.deepcopy(_valid_ledger())
    bad_neg_ds["periods"][0]["debt_service_usd"] = -1.0  # type: ignore[index]
    with pytest.raises(CovenantReplayError, match=">= 0.0"):
        verify_covenant_replay_ledger(bad_neg_ds)

    zero_ds = {
        "schema_version": EXPECTED_SCHEMA_VERSION,
        "scenario_id": "zero_debt_case",
        "lockup_dscr_threshold": 1.20,
        "default_dscr_threshold": 1.05,
        "periods": [
            {
                "period_index": 1,
                "cfads_usd": 50.0,
                "debt_service_usd": 0.0,
                "dscr": None,
                "covenant_locked": False,
                "reserve_balance_usd": 0.0,
                "distribution_usd": 50.0,
            }
        ],
        "summary": {
            "period_count": 1,
            "min_dscr": 1.0,
            "lockup_period_count": 0,
            "default_breach_count": 0,
        },
    }
    with pytest.raises(CovenantReplayError, match="must be null"):
        verify_covenant_replay_ledger(zero_ds)

    zero_ds["summary"]["min_dscr"] = None  # type: ignore[index]
    receipt = verify_covenant_replay_ledger(zero_ds)
    assert receipt.min_dscr is None


def _ledger(
    scenario_id: str, *rows: tuple[float, float, float, float]
) -> dict[str, object]:
    """A ledger of (CFADS, debt service, reserve balance, distribution) rows."""
    periods: list[dict[str, object]] = [
        {
            "period_index": index,
            "cfads_usd": cfads,
            "debt_service_usd": service,
            "dscr": cfads / service if service else None,
            "covenant_locked": bool(service) and cfads / service < 1.2,
            "reserve_balance_usd": reserve,
            "distribution_usd": paid,
        }
        for index, (cfads, service, reserve, paid) in enumerate(rows, start=1)
    ]
    dscrs: list[float] = [
        float(cfads / service) for cfads, service, _, _ in rows if service
    ]
    lockups = sum(
        1 for cfads, service, _, _ in rows if bool(service) and cfads / service < 1.2
    )
    return {
        "schema_version": EXPECTED_SCHEMA_VERSION,
        "scenario_id": scenario_id,
        "lockup_dscr_threshold": 1.20,
        "default_dscr_threshold": 1.05,
        "periods": periods,
        "summary": {
            "period_count": len(periods),
            "min_dscr": min(dscrs) if dscrs else None,
            "lockup_period_count": lockups,
            "default_breach_count": sum(d < 1.05 for d in dscrs),
        },
    }


@pytest.mark.parametrize(
    ("scenario_id", "rows"),
    [
        # Far more than the cash of the only period.
        ("dutchbay_lendercase_2025Q4", [(200.0, 100.0, 0.0, 1e9)]),
        # One dollar more than the cash after debt service.
        ("blue_whale_wind_lot5b_2026", [(200.0, 100.0, 0.0, 101.0)]),
        # The same cash paid out twice.
        ("solar", [(200.0, 100.0, 0.0, 100.0), (150.0, 100.0, 0.0, 51.0)]),
        # Cash that went into the reserve is not there to pay out.
        ("wind", [(200.0, 100.0, 50.0, 100.0), (200.0, 100.0, 90.0, 61.0)]),
        # An earlier shortfall is made good first.
        ("hydro", [(80.0, 100.0, 0.0, 0.0), (200.0, 100.0, 0.0, 81.0)]),
        # The first period's reserve was filled from its own cash.
        ("bess", [(200.0, 100.0, 50.0, 51.0)]),
        ("hybrid", [(200.0, 100.0, 50.0, 0.0), (200.0, 100.0, 0.0, 201.0)]),
        # A reserve that nothing explains is no proof of cash.
        ("rooftop", [(0.0, 0.0, 500.0, 1.0)]),
    ],
)
def test_a_distribution_larger_than_the_cash_is_refused(
    scenario_id: str, rows: list[tuple[float, float, float, float]]
) -> None:
    with pytest.raises(CovenantReplayError, match="more than the cash available"):
        verify_covenant_replay_ledger(_ledger(scenario_id, *rows))


@pytest.mark.parametrize(
    "rows",
    [
        # Everything paid out.
        [(200.0, 100.0, 0.0, 100.0)],
        # Cash held back in one period and paid in the next.
        [(200.0, 100.0, 0.0, 40.0), (150.0, 100.0, 0.0, 110.0)],
        # The reserve is released at the end.
        [(200.0, 100.0, 50.0, 50.0), (150.0, 0.0, 0.0, 200.0)],
        # Rounding in real amounts.
        [(33_333_333.33, 0.1 + 0.2, 0.0, 33_333_333.33 - 0.3)] * 3,
    ],
)
def test_a_funded_distribution_is_accepted(
    rows: list[tuple[float, float, float, float]],
) -> None:
    receipt = verify_covenant_replay_ledger(_ledger("any_project", *rows))
    assert receipt.period_count == len(rows)


def test_negative_distribution_cannot_manufacture_cash_or_bypass_lockup() -> None:
    with pytest.raises(CovenantReplayError, match="distribution_usd must be >= 0.0"):
        verify_covenant_replay_ledger(
            _ledger(
                "any_project",
                (80.0, 100.0, 0.0, -20.0),
                (200.0, 100.0, 0.0, 100.0),
            )
        )


def test_an_opening_reserve_counts_only_when_the_ledger_states_it() -> None:
    rows = [(200.0, 100.0, 50.0, 100.0), (150.0, 0.0, 0.0, 200.0)]
    ledger = _ledger("dutchbay_lendercase_2025Q4", *rows)
    with pytest.raises(CovenantReplayError, match="opening_reserve_balance_usd"):
        verify_covenant_replay_ledger(ledger)
    stated = {**ledger, "opening_reserve_balance_usd": 50.0}
    assert verify_covenant_replay_ledger(stated).period_count == 2
    for wrong in (49.0, -1.0, True, "50", None, float("nan")):
        with pytest.raises(CovenantReplayError):
            verify_covenant_replay_ledger(
                {**ledger, "opening_reserve_balance_usd": wrong}
            )


@pytest.mark.parametrize(
    "scenario",
    ["dutchbay_lendercase_2025Q4", "nepal_mini_hydro_screening", "example_b"],
)
def test_a_payout_raised_by_the_first_years_reserve_is_refused(scenario: str) -> None:
    config = load_scenario_config(str(REPO_ROOT / "scenarios" / f"{scenario}.yaml"))
    result = run_v14_pipeline(config=dict(config))["equity_distribution"]
    # Realized operating settlement ledgers report non-negative equity payouts;
    # balloon-shortfall equity cure calls (when equity_distribution_usd < 0 on a
    # balloon-resolution period) are sponsor cure inflows, not distributions.
    rows = [
        (
            year["cf_pre_debt_usd"],
            year["debt_service_usd"] + year.get("balloon_resolution_usd", 0.0),
            year["reserve_balance_usd"],
            max(0.0, year["equity_distribution_usd"]),
        )
        for year in result["annual_distributions"]
    ]
    ledger = _ledger(scenario, *rows)
    assert verify_covenant_replay_ledger(ledger).period_count == len(rows)

    first_reserve = rows[0][2]
    assert first_reserve > 1e5
    paying = next(i for i, row in enumerate(rows) if row[3] > 0)
    cfads, service, reserve, paid = rows[paying]
    rows[paying] = (cfads, service, reserve, paid + 0.999 * first_reserve)
    with pytest.raises(CovenantReplayError, match="more than the cash available"):
        verify_covenant_replay_ledger(_ledger(scenario, *rows))


def test_verify_file_rejects_directory_oversize_malformed_and_non_object(
    tmp_path: Path,
) -> None:
    with pytest.raises(CovenantReplayError, match="not a regular file"):
        verify_covenant_replay_file(tmp_path)

    oversize = tmp_path / "big.json"
    oversize.write_text(json.dumps(_valid_ledger()), encoding="utf-8")
    with pytest.raises(CovenantReplayError, match="exceeds 16 bytes"):
        verify_covenant_replay_file(oversize, max_bytes=16)

    bad_json = tmp_path / "bad.json"
    bad_json.write_bytes(b"\xff\xfe")
    with pytest.raises(CovenantReplayError, match="Malformed UTF-8 or JSON"):
        verify_covenant_replay_file(bad_json)

    list_json = tmp_path / "list.json"
    list_json.write_text("[]", encoding="utf-8")
    with pytest.raises(CovenantReplayError, match="root must be an object"):
        verify_covenant_replay_file(list_json)
