"""Positive and hostile negative controls for VIS-01 bundle provenance verification (#2156)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from api.pipeline_api import (
    AepBlock,
    CostBlock,
    DebtBlock,
    DebtScheduleRow,
    FinanceReportBlocks,
    FundingBlock,
    KpiBlock,
)
from app.reports.report_model import ReportContext
from app.reports.visual_augmentation import (
    VisualSettings,
    anchor,
    augment_documents,
    canonical_json,
    sha,
)
from app.reports.visual_provenance_verify import (
    VisualProvenanceError,
    verify_visual_bundle,
)

CONFIG = "a" * 64
RUN = {
    "config_sha256": CONFIG,
    "generated_at": "2026-01-01T00:00:00+00:00",
    "engine_version": "synthetic-fixture",
    "git_sha": "b" * 40,
}


def _context() -> ReportContext:
    return ReportContext.model_construct(
        manifest=dict(RUN),
        scenario_variant="synthetic",
        site_name="Synthetic fixture",
        report_grade="screening",
        status="success",
        finance=FinanceReportBlocks(
            aep=AepBlock(net_p50_gwh=100.0, net_p75_gwh=90.0, net_p90_gwh=80.0),
            kpis=KpiBlock(project_irr=0.11, equity_irr=0.16),
            debt=DebtBlock.model_construct(
                schedule=[
                    DebtScheduleRow(year=1, dscr=1.25),
                    DebtScheduleRow(year=2, dscr=1.5),
                ]
            ),
            cost=CostBlock.model_construct(),
            funding=FundingBlock.model_construct(),
        ),
    )


def _write(root: Path, name: str, data: bytes) -> dict[str, str]:
    (root / name).write_bytes(data)
    return {"path": name, "sha256": sha(data)}


def _emit_sample_bundle(
    tmp_path: Path, *, audience: str = "public"
) -> tuple[Any, dict[str, str]]:
    stream = io.BytesIO()
    Image.new("RGB", (16, 16), (28, 80, 110)).save(stream, format="PNG")
    asset = _write(tmp_path, "asset.png", stream.getvalue())
    original = _write(tmp_path, "original.txt", b"synthetic source")
    catalogue = _write(
        tmp_path,
        "catalogue.json",
        canonical_json(
            {
                "schema_version": "1.0",
                "assets": [
                    {
                        "visual_id": "fixture-map",
                        "kind": "evidence_map",
                        "title": "Synthetic map fixture",
                        "alt_text": "Synthetic blue square",
                        "source_id": "fixture",
                        "source_version": "test",
                        "locator": "page 1",
                        "original": original,
                        "asset": asset,
                        "reviewed_asset_sha256": asset["sha256"],
                        "admission": "admitted",
                        "visual_review": "verified",
                        "rights": "permitted",
                        "confidentiality": "public",
                        "sensitivity": "clear",
                        "applicability": "historical_reference",
                        "tags": ["map"],
                    }
                ],
            }
        ),
    )
    policy = {
        "schema_version": "1.0",
        "policy_id": "synthetic-policy",
        "config_sha256": CONFIG,
        "scenario_variant": "synthetic",
        "scope": "synthetic fixture",
        "audience": audience,
        "catalogues": [catalogue],
        "requests": [
            {
                "document_id": "executive",
                "section_id": "section-executive",
                "volume": "executive",
                "slot": "executive",
                "tags": ["map"],
                "required": True,
            },
            {
                "document_id": "engineering",
                "section_id": "section-engineering",
                "volume": "engineering",
                "slot": "engineering",
                "diagrams": ["wake"],
                "required": True,
            },
        ],
    }
    ref = _write(tmp_path, "policy.json", canonical_json(policy))
    settings = VisualSettings(
        enabled=True,
        root=str(tmp_path),
        policy_path=ref["path"],
        policy_sha256=ref["sha256"],
    )
    docs = {
        "executive": f"<html><body>{anchor('executive')}</body></html>",
        "engineering": f"<html><body>{anchor('engineering')}</body></html>",
    }
    bundle = augment_documents(docs, _context(), settings, tmp_path, run_manifest=RUN)
    return bundle, dict(bundle.documents)


def test_verify_visual_bundle_passes_for_legitimate_bundle_and_documents(
    tmp_path: Path,
) -> None:
    bundle, docs = _emit_sample_bundle(tmp_path)
    receipt = verify_visual_bundle(bundle.manifest_path, documents=docs)
    assert receipt.assembly_id == bundle.manifest.assembly_id
    assert receipt.policy_id == "synthetic-policy"
    assert receipt.audience == "public"
    assert receipt.figure_count == 2
    assert receipt.verified_assets == ("VIS-001.png", "VIS-002.svg")
    assert receipt.documents_verified is True
    assert receipt.report_qa_required is True
    assert receipt.lender_acceptance_granted is False

    # Passing the bundle directory directly without documents also succeeds.
    dir_receipt = verify_visual_bundle(bundle.manifest_path.parent)
    assert dir_receipt.assembly_id == bundle.manifest.assembly_id
    assert dir_receipt.documents_verified is False


def test_rejects_tampered_asset_bytes(tmp_path: Path) -> None:
    bundle, _ = _emit_sample_bundle(tmp_path)
    asset_path = bundle.manifest_path.parent / "VIS-001.png"
    asset_path.write_bytes(b"tampered-bytes")
    with pytest.raises(VisualProvenanceError, match="SHA-256 mismatch"):
        verify_visual_bundle(bundle.manifest_path)


def test_rejects_tampered_manifest_assembly_id(tmp_path: Path) -> None:
    bundle, _ = _emit_sample_bundle(tmp_path)
    data = json.loads(bundle.manifest_path.read_text(encoding="utf-8"))
    data["figures"][0]["caption"] = "tampered caption"
    bundle.manifest_path.write_bytes(canonical_json(data))
    with pytest.raises(VisualProvenanceError, match="assembly_id digest mismatch"):
        verify_visual_bundle(bundle.manifest_path)


def test_rejects_bundle_directory_name_mismatch(tmp_path: Path) -> None:
    bundle, _ = _emit_sample_bundle(tmp_path)
    renamed = bundle.manifest_path.parent.parent / ("f" * 64)
    bundle.manifest_path.parent.rename(renamed)
    with pytest.raises(VisualProvenanceError, match="directory name"):
        verify_visual_bundle(renamed)


def test_rejects_orphan_extra_file_in_bundle_directory(tmp_path: Path) -> None:
    bundle, _ = _emit_sample_bundle(tmp_path)
    (bundle.manifest_path.parent / "orphan.png").write_bytes(b"extra")
    with pytest.raises(VisualProvenanceError, match="inventory mismatch"):
        verify_visual_bundle(bundle.manifest_path)


def test_rejects_symlinked_asset_and_symlinked_bundle_dir(tmp_path: Path) -> None:
    bundle, _ = _emit_sample_bundle(tmp_path)
    bundle_dir = bundle.manifest_path.parent
    outside = tmp_path / "outside.svg"
    outside.write_bytes((bundle_dir / "VIS-002.svg").read_bytes())
    (bundle_dir / "VIS-002.svg").unlink()
    (bundle_dir / "VIS-002.svg").symlink_to(outside)
    with pytest.raises(VisualProvenanceError, match="non-symlink"):
        verify_visual_bundle(bundle_dir)

    link_dir = tmp_path / "linked_bundle"
    link_dir.symlink_to(bundle_dir)
    with pytest.raises(VisualProvenanceError, match="symlink"):
        verify_visual_bundle(link_dir)


def test_rejects_restricted_and_private_figure_in_public_bundle(
    tmp_path: Path,
) -> None:
    bundle, _ = _emit_sample_bundle(tmp_path, audience="public")
    data = json.loads(bundle.manifest_path.read_text(encoding="utf-8"))
    data["figures"][0]["confidentiality"] = "private"
    recomputed = sha(
        canonical_json(
            {
                "run": data["run_manifest_sha256"],
                "policy": data["policy_sha256"],
                "input_documents": data["input_document_sha256"],
                "documents": data["output_document_sha256"],
                "figures": data["figures"],
                "decisions": data["decisions"],
            }
        )
    )
    data["assembly_id"] = recomputed
    new_dir = bundle.manifest_path.parent.parent / recomputed
    bundle.manifest_path.parent.rename(new_dir)
    (new_dir / "manifest.json").write_bytes(canonical_json(data))
    with pytest.raises(VisualProvenanceError, match="non-public figure forbidden"):
        verify_visual_bundle(new_dir)


def test_rejects_tampered_output_document(tmp_path: Path) -> None:
    bundle, docs = _emit_sample_bundle(tmp_path)
    docs["executive"] = docs["executive"] + "<!-- tampered -->"
    with pytest.raises(VisualProvenanceError, match="output document SHA-256 mismatch"):
        verify_visual_bundle(bundle.manifest_path, documents=docs)


def test_rejects_duplicate_json_keys_in_manifest(tmp_path: Path) -> None:
    bundle, _ = _emit_sample_bundle(tmp_path)
    raw = bundle.manifest_path.read_text(encoding="utf-8")
    duplicated = raw[:-1] + ',"policy_id":"shadow"}'
    bundle.manifest_path.write_text(duplicated, encoding="utf-8")
    with pytest.raises(VisualProvenanceError, match="duplicate JSON key"):
        verify_visual_bundle(bundle.manifest_path)


def test_rejects_nonfinite_and_invalid_json_manifest(tmp_path: Path) -> None:
    bundle, _ = _emit_sample_bundle(tmp_path)
    bundle.manifest_path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(VisualProvenanceError, match="invalid VIS-01 manifest"):
        verify_visual_bundle(bundle.manifest_path)

    raw = bundle.manifest_path.read_text(encoding="utf-8")
    del raw
    (tmp_path / "b2").mkdir()
    bundle2, _ = _emit_sample_bundle(tmp_path / "b2")
    text = bundle2.manifest_path.read_text(encoding="utf-8").replace('"1.0"', "NaN", 1)
    if "NaN" not in text:
        text = text[:-1] + ',"extra_nan":NaN}'
    bundle2.manifest_path.write_text(text, encoding="utf-8")
    with pytest.raises(VisualProvenanceError, match="non-finite JSON constant"):
        verify_visual_bundle(bundle2.manifest_path)


def test_rejects_bad_paths_symlinks_and_nonregular_entries(tmp_path: Path) -> None:
    with pytest.raises(VisualProvenanceError, match="must be a Path"):
        verify_visual_bundle("not-a-path")  # type: ignore[arg-type]

    with pytest.raises(VisualProvenanceError, match="cannot open non-symlink"):
        verify_visual_bundle(tmp_path / "does_not_exist")

    bundle, _ = _emit_sample_bundle(tmp_path)
    bundle_dir = bundle.manifest_path.parent
    link_dir = tmp_path / "linked_parent"
    link_dir.symlink_to(bundle_dir)
    with pytest.raises(
        VisualProvenanceError, match="bundle directory must not be a symlink"
    ):
        verify_visual_bundle(link_dir / "manifest.json")

    asset = bundle_dir / "VIS-001.png"
    asset.unlink()
    asset.mkdir()
    with pytest.raises(VisualProvenanceError, match="not a regular file"):
        verify_visual_bundle(bundle_dir)

    import os

    from app.reports.visual_provenance_verify import (
        _open_bundle_dir,
        _read_regular_child,
        _validate_child_name,
    )

    with pytest.raises(VisualProvenanceError, match="unsafe bundle entry name"):
        _validate_child_name("../escape")

    _, dir_fd = _open_bundle_dir(bundle_dir)
    try:
        with pytest.raises(VisualProvenanceError, match="exceeds size limit"):
            _read_regular_child(dir_fd, "manifest.json", limit=4)
    finally:
        os.close(dir_fd)


def test_rejects_figure_invariants_and_document_anchor_errors(tmp_path: Path) -> None:
    def _repack(bundle_dir: Path, data: dict) -> Path:
        recomputed = sha(
            canonical_json(
                {
                    "run": data["run_manifest_sha256"],
                    "policy": data["policy_sha256"],
                    "input_documents": data["input_document_sha256"],
                    "documents": data["output_document_sha256"],
                    "figures": data["figures"],
                    "decisions": data["decisions"],
                }
            )
        )
        data["assembly_id"] = recomputed
        new_dir = bundle_dir.parent / recomputed
        bundle_dir.rename(new_dir)
        (new_dir / "manifest.json").write_bytes(canonical_json(data))
        return new_dir

    # Duplicate figure_id
    (tmp_path / "dup_id").mkdir()
    b1, _ = _emit_sample_bundle(tmp_path / "dup_id")
    d1 = json.loads(b1.manifest_path.read_text(encoding="utf-8"))
    d1["figures"][1]["figure_id"] = d1["figures"][0]["figure_id"]
    with pytest.raises(VisualProvenanceError, match="duplicate figure_id"):
        verify_visual_bundle(_repack(b1.manifest_path.parent, d1))

    # Wrong asset_name
    (tmp_path / "bad_name").mkdir()
    b2, _ = _emit_sample_bundle(tmp_path / "bad_name")
    d2 = json.loads(b2.manifest_path.read_text(encoding="utf-8"))
    d2["figures"][0]["asset_name"] = "wrong.png"
    with pytest.raises(VisualProvenanceError, match="does not match"):
        verify_visual_bundle(_repack(b2.manifest_path.parent, d2))

    # Restricted figure
    (tmp_path / "restricted").mkdir()
    b3, _ = _emit_sample_bundle(tmp_path / "restricted", audience="private")
    d3 = json.loads(b3.manifest_path.read_text(encoding="utf-8"))
    d3["figures"][0]["confidentiality"] = "restricted"
    with pytest.raises(VisualProvenanceError, match="restricted figure forbidden"):
        verify_visual_bundle(_repack(b3.manifest_path.parent, d3))

    # Missing figure id in document
    (tmp_path / "missing_fig_doc").mkdir()
    b4, docs4 = _emit_sample_bundle(tmp_path / "missing_fig_doc")
    d4 = json.loads(b4.manifest_path.read_text(encoding="utf-8"))
    docs4["executive"] = "<html><body>no figure id</body></html>"
    d4["output_document_sha256"] = [
        [k, sha(v.encode("utf-8"))] for k, v in sorted(docs4.items())
    ]
    with pytest.raises(VisualProvenanceError, match="missing from emitted document"):
        verify_visual_bundle(_repack(b4.manifest_path.parent, d4), documents=docs4)

    # Unreplaced anchor marker in document
    (tmp_path / "anchor").mkdir()
    b5, docs5 = _emit_sample_bundle(tmp_path / "anchor")
    d5 = json.loads(b5.manifest_path.read_text(encoding="utf-8"))
    docs5["executive"] = docs5["executive"] + " <!--VIS-01:VIS-001-->"
    d5["output_document_sha256"] = [
        [k, sha(v.encode("utf-8"))] for k, v in sorted(docs5.items())
    ]
    with pytest.raises(VisualProvenanceError, match="unreplaced VIS-01 anchor marker"):
        verify_visual_bundle(_repack(b5.manifest_path.parent, d5), documents=docs5)
