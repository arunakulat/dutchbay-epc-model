from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from analytics.emit_selection import EMIT_FLAGS
from scripts.verify_native_artifact_receipt import (
    ArtifactExpectation,
    ArtifactReceiptError,
    ExpectedEmitter,
    ReceiptRunIdentity,
    capture_receipt,
    verify_receipt,
)


@pytest.fixture
def example(tmp_path: Path) -> tuple[Path, ArtifactExpectation, dict[str, Any]]:
    root = tmp_path.resolve() / "out"
    root.mkdir()
    manifest = ReceiptRunIdentity(
        config_sha256="a" * 64,
        git_sha="b" * 40,
        engine_version="15.37.0",
        generated_at="2026-12-04T12:00:00Z",
        manifest_schema_version="1.0",
        seed=None,
        validation_mode="strict",
    )
    names = ("summary.json", "kpis.json", "lender_report.html", "lender_report.pdf")
    expected = ArtifactExpectation(
        run_identity=manifest,
        invocation_config_sha256="c" * 64,
        artifact_paths=names,
        emitters=tuple(
            ExpectedEmitter(
                flag=flag,
                planned_status="run" if flag == "emit_lender_report" else "off",
                source="explicit",
                artifact_paths=(
                    ("lender_report.html", "lender_report.pdf")
                    if flag == "emit_lender_report"
                    else ()
                ),
            )
            for flag in sorted(EMIT_FLAGS)
        ),
    )
    outcomes = {
        flag: {
            "actual_status": "off",
            "planned_status": "off",
            "artifact_paths": [],
            "source": "explicit",
        }
        for flag in EMIT_FLAGS
    }
    outcomes["emit_lender_report"] = {
        "actual_status": "succeeded",
        "planned_status": "run",
        "source": "explicit",
        "artifact_paths": [
            str(root / "lender_report.html"),
            str(root / "lender_report.pdf"),
        ],
    }
    summary = {
        "status": "success",
        "run_manifest": manifest.model_dump(),
        "kpis": {},
        "emitters": {
            flag: {"status": o["planned_status"], "source": o["source"]}
            for flag, o in outcomes.items()
        },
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
    for name in names:
        (root / name).write_bytes(
            json.dumps(summary).encode()
            if name == "summary.json"
            else b"synthetic bytes"
        )
    return root, expected, summary


def test_receipt_roundtrip_and_mutation(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]],
) -> None:
    root, expect, _ = example
    receipt = capture_receipt(root, expect)
    raw = receipt.canonical_bytes()
    assert receipt.digest() == hashlib.sha256(raw).hexdigest()
    assert (
        verify_receipt(root, raw, trusted_sha256=receipt.digest(), expected=expect)
        == receipt
    )
    (root / "lender_report.pdf").write_bytes(b"altered content")
    with pytest.raises(ArtifactReceiptError, match="actual artifact bytes"):
        verify_receipt(root, raw, trusted_sha256=receipt.digest(), expected=expect)


@pytest.mark.parametrize("mode", ["missing", "symlink", "hardlink", "fifo", "empty"])
def test_unsafe_artifact(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]], mode: str
) -> None:
    root, expect, _ = example
    p = root / "lender_report.pdf"
    p.unlink()
    if mode == "symlink":
        p.symlink_to(root / "kpis.json")
    elif mode == "hardlink":
        os.link(root / "kpis.json", p)
    elif mode == "fifo":
        os.mkfifo(p)
    elif mode == "empty":
        p.touch()
    with pytest.raises((ArtifactReceiptError, OSError)):
        capture_receipt(root, expect)


@pytest.mark.parametrize(
    "mode",
    [
        "invocation",
        "run",
        "failure",
        "bool_exit",
        "counts",
        "duplicate",
        "outside",
        "omitted",
        "unknown",
        "mc",
        "cohort",
        "duplicate_json",
        "extra_inventory",
    ],
)
def test_bad_native_summary(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]], mode: str
) -> None:
    root, expect, s = example
    receipt = s["emitter_receipt"]
    outcome = receipt["outcomes"]["emit_lender_report"]
    if mode == "invocation":
        receipt["config_sha256"] = "d" * 64
    elif mode == "run":
        s["run_manifest"]["config_sha256"] = "d" * 64
    elif mode == "failure":
        receipt["all_planned_succeeded"] = False
    elif mode == "bool_exit":
        receipt["cli_exit_code"] = False
    elif mode == "counts":
        receipt["n_succeeded"] = True
    elif mode == "duplicate":
        outcome["artifact_paths"].append(str(root / "lender_report.pdf"))
    elif mode == "outside":
        outcome["artifact_paths"][0] = str(root.parent / "escape.html")
    elif mode == "omitted":
        outcome["artifact_paths"].pop()
    elif mode == "unknown":
        receipt["outcomes"]["unknown"] = receipt["outcomes"].pop("emit_grid_screen")
    elif mode == "mc":
        outcome["mc_object_id"] = "123"
        receipt["shared_mc_object_id"] = "123"
    elif mode == "cohort":
        expect = expect.model_copy(
            update={
                "cohort_content_id": "dutchbay.mc.cohort-content.v1:sha256:" + "d" * 64
            }
        )
    elif mode == "extra_inventory":
        expect = expect.model_copy(
            update={"artifact_paths": (*expect.artifact_paths, "extra.txt")}
        )
        (root / "extra.txt").write_bytes(b"extra")
    raw = json.dumps(s)
    if mode == "duplicate_json":
        raw = raw.replace(
            '"status": "success"', '"status": "success", "status": "success"', 1
        )
    (root / "summary.json").write_text(raw)
    with pytest.raises((ArtifactReceiptError, ValidationError)):
        capture_receipt(root, expect)


@pytest.mark.parametrize(
    "name",
    [
        "../outside",
        "a/../outside",
        "/absolute",
        "a//b",
        "a\\b",
        "./a",
        "a\u202eb",
        "SUMMARY.JSON",
        "summary.json",
    ],
)
def test_inventory_rejects_unsafe_alias(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]], name: str
) -> None:
    _, expect, _ = example
    with pytest.raises((ArtifactReceiptError, ValidationError)):
        ArtifactExpectation(
            run_identity=expect.run_identity,
            invocation_config_sha256=expect.invocation_config_sha256,
            artifact_paths=(*expect.artifact_paths, name),
            emitters=expect.emitters,
        )


def test_receipt_digest_and_expected_authority(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]],
) -> None:
    root, expect, _ = example
    receipt = capture_receipt(root, expect)
    raw = receipt.canonical_bytes()
    with pytest.raises(ArtifactReceiptError, match="digest mismatch"):
        verify_receipt(
            root, raw + b" ", trusted_sha256=receipt.digest(), expected=expect
        )
    wrong = expect.model_copy(update={"invocation_config_sha256": "d" * 64})
    with pytest.raises(ArtifactReceiptError, match="expectation mismatch"):
        verify_receipt(root, raw, trusted_sha256=receipt.digest(), expected=wrong)


@pytest.mark.parametrize(
    "mode",
    [
        "swap",
        "coverage",
        "missing_source",
        "missing_plan",
        "mc_payload",
        "overflow",
        "wrong_plan",
        "wrong_ownership",
    ],
)
def test_internal_review_controls(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]], mode: str
) -> None:
    root, expect, s = example
    r = s["emitter_receipt"]
    o = r["outcomes"]
    if mode == "swap":
        o["emit_lender_report"], o["emit_executive_workbook"] = (
            o["emit_executive_workbook"],
            o["emit_lender_report"],
        )
        (
            s["emitters"]["emit_lender_report"],
            s["emitters"]["emit_executive_workbook"],
        ) = (
            s["emitters"]["emit_executive_workbook"],
            s["emitters"]["emit_lender_report"],
        )
    elif mode == "coverage":
        r["full_output_coverage"] = True
    elif mode == "missing_source":
        o["emit_lender_report"].pop("source")
    elif mode == "missing_plan":
        s.pop("emitters")
    elif mode == "mc_payload":
        s["monte_carlo"] = {"iterations": 100}
    elif mode == "wrong_plan":
        s["emitters"]["emit_lender_report"]["source"] = "default"
    elif mode == "wrong_ownership":
        o["emit_lender_report"]["artifact_paths"] = [str(root / "kpis.json")]
    raw = json.dumps(s)
    if mode == "overflow":
        raw = raw[:-1] + ',"bad":1e999}'
    (root / "summary.json").write_text(raw)
    with pytest.raises((ArtifactReceiptError, ValidationError)):
        capture_receipt(root, expect)


@pytest.fixture(params=[None, 71])
def pair_example(tmp_path: Path, request: pytest.FixtureRequest) -> tuple[Path, Any]:
    from openpyxl import Workbook

    from analytics.executive_workbook import EXECUTIVE_WORKBOOK_F5_CAVEAT
    from scripts.verify_native_artifact_receipt import CohortPairExpectation

    root = tmp_path.resolve() / "pair"
    root.mkdir()
    manifest = ReceiptRunIdentity(
        config_sha256="a" * 64,
        engine_version="15.37.0",
        git_sha="b" * 40,
        generated_at="2026-12-04T12:00:00Z",
        manifest_schema_version="1.0",
        validation_mode="strict",
        seed=request.param,
    )
    cohort = "dutchbay.mc.cohort-content.v1:sha256:" + "d" * 64
    html = b"synthetic native HTML"
    (root / "report.html").write_bytes(html)
    producer = {
        "schema_version": "dutchbay.capital-risk-html-receipt.v1",
        "resolved_run_identity": manifest.model_dump(),
        "cohort_content_id": cohort,
        "mc_seed": 42,
        "mc_engine_config_hash": "c" * 16,
        "mc_metadata_sha256": "e" * 64,
        "requested_trials": 24,
        "effective_trials": 24,
        "configured_minimum_trials": 24,
        "production_trial_floor": 1000,
        "npv_metric": "equity_npv",
        "assembled_at": "2026-12-04T12:00:00Z",
        "artifact": {
            "path": "report.html",
            "size": len(html),
            "sha256": hashlib.sha256(html).hexdigest(),
        },
        "scope": "capital-risk HTML only; no producer authentication or reliance",
    }
    raw = json.dumps(producer).encode()
    (root / "producer.json").write_bytes(raw)
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Manifest"
    ws.append(["Field", "Value"])
    for k, v in manifest.model_dump().items():
        ws.append([k, str(v) if v is not None else None])
    ws = wb.create_sheet("MC_Population")
    ws.append([EXECUTIVE_WORKBOOK_F5_CAVEAT])
    ws.append(["notice"])
    ws.append([])
    ws.append(["Section", "Field", "Value"])
    for k, v in {
        "status": "available",
        "source": "shared_canonical_mc_result",
        "cohort_content_id": cohort,
        "iterations": 24,
        "seed": 42,
        "config_hash": "c" * 16,
        "n_trials_requested": 24,
        "n_trials_effective": 24,
        "toy_fallback_count": 0,
        "failed_iterations": 0,
        "dscr_floor": 1.3,
    }.items():
        ws.append(["Run", k, v])
    for k, v in {
        "effective_count": 24,
        "requested_count": 24,
        "toy_count": 0,
        "failed_or_degraded_count": 0,
        "nondegraded_count": 24,
    }.items():
        ws.append(["Engine population", "trial_population." + k, v])
    wb.create_sheet("Summary").append([EXECUTIVE_WORKBOOK_F5_CAVEAT])
    risk = wb.create_sheet("MC_Risk")
    risk.append([EXECUTIVE_WORKBOOK_F5_CAVEAT])
    risk.append(["notice"])
    risk.append([])
    risk.append(
        [
            "metric",
            "P50",
            "P90",
            "P95",
            "mean",
            "std",
            "defined_trials",
            "total_trials",
            "unavailable_trials",
            "mean_basis",
            "mean_count",
            "percentile_basis",
            "percentile_population_count",
            "percentile_direction",
            "defined_toy_count",
        ]
    )
    for label in ("DSCR (min)", "Prob(DSCR < 1.30)", "Worst-year DSCR (P95 downside)"):
        risk.append(
            [
                label,
                None,
                None,
                None,
                0.0,
                None,
                24,
                24,
                0,
                "defined_trials",
                24,
                None,
                None,
                None,
                0,
            ]
        )

    wb.save(root / "workbook.xlsx")
    wb.close()
    return root, CohortPairExpectation(
        run_identity=manifest,
        cohort_content_id=cohort,
        producer_receipt_sha256=hashlib.sha256(raw).hexdigest(),
        producer_receipt_path="producer.json",
        html_path="report.html",
        workbook_path="workbook.xlsx",
        workbook_sha256=hashlib.sha256(
            (root / "workbook.xlsx").read_bytes()
        ).hexdigest(),
        dscr_floor=1.3,
    )


def test_pair_roundtrip_and_nonsemantic_mutation(
    pair_example: tuple[Path, Any],
) -> None:
    from openpyxl import load_workbook

    from scripts.verify_native_artifact_receipt import (
        capture_cohort_pair,
        verify_cohort_pair,
    )

    root, e = pair_example
    receipt = capture_cohort_pair(root, e)
    raw = receipt.canonical_bytes()
    assert (
        verify_cohort_pair(root, raw, trusted_sha256=receipt.digest(), expected=e)
        == receipt
    )
    wb = load_workbook(root / "workbook.xlsx")
    wb["MC_Risk"]["A2"] = "different presentation"
    wb.save(root / "workbook.xlsx")
    wb.close()
    with pytest.raises(ArtifactReceiptError, match="trusted workbook bytes"):
        verify_cohort_pair(root, raw, trusted_sha256=receipt.digest(), expected=e)


@pytest.mark.parametrize(
    "mode",
    [
        "html",
        "producer",
        "cohort",
        "seed",
        "count",
        "config",
        "toy",
        "duplicate",
        "formula",
        "manifest",
        "hidden",
        "symlink",
        "wrong_expected",
        "manifest_seed_bool",
        "manifest_seed_fraction",
        "manifest_seed_text",
        "manifest_seed_formula",
        "manifest_seed_leading_zero",
        "floor",
        "degraded",
        "risk_hidden",
        "risk_empty",
        "risk_formula",
        "f5",
        "risk_count",
    ],
)
def test_pair_adversarial_refusal(pair_example: tuple[Path, Any], mode: str) -> None:
    from openpyxl import load_workbook

    from scripts.verify_native_artifact_receipt import capture_cohort_pair

    root, e = pair_example
    if mode == "html":
        (root / "report.html").write_bytes(b"altered")
    elif mode == "producer":
        (root / "producer.json").write_bytes(b"{}")
    elif mode == "symlink":
        p = root / "workbook.xlsx"
        p.unlink()
        p.symlink_to(root / "report.html")
    elif mode == "wrong_expected":
        e = e.model_copy(
            update={
                "cohort_content_id": "dutchbay.mc.cohort-content.v1:sha256:" + "f" * 64
            }
        )
    else:
        wb = load_workbook(root / "workbook.xlsx")
        ws = wb["MC_Population"]
        updates: dict[str, tuple[str, int | float | str]] = {
            "cohort": ("cohort_content_id", "wrong"),
            "seed": ("seed", 43),
            "count": ("iterations", 25),
            "config": ("config_hash", "f" * 16),
            "toy": ("toy_fallback_count", 1),
            "formula": ("seed", "=42"),
            "floor": ("dscr_floor", 1.2),
        }
        if mode in updates:
            field, value = updates[mode]
            for row in ws.iter_rows(min_row=5):
                if row[0].value == "Run" and row[1].value == field:
                    row[2].value = value
        elif mode == "duplicate":
            ws.append(["Run", "cohort_content_id", e.cohort_content_id])
        elif mode == "manifest":
            wb["Manifest"]["B2"] = "0" * 64
        elif mode == "hidden":
            ws.sheet_state = "hidden"
        elif mode.startswith("manifest_seed_"):
            values: dict[str, bool | float | str] = {
                "manifest_seed_bool": True,
                "manifest_seed_fraction": 71.5,
                "manifest_seed_text": "71.0",
                "manifest_seed_formula": "=71",
                "manifest_seed_leading_zero": "071",
            }
            for row in wb["Manifest"].iter_rows(min_row=2):
                if row[0].value == "seed":
                    row[1].value = values[mode]
        elif mode == "degraded":
            for row in ws.iter_rows(min_row=5):
                if (
                    row[0].value == "Engine population"
                    and row[1].value == "trial_population.failed_or_degraded_count"
                ):
                    row[2].value = 999
        elif mode == "risk_hidden":
            wb["MC_Risk"].sheet_state = "veryHidden"
        elif mode == "risk_empty":
            wb["MC_Risk"].delete_rows(5, 3)
        elif mode == "risk_formula":
            wb["MC_Risk"]["E5"] = "=1"
        elif mode == "risk_count":
            wb["MC_Risk"]["G5"] = 25
        elif mode == "f5":
            wb["Summary"]["A1"] = "Approved for reliance"

        wb.save(root / "workbook.xlsx")
        wb.close()
        # Even if a trusted authority supplied this structurally invalid
        # workbook digest, the structural checks must reject independently.
        e = e.model_copy(
            update={
                "workbook_sha256": hashlib.sha256(
                    (root / "workbook.xlsx").read_bytes()
                ).hexdigest()
            }
        )
    with pytest.raises((ArtifactReceiptError, ValidationError, OSError)):
        capture_cohort_pair(root, e)


def test_pair_rejects_precapture_changed_workbook(
    pair_example: tuple[Path, Any],
) -> None:
    from openpyxl import load_workbook

    from scripts.verify_native_artifact_receipt import capture_cohort_pair

    root, e = pair_example
    wb = load_workbook(root / "workbook.xlsx")
    wb["MC_Risk"]["E5"] = 0.123
    wb.save(root / "workbook.xlsx")
    wb.close()
    with pytest.raises(ArtifactReceiptError, match="trusted workbook bytes"):
        capture_cohort_pair(root, e)


@pytest.fixture
def closed_pair_example(pair_example: tuple[Path, Any]) -> tuple[Path, Any]:
    from scripts.verify_native_artifact_receipt import (
        ArtifactExpectation,
        ClosedPairExpectation,
        ExpectedEmitter,
        capture_cohort_pair,
    )

    root, pair = pair_example
    producer = json.loads((root / pair.producer_receipt_path).read_bytes())
    names = {
        "emit_capital_risk_report": [pair.html_path, pair.producer_receipt_path],
        "emit_executive_workbook": [
            pair.workbook_path,
            "workbook.producer.json",
            "workbook.pair.json",
        ],
        "emit_lender_report": ["lender.html", "lender.pdf"],
    }
    for path in (
        "lender.html",
        "lender.pdf",
        "npv_distribution_equity_npv.png",
        "annual_rows.csv",
        "kpis.json",
        "debt_result.json",
        "equity_distribution.json",
    ):
        (root / path).write_bytes(b"synthetic native bytes")
    record = capture_cohort_pair(root, pair)
    (root / "workbook.pair.json").write_bytes(record.canonical_bytes())
    wb = root / pair.workbook_path
    side = {
        "schema_version": "dutchbay.validated-mc-workbook-producer.v1",
        "resolved_run_identity": pair.run_identity.model_dump(),
        "cohort_content_id": pair.cohort_content_id,
        "mc_metadata_sha256": producer["mc_metadata_sha256"],
        "mc_engine_config_hash": producer["mc_engine_config_hash"],
        "mc_seed": producer["mc_seed"],
        "effective_trials": 24,
        "requested_trials": 24,
        "risk_config": {"min_dscr": 1.3},
        "derived_statistics_sha256": "d" * 64,
        "artifact": {
            "path": wb.name,
            "size": wb.stat().st_size,
            "sha256": pair.workbook_sha256,
        },
        "scope": "canonical copied tail and IRR coverage; no raw engine or financial reliance qualification",
    }
    side_raw = json.dumps(side).encode()
    (root / "workbook.producer.json").write_bytes(side_raw)
    digest = hashlib.sha256(side_raw).hexdigest()
    flags = sorted(EMIT_FLAGS)
    plans = tuple(
        ExpectedEmitter(
            flag=f,
            planned_status="run" if f in names else "off",
            source="explicit",
            artifact_paths=tuple(sorted(names.get(f, []))),
        )
        for f in flags
    )
    info = {
        "cohort_content_id": pair.cohort_content_id,
        "producer_receipt_path": str(root / pair.producer_receipt_path),
        "producer_receipt_sha256": pair.producer_receipt_sha256,
        "workbook_receipt_path": str(root / "workbook.producer.json"),
        "workbook_receipt_sha256": digest,
        "workbook_sha256": pair.workbook_sha256,
        "pair_receipt_path": str(root / "workbook.pair.json"),
        "pair_receipt_sha256": record.digest(),
        "scope": "paired MC HTML and workbook only; no financial reliance",
    }
    summary = {
        "status": "success",
        "run_manifest": pair.run_identity.model_dump(),
        "kpis": {},
        "debt_result": {},
        "equity_distribution": {},
        "annual_rows": [],
        "mc_artifact_pair": info,
        "emitter_receipt": {
            "config_sha256": "c" * 64,
            "cli_exit_code": 0,
            "all_planned_succeeded": True,
            "full_output_coverage": False,
            "n_planned_run": 3,
            "n_succeeded": 3,
            "n_failed": 0,
            "n_off": len(flags) - 3,
            "n_not_run": 0,
            "shared_mc_object_id": "test",
            "outcomes": {
                p.flag: {
                    "planned_status": p.planned_status,
                    "source": "explicit",
                    "actual_status": "succeeded" if p.flag in names else "off",
                    "artifact_paths": [str(root / n) for n in p.artifact_paths],
                    **({"mc_object_id": "test"} if p.flag in names else {}),
                }
                for p in plans
            },
        },
    }
    (root / "summary.json").write_text(json.dumps(summary))
    native = ArtifactExpectation(
        run_identity=pair.run_identity,
        invocation_config_sha256="c" * 64,
        artifact_paths=tuple(sorted(p.name for p in root.iterdir())),
        emitters=plans,
        cohort_content_id=pair.cohort_content_id,
    )
    return root, ClosedPairExpectation(
        native=native,
        pair=pair,
        pair_receipt_path="workbook.pair.json",
        pair_receipt_sha256=record.digest(),
        workbook_receipt_path="workbook.producer.json",
        workbook_receipt_sha256=digest,
        plot_path="npv_distribution_equity_npv.png",
    )


def test_closed_pair_inventory(closed_pair_example: tuple[Path, Any]) -> None:
    from scripts.verify_native_artifact_receipt import (
        capture_closed_pair,
        verify_closed_pair,
    )

    root, expected = closed_pair_example
    receipt = capture_closed_pair(root, expected)
    assert len(receipt.artifacts) == 13
    assert (
        verify_closed_pair(
            root,
            receipt.canonical_bytes(),
            trusted_sha256=receipt.digest(),
            expected=expected,
        )
        == receipt
    )


@pytest.mark.parametrize(
    "mode",
    [
        "pdf",
        "csv",
        "png",
        "extra",
        "missing",
        "sidecar",
        "symlink",
        "summary",
        "wrong_digest",
    ],
)
def test_closed_pair_refuses_changed_artifacts(
    closed_pair_example: tuple[Path, Any], mode: str
) -> None:
    from scripts.verify_native_artifact_receipt import (
        capture_closed_pair,
        verify_closed_pair,
    )

    root, expected = closed_pair_example
    record = capture_closed_pair(root, expected)
    if mode in {"pdf", "csv", "png", "sidecar"}:
        path = (
            root
            / {
                "pdf": "lender.pdf",
                "csv": "annual_rows.csv",
                "png": "npv_distribution_equity_npv.png",
                "sidecar": "workbook.producer.json",
            }[mode]
        )
        path.write_bytes(path.read_bytes() + b"changed")
    elif mode == "extra":
        (root / "unlisted.txt").write_bytes(b"extra")
    elif mode == "missing":
        (root / "lender.pdf").unlink()
    elif mode == "symlink":
        (root / "unlisted").symlink_to(root / "lender.pdf")
    elif mode == "summary":
        s = json.loads((root / "summary.json").read_bytes())
        s["mc_artifact_pair"]["cohort_content_id"] = "wrong"
        (root / "summary.json").write_text(json.dumps(s))
    digest = "0" * 64 if mode == "wrong_digest" else record.digest()
    with pytest.raises((ArtifactReceiptError, OSError, ValidationError)):
        verify_closed_pair(
            root, record.canonical_bytes(), trusted_sha256=digest, expected=expected
        )


def test_closed_native_distinct_roundtrip_and_legacy_compatibility(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]],
) -> None:
    from scripts.verify_native_artifact_receipt import (
        capture_closed_native,
        verify_closed_native,
    )

    root, expected, _ = example
    prior = capture_receipt(root, expected)
    closed = capture_closed_native(root, expected)
    assert closed.native == prior
    assert closed.digest() != prior.digest()
    assert (
        verify_closed_native(
            root,
            closed.canonical_bytes(),
            trusted_sha256=closed.digest(),
            expected=expected,
        )
        == closed
    )
    with pytest.raises(ValidationError):
        verify_closed_native(
            root,
            prior.canonical_bytes(),
            trusted_sha256=prior.digest(),
            expected=expected,
        )
    (root / "unlisted.txt").write_bytes(b"unexpected")
    assert (
        capture_receipt(root, expected) == prior
    )  # legacy mode is explicitly listed-file only
    with pytest.raises(ArtifactReceiptError, match="inventory"):
        capture_closed_native(root, expected)
    with pytest.raises(ArtifactReceiptError, match="inventory"):
        verify_closed_native(
            root,
            closed.canonical_bytes(),
            trusted_sha256=closed.digest(),
            expected=expected,
        )


@pytest.mark.parametrize(
    "mode", ["extra_nested", "symlink_file", "symlink_dir", "fifo", "missing"]
)
def test_closed_native_unsafe_or_unlisted_entry(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]],
    mode: str,
) -> None:
    from scripts.verify_native_artifact_receipt import capture_closed_native

    root, expected, _ = example
    if mode == "extra_nested":
        (root / "extra").mkdir()
        (root / "extra" / "file").write_bytes(b"extra")
    elif mode == "symlink_file":
        (root / "link").symlink_to(root / "kpis.json")
    elif mode == "symlink_dir":
        (root / "link").symlink_to(root.parent, target_is_directory=True)
    elif mode == "fifo":
        os.mkfifo(root / "pipe")
    else:
        (root / "kpis.json").unlink()
    with pytest.raises(ArtifactReceiptError, match="inventory"):
        capture_closed_native(root, expected)


def test_closed_native_detects_inventory_added_during_capture(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import verify_native_artifact_receipt as verifier

    root, expected, _ = example
    original = verifier.capture_receipt

    def mutate(
        root: Path, expected: ArtifactExpectation
    ) -> verifier.NativeArtifactReceipt:
        captured = original(root, expected)
        (root / "added").write_bytes(b"unexpected")
        return captured

    monkeypatch.setattr(verifier, "capture_receipt", mutate)
    with pytest.raises(ArtifactReceiptError, match="inventory changed"):
        verifier.capture_closed_native(root, expected)


def test_closed_native_cli_detached_and_byte_mutation(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import sys

    from scripts import verify_native_artifact_receipt as verifier

    root, expected, _ = example
    expectation = root.parent / "expectation.json"
    expectation.write_text(expected.model_dump_json())
    target = root.parent / "closed.json"
    args = [
        "--root",
        str(root),
        "--expectation",
        str(expectation),
        "--receipt",
        str(target),
    ]
    monkeypatch.setattr(sys, "argv", ["verify", "capture-closed-native", *args])
    verifier.main()
    digest = capsys.readouterr().out.strip()
    assert digest == hashlib.sha256(target.read_bytes()).hexdigest()
    with pytest.raises(FileExistsError):
        verifier.main()
    monkeypatch.setattr(
        sys,
        "argv",
        ["verify", "verify-closed-native", *args, "--trusted-sha256", digest],
    )
    verifier.main()
    assert capsys.readouterr().out.strip() == digest
    (root / "lender_report.pdf").write_bytes(b"mutated")
    with pytest.raises(ArtifactReceiptError, match="artifact bytes differ"):
        verifier.main()


def test_emitter_run_receipt_emits_explicit_invocation_config_sha256() -> None:
    from analytics.emit_selection import (
        EmitterDecision,
        reconcile_emitter_outcomes,
    )

    plan = {
        flag: EmitterDecision(
            flag=flag,
            run=flag == "emit_lender_report",
            status="run" if flag == "emit_lender_report" else "off",
            source="explicit",
        )
        for flag in EMIT_FLAGS
    }
    receipt = reconcile_emitter_outcomes(
        plan,
        {
            "emit_lender_report": {
                "status": "succeeded",
                "artifact_paths": ["/tmp/lender.html"],
            }
        },
        config_sha256="c" * 64,
        cli_exit_code=0,
    ).as_dict()
    assert receipt["invocation_config_sha256"] == "c" * 64
    assert receipt["config_sha256"] == "c" * 64


@pytest.mark.parametrize(
    "mode",
    [
        "explicit_only",
        "both_match",
        "both_disagree",
        "explicit_null_legacy_valid",
        "explicit_valid_legacy_null",
        "both_null",
    ],
)
def test_verifier_invocation_config_sha256_key_contract(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]], mode: str
) -> None:
    from scripts.verify_native_artifact_receipt import (
        closed_native_expectation_from_summary,
    )

    root, expected, summary = example
    receipt = summary["emitter_receipt"]
    if mode == "explicit_only":
        receipt["invocation_config_sha256"] = receipt.pop("config_sha256")
    elif mode == "both_match":
        receipt["invocation_config_sha256"] = receipt["config_sha256"]
    elif mode == "both_disagree":
        receipt["invocation_config_sha256"] = "f" * 64
    elif mode == "explicit_null_legacy_valid":
        receipt["invocation_config_sha256"] = None
    elif mode == "explicit_valid_legacy_null":
        receipt["invocation_config_sha256"] = receipt["config_sha256"]
        receipt["config_sha256"] = None
    else:
        receipt["invocation_config_sha256"] = None
        receipt["config_sha256"] = None
    (root / "summary.json").write_text(json.dumps(summary))

    if mode in {
        "both_disagree",
        "explicit_null_legacy_valid",
        "explicit_valid_legacy_null",
    }:
        with pytest.raises(ArtifactReceiptError, match="disagrees with config_sha256"):
            capture_receipt(root, expected)
        with pytest.raises(ArtifactReceiptError, match="disagrees with config_sha256"):
            closed_native_expectation_from_summary(root)
    elif mode == "both_null":
        with pytest.raises(
            ArtifactReceiptError, match="invocation configuration mismatch"
        ):
            capture_receipt(root, expected)
        with pytest.raises(ArtifactReceiptError, match="cannot express"):
            closed_native_expectation_from_summary(root)
    else:
        captured = capture_receipt(root, expected)
        assert captured.expectation == expected
        derived = closed_native_expectation_from_summary(root)
        assert derived.invocation_config_sha256 == expected.invocation_config_sha256
