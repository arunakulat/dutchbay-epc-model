"""Fail-closed source-safe R3 report and evidence-asset review.

Not a licence to publish: it checks the named files and obvious source leaks.
It cannot prove copyright consent, secret absence inside all image pixels or
that historic source interpretations are accurate.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import math
import re
import struct
import zlib
from collections import Counter
from pathlib import Path
from typing import Any

import pymupdf

PKG = Path(__file__).resolve().parents[1]
_SIBLING_PDF_PROFILE = (
    PKG.parent
    / "envision14_publication_methods_2026_11_24"
    / "tools"
    / "pdf_profile.py"
)
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_ALLOWED_CHUNKS = frozenset({b"IHDR", b"pHYs", b"IDAT", b"IEND", b"tEXt"})
_PNG_MAX_DECOMPRESSED_BYTES = 25_000_000
# Only PNG modes whose complete structure the source-safe profile can verify.
# Indexed-color PNGs require a PLTE chunk, intentionally disallowed above.
_PNG_ALLOWED_DEPTHS = {
    0: frozenset({1, 2, 4, 8, 16}),  # grayscale
    2: frozenset({8, 16}),  # truecolor
    4: frozenset({8, 16}),  # grayscale + alpha
    6: frozenset({8, 16}),  # truecolor + alpha
}
_PNG_SAMPLES_PER_PIXEL = {0: 1, 2: 3, 4: 2, 6: 4}
ALLOWED = frozenset(
    {
        "DATA_HANDLING.md",
        "README.md",
        "evidence/consolidated_input_21.csv",
        "evidence/COVERAGE_RUBRIC_AND_BASELINE.md",
        "evidence/CP_feasibility_33_EIA_crosswalk.csv",
        "evidence/EIA_OCR_QC_summary.json",
        "evidence/module_assurance_matrix_25.csv",
        "evidence/R3_REMEDIATION_AND_RESIDUAL_HOLDS.md",
        "evidence/REPRODUCIBILITY_AND_QA.md",
        "grid_screen_config.yaml",
        "report/DBPL_build_receipt.json",
        "report/DBPL_Envision14_Wariyapola_SourceSafe_R3_P05.pdf",
        "report/layout_14counted_T2external.png",
        "report/reporting_activation.md",
        "report/windrose_16sector_screening.png",
        "results/finance_screening_hold.json",
        "results/grid_10_case_screening.json",
        "results/wake_7_case_screening.csv",
        "results/wind_robustness_screening.json",
        "results/windrose_16sector_screening.csv",
        "tools/path_guard.py",
        "tools/render_source_safe_dbpl.py",
        "tools/reproduce_grid_screening.py",
        "tools/reproduce_wind_screening.py",
        "tools/test_screening_safety.py",
        "tools/test_source_safe_verifier.py",
        "tools/validate_selective_eia_ocr.py",
        "tools/verify_public_package.py",
        "wind_screen_config.yaml",
    }
)

# Split patterns so this verifier does not trigger its own scan.
PRIVATE_MARKERS = (
    b"/" + b"Users/aruna",
    b"/" + b"Volumes/Data backup",
    b"617725" + "数据导出".encode(),
    b"BEGIN " + b"PRIVATE KEY",
    b"sk-ant-" + b"api",
)


def _load_sibling_pdf_profile() -> Any:
    if not _SIBLING_PDF_PROFILE.is_file():
        raise ValueError("missing trusted sibling pdf_profile.py screening module")
    spec = importlib.util.spec_from_file_location(
        "envision14_sibling_pdf_profile", _SIBLING_PDF_PROFILE
    )
    if spec is None or spec.loader is None:
        raise ValueError("cannot load trusted sibling pdf_profile.py screening module")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify_png_bytes(
    data: bytes, *, expected_sha256: str | None = None
) -> dict[str, int]:
    """Strict PNG structural, CRC, allowlisted chunk, metadata and zlib screening."""
    if not data.startswith(_PNG_SIG) or len(data) > 2_000_000:
        raise ValueError("invalid PNG signature or size")
    if expected_sha256 is not None:
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
            raise ValueError("invalid expected PNG SHA256 digest")
        if hashlib.sha256(data).hexdigest() != expected_sha256:
            raise ValueError("PNG SHA256 digest mismatch")
    if any(token in data for token in PRIVATE_MARKERS):
        raise ValueError("private marker inside PNG bytes")

    pos = len(_PNG_SIG)
    saw_ihdr = False
    saw_iend = False
    idat_closed = False
    width = height = bit_depth = color_type = 0
    idat_parts: list[bytes] = []

    while pos < len(data):
        if saw_iend:
            raise ValueError("trailing bytes after PNG IEND chunk")
        if pos + 12 > len(data):
            raise ValueError("truncated PNG chunk header")
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        payload_start = pos + 8
        payload_end = payload_start + length
        crc_end = payload_end + 4
        if crc_end > len(data):
            raise ValueError("truncated PNG chunk payload or CRC")
        payload = data[payload_start:payload_end]
        expected_crc = struct.unpack(">I", data[payload_end:crc_end])[0]
        if (zlib.crc32(ctype + payload) & 0xFFFFFFFF) != expected_crc:
            raise ValueError(f"PNG CRC mismatch in chunk {ctype!r}")
        if ctype not in _PNG_ALLOWED_CHUNKS:
            raise ValueError(f"disallowed PNG chunk type {ctype!r}")

        if not saw_ihdr:
            if ctype != b"IHDR" or length != 13:
                raise ValueError("PNG must start with valid 13-byte IHDR chunk")
            width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(
                ">IIBBBBB", payload
            )
            if (
                width <= 0
                or height <= 0
                or width > 10_000
                or height > 10_000
                or comp != 0
                or filt != 0
                or interlace != 0
                or bit_depth not in _PNG_ALLOWED_DEPTHS.get(color_type, ())
            ):
                raise ValueError("unsupported or invalid PNG IHDR parameters")
            saw_ihdr = True
        elif ctype == b"IHDR":
            raise ValueError("duplicate PNG IHDR chunk")
        elif ctype == b"tEXt":
            if b"\x00" not in payload:
                raise ValueError("malformed PNG tEXt metadata chunk")
            key, val = payload.split(b"\x00", 1)
            if key != b"Software" or not val.startswith(b"Matplotlib "):
                raise ValueError("disallowed PNG text metadata chunk")
            if re.search(rb"(?i)(?:/Users/|/Volumes/|/home/|file://)", val):
                raise ValueError("local path inside PNG metadata")
        elif ctype == b"pHYs":
            if length != 9:
                raise ValueError("invalid PNG pHYs chunk length")
            if idat_parts:
                raise ValueError("PNG pHYs chunk must precede IDAT")
        elif ctype == b"IDAT":
            if idat_closed:
                raise ValueError("nonconsecutive PNG IDAT chunks")
            idat_parts.append(payload)
        elif ctype == b"IEND":
            if length != 0:
                raise ValueError("non-empty PNG IEND chunk")
            saw_iend = True
        if ctype != b"IDAT" and idat_parts:
            idat_closed = True
        pos = crc_end

    if not saw_ihdr or not saw_iend or not idat_parts:
        raise ValueError("incomplete PNG structure (missing IHDR, IDAT or IEND)")

    decoder = zlib.decompressobj()
    try:
        decoded = decoder.decompress(
            b"".join(idat_parts), _PNG_MAX_DECOMPRESSED_BYTES + 1
        )
    except zlib.error as exc:
        raise ValueError("corrupted PNG zlib IDAT stream") from exc
    if (
        len(decoded) > _PNG_MAX_DECOMPRESSED_BYTES
        or not decoder.eof
        or decoder.unused_data
        or decoder.unconsumed_tail
    ):
        raise ValueError(
            "PNG IDAT stream exceeds budget or has trailing compressed bytes"
        )

    bpp = _PNG_SAMPLES_PER_PIXEL[color_type] * bit_depth
    row_bytes = 1 + math.ceil(width * bpp / 8)
    expected_bytes = height * row_bytes
    if len(decoded) != expected_bytes:
        raise ValueError("PNG decompressed image length disagrees with IHDR dimensions")
    # PNG filter byte precedes *every* row, including rows after the first.
    # A CRC-correct, size-correct stream with filter 5..255 is not a valid PNG.
    if any(
        decoded[offset] not in (0, 1, 2, 3, 4)
        for offset in range(0, len(decoded), row_bytes)
    ):
        raise ValueError("unsupported PNG scanline filter method")
    return {"width": width, "height": height, "decoded_bytes": len(decoded)}


def csv_rows(relative: str) -> list[dict[str, str]]:
    with (PKG / relative).open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


_ALLOWED_TOOL_STEMS = frozenset(
    Path(rel).stem
    for rel in ALLOWED
    if rel.startswith("tools/") and rel.endswith(".py")
)


def _is_allowlisted_tool_bytecode(relative_path: Path) -> bool:
    parts = relative_path.parts
    return (
        len(parts) == 3
        and parts[0] == "tools"
        and parts[1] == "__pycache__"
        and parts[2].endswith(".pyc")
        and parts[2].split(".", 1)[0] in _ALLOWED_TOOL_STEMS
    )


def inventory_and_privacy() -> dict[str, int]:
    paths = list(PKG.rglob("*"))
    symlinks = [str(x.relative_to(PKG)) for x in paths if x.is_symlink()]
    if symlinks:
        raise ValueError(
            f"symbolic links disallowed in source-safe package: {symlinks}"
        )
    actual = {
        rel.as_posix()
        for path in paths
        if path.is_file()
        for rel in (path.relative_to(PKG),)
        if not _is_allowlisted_tool_bytecode(rel)
    }
    if actual != ALLOWED:
        raise ValueError(
            f"unexpected or missing package assets (reject by default): "
            f"new={sorted(actual - ALLOWED)}, missing={sorted(ALLOWED - actual)}"
        )
    images = []
    for relative in sorted(actual):
        file = PKG / relative
        contents = file.read_bytes()
        if not contents:
            raise ValueError(f"Empty package asset: {relative}")
        if any(token in contents for token in PRIVATE_MARKERS):
            raise ValueError(f"Potential confidential path/key material: {relative}")
        suffix = file.suffix.lower()
        if suffix == ".pdf":
            continue
        if suffix == ".png":
            verify_png_bytes(contents)
            images.append(relative)
        elif suffix in {".json", ".md", ".csv", ".yaml", ".py"}:
            try:
                contents.decode("utf-8")
            except UnicodeError as exc:
                raise ValueError(f"unexpected non-text bytes: {relative}") from exc
        else:
            raise ValueError(f"unapproved asset extension: {relative}")
        if file.stat().st_size > 2_000_000:
            raise ValueError(f"unexpected large artifact: {relative}")
    if len(images) != 2:
        raise ValueError("unexpected binary figure count")
    return {"allowlisted_files": len(actual), "derived_pngs": len(images)}


def verify() -> dict[str, Any]:
    inventory = inventory_and_privacy()
    modules = csv_rows("evidence/module_assurance_matrix_25.csv")
    cross = csv_rows("evidence/CP_feasibility_33_EIA_crosswalk.csv")
    inputs = csv_rows("evidence/consolidated_input_21.csv")
    rose = csv_rows("results/windrose_16sector_screening.csv")
    wake = csv_rows("results/wake_7_case_screening.csv")
    grid = json.loads((PKG / "results/grid_10_case_screening.json").read_text())
    finance = json.loads((PKG / "results/finance_screening_hold.json").read_text())
    stress = json.loads((PKG / "results/wind_robustness_screening.json").read_text())
    receipt = json.loads((PKG / "report/DBPL_build_receipt.json").read_text())

    if tuple(
        map(len, (modules, cross, inputs, rose, wake, grid["cases"], stress["cases"]))
    ) != (25, 33, 21, 16, 7, 10, 5):
        raise ValueError("unexpected scope/count in R3 register")
    cp = [row for row in cross if row["type"] == "condition_precedent"]
    feas = [row for row in cross if row["type"] == "feasibility_section"]
    if len(cp) != 13 or len(feas) != 20:
        raise ValueError("not 13 CP and 20 feasibility sections")
    if Counter(row["coverage"] for row in cp) != {
        "supporting": 2,
        "contextual": 7,
        "none": 4,
    }:
        raise ValueError("historical CP coverage drift")
    if Counter(row["coverage"] for row in feas) != {
        "substantial": 4,
        "partial": 11,
        "insufficient": 5,
    }:
        raise ValueError("historical feasibility coverage drift")
    if any("NOT ASSESSED" not in row["revised_project_status"] for row in feas):
        raise ValueError("historic EIA falsely attributed to revised project")
    if any(row["completion_status"].startswith("VERIFIED") for row in cross):
        raise ValueError("unsupported CP/feasibility completion")
    if any(not 0 < float(row["weibull_k"]) for row in rose):
        raise ValueError("invalid Weibull source")
    if abs(sum(float(row["frequency"]) for row in rose) - 1) > 0.0001:
        raise ValueError("rose frequencies incomplete")
    if finance["finance_KPIs_promoted"] is not False:
        raise ValueError("conditional energy improperly promoted")
    if not finance["pipeline_status"].startswith("FAILED_LOUD"):
        raise ValueError("AEP provenance guard removed")
    if "NOT_P90" not in finance:
        # Explicitly check the renamed nonbankable field rather than relying on prose.
        if "illustrative_uncertainty_ratio_transfer_gwh_NOT_P90" not in finance:
            raise ValueError("provisional P90 mislabeled as lender grade")
    if grid["status"] != "ILLUSTRATIVE_NON_BANKABLE":
        raise ValueError("utility SCR is not certified")
    if any("bankable" in row and row["bankable"] for row in grid["cases"]):
        raise ValueError("grid screen improperly flagged bankable")
    if "transformer_n_minus_one" not in grid:
        raise ValueError("N-1 missing transformer limitation")
    baseline = next(
        row
        for row in wake
        if row["name"] == "nasa_mcp_16sector_14plus_external_T2"
        and float(row["TI"]) == 0.10
    )
    if abs(float(baseline["net_screening_aep_gwh"]) - 462.9226999232198) > 1e-8:
        raise ValueError("source baseline mismatch")
    rotated = [row for row in stress["cases"] if "_rose_" in row["case"]]
    if (
        len(rotated) != 2
        or not 407 <= min(row["net_screening_gwh"] for row in rotated) <= 408
    ):
        raise ValueError("adverse rose stress missing")

    pdf = PKG / "report/DBPL_Envision14_Wariyapola_SourceSafe_R3_P05.pdf"
    pdf_bytes = pdf.read_bytes()
    digest = hashlib.sha256(pdf_bytes).hexdigest()
    if digest != receipt["sha256"]:
        raise ValueError("DBPL PDF checksum mismatch")
    if not receipt.get("integrity_receipt_only_not_independent_source_certification"):
        raise ValueError("receipt falsely claims independent source proof")
    for rel, expected in receipt.get("source_inputs_sha256", {}).items():
        if (
            rel not in ALLOWED
            or hashlib.sha256((PKG / rel).read_bytes()).hexdigest() != expected
        ):
            raise ValueError("report input SHA mismatch")
    if len(receipt.get("source_inputs_sha256", {})) < 8:
        raise ValueError("missing report source input digest manifest")

    # Screen the exact same immutable byte snapshot through the trusted sibling
    # bound-PDF profile before site-specific page/label/A4 assertions.
    pdf_profile = _load_sibling_pdf_profile()
    pdf_profile.verify_bound_generated_pdf(pdf_bytes, receipt["sha256"])

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as report:  # type: ignore[no-untyped-call]
        if len(report) != receipt["pages"] or len(report) < 13:
            raise ValueError("unexpected report page count")
        text = " ".join(page.get_text() for page in report)
        metadata = " ".join(str(v) for v in report.metadata.values())
        if any(
            token in text.encode() or token in metadata.encode()
            for token in PRIVATE_MARKERS
        ):
            raise ValueError(
                "private evidence/path marker inside PDF decoded text or metadata"
            )
        if re.search(
            r"(?:/Users/|/Volumes/|file://|BEGIN\s+PRIVATE\s+KEY)", text + metadata
        ):
            raise ValueError("absolute local path or private material inside PDF")
        for label in (
            "Wariyapola",
            "F-5 HOLD",
            "462.923",
            "13. Insurance",
            "20. Appendices",
            "render_source_safe_dbpl.py",
            "CHANGES_REQUESTED",
            "453.664",
            "377.175",
        ):
            if label.casefold() not in text.casefold():
                raise ValueError(f"missing R3 report qualification: {label}")
        if "Generated by run_full_pipeline_v14" in text:
            raise ValueError("false lender pipeline generation provenance")
        if any(
            not 594 < page.rect.width < 597 or not 840 < page.rect.height < 844
            for page in report
        ):
            raise ValueError("DBPL not on A4 paper")
    return {
        "status": "PASS_SAFE_INVENTORY_AND_R3_SCREENING",
        **inventory,
        "modules": len(modules),
        "historical_conditions_precedent": len(cp),
        "historical_feasibility_sections": len(feas),
        "input_dependencies": len(inputs),
        "wind_sector_count": len(rose),
        "wind_cases": len(wake),
        "adversarial_wind_cases": len(stress["cases"]),
        "grid_cases": len(grid["cases"]),
        "DBPL_pages": receipt["pages"],
        "DBPL_sha256": digest,
        "receipt_is_integrity_only": True,
        "F5_hold": True,
        "R3_review_complete": False,
        "external_rights_clearance": False,
    }


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2))
