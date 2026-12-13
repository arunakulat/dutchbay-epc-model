"""ANN-B projection must consume verified existing receipts, never inferred calls."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from analytics.emit_selection import EMIT_FLAGS
from app.reports.module_ledger import load_module_role_registry
from scripts.ann_b_native_ledger import (
    DIRECTORY_PAYLOADS,
    EMITTER_MODULES,
    reconcile_verified_directory_emitter,
    reconcile_verified_native_emitters,
    reconcile_verified_paired_emitters,
)
from scripts.verify_native_artifact_receipt import (
    ArtifactExpectation,
    ArtifactReceiptError,
    ClosedPairExpectation,
    capture_closed_native,
    capture_closed_pair,
)
from tests.app import test_native_artifact_receipt_2170 as receipt_tests

example = receipt_tests.example


def test_direct_root_only(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]],
) -> None:
    root, expectation, _ = example
    receipt = capture_closed_native(root, expectation)
    registry = load_module_role_registry()
    ledger = reconcile_verified_native_emitters(
        root,
        receipt.canonical_bytes(),
        trusted_sha256=receipt.digest(),
        expected=expectation,
        registry=registry,
    )
    assert set(EMITTER_MODULES) == set(EMIT_FLAGS)
    for module in EMITTER_MODULES.values():
        assert registry.get(module).module_path == module
    assert ledger.assessed_count == 1
    assert ledger.unassessed_count == len(registry.modules) - 1
    record = ledger.ledger.records[0]
    assert record.module_path == "app.reports.lender_report_emit"
    assert record.key_outputs == ("lender_report.html", "lender_report.pdf")
    assert f"closed-native:sha256:{receipt.digest()}" in record.provenance_refs
    for artifact in receipt.native.artifacts:
        if artifact.path in record.key_outputs:
            assert f"{artifact.path}:sha256:{artifact.sha256}" in record.provenance_refs
    assert "analytics.executive_workbook" in ledger.unassessed_modules
    assert "run_full_pipeline_v14" in ledger.unassessed_modules
    assert sum(ledger.coverage_counts.values()) == len(registry.modules)


@pytest.mark.parametrize(
    "mutation", ["digest", "file", "extra", "identity", "invocation"]
)
def test_invalid_evidence_refused(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]], mutation: str
) -> None:
    root, expectation, _ = example
    receipt = capture_closed_native(root, expectation)
    digest = receipt.digest()
    if mutation == "digest":
        digest = "0" * 64
    elif mutation == "file":
        (root / "lender_report.pdf").write_bytes(b"changed")
    elif mutation == "extra":
        (root / "extra.txt").write_text("unowned")
    elif mutation == "identity":
        expectation = expectation.model_copy(
            update={
                "run_identity": expectation.run_identity.model_copy(
                    update={"config_sha256": "e" * 64}
                )
            }
        )
    else:
        expectation = expectation.model_copy(
            update={"invocation_config_sha256": "f" * 64}
        )
    with pytest.raises(ArtifactReceiptError):
        reconcile_verified_native_emitters(
            root,
            receipt.canonical_bytes(),
            trusted_sha256=digest,
            expected=expectation,
        )


# Reuse the canonical verifier's current full-plan fixture, including
# parameterized seed identity; no fabricated historical upgrade.
pair_example = receipt_tests.pair_example
closed_pair_example = receipt_tests.closed_pair_example


def test_paired_projection_direct_roots_and_plot(
    closed_pair_example: tuple[Path, ClosedPairExpectation],
) -> None:
    root, expected = closed_pair_example
    receipt = capture_closed_pair(root, expected)
    ledger = reconcile_verified_paired_emitters(
        root,
        receipt.canonical_bytes(),
        trusted_sha256=receipt.digest(),
        expected=expected,
    )
    records = {r.module_path: r for r in ledger.ledger.records}
    assert set(records) == {
        "analytics.executive_workbook",
        "app.reports.capital_risk_emit",
        "app.reports.lender_report_emit",
    }
    assert ledger.assessed_count == 3
    assert ledger.unassessed_count == ledger.registry_total - 3
    for r in records.values():
        assert f"cohort:{expected.native.cohort_content_id}" in r.provenance_refs
        assert f"closed-pair:sha256:{receipt.digest()}" in r.provenance_refs
    assert expected.plot_path in records["app.reports.capital_risk_emit"].key_outputs
    assert "app.reports.shared_bess_emit" in ledger.unassessed_modules


@pytest.mark.parametrize("mutation", ["plot", "extra", "digest", "workbook"])
def test_paired_projection_refuses_invalid_evidence(
    closed_pair_example: tuple[Path, ClosedPairExpectation], mutation: str
) -> None:
    root, expected = closed_pair_example
    receipt = capture_closed_pair(root, expected)
    digest = receipt.digest()
    if mutation == "plot":
        (root / expected.plot_path).write_bytes(b"changed")
    elif mutation == "extra":
        (root / "unowned.txt").write_bytes(b"unowned")
    elif mutation == "workbook":
        (root / expected.pair.workbook_path).write_bytes(b"changed")
    else:
        digest = "0" * 64
    with pytest.raises(ArtifactReceiptError):
        reconcile_verified_paired_emitters(
            root, receipt.canonical_bytes(), trusted_sha256=digest, expected=expected
        )


def _directory_fixture(root: Path, flag: str) -> tuple[str, str]:
    files = {}
    for name in DIRECTORY_PAYLOADS[flag]:
        data = name.encode()
        (root / name).write_bytes(data)
        files[name] = hashlib.sha256(data).hexdigest()
    receipt = "a" * 64
    manifest = {"receipt_sha256": receipt, "files": files}
    if flag == "emit_project_accounting":
        manifest["schema"] = "private-project-accounting-annexure-v1"
    else:
        manifest["non_reliance_notice"] = "Synthetic only"
    raw = json.dumps(manifest).encode()
    (root / "manifest.json").write_bytes(raw)
    return hashlib.sha256(raw).hexdigest(), receipt


@pytest.mark.parametrize("flag", sorted(DIRECTORY_PAYLOADS))
def test_directory_projection(tmp_path: Path, flag: str) -> None:
    pin, receipt = _directory_fixture(tmp_path, flag)
    ledger = reconcile_verified_directory_emitter(
        tmp_path.resolve(),
        emitter_flag=flag,
        trusted_manifest_sha256=pin,
        expected_receipt_sha256=receipt,
    )
    assert ledger.assessed_count == 1
    record = ledger.ledger.records[0]
    assert record.module_path == EMITTER_MODULES[flag]
    assert set(record.key_outputs) == set(DIRECTORY_PAYLOADS[flag]) | {"manifest.json"}
    assert f"directory-manifest:sha256:{pin}" in record.provenance_refs
    assert f"directory-receipt:sha256:{receipt}" in record.provenance_refs
    assert ledger.unassessed_count == ledger.registry_total - 1


@pytest.mark.parametrize(
    "mutation",
    [
        "payload",
        "extra",
        "missing",
        "symlink",
        "hardlink",
        "manifest",
        "receipt",
        "wrong_flag",
        "nested",
        "duplicate_json",
    ],
)
def test_directory_projection_refuses(tmp_path: Path, mutation: str) -> None:
    flag = "emit_shared_bess"
    pin, receipt = _directory_fixture(tmp_path, flag)
    f = tmp_path / DIRECTORY_PAYLOADS[flag][0]
    if mutation == "payload":
        f.write_bytes(b"changed")
    elif mutation == "extra":
        (tmp_path / "extra.txt").write_bytes(b"extra")
    elif mutation == "missing":
        f.unlink()
    elif mutation == "symlink":
        f.unlink()
        f.symlink_to(tmp_path / "manifest.json")
    elif mutation == "hardlink":
        f.unlink()
        f.hardlink_to(tmp_path / "manifest.json")
    elif mutation == "manifest":
        pin = "0" * 64
    elif mutation == "receipt":
        receipt = "0" * 64
    elif mutation == "wrong_flag":
        flag = "emit_joint_spv"
    elif mutation == "nested":
        (tmp_path / "integrated").mkdir()
    else:
        raw = (
            (tmp_path / "manifest.json")
            .read_bytes()
            .replace(b'"files":', b'"files": {}, "files":', 1)
        )
        (tmp_path / "manifest.json").write_bytes(raw)
        pin = hashlib.sha256(raw).hexdigest()
    with pytest.raises((ValueError, OSError)):
        reconcile_verified_directory_emitter(
            tmp_path.resolve(),
            emitter_flag=flag,
            trusted_manifest_sha256=pin,
            expected_receipt_sha256=receipt,
        )
