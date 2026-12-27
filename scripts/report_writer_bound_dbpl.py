"""Bind an independently pinned, already authored held report in one DBPL print.

No model execution, calculation, evidence admission, or report/release GO.
The caller owns the exact component expectation and source/semantic qualification.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from html import escape
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Literal, Mapping

import pymupdf
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, run_identity
from analytics.run_manifest import config_sha256
from app.reports.assembly_provenance import (
    AssemblyProvenance,
    RunIdentity,
    build_assembly_provenance,
    sha256_bytes,
    verify_surface_provenance_alignment,
)
from app.reports.dbpl import render_dbpl_pdf

# Technical input/serialization limits only; no project/model inputs.
_MAX_FILE = 64 * 1024 * 1024
_MAX_TOTAL = 256 * 1024 * 1024
_MAX_PIXELS = 40_000_000  # arch01: operational image decompression-bomb pixel cap
_EDGE_TOL_PT = 0.5  # arch01: PDF point rounding tolerance (0.5 pt)
_SHA = r"^[0-9a-f]{64}$"
_PART_ID = r"^[A-Za-z][A-Za-z0-9_-]{0,79}$"

_CSS = """
.rw-part { break-before: page; }
.rw-index { list-style: none; padding: 0; hyphens: none; }
.rw-contents-heading { break-before: page; }
.rw-index-heading-clean { margin-top: 14.2pt; }
.rw-page-break { break-before: page; }
.rw-page-break-after { break-after: page; }
.rw-exec-control-box { break-inside: avoid; margin: 14.2pt 0; }
.dbpl-caveat { hyphens: none; }
.rw-index a { display: block; color: inherit; text-decoration: none; }
.rw-index a::after { content: leader('.') target-counter(attr(href), page); }
.rw-index li { break-inside: avoid; max-width: none; }
.rw-part h2 { bookmark-level: 1; }
h1, .rw-index-heading, .rw-part h3 { bookmark-level: none; }
.rw-part td, .rw-part th, .rw-part p { overflow-wrap: anywhere; }
.rw-figure { break-inside: avoid; margin: 8pt 0; }
.rw-figure img { width: 100%; max-width: 100%; max-height: 160mm; object-fit: contain; }
.rw-figure figcaption {
  font-family: var(--dbpl-font-sans);
  font-size: var(--dbpl-size-caption);
  font-weight: 600;
  color: var(--dbpl-ink);
  margin-top: 4pt;
}
.rw-source { overflow-wrap: anywhere; }
"""

PresentationProfile = Literal["diagnostic_forensic", "institutional_clean"]
_INSTITUTIONAL_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("source locator", re.compile(r"source\s+locator\s*:", re.IGNORECASE)),
    (
        "codebase file path",
        re.compile(
            r"\b[\w./-]+\.(?:py|yaml|yml|json|csv|md|sh|toml|xlsx|xlsm|env)\b",
            re.IGNORECASE,
        ),
    ),
    ("workstation path", re.compile(r"/(?:Users|Volumes)/[\w./ -]+")),
    (
        "issue/PR citation",
        re.compile(r"(?:#\d{3,5}\b|\bPR\s*#?\d+\b)", re.IGNORECASE),
    ),
    (
        "internal engine/governance token",
        re.compile(
            r"\b(?:v14|v15(?:\.\d+(?:\.\d+)?)?|15\.\d+\.\d+|DBPL-0[12]|"
            r"ANN-C(?:-SYN|\.SYN)?|DATA-01|HOLD-\d+(?:-\d+)?|F-5|TEST-02|"
            r"f5_exit_lifted)\b",
            re.IGNORECASE,
        ),
    ),
    ("raw hex digest", re.compile(r"\b[0-9a-fA-F]{40,64}\b")),
    ("legacy parcel identifier", re.compile(r"\bLot\s*5B\b", re.IGNORECASE)),
)
_ALL_CAPS_RUNIN_RE = re.compile(r"^[A-Z][A-Z0-9 ,/&'()-]{10,}[.:]\s+[A-Z]")
_HOLD_DISCLOSURE_RE = re.compile(r"\b(?:hold|conditions precedent)\b", re.IGNORECASE)


class BoundDbplError(ValueError):
    """The held bundle cannot be bound without relaxing its declared expectations."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise BoundDbplError(message)


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        _require(key not in out, "duplicate JSON key")
        out[key] = value
    return out


def _nonfinite(value: str) -> Any:
    raise BoundDbplError("non-finite JSON value")


def _json(raw: bytes) -> dict[str, Any]:
    _require(0 < len(raw) <= _MAX_FILE, "input byte bound")
    try:
        data = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_nonfinite)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise BoundDbplError("invalid input JSON") from exc
    if not isinstance(data, dict):
        raise BoundDbplError("expected JSON object")
    # Reject exponent overflow and nonfinite nested values too.
    try:
        json.dumps(data, allow_nan=False)
    except ValueError as exc:
        raise BoundDbplError("non-finite JSON value") from exc
    return data


def _pin(raw: bytes, expected: str, label: str) -> None:
    _require(bool(re.fullmatch(_SHA, expected)), f"{label}: invalid SHA-256 pin")
    _require(0 < len(raw) <= _MAX_FILE, f"{label}: input byte bound")
    _require(sha256_bytes(raw) == expected, f"{label}: byte pin mismatch")


def _plain(value: str, *, allow_empty: bool = False) -> str:
    _require(allow_empty or bool(value.strip()), "empty component text")
    _require(
        not any(ord(c) < 32 and c not in "\n\t" for c in value),
        "control character in component text",
    )
    return value


def _same(a: Any, b: Any) -> bool:
    return json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(
        b, sort_keys=True, allow_nan=False
    )


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class PartExpectation(StrictModel):
    part_id: str = Field(pattern=_PART_ID)
    kind: Literal["volume", "annex", "register"]
    title: str = Field(min_length=1, max_length=160)
    sha256: str = Field(pattern=_SHA)


class BundleExpectation(StrictModel):
    schema_id: Literal["dutchbay.rw.held-bound-expectation.v1"]
    title: str = Field(min_length=1, max_length=200)
    document_id: str = Field(min_length=1, max_length=100)
    scenario_name: str = Field(min_length=1, max_length=200)
    native_summary_sha256: str = Field(pattern=_SHA)
    source_manifest_sha256: str = Field(pattern=_SHA)
    manifest: dict[str, Any]
    assembly_id: str = Field(min_length=1, max_length=100)
    assembled_at: str
    assembler_version: str
    components: list[PartExpectation] = Field(min_length=1)
    presentation_profile: PresentationProfile = "diagnostic_forensic"
    checked_reviewed_approved: str = "Pending Independent Review"
    exec_summary_end_block_index: int | None = None

    @model_validator(mode="after")
    def _check(self) -> "BundleExpectation":
        for value in (
            self.title,
            self.document_id,
            self.scenario_name,
            self.assembly_id,
            self.assembled_at,
            self.assembler_version,
            self.checked_reviewed_approved,
        ):
            _plain(value)
        if self.exec_summary_end_block_index is not None:
            _require(
                self.exec_summary_end_block_index >= 0,
                "exec_summary_end_block_index must be non-negative",
            )
        ids = [part.part_id for part in self.components]
        _require(len(set(ids)) == len(ids), "duplicate expected component")
        # The independently supplied expectation defines the number and names.
        # Require an ordered volume / annex / register plan, not a guessed inventory.
        order = {"volume": 0, "annex": 1, "register": 2}
        kinds = [part.kind for part in self.components]
        _require({"volume", "annex"} <= set(kinds), "incomplete part kinds")
        _require(
            kinds == sorted(kinds, key=order.__getitem__),
            "component kinds out of order",
        )
        for part in self.components:
            _require(
                bool(re.fullmatch(_PART_ID, part.part_id)), "invalid part identifier"
            )
            _plain(part.title)
        _require(
            _same(run_identity(self.manifest, "bundle expectation"), self.manifest),
            "expectation must carry exactly the canonical run identity",
        )
        _require(
            self.manifest.get("validation_mode") == "strict",
            "bound diagnostic must originate from strict validation",
        )
        _require(
            self.assembly_id != f"native-summary-{self.native_summary_sha256}",
            "assembly identity must differ from original snapshot",
        )
        return self


class TextBlock(StrictModel):
    kind: Literal["paragraph", "heading"]
    text: str
    source: str
    page_break_before: bool = False


class TableBlock(StrictModel):
    kind: Literal["table"]
    caption: str
    units: str
    columns: list[str] = Field(min_length=1)
    rows: list[list[str]] = Field(min_length=1)
    source: str

    @model_validator(mode="after")
    def _shape(self) -> "TableBlock":
        _require(
            all(len(row) == len(self.columns) for row in self.rows),
            "ragged table is not a rendered component",
        )
        _require(len(set(self.columns)) == len(self.columns), "duplicate table column")
        return self


class FigureBlock(StrictModel):
    kind: Literal["figure"]
    caption: str
    alt: str
    png_base64: str
    source: str


class Component(StrictModel):
    schema_id: Literal["dutchbay.rw.held-bound-component.v1"]
    part_id: str = Field(pattern=_PART_ID)
    kind: Literal["volume", "annex", "register"]
    title: str
    native_summary_sha256: str = Field(pattern=_SHA)
    manifest: dict[str, Any]
    blocks: list[TextBlock | TableBlock | FigureBlock] = Field(min_length=1)


@dataclass(frozen=True)
class BoundDbpl:
    pdf: bytes
    receipt: dict[str, Any]


def _validate(
    expectation: bytes,
    expectation_sha256: str,
    native_summary: bytes,
    source_manifest: bytes,
    components: Mapping[str, bytes],
) -> tuple[BundleExpectation, list[Component], AssemblyProvenance]:
    _require(
        len(expectation)
        + len(native_summary)
        + len(source_manifest)
        + sum(map(len, components.values()))
        <= _MAX_TOTAL,
        "bundle input byte bound",
    )
    _pin(expectation, expectation_sha256, "expectation")
    spec = BundleExpectation.model_validate(_json(expectation))
    _pin(native_summary, spec.native_summary_sha256, "native summary")
    _pin(source_manifest, spec.source_manifest_sha256, "source manifest")
    summary = _json(native_summary)
    _require(summary.get("status") == "success", "unsuccessful native summary")
    manifest = summary.get("run_manifest")
    _require(isinstance(manifest, dict), "missing native run manifest")
    _require(
        _same(run_identity(manifest, "native summary"), spec.manifest),
        "native run identity disagrees with expectation",
    )
    result = summary.get("scenario_result")
    if not isinstance(result, dict):
        raise BoundDbplError("missing native scenario result")
    config = result.get("config")
    if not isinstance(config, dict):
        raise BoundDbplError("missing native resolved configuration")
    _require(
        config_sha256(config) == spec.manifest["config_sha256"],
        "native resolved configuration disagrees with pinned identity",
    )
    project = config.get("project")
    _require(
        isinstance(project, dict) and project.get("name") == spec.scenario_name,
        "native scenario name disagrees with expectation",
    )
    _require(
        set(components) == {item.part_id for item in spec.components},
        "missing or extra report component",
    )
    parts: list[Component] = []
    artifact_bytes = {
        "artifact:bound-expectation": expectation,
        "artifact:native-summary": native_summary,
        "artifact:source-manifest": source_manifest,
    }
    artifact_digests = {
        "artifact:bound-expectation": expectation_sha256,
        "artifact:native-summary": spec.native_summary_sha256,
        "artifact:source-manifest": spec.source_manifest_sha256,
    }
    for item in spec.components:
        raw = components[item.part_id]
        _pin(raw, item.sha256, item.part_id)
        part = Component.model_validate(_json(raw))
        _require(
            (part.part_id, part.kind, part.title)
            == (item.part_id, item.kind, item.title),
            "component identity disagrees with expectation",
        )
        _require(
            part.native_summary_sha256 == spec.native_summary_sha256
            and _same(part.manifest, spec.manifest),
            "component belongs to a different native run",
        )
        parts.append(part)
        identifier = f"artifact:part-{item.part_id}"
        artifact_bytes[identifier] = raw
        artifact_digests[identifier] = item.sha256
    if spec.presentation_profile == "institutional_clean":
        _validate_institutional_clean(spec, parts)
    # The native CLI manifest has no producer-issued run UUID. This symbolic
    # identity binds the exact native summary bytes and is NOT a producer ID.
    original = RunIdentity(
        run_id=f"native-summary-{spec.native_summary_sha256}",
        computed_at=spec.manifest["generated_at"],
        config_sha256=spec.manifest["config_sha256"],
        scenario_variant=spec.scenario_name,
        model_version=spec.manifest["engine_version"],
        source_digest=spec.source_manifest_sha256,
    )
    provenance = build_assembly_provenance(
        original_run=original,
        assembly_id=spec.assembly_id,
        assembled_at=spec.assembled_at,
        assembler_version=spec.assembler_version,
        assembly_method="replay",
        is_replay=True,
        input_artifact_digests=artifact_digests,
        artifact_bytes=artifact_bytes,
    )
    return spec, parts, provenance


def _label(part: PartExpectation | Component) -> str:
    return f"{part.part_id} - {part.title}"


def _source(value: str) -> str:
    return (
        '<p class="dbpl-source rw-source"><strong>Source locator:</strong> '
        f"{escape(_plain(value))}</p>"
    )


def _figure_image(block: FigureBlock) -> str:
    try:
        raw = base64.b64decode(block.png_base64, validate=True)
        _require(0 < len(raw) <= _MAX_FILE, "figure input byte bound")
        with Image.open(BytesIO(raw)) as image:
            _require(image.format == "PNG", "figure must be PNG")
            _require(
                image.width > 0
                and image.height > 0
                and image.width * image.height <= _MAX_PIXELS
                and getattr(
                    image, "n_frames", 1
                )  # arch01: single-frame raster invariant
                == 1,
                "figure geometry or frame count outside supported profile",
            )
            image.verify()
    except (binascii.Error, OSError, Image.DecompressionBombError) as exc:
        raise BoundDbplError("invalid embedded PNG") from exc
    # Canonicalized base64, no external filesystem or network references.
    return base64.b64encode(raw).decode("ascii")


def _scan_institutional_text(text: str, field_label: str) -> None:
    for rule_label, pattern in _INSTITUTIONAL_FORBIDDEN_PATTERNS:
        match = pattern.search(text)
        _require(
            match is None,
            (
                f"institutional_clean forbids {rule_label} in {field_label}: "
                f"{match.group(0)!r}"
                if match is not None
                else ""
            ),
        )


def _validate_institutional_clean(
    spec: BundleExpectation, parts: list[Component]
) -> None:
    _scan_institutional_text(spec.title, "spec.title")
    _scan_institutional_text(spec.document_id, "spec.document_id")
    _scan_institutional_text(spec.assembly_id, "spec.assembly_id")
    _scan_institutional_text(spec.scenario_name, "spec.scenario_name")
    _scan_institutional_text(
        spec.checked_reviewed_approved, "spec.checked_reviewed_approved"
    )
    if spec.exec_summary_end_block_index is not None:
        _require(
            0 <= spec.exec_summary_end_block_index < len(parts[0].blocks),
            "exec_summary_end_block_index out of bounds for first volume",
        )
    for part in parts:
        _scan_institutional_text(part.part_id, f"{part.part_id}.part_id")
        _scan_institutional_text(part.title, f"{part.part_id}.title")
        for idx, block in enumerate(part.blocks):
            loc = f"{part.part_id}.blocks[{idx}]"
            if isinstance(block, TextBlock):
                _scan_institutional_text(block.text, f"{loc}.text")
                if block.kind == "paragraph":
                    _require(
                        _ALL_CAPS_RUNIN_RE.match(block.text.lstrip()) is None,
                        f"institutional_clean forbids ALL-CAPS run-in prefix in {loc}",
                    )
            elif isinstance(block, TableBlock):
                _scan_institutional_text(block.caption, f"{loc}.caption")
                _scan_institutional_text(block.units, f"{loc}.units")
                for col_i, col in enumerate(block.columns):
                    _scan_institutional_text(col, f"{loc}.columns[{col_i}]")
                for row_i, row in enumerate(block.rows):
                    for cell_i, cell in enumerate(row):
                        _scan_institutional_text(cell, f"{loc}.rows[{row_i}][{cell_i}]")
            else:
                _scan_institutional_text(block.caption, f"{loc}.caption")
                _scan_institutional_text(block.alt, f"{loc}.alt")
    last_block = parts[0].blocks[-1]
    if not isinstance(last_block, TextBlock) or last_block.kind != "paragraph":
        raise BoundDbplError(
            "institutional_clean requires the final block of first volume to be a "
            "final disclosure paragraph"
        )
    _require(
        bool(_HOLD_DISCLOSURE_RE.search(last_block.text)),
        "institutional_clean requires final paragraph of first volume to disclose "
        "HOLD or conditions precedent",
    )


def _block_html(
    block: TextBlock | TableBlock | FigureBlock, *, include_source: bool = True
) -> str:
    src = _source(block.source) if include_source else ""
    if isinstance(block, TextBlock):
        tag = "h3" if block.kind == "heading" else "p"
        classes: list[str] = []
        if tag == "h3":
            classes.append("dbpl-subsection")
        if block.page_break_before:
            classes.append("rw-page-break")
        cls = f' class="{" ".join(classes)}"' if classes else ""
        return f"<{tag}{cls}>{escape(_plain(block.text))}</{tag}>" + src
    if isinstance(block, TableBlock):
        cells = "".join(
            f'<th scope="col">{escape(_plain(x))}</th>' for x in block.columns
        )
        rows = "".join(
            "<tr>"
            + "".join(f"<td>{escape(_plain(x, allow_empty=True))}</td>" for x in row)
            + "</tr>"
            for row in block.rows
        )
        return (
            '<table class="dbpl"><caption>'
            f"{escape(_plain(block.caption))}"
            f'<span class="dbpl-unit">{escape(_plain(block.units))}</span>'
            f"</caption><thead><tr>{cells}</tr></thead><tbody>{rows}</tbody></table>"
            + src
        )
    png = _figure_image(block)
    return (
        '<figure class="rw-figure">'
        f'<img src="data:image/png;base64,{png}" alt="{escape(_plain(block.alt))}">'
        f"<figcaption>{escape(_plain(block.caption))}</figcaption></figure>" + src
    )


def _exec_control_box_html(
    spec: BundleExpectation, *, page_break_after: bool = False
) -> str:
    exec_control = [
        ("Document Name", spec.title),
        ("Scenario", spec.scenario_name),
        ("Checked / Reviewed / Approved", spec.checked_reviewed_approved),
        ("Assembly ID", spec.assembly_id),
    ]
    rows = "".join(
        f"<tr><td>{escape(key)}</td><td>{escape(value)}</td></tr>"
        for key, value in exec_control
    )
    cls = (
        "rw-exec-control-box rw-page-break-after"
        if page_break_after
        else "rw-exec-control-box"
    )
    return (
        f'<div class="{cls}">'
        '<table class="dbpl dbpl-control"><caption>Document Control</caption>'
        '<thead><tr><th scope="col">Control Field</th>'
        '<th scope="col">Controlled Value</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></div>"
    )


def _institutional_part_html(
    spec: BundleExpectation, part: Component, *, is_first: bool
) -> str:
    header = (
        f'<section class="rw-part"><h2 class="dbpl-section" id="part-{part.part_id}">'
        f"{escape(_label(part))}</h2>"
    )
    if not is_first:
        return (
            header
            + "".join(_block_html(b, include_source=False) for b in part.blocks)
            + "</section>"
        )
    insert_before: int | None = None
    if spec.exec_summary_end_block_index is not None:
        insert_before = spec.exec_summary_end_block_index + 1
    else:
        for idx, block in enumerate(part.blocks):
            if (
                isinstance(block, TextBlock)
                and block.kind == "heading"
                and block.text.lstrip().startswith("1.1")
            ):
                insert_before = idx
                break
        if insert_before is None:
            insert_before = len(part.blocks)
    control_box = _exec_control_box_html(
        spec, page_break_after=(insert_before < len(part.blocks))
    )
    chunks: list[str] = [header]
    for idx, block in enumerate(part.blocks):
        if idx == insert_before:
            chunks.append(control_box)
        chunks.append(_block_html(block, include_source=False))
    if insert_before == len(part.blocks):
        chunks.append(control_box)
    chunks.append("</section>")
    return "".join(chunks)


def _html(spec: BundleExpectation, parts: list[Component]) -> str:
    index = "".join(
        f'<li><a href="#part-{part.part_id}">{escape(_label(part))}</a></li>'
        for part in parts
    )
    if spec.presentation_profile == "institutional_clean":
        body = "".join(
            _institutional_part_html(spec, part, is_first=(i == 0))
            for i, part in enumerate(parts)
        )
        return (
            '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f"<title>{escape(spec.title)}</title></head>"
            '<body class="dbpl-institutional">'
            f'<div class="dbpl-banner">{escape(spec.title)}</div>'
            f'<div class="dbpl-docline">{escape(spec.document_id)} | '
            f"{escape(spec.scenario_name)}</div>"
            f'<h1 class="dbpl-title">{escape(spec.title)}</h1>'
            '<h2 class="dbpl-section rw-index-heading rw-index-heading-clean">'
            "Contents</h2>"
            f'<ol class="rw-index">{index}</ol>{body}</body></html>'
        )
    caveat = escape(F5_NON_RELIANCE_NOTICE)
    body = "".join(
        f'<section class="rw-part"><h2 class="dbpl-section" id="part-{part.part_id}">'
        f'{escape(_label(part))}</h2><div class="dbpl-caveat">{caveat}</div>'
        + "".join(_block_html(block) for block in part.blocks)
        + "</section>"
        for part in parts
    )
    control = [
        ("Document", spec.document_id),
        ("Status / reason for issue", "Internal engineering diagnostic - HOLD"),
        ("Scenario", spec.scenario_name),
        ("Pipeline engine", str(spec.manifest["engine_version"])),
        ("Pipeline source commit", str(spec.manifest["git_sha"])),
        ("Native computation time", str(spec.manifest["generated_at"])),
        ("Assembly ID", spec.assembly_id),
        ("Assembled at", spec.assembled_at),
        ("Assembler version", spec.assembler_version),
        ("Checked / reviewed / approved", "Independent qualification not asserted"),
        ("Native summary SHA-256", spec.native_summary_sha256),
        ("Resolved scenario SHA-256", str(spec.manifest["config_sha256"])),
        ("Source manifest SHA-256", spec.source_manifest_sha256),
    ]
    rows = "".join(
        f"<tr><td>{escape(key)}</td><td>{escape(value)}</td></tr>"
        for key, value in control
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{escape(spec.title)}</title></head><body>"
        '<div class="dbpl-banner">INTERNAL ENGINEERING DIAGNOSTIC | HOLD - NO RELIANCE</div>'
        f'<div class="dbpl-docline">{escape(spec.document_id)} | {escape(spec.assembly_id)} | HOLD</div>'
        f'<h1 class="dbpl-title">{escape(spec.title)}</h1>'
        f'<div class="dbpl-caveat">{caveat}</div>'
        "<p>Bound component-byte and run-identity consistency only. "
        "No source authentication, semantic completeness, independent acceptance, "
        "Report Writer GO, or release is asserted.</p>"
        '<h2 class="dbpl-section rw-index-heading">Document control</h2>'
        '<table class="dbpl dbpl-control"><caption>Document control</caption>'
        '<thead><tr><th scope="col">Control field</th><th scope="col">Controlled value</th></tr></thead>'
        f"<tbody>{rows}</tbody></table>"
        '<h2 class="dbpl-section rw-index-heading rw-contents-heading">Contents</h2>'
        f'<ol class="rw-index">{index}</ol>{body}</body></html>'
    )


def _verify_pdf(
    pdf: bytes, spec: BundleExpectation, provenance: AssemblyProvenance
) -> tuple[list[dict[str, Any]], int]:
    verify_surface_provenance_alignment(
        provenance, pdf_bytes=pdf, exclusive_pdf_attachment=True
    )
    open_pdf: Callable[..., pymupdf.Document] = pymupdf.open
    with open_pdf(stream=pdf, filetype="pdf") as doc:
        names = doc.get_toc()
        _require(
            [row[1] for row in names] == [_label(part) for part in spec.components],
            "bound PDF bookmark sequence mismatch",
        )
        starts = [row[2] for row in names]
        _require(
            all(1 < page <= len(doc) for page in starts)
            and starts == sorted(set(starts)),
            "bound PDF component page order mismatch",
        )
        # The canonical single print uses named PDF destinations. WeasyPrint can
        # emit several overlapping link annotations for the title/leader/page
        # counter of one contents row. Resolve every annotation and collapse
        # only adjacent annotations for the same verified target.
        expected_targets = {
            f"part-{part.part_id}": (start, _label(part))
            for part, start in zip(spec.components, starts, strict=True)
        }
        destinations = doc.resolve_names()
        _require(
            set(destinations) == set(expected_targets),
            "bound PDF named destination census mismatch",
        )
        ordered_targets: list[str] = []
        printed_labels: set[str] = set()
        for page in doc:
            for link in page.get_links():
                name = link.get("nameddest")
                _require(
                    page.number < starts[0] - 1
                    and link.get("kind") == pymupdf.LINK_NAMED
                    and name in expected_targets,
                    "unexpected bound PDF link",
                )
                start, label = expected_targets[name]
                _require(
                    link.get("page") == start - 1
                    and destinations[name]["page"] == start - 1,
                    "bound PDF contents destination mismatch",
                )
                if not ordered_targets or ordered_targets[-1] != name:
                    ordered_targets.append(name)
                # Inspect the actual printed index row, not the HTML counter
                # alone. A row's full-width annotation encloses both the title
                # and its page counter; overlapping partial annotations need not.
                text = page.get_textbox(link["from"])
                lines = [line.strip() for line in text.splitlines() if line.strip()]
                if lines and lines[-1] == str(start):
                    title = " ".join(line for line in lines[:-1] if set(line) != {"."})
                    if title == label:
                        printed_labels.add(name)
        _require(
            ordered_targets == list(expected_targets)
            and printed_labels == set(expected_targets),
            "bound PDF contents links or printed page labels do not match bookmarks",
        )
        end_pages = starts[1:] + [len(doc) + 1]
        for page in doc:
            _require(bool(page.get_text().strip()), "bound PDF has a text-empty page")
            for block in page.get_text("dict")["blocks"]:
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        x0, y0, x1, y1 = span["bbox"]
                        _require(
                            x0 >= -_EDGE_TOL_PT
                            and y0 >= -_EDGE_TOL_PT
                            and x1 <= page.rect.width + _EDGE_TOL_PT
                            and y1 <= page.rect.height + _EDGE_TOL_PT,
                            "bound PDF text geometry exceeds physical page",
                        )
        return [
            {
                "part_id": item.part_id,
                "kind": item.kind,
                "start_page": start,
                "end_page": end - 1,
            }
            for item, start, end in zip(spec.components, starts, end_pages, strict=True)
        ], len(doc)


def bind_held_dbpl(
    *,
    expectation: bytes,
    expectation_sha256: str,
    native_summary: bytes,
    source_manifest: bytes,
    components: Mapping[str, bytes],
) -> BoundDbpl:
    """Single-print the exact component set, never model evaluation or acceptance."""
    spec, parts, provenance = _validate(
        expectation, expectation_sha256, native_summary, source_manifest, components
    )
    html = _html(spec, parts)
    printed = render_dbpl_pdf(html, extra_css=_CSS, assembly_provenance=provenance)
    ranges, pages = _verify_pdf(printed.pdf, spec, provenance)
    return BoundDbpl(
        pdf=printed.pdf,
        receipt={
            "schema_id": "dutchbay.rw.held-bound-dbpl.v1",
            "native_summary_sha256": spec.native_summary_sha256,
            "expectation_sha256": expectation_sha256,
            "source_manifest_sha256": spec.source_manifest_sha256,
            "run_manifest": spec.manifest,
            "assembly_id": spec.assembly_id,
            "presentation_profile": spec.presentation_profile,
            "pdf_sha256": sha256_bytes(printed.pdf),
            "pages": pages,
            "parts": ranges,
            "component_byte_and_identity_match": True,
            "bookmark_and_link_match": True,
            "pdf_text_geometry_within_page": True,
            "assembly_attachment_match": True,
            "semantic_parity": "not_evaluated",
            "qualification": "not_evaluated",
            "report_go": False,
            "release_authorized": False,
        },
    )


def _read(path: Path) -> bytes:
    _require(path.is_file() and not path.is_symlink(), "non-regular or symlink input")
    with path.open("rb") as stream:
        raw = stream.read(_MAX_FILE + 1)
    _require(0 < len(raw) <= _MAX_FILE, "input byte bound")
    return raw


def _read_parts(root: Path) -> dict[str, bytes]:
    _require(root.is_dir() and not root.is_symlink(), "invalid component directory")
    files = sorted(root.iterdir())
    _require(
        all(
            path.suffix == ".json" and re.fullmatch(_PART_ID, path.stem)
            for path in files
        ),
        "component directory must contain only expected part JSON files",
    )
    return {path.stem: _read(path) for path in files}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expectation", type=Path, required=True)
    parser.add_argument("--expectation-sha256", required=True)
    parser.add_argument("--native-summary", type=Path, required=True)
    parser.add_argument("--source-manifest", type=Path, required=True)
    parser.add_argument("--components-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        output: Path = args.output
        _require(
            output.suffix == ".pdf"
            and not output.exists()
            and not output.is_symlink()
            and not output.resolve().is_relative_to(args.components_dir.resolve()),
            "output must be a new PDF outside the component directory",
        )
        paths = (args.expectation, args.native_summary, args.source_manifest)
        raw = tuple(_read(path) for path in paths)
        parts = _read_parts(args.components_dir)
        result = bind_held_dbpl(
            expectation=raw[0],
            expectation_sha256=args.expectation_sha256,
            native_summary=raw[1],
            source_manifest=raw[2],
            components=parts,
        )
        _require(
            raw == tuple(_read(path) for path in paths)
            and parts == _read_parts(args.components_dir),
            "input changed during assembly",
        )
        # Stage beside the destination, verify bytes, then publish with an
        # exclusive hard link. A collision never replaces existing output.
        with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".pdf") as stage:
            stage.write(result.pdf)
            stage.flush()
            with open(stage.name, "rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            _require(digest == result.receipt["pdf_sha256"], "output byte mismatch")
            os.link(stage.name, output)
        print(json.dumps(result.receipt, sort_keys=True, allow_nan=False))
        return 0
    except (BoundDbplError, ValidationError, ValueError, OSError) as exc:
        print(f"BOUND DBPL REFUSED: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
