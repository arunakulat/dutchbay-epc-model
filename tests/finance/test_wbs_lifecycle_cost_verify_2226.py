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


def test_verify_wbs_lifecycle_cost_comprehensive_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. payload not a mapping
    with pytest.raises(WbsLifecycleCostError, match="payload must be a mapping"):
        verify_wbs_lifecycle_cost_ledger("not-a-mapping")  # type: ignore[arg-type]

    # 2. invalid schema_version
    bad_schema = copy.deepcopy(_valid_wbs_ledger())
    bad_schema["schema_version"] = "wrong-version"
    with pytest.raises(WbsLifecycleCostError, match="schema_version must be"):
        verify_wbs_lifecycle_cost_ledger(bad_schema)

    # 3. invalid price_vintage_date ISO / canonical formatting
    bad_date = copy.deepcopy(_valid_wbs_ledger())
    bad_date["price_vintage_date"] = "not-a-date"
    with pytest.raises(WbsLifecycleCostError, match="must be YYYY-MM-DD"):
        verify_wbs_lifecycle_cost_ledger(bad_date)

    non_canonical_date = copy.deepcopy(_valid_wbs_ledger())

    class MockDate:
        @classmethod
        def fromisoformat(cls, s):
            class D:
                def isoformat(self):
                    return "other-string"

            return D()

    monkeypatch.setattr("finance.wbs_lifecycle_cost_verify.date", MockDate)
    with pytest.raises(WbsLifecycleCostError, match="must be canonical YYYY-MM-DD"):
        verify_wbs_lifecycle_cost_ledger(non_canonical_date)
    monkeypatch.undo()

    # 4. _require_decimal checks (boolean, invalid decimal string, non-finite decimal, <= 0, < 0)
    bad_dec_type = copy.deepcopy(_valid_wbs_ledger())
    bad_dec_type["fx_lkr_per_usd"] = True  # type: ignore[dict-item]
    with pytest.raises(WbsLifecycleCostError, match="must be a numeric/decimal value"):
        verify_wbs_lifecycle_cost_ledger(bad_dec_type)

    bad_dec_parse = copy.deepcopy(_valid_wbs_ledger())
    bad_dec_parse["fx_lkr_per_usd"] = "abc"
    with pytest.raises(WbsLifecycleCostError, match="is not a valid decimal"):
        verify_wbs_lifecycle_cost_ledger(bad_dec_parse)

    bad_dec_finite = copy.deepcopy(_valid_wbs_ledger())
    bad_dec_finite["fx_lkr_per_usd"] = float("inf")
    with pytest.raises(WbsLifecycleCostError, match="must be finite"):
        verify_wbs_lifecycle_cost_ledger(bad_dec_finite)

    bad_dec_pos = copy.deepcopy(_valid_wbs_ledger())
    bad_dec_pos["fx_lkr_per_usd"] = "0"
    with pytest.raises(WbsLifecycleCostError, match="must be > 0"):
        verify_wbs_lifecycle_cost_ledger(bad_dec_pos)

    bad_dec_min = copy.deepcopy(_valid_wbs_ledger())
    lines_list = bad_dec_min["lines"]
    assert isinstance(lines_list, list)
    lines_list[0]["native_amount"] = "-1"
    with pytest.raises(WbsLifecycleCostError, match="must be >= 0"):
        verify_wbs_lifecycle_cost_ledger(bad_dec_min)

    # 5. _require_finite_float checks (boolean, overflow, non-finite, min_value)
    from finance.wbs_lifecycle_cost_verify import _require_finite_float

    with pytest.raises(WbsLifecycleCostError, match="must be a finite number"):
        _require_finite_float(True, "x")

    with pytest.raises(WbsLifecycleCostError, match="must be finite"):
        _require_finite_float(float("nan"), "x")

    with pytest.raises(WbsLifecycleCostError, match="must be >= 0.0"):
        _require_finite_float(-1.0, "x", min_value=0.0)

    # 6. lines must be non-empty list / non-mapping line
    no_lines = copy.deepcopy(_valid_wbs_ledger())
    no_lines["lines"] = []
    with pytest.raises(WbsLifecycleCostError, match="lines must be a non-empty list"):
        verify_wbs_lifecycle_cost_ledger(no_lines)

    bad_line_type = copy.deepcopy(_valid_wbs_ledger())
    bad_line_type["lines"] = ["not-a-mapping"]  # type: ignore[list-item]
    with pytest.raises(WbsLifecycleCostError, match="must be a mapping"):
        verify_wbs_lifecycle_cost_ledger(bad_line_type)

    # 7. invalid cost_category or currency
    bad_cat = copy.deepcopy(_valid_wbs_ledger())
    lines_c = bad_cat["lines"]
    assert isinstance(lines_c, list)
    lines_c[0]["cost_category"] = "unknown_cat"
    with pytest.raises(WbsLifecycleCostError, match="cost_category must be one of"):
        verify_wbs_lifecycle_cost_ledger(bad_cat)

    bad_curr = copy.deepcopy(_valid_wbs_ledger())
    lines_curr = bad_curr["lines"]
    assert isinstance(lines_curr, list)
    lines_curr[0]["currency"] = "EUR"
    with pytest.raises(WbsLifecycleCostError, match="currency must be one of"):
        verify_wbs_lifecycle_cost_ledger(bad_curr)

    # 8. non-finite USD projection
    inf_proj = copy.deepcopy(_valid_wbs_ledger())
    lines_inf = inf_proj["lines"]
    assert isinstance(lines_inf, list)
    lines_inf[0][
        "native_amount"
    ] = "1e309"  # causes float('inf') conversion if parsed as float or large decimal
    # Mock or patch float conversion / Fraction to result in non-finite float
    # Or test when fx_rate is extremely large or similar, but line 256 checks math.isfinite(usd_val).
    # Since Decimal to float might overflow or become inf:
    # Actually Decimal('1e1000') overflows float() conversion directly!
    # Let's test Decimal('1e1000') for native_amount when currency == USD:
    inf_proj["lines"][0]["native_amount"] = "1e1000"
    with pytest.raises(OverflowError):
        verify_wbs_lifecycle_cost_ledger(inf_proj)

    # 9. summary must be a mapping
    bad_sum_map = copy.deepcopy(_valid_wbs_ledger())
    bad_sum_map["summary"] = "not-a-mapping"  # type: ignore[dict-item]
    with pytest.raises(WbsLifecycleCostError, match="summary must be a mapping"):
        verify_wbs_lifecycle_cost_ledger(bad_sum_map)

    # 10. financed_capex_usd <= 0 when provided
    zero_fin = copy.deepcopy(_valid_wbs_ledger())
    zero_fin["financed_capex_usd"] = 0.0
    with pytest.raises(WbsLifecycleCostError, match="financed_capex_usd must be > 0"):
        verify_wbs_lifecycle_cost_ledger(zero_fin)

    # 11. verify_wbs_lifecycle_cost_file error paths: max_bytes invalid type/value, non-regular file, file size exceeded
    valid_ledger_bytes = json.dumps(_valid_wbs_ledger()).encode("utf-8")
    p = tmp_path / "ledger.json"
    p.write_bytes(valid_ledger_bytes)

    with pytest.raises(WbsLifecycleCostError, match="max_bytes must be a positive int"):
        verify_wbs_lifecycle_cost_file(p, max_bytes=0)

    with pytest.raises(WbsLifecycleCostError, match="max_bytes must be a positive int"):
        verify_wbs_lifecycle_cost_file(p, max_bytes="1000")  # type: ignore[arg-type]

    with pytest.raises(WbsLifecycleCostError, match="is not a regular file"):
        verify_wbs_lifecycle_cost_file(tmp_path)

    with pytest.raises(WbsLifecycleCostError, match="exceeds"):
        verify_wbs_lifecycle_cost_file(p, max_bytes=5)

    # file exceeded while reading (if file grows or max_bytes smaller than read)
    # also non-dict JSON root:
    non_dict_file = tmp_path / "non_dict.json"
    non_dict_file.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(
        WbsLifecycleCostError, match="WBS ledger JSON root must be an object"
    ):
        verify_wbs_lifecycle_cost_file(non_dict_file)

    # malformed UTF-8 in file
    bad_utf8 = tmp_path / "bad_utf8.json"
    bad_utf8.write_bytes(b"\\xff\\xff")
    with pytest.raises(WbsLifecycleCostError, match="Malformed UTF-8 or JSON"):
        verify_wbs_lifecycle_cost_file(bad_utf8)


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
