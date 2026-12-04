"""Report assembly provenance separated from computational run identity (#2029, CAMP-06).

Computational runs produce immutable numerical outputs tied to a ``run_id``,
``computed_at``, ``config_sha256``, and optional ``source_digest``. Replaying or
re-assembling a report (HTML, PDF, or workbook) later must never overwrite or
masquerade as the original computational run: assembly carries its own
``assembly_id``, ``assembled_at``, ``assembler_version``, ``assembly_method``,
and ``input_artifact_digests``.

All validation fails closed with :class:`ProvenanceMismatchError`.
"""

from __future__ import annotations

import hashlib
import re
from html.parser import HTMLParser
from types import MappingProxyType
from typing import Annotated, Any, Dict, Literal, Mapping, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    field_validator,
    model_validator,
)

from analytics.run_manifest import config_sha256

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

AssemblyMethod = Literal["canonical_cli", "replay", "api", "workbook_export"]


class ProvenanceMismatchError(ValueError):
    """Raised when computational run identity and report assembly provenance disagree."""


def _require_non_empty(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ProvenanceMismatchError(f"{field_name} must be a non-empty string")
    return cleaned


def _require_sha256(value: str, field_name: str) -> str:
    cleaned = value.strip().lower()
    if not _SHA256_RE.fullmatch(cleaned):
        raise ProvenanceMismatchError(
            f"{field_name} must be a 64-char lowercase hex SHA-256 digest, got {value!r}"
        )
    return cleaned


class RunIdentity(BaseModel):
    """Immutable identity of the originating computational pipeline run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    computed_at: str
    config_sha256: str
    scenario_variant: str
    model_version: str
    source_digest: Optional[str] = None

    @field_validator("run_id", "computed_at", "scenario_variant", "model_version")
    @classmethod
    def _validate_non_empty(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("config_sha256")
    @classmethod
    def _validate_config_sha(cls, value: str) -> str:
        return _require_sha256(value, "config_sha256")

    @field_validator("source_digest")
    @classmethod
    def _validate_source_digest(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _require_sha256(value, "source_digest")


class AssemblyProvenance(BaseModel):
    """Immutable provenance of one report assembly / replay event."""

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    assembly_id: str
    assembled_at: str
    assembler_version: str
    assembly_method: AssemblyMethod
    is_replay: bool = False
    input_artifact_digests: Annotated[
        Mapping[str, str],
        PlainSerializer(lambda m: dict(m), return_type=Dict[str, str]),
    ] = Field(default_factory=lambda: MappingProxyType({}))
    original_run: RunIdentity

    @field_validator("assembly_id", "assembled_at", "assembler_version")
    @classmethod
    def _validate_non_empty(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("input_artifact_digests")
    @classmethod
    def _validate_digests(cls, value: Mapping[str, str]) -> Mapping[str, str]:
        normalized: Dict[str, str] = {}
        for name, digest in value.items():
            key = _require_non_empty(str(name), "input_artifact_digests key")
            if key in normalized:
                raise ProvenanceMismatchError(
                    f"duplicate normalized artifact name {key!r}"
                )
            normalized[key] = _require_sha256(
                str(digest), f"input_artifact_digests[{key!r}]"
            )
        return MappingProxyType(normalized)

    @model_validator(mode="after")
    def _validate_provenance_invariants(self) -> "AssemblyProvenance":
        if not self.input_artifact_digests:
            raise ProvenanceMismatchError(
                "input_artifact_digests must record at least one verified input artifact digest"
            )
        if self.is_replay or self.assembly_method == "replay":
            if self.assembly_method == "canonical_cli":
                raise ProvenanceMismatchError(
                    "replay assembly must not claim assembly_method='canonical_cli'"
                )
            if not self.is_replay or self.assembly_method != "replay":
                raise ProvenanceMismatchError(
                    "is_replay=True and assembly_method='replay' must agree"
                )
            if self.assembly_id == self.original_run.run_id:
                raise ProvenanceMismatchError(
                    "replay assembly_id must be distinct from computational run_id"
                )
        return self


def sha256_bytes(payload: bytes) -> str:
    """Return the lowercase 64-hex SHA-256 digest of raw bytes."""
    return hashlib.sha256(payload).hexdigest()


def build_assembly_provenance(
    *,
    original_run: RunIdentity,
    assembly_id: str,
    assembled_at: str,
    assembler_version: str,
    assembly_method: AssemblyMethod,
    is_replay: bool,
    input_artifact_digests: Mapping[str, str],
    annexure_manifests: Optional[Mapping[str, Mapping[str, Any]]] = None,
    artifact_bytes: Optional[Mapping[str, bytes]] = None,
) -> AssemblyProvenance:
    """Build and fail-closed validate an :class:`AssemblyProvenance` record.

    Enforces:
    - Replay assemblies must carry a distinct ``assembly_id`` from ``original_run.run_id``,
      must not claim ``assembly_method == "canonical_cli"``, and must bind at least one
      input artifact digest.
    - Every supplied ``artifact_bytes`` payload must match its declared SHA-256 digest.
    - Every supplied annexure manifest must match ``original_run.run_id`` (when declared),
      ``original_run.config_sha256``, and ``original_run.scenario_variant`` (when declared).
    """
    if not input_artifact_digests:
        raise ProvenanceMismatchError(
            "input_artifact_digests must record at least one verified input artifact digest"
        )
    if is_replay or assembly_method == "replay":
        if assembly_method == "canonical_cli":
            raise ProvenanceMismatchError(
                "replay assembly must not claim assembly_method='canonical_cli'"
            )
        if not is_replay or assembly_method != "replay":
            raise ProvenanceMismatchError(
                "is_replay=True and assembly_method='replay' must agree"
            )
        if assembly_id.strip() == original_run.run_id:
            raise ProvenanceMismatchError(
                "replay assembly_id must be distinct from computational run_id"
            )

    provenance = AssemblyProvenance(
        assembly_id=assembly_id,
        assembled_at=assembled_at,
        assembler_version=assembler_version,
        assembly_method=assembly_method,
        is_replay=is_replay,
        input_artifact_digests=dict(input_artifact_digests),
        original_run=original_run,
    )

    if artifact_bytes is not None:
        for name, raw in artifact_bytes.items():
            if name not in provenance.input_artifact_digests:
                raise ProvenanceMismatchError(
                    f"artifact_bytes supplied for undeclared artifact {name!r}"
                )
            actual = sha256_bytes(raw)
            expected = provenance.input_artifact_digests[name]
            if actual != expected:
                raise ProvenanceMismatchError(
                    f"artifact {name!r} SHA-256 mismatch: expected {expected}, got {actual}"
                )

    if annexure_manifests is not None:
        for name, manifest in annexure_manifests.items():
            ann_sha = manifest.get("config_sha256")
            if (
                not isinstance(ann_sha, str)
                or ann_sha.strip().lower() != original_run.config_sha256
            ):
                raise ProvenanceMismatchError(
                    f"annexure {name!r} config_sha256 mismatch against original run"
                )
            ann_run = manifest.get("run_id")
            if ann_run is not None and str(ann_run).strip() != original_run.run_id:
                raise ProvenanceMismatchError(
                    f"annexure {name!r} run_id {ann_run!r} != original_run.run_id {original_run.run_id!r}"
                )
            ann_variant = manifest.get("scenario_variant")
            if (
                ann_variant is not None
                and str(ann_variant).strip() != original_run.scenario_variant
            ):
                raise ProvenanceMismatchError(
                    f"annexure {name!r} scenario_variant {ann_variant!r} != {original_run.scenario_variant!r}"
                )

    return provenance


def verify_scenario_and_manifest_binding(
    provenance: AssemblyProvenance,
    *,
    scenario_variant: str,
    run_manifest: Optional[Mapping[str, Any]] = None,
    scenario_config: Optional[Mapping[str, Any]] = None,
) -> None:
    """Fail closed when report context inputs disagree with ``provenance.original_run``."""
    orig = provenance.original_run
    if scenario_variant.strip() != orig.scenario_variant:
        raise ProvenanceMismatchError(
            f"scenario_variant {scenario_variant!r} disagrees with "
            f"original_run.scenario_variant {orig.scenario_variant!r}"
        )
    if run_manifest is None and scenario_config is None:
        raise ProvenanceMismatchError(
            "at least one of run_manifest or scenario_config must be supplied "
            "to verify provenance binding"
        )
    if run_manifest is not None:
        if not isinstance(run_manifest, Mapping):
            raise ProvenanceMismatchError("run_manifest must be a mapping")
        m_sha = run_manifest.get("config_sha256")
        if not isinstance(m_sha, str) or not m_sha.strip():
            raise ProvenanceMismatchError(
                "run_manifest must supply a non-empty config_sha256"
            )
        if m_sha.strip().lower() != orig.config_sha256:
            raise ProvenanceMismatchError(
                "run_manifest config_sha256 disagrees with original_run.config_sha256"
            )
        m_run = run_manifest.get("run_id")
        if m_run is not None and str(m_run).strip() != orig.run_id:
            raise ProvenanceMismatchError(
                f"run_manifest run_id {m_run!r} disagrees with original_run.run_id {orig.run_id!r}"
            )
        for ver_key in ("engine_version", "model_version"):
            m_ver = run_manifest.get(ver_key)
            if m_ver is not None and str(m_ver).strip() != orig.model_version:
                raise ProvenanceMismatchError(
                    f"run_manifest {ver_key} {m_ver!r} disagrees with "
                    f"original_run.model_version {orig.model_version!r}"
                )
        for ts_key in ("generated_at", "computed_at"):
            m_ts = run_manifest.get(ts_key)
            if m_ts is not None and str(m_ts).strip() != orig.computed_at:
                raise ProvenanceMismatchError(
                    f"run_manifest {ts_key} {m_ts!r} disagrees with "
                    f"original_run.computed_at {orig.computed_at!r}"
                )
    if scenario_config is not None:
        actual_sha = config_sha256(scenario_config)
        if actual_sha != orig.config_sha256:
            raise ProvenanceMismatchError(
                f"scenario_config SHA-256 {actual_sha} disagrees with "
                f"original_run.config_sha256 {orig.config_sha256}"
            )


def workbook_provenance_metadata(provenance: AssemblyProvenance) -> Dict[str, str]:
    """Return canonical key/value metadata rows for Excel/workbook provenance sheets."""
    orig = provenance.original_run
    meta: Dict[str, str] = {
        "run_id": orig.run_id,
        "computed_at": orig.computed_at,
        "config_sha256": orig.config_sha256,
        "scenario_variant": orig.scenario_variant,
        "model_version": orig.model_version,
        "assembly_id": provenance.assembly_id,
        "assembled_at": provenance.assembled_at,
        "assembler_version": provenance.assembler_version,
        "assembly_method": provenance.assembly_method,
        "is_replay": str(provenance.is_replay).lower(),
    }
    if orig.source_digest is not None:
        meta["source_digest"] = orig.source_digest
    for name, digest in provenance.input_artifact_digests.items():
        meta[f"input_artifact_sha256:{name}"] = digest
    return meta


_PROVENANCE_HEADING = "Computational Run Identity & Assembly Provenance"


def _display_text(value: str) -> str:
    return " ".join(value.split())


def _provenance_rows(provenance: AssemblyProvenance) -> list[tuple[str, str]]:
    """Expected labelled presentation rows in native DBPL rendering order."""
    orig = provenance.original_run
    rows = [
        ("Computational run ID", orig.run_id),
        ("Computed at", orig.computed_at),
        ("Config SHA-256", orig.config_sha256),
        ("Model version", orig.model_version),
    ]
    if orig.source_digest is not None:
        rows.append(("Source digest", orig.source_digest))
    rows.extend(
        [
            ("Assembly ID", provenance.assembly_id),
            ("Assembled at", provenance.assembled_at),
            ("Assembler version", provenance.assembler_version),
            (
                "Assembly method",
                provenance.assembly_method
                + (" (replay)" if provenance.is_replay else ""),
            ),
        ]
    )
    rows.extend(
        (f"Input artifact ({name})", digest)
        for name, digest in provenance.input_artifact_digests.items()
    )
    return [(_display_text(label), _display_text(value)) for label, value in rows]


class _ProvenanceTableParser(HTMLParser):
    """Read the native provenance heading and its following table, not free text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.heading: list[str] | None = None
        self.pending = False
        self.active = False
        self.seen = 0
        self.tables: list[list[tuple[str, ...]]] = []
        self.rows: list[tuple[str, ...]] = []
        self.row: list[str] | None = None
        self.cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            if self.active:
                raise ProvenanceMismatchError(
                    "HTML provenance table contains a heading"
                )
            if tag == "h3":
                self.heading = []
            self.pending = False
        elif tag == "table":
            if self.active:
                raise ProvenanceMismatchError(
                    "HTML provenance table contains nested table"
                )
            if self.pending:
                self.pending = False
                self.active = True
                self.rows = []
        elif self.active and tag == "tr":
            if self.row is not None:
                raise ProvenanceMismatchError(
                    "HTML provenance table contains nested row"
                )
            self.row = []
        elif self.active and tag in {"td", "th"}:
            if self.row is None or self.cell is not None:
                raise ProvenanceMismatchError(
                    "HTML provenance table contains malformed cell"
                )
            self.cell = []

    def handle_data(self, data: str) -> None:
        if self.heading is not None:
            self.heading.append(data)
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "h3" and self.heading is not None:
            heading = _display_text("".join(self.heading))
            self.heading = None
            if heading == _PROVENANCE_HEADING:
                self.seen += 1
                self.pending = True
        elif self.active and tag in {"td", "th"}:
            if self.cell is None or self.row is None:
                raise ProvenanceMismatchError(
                    "HTML provenance table contains unmatched cell"
                )
            self.row.append(_display_text("".join(self.cell)))
            self.cell = None
        elif self.active and tag == "tr":
            if self.row is None or self.cell is not None:
                raise ProvenanceMismatchError(
                    "HTML provenance table contains unmatched row"
                )
            self.rows.append(tuple(self.row))
            self.row = None
        elif self.active and tag == "table":
            if self.row is not None or self.cell is not None:
                raise ProvenanceMismatchError("HTML provenance table is incomplete")
            self.tables.append(self.rows)
            self.active = False


def _verify_html_rows(html_text: str, expected: list[tuple[str, str]]) -> None:
    parser = _ProvenanceTableParser()
    parser.feed(html_text)
    parser.close()
    if parser.seen != 1 or len(parser.tables) != 1 or parser.active or parser.pending:
        raise ProvenanceMismatchError(
            "HTML report must contain exactly one complete provenance table"
        )
    if parser.tables[0] != expected:
        raise ProvenanceMismatchError(
            "HTML report labelled provenance rows disagree with expected identity"
        )


def _verify_pdf_rows(pdf_text: str, expected: list[tuple[str, str]]) -> None:
    # This interface takes reading-order extracted text (e.g. PyMuPDF get_text
    # or pdftotext without -layout), not a visual layout reconstruction.
    normalized = _display_text(pdf_text)
    heading = _PROVENANCE_HEADING
    if normalized.count(heading) != 1:
        raise ProvenanceMismatchError(
            "PDF report must contain exactly one provenance heading"
        )
    body = normalized.split(heading, 1)[1].lstrip()
    expected_body = " ".join(f"{label} {value}" for label, value in expected)
    if body != expected_body and not body.startswith(expected_body + " "):
        raise ProvenanceMismatchError(
            "PDF report labelled provenance rows disagree with expected identity"
        )
    remainder = body[len(expected_body) :].lstrip()
    labels = [label for label, _ in expected] + ["Input artifact ("]
    if any(remainder.startswith(label) for label in labels):
        raise ProvenanceMismatchError(
            "PDF report contains unexpected extra provenance row"
        )


def verify_surface_provenance_alignment(
    provenance: AssemblyProvenance,
    *,
    html_text: Optional[str] = None,
    pdf_text: Optional[str] = None,
    workbook_meta: Optional[Mapping[str, Any]] = None,
) -> None:
    """Verify supplied labelled provenance projections, not mere token presence.

    At least one actual surface is required. HTML is checked against the native
    table rows and PDF against reading-order extracted text, with whitespace
    normalization to accommodate line wrapping. Workbook metadata must carry
    every expected field and declared artifact digest. This is presentation
    reconciliation, not authentication of source bytes or PDF visual appearance.
    """
    if html_text is None and pdf_text is None and workbook_meta is None:
        raise ProvenanceMismatchError("at least one provenance surface is required")
    expected = _provenance_rows(provenance)
    if html_text is not None:
        _verify_html_rows(html_text, expected)
    if pdf_text is not None:
        _verify_pdf_rows(pdf_text, expected)
    if workbook_meta is not None:
        expected_meta = workbook_provenance_metadata(provenance)
        for key, want in expected_meta.items():
            got = workbook_meta.get(key)
            if got != want or type(got) is not str:
                raise ProvenanceMismatchError(
                    f"workbook metadata {key!r} mismatch: expected {want!r}, got {got!r}"
                )
        for key in workbook_meta:
            if key.startswith("input_artifact_sha256:") and key not in expected_meta:
                raise ProvenanceMismatchError(
                    f"workbook metadata has undeclared artifact {key!r}"
                )
