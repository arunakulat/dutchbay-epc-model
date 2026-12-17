"""Read-only held native surface consistency against an explicit pinned run.

No finance run, report generation, source authentication, or acceptance. The
caller supplies independently retained exact file and evaluated-config pins.
A separately supplied original YAML may additionally be checked with the
canonical loader and evaluation normalization, not the finance pipeline.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from io import BytesIO
from pathlib import Path
from typing import Any, Mapping

import pymupdf
from openpyxl import load_workbook

from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.executive_workbook import (
    EQUITY_IRR_CAVEAT_LABEL,
    EXECUTIVE_WORKBOOK_F5_CAVEAT,
    RUN_MANIFEST_SHEET,
)
from analytics.run_identity import RUN_IDENTITY_FIELDS, run_identity
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from app.reports.assembly_provenance import ASSEMBLY_PROVENANCE_ATTACHMENT

_NATIVE_COPIES = ("kpis", "debt_result", "equity_distribution")
_REQUIRED_FILES = frozenset(
    ("summary.json", "executive_workbook.xlsx", "lender_report.pdf")
    + tuple(f"{key}.json" for key in _NATIVE_COPIES)
)
_SHA = re.compile(r"[0-9a-f]{64}")
# Technical serialization tolerances only, not financial/model assumptions.
_EXCEL_REL_TOL = 1e-12  # arch01: Excel floating-point serialization comparison.
_EXCEL_ABS_TOL = 1e-10  # arch01: near-zero serialization comparison.
_PDF_EDGE_TOL_PT = 0.5  # arch01: PDF text-coordinate rounding in points.


class SurfaceParityError(ValueError):
    """Invalid or changed comparison subject; no parity result may be asserted."""


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SurfaceParityError("expected JSON object")
    return value


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise SurfaceParityError("duplicate JSON field")
        result[key] = value
    return result


def _nonfinite(value: str) -> Any:
    raise SurfaceParityError("non-finite JSON number")


def _finite_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise SurfaceParityError("non-finite JSON number")
    return result


def _json(raw: bytes) -> Any:
    return json.loads(
        raw,
        object_pairs_hook=_pairs,
        parse_constant=_nonfinite,
        parse_float=_finite_float,
    )


def _exact(left: Any, right: Any) -> bool:
    # JSON structural equality including scalar types (bool is not int).
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(
        right, sort_keys=True, allow_nan=False
    )


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _pin(value: Any) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise SurfaceParityError("expected lowercase SHA-256 pin")
    return value


def _read_pinned(path: Path, digest: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise SurfaceParityError("expected a regular, non-symlink input file")
    raw = path.read_bytes()
    if _sha(raw) != _pin(digest):
        raise SurfaceParityError("independently supplied byte pin mismatch")
    return raw


def _same_cell(expected: Any, actual: Any) -> bool:
    if type(expected) is bool or type(actual) is bool:
        return type(actual) is type(expected) and actual == expected
    if type(expected) is int:
        return type(actual) in (int, float) and actual == expected
    if type(expected) is float:
        return type(actual) in (int, float) and math.isclose(
            expected, actual, rel_tol=_EXCEL_REL_TOL, abs_tol=_EXCEL_ABS_TOL
        )
    return type(expected) is type(actual) and expected == actual


def _literal_table(
    sheet: Any, header: tuple[str, str], *, preamble: bool = False
) -> dict[str, Any]:
    if sheet.max_column != len(header):
        raise SurfaceParityError("unexpected workbook table width")
    found = False
    rows: dict[str, Any] = {}
    for index, cells in enumerate(sheet.iter_rows(), start=1):
        a, b = cells
        if a.data_type == "f" or b.data_type == "f":
            raise SurfaceParityError("formula is not a literal workbook value")
        key, value = a.value, b.value
        if not found:
            if preamble and index == 1:
                if (key, value) != (EXECUTIVE_WORKBOOK_F5_CAVEAT, None):
                    raise SurfaceParityError(
                        "missing canonical workbook non-reliance notice"
                    )
            elif preamble and index == 2:
                if (key, value) != (None, None):
                    raise SurfaceParityError("unexpected workbook preamble")
            elif (key, value) == header:
                found = True
            else:
                raise SurfaceParityError("workbook table header mismatch")
            continue
        if key is None and value is None:
            continue
        if not isinstance(key, str) or not key or key in rows:
            raise SurfaceParityError("invalid or duplicate workbook table label")
        rows[key] = value
    if not found:
        raise SurfaceParityError("missing workbook table header")
    return rows


def _workbook(
    raw: bytes, manifest: Mapping[str, Any], kpis: Mapping[str, Any]
) -> dict[str, Any]:
    book = load_workbook(BytesIO(raw), read_only=True, data_only=False)
    try:
        if not {"Summary", RUN_MANIFEST_SHEET} <= set(book.sheetnames):
            raise SurfaceParityError("missing native workbook sheet")
        manifest_cells = _literal_table(book[RUN_MANIFEST_SHEET], ("Field", "Value"))
        if set(manifest_cells) != set(RUN_IDENTITY_FIELDS):
            raise SurfaceParityError("unexpected workbook identity fields")
        # Canonical writer serializes non-null manifest fields as text, seed as
        # integral text; empty nullable fields are blank (see read_workbook_run_manifest).
        identity: dict[str, Any] = {}
        for key, value in manifest_cells.items():
            if value is None or value == "":
                identity[key] = None
            elif key == "seed":
                if not isinstance(value, str):
                    raise SurfaceParityError("expected literal manifest seed text")
                identity[key] = int(value)
            elif isinstance(value, str):
                identity[key] = value
            else:
                raise SurfaceParityError("expected literal manifest text")
        expected_identity = run_identity(manifest, "pinned summary")
        actual_identity = run_identity(identity, "workbook manifest")
        identity_mismatches = [
            key
            for key in RUN_IDENTITY_FIELDS
            if not _exact(expected_identity[key], actual_identity[key])
        ]
        # The producer's Summary table is every scalar KPI (not structured
        # collections); the only recognized non-KPI row is the canonical caveat.
        expected = {k: v for k, v in kpis.items() if not isinstance(v, (list, dict))}
        if not expected:
            raise SurfaceParityError("empty scalar KPI expectation")
        cells = _literal_table(book["Summary"], ("Metric", "Value"), preamble=True)
        if EQUITY_IRR_CAVEAT_LABEL not in expected:
            cells.pop(EQUITY_IRR_CAVEAT_LABEL, None)
        missing = sorted(expected.keys() - cells.keys())
        extra = sorted(cells.keys() - expected.keys())
        unequal = sorted(
            k
            for k in expected.keys() & cells.keys()
            if not _same_cell(expected[k], cells[k])
        )
        return {
            "manifest_fields_total": len(RUN_IDENTITY_FIELDS),
            "manifest_mismatched_fields": identity_mismatches,
            "scalar_kpis_total": len(expected),
            "scalar_kpis_matched": len(expected) - len(missing) - len(unequal),
            "scalar_kpi_missing_fields": missing,
            "scalar_kpi_unexpected_fields": extra,
            "scalar_kpi_mismatched_fields": unequal,
        }
    finally:
        book.close()


def _pdf(raw: bytes) -> dict[str, Any]:
    with pymupdf.open(stream=raw, filetype="pdf") as document:
        with_text = 0
        violations: list[dict[str, Any]] = []
        for index, page in enumerate(document, start=1):
            # get_text is in unrotated coordinates. Infinite clipping exposes
            # overhanging text instead of hiding it at the page boundary.
            box = page.rect * page.derotation_matrix
            found = False
            for block in page.get_text("blocks", clip=pymupdf.INFINITE_RECT()):
                if block[6] != 0 or not str(block[4]).strip():
                    continue
                found = True
                x0, y0, x1, y1 = block[:4]
                overhang = max(box.x0 - x0, box.y0 - y0, x1 - box.x1, y1 - box.y1)
                if overhang > _PDF_EDGE_TOL_PT:
                    violations.append(
                        {"page": index, "overhang_pt": round(overhang, 3)}
                    )
            with_text += int(found)
        return {
            "pages": document.page_count,
            "pages_with_extracted_text": with_text,
            "text_geometry_violations": violations,
            "assembly_provenance_attachment_present": (
                ASSEMBLY_PROVENANCE_ATTACHMENT in document.embfile_names()
            ),
        }


def audit_surface_parity(
    root: Path,
    *,
    expected_files: Mapping[str, str],
    expected_config_sha256: str,
    scenario_yaml: Path | None = None,
    expected_scenario_yaml_sha256: str | None = None,
) -> dict[str, Any]:
    """Inspect six fixed pinned files from a quiescent caller-controlled root."""
    if not root.is_dir() or root.is_symlink():
        raise SurfaceParityError("expected a real artifact directory")
    if set(expected_files) != _REQUIRED_FILES:
        raise SurfaceParityError("expected exact six-file pin inventory")
    config_pin = _pin(expected_config_sha256)
    raw = {
        name: _read_pinned(root / name, expected_files[name])
        for name in sorted(_REQUIRED_FILES)
    }
    summary = _object(_json(raw["summary.json"]))
    manifest = _object(summary.get("run_manifest"))
    result = _object(summary.get("scenario_result"))
    config = _object(result.get("config"))
    if not set(RUN_IDENTITY_FIELDS) <= manifest.keys():
        raise SurfaceParityError("incomplete pinned summary run identity")
    if (
        manifest.get("config_sha256") != config_pin
        or config_sha256(config) != config_pin
    ):
        raise SurfaceParityError("resolved configuration pin mismatch")
    if (scenario_yaml is None) != (expected_scenario_yaml_sha256 is None):
        raise SurfaceParityError(
            "explicit YAML path and independent byte pin must be supplied together"
        )
    yaml_checked = False
    if scenario_yaml is not None and expected_scenario_yaml_sha256 is not None:
        yaml_bytes = _read_pinned(scenario_yaml, expected_scenario_yaml_sha256)
        resolved = evaluated_scenario_config(
            load_scenario_config(scenario_yaml, verified_bytes=yaml_bytes)
        )
        if config_sha256(resolved) != config_pin:
            raise SurfaceParityError(
                "supplied YAML does not resolve to the pinned historical configuration"
            )
        yaml_checked = True
    native = {
        key: _exact(_object(summary.get(key)), _object(_json(raw[f"{key}.json"])))
        for key in _NATIVE_COPIES
    }
    embedded = {
        key: _exact(_object(summary.get(key)), _object(result.get(key)))
        for key in ("kpis", "debt_result")
    }
    workbook = _workbook(
        raw["executive_workbook.xlsx"], manifest, _object(summary["kpis"])
    )
    pdf = _pdf(raw["lender_report.pdf"])
    # Detect drift over the inspection window. This is not a closed native
    # receipt, so independent custody and a quiescent input root remain required.
    for name in sorted(_REQUIRED_FILES):
        _read_pinned(root / name, expected_files[name])
    if scenario_yaml is not None and expected_scenario_yaml_sha256 is not None:
        _read_pinned(scenario_yaml, expected_scenario_yaml_sha256)
    consistent = (
        all(native.values())
        and all(embedded.values())
        and not workbook["manifest_mismatched_fields"]
        and not workbook["scalar_kpi_missing_fields"]
        and not workbook["scalar_kpi_unexpected_fields"]
        and not workbook["scalar_kpi_mismatched_fields"]
        and pdf["pages"] > 0
        and pdf["pages"] == pdf["pages_with_extracted_text"]
        and not pdf["text_geometry_violations"]
    )
    return {
        "schema": "dutchbay.report-writer.held-surface-parity.v1",
        "resolved_config_sha256": config_pin,
        "original_yaml_checked": yaml_checked,
        "file_pins_matched_before_and_after": True,
        "native_json_exact": native,
        "embedded_result_exact": embedded,
        "workbook": workbook,
        "pdf_text_geometry_only": pdf,
        "surface_consistency": "consistent" if consistent else "mismatch",
        "qualification": "not_evaluated",
        "report_go": False,
        "release_authorized": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--expectation",
        type=Path,
        required=True,
        help="independently retained JSON config_sha256 and files mapping",
    )
    parser.add_argument("--scenario-yaml", type=Path)
    parser.add_argument("--expected-scenario-yaml-sha256")
    args = parser.parse_args()
    try:
        expectation = _object(_json(args.expectation.read_bytes()))
        if set(expectation) != {"config_sha256", "files"}:
            raise SurfaceParityError("unexpected expectation fields")
        receipt = audit_surface_parity(
            args.root,
            expected_files=_object(expectation["files"]),
            expected_config_sha256=expectation["config_sha256"],
            scenario_yaml=args.scenario_yaml,
            expected_scenario_yaml_sha256=args.expected_scenario_yaml_sha256,
        )
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(2, f"Surface consistency refused: {type(exc).__name__}\n")
    print(json.dumps(receipt, sort_keys=True, indent=2))
    parser.exit(0 if receipt["surface_consistency"] == "consistent" else 1)


if __name__ == "__main__":
    main()
