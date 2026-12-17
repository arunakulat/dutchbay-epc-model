from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, cast

import pytest

from analytics.emit_selection import EMIT_FLAGS
from scripts.ann_b_finance_parity import (
    FinanceParityResult,
    main,
    verify_finance_parity,
)
from scripts.verify_native_artifact_receipt import (
    ArtifactExpectation,
    ArtifactReceiptError,
    ExpectedEmitter,
    ReceiptRunIdentity,
    capture_closed_native,
)


def make_bundle(root: Path, *, mutate: str = "") -> ArtifactExpectation:
    root.mkdir(exist_ok=True)
    identity = ReceiptRunIdentity(
        config_sha256="a" * 64,
        engine_version="synthetic-test",
        git_sha="b" * 40,
        generated_at="2026-01-01T00:00:00+00:00",
        manifest_schema_version="1.0",
        validation_mode="strict",
        seed=None,
    )
    expectation = ArtifactExpectation(
        run_identity=identity,
        invocation_config_sha256="c" * 64,
        artifact_paths=(
            "summary.json",
            "kpis.json",
            "debt_result.json",
            "equity_distribution.json",
            "annual_rows.csv",
            "executive_workbook.xlsx",
        ),
        emitters=tuple(
            ExpectedEmitter(
                flag=flag,
                source="explicit",
                planned_status="run" if flag == "emit_executive_workbook" else "off",
                artifact_paths=(
                    ("executive_workbook.xlsx",)
                    if flag == "emit_executive_workbook"
                    else ()
                ),
            )
            for flag in sorted(EMIT_FLAGS)
        ),
    )
    kpis: dict[str, Any] = {
        "total_cfads_usd": 125.0,
        "total_idc_usd": 12.0,
        "total_equity_distributed_usd": 20.0,
        "equity_npv": -2.0,
        "equity_irr": None,
        "llcr": 1.4,
        "plcr": 1.6,
        "min_dscr": 1.25,
    }
    annual: list[dict[str, Any]] = [{"cfads_usd": 75.0}, {"cfads_usd": 50.0}]
    equity: dict[str, Any] = {
        "annual_distributions": [
            {"equity_distribution_usd": 10.0},
            {"equity_distribution_usd": 10.0},
        ],
        "equity_summary": {
            "total_equity_distributed_usd": 20.0,
            "equity_npv": -2.0,
            "equity_irr": None,
        },
        "equity_cashflows_usd": [-100.0, 112.0],
    }
    funding: dict[str, Any] = {
        "sources": {"senior_debt_usd": 80.0, "equity_usd": 37.0},
        "uses": {
            "capex_usd": 100.0,
            "import_levies_usd": 11.0,
            "idc_usd": 12.0,
            "initial_dsra_usd": 5.0,
        },
        "sources_total_usd": 117.0,
        "uses_total_usd": 117.0,
        "balanced": True,
    }
    debt: dict[str, Any] = {
        "idc_by_tranche": {"usd": 10.0, "lkr": 2.0},
        "total_idc": 12.0,
        "llcr": 1.4,
        "plcr": 1.6,
        "min_dscr": 1.3,
        "funding": {"sources_and_uses": funding},
    }
    if mutate == "double_levy":
        funding["uses_total_usd"] = 128.0
    elif mutate == "unknown_funding":
        funding["uses"]["invented_usd"] = 0.0
    elif mutate == "funding_rounding_pass":
        funding["sources_total_usd"] = 117.01
        funding["uses_total_usd"] = 116.98
    elif mutate == "funding_rounding_fail":
        funding["sources_total_usd"] = 117.02
    elif mutate == "fractional_cent":
        funding["uses"]["initial_dsra_usd"] = 5.001
    elif mutate == "levy_exceeds_capex":
        funding["uses"]["import_levies_usd"] = 101.0
    elif mutate == "cfads":
        annual[0]["cfads_usd"] = 76.0
    elif mutate == "boolean":
        annual[0]["cfads_usd"] = True
    elif mutate == "idc":
        debt["idc_by_tranche"]["usd"] = 11.0
    elif mutate == "idc_kpi":
        kpis["total_idc_usd"] = 13.0
    elif mutate == "distribution":
        equity["annual_distributions"][0]["equity_distribution_usd"] = 11.0
    elif mutate == "undefined_irr":
        kpis["equity_irr"] = 0.0
    elif mutate == "missing_irr":
        del kpis["equity_irr"]
    elif mutate == "funding_idc":
        funding["uses"]["idc_usd"] = 13.0
        funding["uses_total_usd"] = 118.0
    elif mutate == "empty_rows":
        annual.clear()
    elif mutate == "empty_distributions":
        equity["annual_distributions"] = []
    elif mutate == "bad_object":
        debt["funding"] = None
    elif mutate == "equity_irr":
        kpis["equity_irr"] = 0.12
        equity["equity_summary"]["equity_irr"] = 0.12
    elif mutate == "irr_root":
        kpis["equity_irr"] = 0.12
        equity["equity_summary"]["equity_irr"] = 0.12
        equity["equity_cashflows_usd"] = [-100.0, 120.0]
    elif mutate == "irr_flows_missing":
        kpis["equity_irr"] = 0.12
        equity["equity_summary"]["equity_irr"] = 0.12
        del equity["equity_cashflows_usd"]
    elif mutate == "irr_below_minus_one":
        kpis["equity_irr"] = -1.5
        equity["equity_summary"]["equity_irr"] = -1.5
    elif mutate == "irr_overflow":
        kpis["equity_irr"] = -0.999999
        equity["equity_summary"]["equity_irr"] = -0.999999
        equity["equity_cashflows_usd"] = [-100.0] + [1e300] * 60
    elif mutate == "llcr_kpi":
        kpis["llcr"] = 1.5
    elif mutate == "plcr_missing":
        del kpis["plcr"]
    elif mutate == "headline_above_engine":
        kpis["min_dscr"] = 1.31
    elif mutate == "engine_undefined":
        debt["llcr"] = None
        debt["plcr"] = None
        debt["min_dscr"] = None
        kpis["llcr"] = 0.0
    plans = {
        e.flag: {"status": e.planned_status, "source": e.source}
        for e in expectation.emitters
    }
    outcomes = {
        e.flag: {
            "planned_status": e.planned_status,
            "actual_status": (
                "succeeded" if e.planned_status == "run" else e.planned_status
            ),
            "source": e.source,
            "artifact_paths": [str(root / f) for f in e.artifact_paths],
        }
        for e in expectation.emitters
    }
    summary = {
        "status": "success",
        "run_manifest": identity.model_dump(),
        "kpis": kpis,
        "debt_result": debt,
        "equity_distribution": equity,
        "annual_rows": annual,
        "emitters": plans,
        "emitter_receipt": {
            "config_sha256": expectation.invocation_config_sha256,
            "cli_exit_code": 0,
            "all_planned_succeeded": True,
            "full_output_coverage": False,
            "n_planned_run": 1,
            "n_succeeded": 1,
            "n_failed": 0,
            "n_not_run": 0,
            "n_off": len(EMIT_FLAGS) - 1,
            "shared_mc_object_id": None,
            "outcomes": outcomes,
        },
    }
    for name, obj in (
        ("summary", summary),
        ("kpis", kpis),
        ("debt_result", debt),
        ("equity_distribution", equity),
    ):
        (root / (name + ".json")).write_text(json.dumps(obj))
    (root / "annual_rows.csv").write_text("cfads_usd\n75\n50\n")
    # Byte-owned workbook stub: finance parity does not parse or claim workbook validation.
    (root / "executive_workbook.xlsx").write_bytes(b"synthetic byte-owned output")
    return expectation


def verify(root: Path, expected: ArtifactExpectation) -> FinanceParityResult:
    receipt = capture_closed_native(root, expected)
    return verify_finance_parity(
        root,
        receipt.canonical_bytes(),
        trusted_sha256=receipt.digest(),
        expected=expected,
        receipt_origin="retrospective",
    )


@pytest.mark.parametrize(
    "mutate", ["", "funding_rounding_pass", "equity_irr", "engine_undefined"]
)
def test_valid_disclosures(tmp_path: Path, mutate: str) -> None:
    root = tmp_path.resolve() / "out"
    expected = make_bundle(root, mutate=mutate)
    result = verify(root, expected)
    assert result.annual_rows == result.equity_rows == 2
    assert result.finance_eligible is False
    assert len(result.checks) == 17
    assert (
        "equity_irr_zeroes_equity_cashflow_npv"
        if mutate == "equity_irr"
        else "equity_irr_root_undefined"
    ) in result.checks
    assert (
        "llcr_engine_undefined" if mutate == "engine_undefined" else "llcr_debt_to_kpi"
    ) in result.checks
    assert result.funding_sources_minus_uses_usd == (
        "0.03" if mutate == "funding_rounding_pass" else "0.00"
    )
    assert json.loads(result.to_json())["receipt_origin"] == "retrospective"


@pytest.mark.parametrize(
    ("mutate", "error"),
    [
        ("double_levy", "funding component totals"),
        ("unknown_funding", "funding line inventory"),
        ("funding_rounding_fail", "funding component totals"),
        ("fractional_cent", "USD cents"),
        ("levy_exceeds_capex", "import levies"),
        ("cfads", "annual_cfads_to_kpi"),
        ("boolean", "invalid numeric"),
        ("idc", "tranche_idc_to_total"),
        ("idc_kpi", "idc_to_kpi"),
        ("distribution", "equity_distributions_to_summary"),
        ("undefined_irr", "invalid numeric"),
        ("missing_irr", "missing native equity KPI"),
        ("funding_idc", "funding_idc_to_debt"),
        ("empty_rows", "annual_rows"),
        ("empty_distributions", "annual_distributions"),
        ("bad_object", "invalid object"),
        ("irr_root", "equity_irr_root"),
        ("irr_flows_missing", "equity cashflows"),
        ("irr_below_minus_one", "equity_irr_root"),
        ("irr_overflow", "equity_irr_root"),
        ("llcr_kpi", "llcr_debt_to_kpi"),
        ("plcr_missing", "missing native coverage KPI: plcr"),
        ("headline_above_engine", "headline_min_dscr"),
    ],
)
def test_rehashed_mismatches(tmp_path: Path, mutate: str, error: str) -> None:
    root = tmp_path.resolve() / "out"
    expected = make_bundle(root, mutate=mutate)
    with pytest.raises(ArtifactReceiptError, match=error):
        verify(root, expected)


def test_standalone_json_type_mismatch(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "out"
    expected = make_bundle(root)
    path = root / "kpis.json"
    data = json.loads(path.read_bytes())
    data["equity_irr"] = False
    path.write_text(json.dumps(data))
    with pytest.raises(ArtifactReceiptError, match="native finance JSON mismatch"):
        verify(root, expected)


def test_wrong_receipt(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "out"
    expected = make_bundle(root)
    receipt = capture_closed_native(root, expected)
    with pytest.raises(ArtifactReceiptError, match="digest mismatch"):
        verify_finance_parity(
            root,
            receipt.canonical_bytes(),
            trusted_sha256="0" * 64,
            expected=expected,
            receipt_origin="retained",
        )
    with pytest.raises(ArtifactReceiptError, match="expectation mismatch"):
        verify_finance_parity(
            root,
            receipt.canonical_bytes(),
            trusted_sha256=receipt.digest(),
            expected=expected.model_copy(update={"invocation_config_sha256": "0" * 64}),
            receipt_origin="retained",
        )


def test_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path.resolve() / "out"
    expected = make_bundle(root)
    receipt = capture_closed_native(root, expected)
    r = tmp_path / "receipt.json"
    e = tmp_path / "expectation.json"
    r.write_bytes(receipt.canonical_bytes())
    e.write_text(expected.model_dump_json())
    monkeypatch.setattr(
        "sys.argv",
        [
            "ann_b_finance_parity",
            "--root",
            str(root),
            "--receipt",
            str(r),
            "--expectation",
            str(e),
            "--trusted-sha256",
            receipt.digest(),
            "--receipt-origin",
            "retained",
        ],
    )
    main()
    output = json.loads(capsys.readouterr().out)
    assert output["schema"] == "dutchbay.ann-b.finance-parity.v1"
    assert output["finance_eligible"] is False


def test_invalid_origin(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "out"
    expected = make_bundle(root)
    receipt = capture_closed_native(root, expected)
    with pytest.raises(ArtifactReceiptError, match="invalid receipt origin"):
        verify_finance_parity(
            root,
            receipt.canonical_bytes(),
            trusted_sha256=receipt.digest(),
            expected=expected,
            receipt_origin=cast(Literal["retained", "retrospective"], "unproven"),
        )


def test_overflowing_aggregate(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "out"
    expected = make_bundle(root)
    p = root / "summary.json"
    data = json.loads(p.read_bytes())
    data["annual_rows"] = [{"cfads_usd": 1e308}, {"cfads_usd": 1e308}]
    p.write_text(json.dumps(data))
    with pytest.raises(ArtifactReceiptError, match="invalid aggregate"):
        verify(root, expected)


def test_overflowing_integer(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "out"
    expected = make_bundle(root)
    p = root / "summary.json"
    data = json.loads(p.read_bytes())
    data["annual_rows"][0]["cfads_usd"] = 10**400
    p.write_text(json.dumps(data))
    with pytest.raises(ArtifactReceiptError, match="invalid numeric value"):
        verify(root, expected)
