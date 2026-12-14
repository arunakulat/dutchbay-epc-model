from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook

from analytics.emit_selection import EMIT_FLAGS
from analytics.executive_workbook import EXECUTIVE_WORKBOOK_F5_CAVEAT
from scripts.ann_b_consumer_parity import (
    ConsumerParityResult,
    ReceiptOrigin,
    main,
    verify_consumer_parity,
)
from scripts.verify_native_artifact_receipt import (
    ArtifactExpectation,
    ArtifactReceiptError,
    ExpectedEmitter,
    ReceiptRunIdentity,
    capture_closed_native,
)


@pytest.fixture
def bundle(tmp_path: Path) -> tuple[Path, ArtifactExpectation]:
    root = tmp_path.resolve() / "out"
    root.mkdir()
    identity = ReceiptRunIdentity(
        config_sha256="a" * 64,
        engine_version="synthetic-test",
        git_sha="b" * 40,
        generated_at="2026-01-01T00:00:00+00:00",
        manifest_schema_version="1.0",
        validation_mode="strict",
        seed=17,
    )
    expected = ArtifactExpectation(
        run_identity=identity,
        invocation_config_sha256="c" * 64,
        artifact_paths=(
            "summary.json",
            "kpis.json",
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
    kpis = {
        "min_dscr": 1.3,
        "balloon_covenant_breach": False,
        "project_irr": None,
        "scenario_name": "fictional",
        "dscr_series": [1.3, 1.4],
    }
    rows = [
        {
            "year": 1,
            "revenue_lkr": 1234.567,
            "held": True,
            "note": "fictional",
            "optional": None,
        },
        {
            "year": 2,
            "revenue_lkr": 200.0,
            "held": False,
            "note": "fictional",
            "optional": None,
        },
    ]
    plans = {
        e.flag: {"status": e.planned_status, "source": e.source}
        for e in expected.emitters
    }
    outcomes = {
        e.flag: {
            "planned_status": e.planned_status,
            "actual_status": (
                "succeeded" if e.planned_status == "run" else e.planned_status
            ),
            "source": e.source,
            "artifact_paths": [str(root / p) for p in e.artifact_paths],
        }
        for e in expected.emitters
    }
    summary = {
        "status": "success",
        "run_manifest": identity.model_dump(),
        "kpis": kpis,
        "annual_rows": rows,
        "emitters": plans,
        "emitter_receipt": {
            "config_sha256": expected.invocation_config_sha256,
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
    (root / "summary.json").write_text(json.dumps(summary))
    (root / "kpis.json").write_text(json.dumps(kpis))
    with (root / "annual_rows.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    workbook = Workbook()
    ws = workbook.active
    assert ws is not None
    ws.title = "Summary"
    ws.append([EXECUTIVE_WORKBOOK_F5_CAVEAT])
    ws.append([None, None])
    ws.append(["Metric", "Value"])
    for key in sorted(kpis):
        if not isinstance(kpis[key], list):
            ws.append([key, kpis[key]])
    ratios = workbook.create_sheet("Ratios")
    ratios.append(["Metric", "Value"])
    ratios.append(["min_dscr", 1.3])
    ratios.append(["balloon_covenant_breach", False])
    ratios.append(["dscr_threshold", 1.2])
    annual = workbook.create_sheet("Cashflow")
    annual.append(list(rows[0]))
    for row in rows:
        annual.append(list(row.values()))
    manifest = workbook.create_sheet("Manifest")
    manifest.append(["Field", "Value"])
    for key, value in identity.model_dump().items():
        manifest.append([key, str(value) if key == "seed" else value])
    workbook.save(root / "executive_workbook.xlsx")
    workbook.close()
    return root, expected


def verify(
    bundle: tuple[Path, ArtifactExpectation], origin: ReceiptOrigin = "retained"
) -> ConsumerParityResult:
    root, expected = bundle
    receipt = capture_closed_native(root, expected)
    return verify_consumer_parity(
        root,
        receipt.canonical_bytes(),
        trusted_sha256=receipt.digest(),
        expected=expected,
        receipt_origin=origin,
    )


def test_complete_scoped_parity(bundle: tuple[Path, ArtifactExpectation]) -> None:
    result = verify(bundle, "retrospective")
    assert result.summary_kpis == 4
    assert result.ratio_kpis == 2
    assert result.annual_rows == 2
    assert result.annual_workbook_cells == result.annual_csv_cells == 10
    assert result.excluded_ratio_disclosures == ("dscr_threshold",)
    assert result.finance_eligible is False
    assert json.loads(result.to_json())["receipt_origin"] == "retrospective"


@pytest.mark.parametrize(
    ("sheet", "cell", "value", "message"),
    [
        ("Summary", "B4", 0, "Summary KPI mismatch"),
        ("Summary", "A1", "no caveat", "HOLD notice"),
        ("Summary", "A5", "balloon_covenant_breach", "duplicate"),
        ("Summary", "B5", "=1+1", "formula"),
        ("Ratios", "B2", 1.2, "Ratios KPI mismatch"),
        ("Ratios", "A2", "unrecognized", "Ratios KPI population"),
        ("Cashflow", "A2", 2, "Cashflow mismatch"),
        ("Cashflow", "C2", 1, "Cashflow mismatch"),
        ("Cashflow", "E2", 0, "Cashflow mismatch"),
        ("Cashflow", "B1", "missing_column", "Cashflow column"),
        ("Manifest", "B2", "different", "workbook run identity"),
    ],
)
def test_rehashed_workbook_mismatch(
    bundle: tuple[Path, ArtifactExpectation],
    sheet: str,
    cell: str,
    value: Any,
    message: str,
) -> None:
    path = bundle[0] / "executive_workbook.xlsx"
    workbook = load_workbook(path)
    workbook[sheet][cell] = value
    workbook.save(path)
    workbook.close()
    with pytest.raises(ArtifactReceiptError, match=message):
        verify(bundle)


@pytest.mark.parametrize(
    "kind",
    [
        "wrong_value",
        "extra_row",
        "missing_column",
        "duplicate_header",
        "boolean_as_number",
    ],
)
def test_rehashed_csv_mismatch(
    bundle: tuple[Path, ArtifactExpectation], kind: str
) -> None:
    path = bundle[0] / "annual_rows.csv"
    text = path.read_text()
    if kind == "wrong_value":
        text = text.replace("1234.567", "999.0")
    elif kind == "extra_row":
        text += text.splitlines()[1] + "\n"
    elif kind == "missing_column":
        text = text.replace("optional", "wrong")
    elif kind == "duplicate_header":
        text = text.replace("optional", "year")
    else:
        text = text.replace("True", "1")
    path.write_text(text)
    with pytest.raises(ArtifactReceiptError, match="annual CSV"):
        verify(bundle)


def test_standalone_kpi_mismatch(bundle: tuple[Path, ArtifactExpectation]) -> None:
    path = bundle[0] / "kpis.json"
    data = json.loads(path.read_bytes())
    data["min_dscr"] = 0.0
    path.write_text(json.dumps(data))
    with pytest.raises(ArtifactReceiptError, match="native KPI JSON"):
        verify(bundle)


def test_wrong_receipt_and_invocation(bundle: tuple[Path, ArtifactExpectation]) -> None:
    root, expected = bundle
    receipt = capture_closed_native(root, expected)
    with pytest.raises(ArtifactReceiptError, match="digest mismatch"):
        verify_consumer_parity(
            root,
            receipt.canonical_bytes(),
            trusted_sha256="0" * 64,
            expected=expected,
            receipt_origin="retained",
        )
    with pytest.raises(ArtifactReceiptError, match="expectation mismatch"):
        verify_consumer_parity(
            root,
            receipt.canonical_bytes(),
            trusted_sha256=receipt.digest(),
            expected=expected.model_copy(update={"invocation_config_sha256": "0" * 64}),
            receipt_origin="retained",
        )


def test_missing_workbook_row(bundle: tuple[Path, ArtifactExpectation]) -> None:
    path = bundle[0] / "executive_workbook.xlsx"
    workbook = load_workbook(path)
    workbook["Cashflow"].delete_rows(3)
    workbook.save(path)
    workbook.close()
    with pytest.raises(ArtifactReceiptError, match="Cashflow row population"):
        verify(bundle)


def test_native_integral_float_year(bundle: tuple[Path, ArtifactExpectation]) -> None:
    root, _ = bundle
    path = root / "summary.json"
    data = json.loads(path.read_bytes())
    for row in data["annual_rows"]:
        row["year"] = float(row["year"])
    path.write_text(json.dumps(data))
    assert verify(bundle).annual_rows == 2
    data["annual_rows"][0]["year"] = 1.5
    path.write_text(json.dumps(data))
    with pytest.raises(ArtifactReceiptError, match="unsupported annual row fields"):
        verify(bundle)


def test_annual_csv_year_is_exact(bundle: tuple[Path, ArtifactExpectation]) -> None:
    path = bundle[0] / "annual_rows.csv"
    rows = path.read_text().splitlines()
    rows[1] = rows[1].replace("1,", "1.000000001,", 1)
    path.write_text("\n".join(rows) + "\n")
    with pytest.raises(ArtifactReceiptError, match="annual CSV mismatch"):
        verify(bundle)


def test_cli_reuses_existing_receipt_contract(
    bundle: tuple[Path, ArtifactExpectation],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, expected = bundle
    receipt = capture_closed_native(root, expected)
    receipt_path = tmp_path / "receipt.json"
    expectation_path = tmp_path / "expectation.json"
    receipt_path.write_bytes(receipt.canonical_bytes())
    expectation_path.write_text(expected.model_dump_json())
    monkeypatch.setattr(
        "sys.argv",
        [
            "ann_b_consumer_parity",
            "--root",
            str(root),
            "--receipt",
            str(receipt_path),
            "--expectation",
            str(expectation_path),
            "--trusted-sha256",
            receipt.digest(),
            "--receipt-origin",
            "retained",
        ],
    )
    main()
    result = json.loads(capsys.readouterr().out)
    assert result["schema"] == "dutchbay.ann-b.consumer-parity.v1"
    assert result["finance_eligible"] is False
    assert result["receipt_sha256"] == receipt.digest()


@pytest.mark.parametrize("bad", ["not-a-number", "NaN", "inf"])
def test_nonfinite_or_malformed_csv(
    bundle: tuple[Path, ArtifactExpectation], bad: str
) -> None:
    path = bundle[0] / "annual_rows.csv"
    path.write_text(path.read_text().replace("1234.567", bad))
    with pytest.raises(ArtifactReceiptError, match="annual CSV mismatch"):
        verify(bundle)


def test_invalid_year_csv(bundle: tuple[Path, ArtifactExpectation]) -> None:
    path = bundle[0] / "annual_rows.csv"
    rows = path.read_text().splitlines()
    rows[1] = rows[1].replace("1,", "invalid,", 1)
    path.write_text("\n".join(rows) + "\n")
    with pytest.raises(ArtifactReceiptError, match="annual CSV mismatch"):
        verify(bundle)
