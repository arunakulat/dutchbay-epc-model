"""Positive and hostile negative controls for ANN-C WBS lifecycle cost verification (#2226)."""

from __future__ import annotations

import copy
import json
from decimal import Decimal
from pathlib import Path

import pytest

from finance.wbs_lifecycle_cost_verify import (
    EXPECTED_SCHEMA_VERSION,
    WbsLifecycleCostError,
    verify_wbs_lifecycle_cost_file,
    verify_wbs_lifecycle_cost_ledger,
)


def _valid_wbs_ledger() -> dict[str, object]:
    # FX = 300 LKR/USD:
    # WBS-01 capex: 100,000,000 USD
    # WBS-02 capex: 3,000,000,000 LKR = 10,000,000 USD -> total capex = 110,000,000 USD
    # WBS-03 opex_annual: 600,000,000 LKR = 2,000,000 USD
    # WBS-04 replacement: 5,000,000 USD
    # WBS-05 decommissioning: 1,500,000 USD
    # lifecycle_total_usd = 118,500,000 USD; financed_capex_usd = 120,000,000 USD (10M BOP residual)
    return {
        "schema_version": EXPECTED_SCHEMA_VERSION,
        "price_basis_id": "ANN-C-2026Q4-BASE",
        "price_vintage_date": "2026-10-01",
        "fx_date": "2026-10-01",
        "fx_source": "CBSL_MID_2026-10-01",
        "fx_lkr_per_usd": "300",
        "financed_capex_usd": 120_000_000.0,
        "lines": [
            {
                "wbs_code": "ANN-C.COST.01",
                "asset_id": "wind_wtg",
                "component_id": "turbine_supply",
                "cost_category": "capex",
                "currency": "USD",
                "native_amount": "100000000",
                "evidence_id": "EV-OEM-001",
            },
            {
                "wbs_code": "ANN-C.COST.02",
                "asset_id": "wind_bop",
                "component_id": "civil_foundations",
                "cost_category": "capex",
                "currency": "LKR",
                "native_amount": "3000000000",
                "evidence_id": "EV-EPC-002",
            },
            {
                "wbs_code": "ANN-C.COST.06",
                "asset_id": "wind_om",
                "component_id": "annual_service",
                "cost_category": "opex_annual",
                "currency": "LKR",
                "native_amount": "600000000",
                "evidence_id": "EV-OM-006",
            },
            {
                "wbs_code": "ANN-C.COST.11",
                "asset_id": "bess_pack",
                "component_id": "year10_augmentation",
                "cost_category": "replacement",
                "currency": "USD",
                "native_amount": "5000000",
                "evidence_id": "EV-BESS-011",
            },
            {
                "wbs_code": "ANN-C.COST.15",
                "asset_id": "site_close",
                "component_id": "decommissioning_reserve",
                "cost_category": "decommissioning",
                "currency": "USD",
                "native_amount": "1500000",
                "evidence_id": "EV-DECOM-015",
            },
        ],
        "summary": {
            "capex_usd": 110_000_000.0,
            "opex_annual_usd": 2_000_000.0,
            "replacement_usd": 5_000_000.0,
            "decommissioning_usd": 1_500_000.0,
            "lifecycle_total_usd": 118_500_000.0,
        },
    }


def test_verify_wbs_lifecycle_cost_ledger_and_file_accept_valid_payload(
    tmp_path: Path,
) -> None:
    ledger = _valid_wbs_ledger()
    receipt = verify_wbs_lifecycle_cost_ledger(ledger)
    assert receipt.schema_version == EXPECTED_SCHEMA_VERSION
    assert receipt.fx_lkr_per_usd == Decimal("300")
    assert receipt.line_count == 5
    assert receipt.capex_usd == pytest.approx(110_000_000.0)
    assert receipt.opex_annual_usd == pytest.approx(2_000_000.0)
    assert receipt.replacement_usd == pytest.approx(5_000_000.0)
    assert receipt.decommissioning_usd == pytest.approx(1_500_000.0)
    assert receipt.lifecycle_total_usd == pytest.approx(118_500_000.0)
    assert receipt.capex_residual_usd == pytest.approx(10_000_000.0)
    assert len(receipt.ledger_sha256) == 64
    assert receipt.bankable_cost_certified is False
    assert receipt.independent_r3_approved is False

    ledger_path = tmp_path / "ann_c_wbs.json"
    ledger_path.write_text(json.dumps(ledger), encoding="utf-8")
    assert verify_wbs_lifecycle_cost_file(ledger_path) == receipt


def test_verify_rejects_missing_evidence_id_and_duplicate_wbs_key() -> None:
    no_ev = copy.deepcopy(_valid_wbs_ledger())
    lines = no_ev["lines"]
    assert isinstance(lines, list)
    lines[0]["evidence_id"] = "   "
    with pytest.raises(WbsLifecycleCostError, match="evidence_id"):
        verify_wbs_lifecycle_cost_ledger(no_ev)

    dup = copy.deepcopy(_valid_wbs_ledger())
    lines2 = dup["lines"]
    assert isinstance(lines2, list)
    lines2.append(copy.deepcopy(lines2[0]))
    with pytest.raises(WbsLifecycleCostError, match="duplicates WBS line key"):
        verify_wbs_lifecycle_cost_ledger(dup)


def test_verify_rejects_fx_date_mismatch_and_over_attribution() -> None:
    bad_fx = copy.deepcopy(_valid_wbs_ledger())
    bad_fx["fx_date"] = "2026-10-02"
    with pytest.raises(WbsLifecycleCostError, match="fx_date"):
        verify_wbs_lifecycle_cost_ledger(bad_fx)

    over = copy.deepcopy(_valid_wbs_ledger())
    over["financed_capex_usd"] = 100_000_000.0
    with pytest.raises(WbsLifecycleCostError, match="over-attributes"):
        verify_wbs_lifecycle_cost_ledger(over)


def test_verify_rejects_summary_rollup_drift() -> None:
    bad_sum = copy.deepcopy(_valid_wbs_ledger())
    summary = bad_sum["summary"]
    assert isinstance(summary, dict)
    summary["lifecycle_total_usd"] = 119_000_000.0
    with pytest.raises(WbsLifecycleCostError, match="lifecycle_total_usd"):
        verify_wbs_lifecycle_cost_ledger(bad_sum)


def test_verify_file_rejects_symlink_duplicate_keys_and_nonfinite_json(
    tmp_path: Path,
) -> None:
    real = tmp_path / "real.json"
    real.write_text(json.dumps(_valid_wbs_ledger()), encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    with pytest.raises(WbsLifecycleCostError, match="Refused to open"):
        verify_wbs_lifecycle_cost_file(link)

    dup_file = tmp_path / "dup.json"
    dup_file.write_text(
        '{"schema_version": "ann-c-wbs-lifecycle-v1", "schema_version": "ann-c-wbs-lifecycle-v1"}',
        encoding="utf-8",
    )
    with pytest.raises(WbsLifecycleCostError, match="Duplicate JSON key"):
        verify_wbs_lifecycle_cost_file(dup_file)

    nan_file = tmp_path / "nan.json"
    nan_file.write_text(
        '{"schema_version": "ann-c-wbs-lifecycle-v1", "financed_capex_usd": NaN}',
        encoding="utf-8",
    )
    with pytest.raises(WbsLifecycleCostError, match="Non-finite JSON constant"):
        verify_wbs_lifecycle_cost_file(nan_file)
