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
import unicodedata
from types import MappingProxyType
from typing import Annotated, Any, Dict, Literal, Mapping, Optional

from bs4 import BeautifulSoup, Comment, NavigableString, Tag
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
    # Identity is not a display string: never silently canonicalize its value.
    if (
        not value
        or value != _display_text(value)
        or value != unicodedata.normalize("NFC", value)
        or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in value)
    ):
        raise ProvenanceMismatchError(
            f"{field_name} must be non-empty canonical display text"
        )
    return value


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
        folded: set[str] = set()
        for name, digest in value.items():
            key = _require_non_empty(name, "input_artifact_digests key")
            # Parentheses delimit the native artifact label. Keep raw names
            # exact; case-fold/NFC collisions are ambiguous across surfaces.
            canonical = unicodedata.normalize("NFKC", key).casefold()
            if "(" in canonical or ")" in canonical:
                raise ProvenanceMismatchError(
                    f"ambiguous artifact display name {key!r}"
                )
            if canonical in folded:
                raise ProvenanceMismatchError(
                    f"duplicate normalized artifact name {key!r}"
                )
            folded.add(canonical)
            normalized[key] = _require_sha256(
                digest, f"input_artifact_digests[{key!r}]"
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


# Native report grammar. Reserved identity labels are recognized outside the
# table for conflict detection, without changing the exact expected row values.
_PROVENANCE_LABELS = frozenset(
    label.casefold()
    for label in (
        "Computational run ID",
        "Computed at",
        "Config SHA-256",
        "Model version",
        "Source digest",
        "Assembly ID",
        "Assembled at",
        "Assembler version",
        "Assembly method",
    )
)
_LABEL_DASHES = str.maketrans({c: "-" for c in "‐‑‒–—―−"})


def _label_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).translate(_LABEL_DASHES)
    return _display_text(
        "".join(c for c in value if unicodedata.category(c) != "Cf")
    ).casefold()


_LABEL_PREFIX = re.compile(
    r"^(?:"
    + "|".join(
        re.escape(label) + r"(?=$|\s|:|_)"
        for label in sorted(_PROVENANCE_LABELS, key=len, reverse=True)
    )
    + r"|input artifact\s*\([^)]*\))"
)
_INERT_TAGS = frozenset(
    {
        "template",
        "noscript",
        "script",
        "style",
        "head",
        "datalist",
        "canvas",
        "object",
        "svg",
        "iframe",
        "select",
        "textarea",
    }
)


def _label_match(value: str) -> re.Match[str] | None:
    return _LABEL_PREFIX.match(_label_text(value))


def _is_provenance_label(value: str) -> bool:
    normalized = _label_text(value).rstrip(":").strip()
    match = _LABEL_PREFIX.fullmatch(normalized)
    return match is not None


def _row_like_text(value: str, *, following: str = "") -> bool:
    """Recognize reserved row-shaped fields, not ordinary methodology prose.

    A label on its own, a colon-delimited field, or a label followed by a
    compact identity value is a row. Ambiguous generic labels with prose
    following are not an authenticated field outside the canonical block.
    """
    text = _label_text(value)
    match = _LABEL_PREFIX.match(text)
    if match is None:
        return False
    rest = text[match.end() :].strip()
    if rest.startswith((":", "_")):
        return True
    if not rest:
        # Generic headings in limitations can introduce explanatory prose.
        if text in {"model version", "computed at"} and following:
            return len(following.split()) <= 1
        return True
    return (
        len(rest.split()) == 1
        or match.group().startswith(
            (
                "computational run id",
                "input artifact",
                "config sha-256",
                "source digest",
                "assembly id",
                "assembler version",
            )
        )
        or rest in {"canonical_cli", "replay (replay)", "api", "workbook_export"}
    )


def _require_structurally_visible(element: Tag) -> None:
    """Use a narrow native HTML markup contract, not a CSS layout claim.

    The native heading/table/ancestors need no inline styles. Reject them
    rather than attempting to interpret an arbitrary CSS cascade.
    """
    tags = [element, *element.find_all(True)]
    tags.extend(parent for parent in element.parents if isinstance(parent, Tag))
    for tag in tags:
        if (
            tag.name in _INERT_TAGS
            or (tag.name in {"details", "dialog"} and not tag.has_attr("open"))
            or tag.has_attr("hidden")
            or tag.has_attr("inert")
            or (
                tag.has_attr("aria-hidden")
                and str(tag["aria-hidden"]).strip().casefold() != "false"
            )
            or str(tag.get("style", "")).strip()
        ):
            raise ProvenanceMismatchError(
                "HTML provenance contains hidden, inert or unsupported inline markup"
            )


def _native_children(element: Tag, permitted: set[str]) -> list[Tag]:
    children: list[Tag] = []
    for child in element.children:
        if isinstance(child, Comment):
            continue
        if isinstance(child, Tag) and child.name in permitted:
            children.append(child)
        elif isinstance(child, NavigableString) and not str(child).strip():
            continue
        else:
            raise ProvenanceMismatchError(
                "HTML provenance contains unexpected structural content"
            )
    return children


def _verify_html_rows(html_text: str, expected: list[tuple[str, str]]) -> None:
    document = BeautifulSoup(html_text, "html.parser")
    # A heading-shaped node elsewhere cannot substitute for or duplicate the
    # native h3. Restrict the check to leaf textual blocks.
    headings = [
        tag
        for tag in document.find_all(
            [
                "h1",
                "h2",
                "h3",
                "h4",
                "h5",
                "h6",
                "p",
                "div",
                "span",
                "caption",
                "dt",
                "td",
                "th",
            ]
        )
        if _label_text(tag.get_text()) == _label_text(_PROVENANCE_HEADING)
        and not any(
            _label_text(c.get_text()) == _label_text(_PROVENANCE_HEADING)
            for c in tag.find_all(True, recursive=False)
        )
    ]
    if len(headings) != 1 or headings[0].name != "h3":
        raise ProvenanceMismatchError(
            "HTML report must contain exactly one complete provenance table"
        )
    heading = headings[0]
    table: Tag | None = None
    for sibling in heading.next_siblings:
        if (
            isinstance(sibling, Comment)
            or isinstance(sibling, NavigableString)
            and not str(sibling).strip()
        ):
            continue
        if isinstance(sibling, Tag) and sibling.name == "table":
            table = sibling
        break
    if table is None:
        raise ProvenanceMismatchError(
            "HTML provenance heading must immediately precede its table"
        )
    _require_structurally_visible(heading)
    _require_structurally_visible(table)
    if heading.find(True) is not None:
        raise ProvenanceMismatchError(
            "HTML provenance heading must contain literal text"
        )
    # Closed native grammar: table -> tbody -> tr -> two literal td cells.
    bodies = _native_children(table, {"tbody"})
    if len(bodies) != 1:
        raise ProvenanceMismatchError("HTML provenance table requires one tbody")
    rows: list[tuple[str, ...]] = []
    for row in _native_children(bodies[0], {"tr"}):
        cells = _native_children(row, {"td"})
        if len(cells) != 2 or any(
            cell.find(True) is not None
            or cell.has_attr("rowspan")
            or cell.has_attr("colspan")
            for cell in cells
        ):
            raise ProvenanceMismatchError(
                "HTML provenance table contains ambiguous cells"
            )
        rows.append(tuple(_display_text(cell.get_text()) for cell in cells))
    if rows != expected:
        raise ProvenanceMismatchError(
            "HTML report labelled provenance rows disagree with expected identity"
        )
    # Inspect all external cells (including nested cells from omitted end
    # tags), and explicit standalone labelled fields. Do not treat ordinary
    # prose containing a label phrase as a provenance row.
    for node in document.find_all(["td", "th", "dt", "p", "div", "caption", "li"]):
        if (
            node.find_parent("table") is table
            or node is heading
            or heading in node.descendants
            or table in node.descendants
        ):
            continue
        if node.name in {"td", "th"}:
            # Direct text detects omitted </td> parsed as nested cells.
            direct = _display_text(
                "".join(
                    str(c)
                    for c in node.children
                    if isinstance(c, NavigableString) and not isinstance(c, Comment)
                )
            )
            if _is_provenance_label(direct) or _row_like_text(direct):
                # The native limitations table may use these generic topics
                # for prose; its second cell is not a compact identity value.
                next_cell = node.find_next_sibling(["td", "th"])
                if (
                    _label_text(direct) in {"model version", "computed at"}
                    and isinstance(next_cell, Tag)
                    and len(next_cell.get_text().split()) > 1
                ):
                    continue
                raise ProvenanceMismatchError(
                    "HTML report contains provenance row outside bound table"
                )
        elif node.find(True) is None and _row_like_text(node.get_text()):
            raise ProvenanceMismatchError(
                "HTML report contains provenance row outside bound table"
            )


# Native WeasyPrint page margin boxes as extracted by PyMuPDF. Treat only
# this exact two-line footer as pagination, never arbitrary text deletion.
_PAGE_FOOTER = r"\n[ \t]*Strictly Private &(?:amp;)? Confidential[ \t]*\n[ \t]*Page [1-9][0-9]* of [1-9][0-9]*[ \t]*\n"
_FOOTER_RE = re.compile(_PAGE_FOOTER)
_GAP = r"[ \t\r\n]+"
# A native label/value can wrap after a slash or hyphen without adding a
# semantic space. Literal spaces in the identity remain required.
_WRAP = r"(?:[ \t]*\r?\n[ \t]*)?"


def _literal_pdf_pattern(value: str) -> str:
    return "".join(
        _GAP if c == " " else re.escape(c) + (_WRAP if c in "-/" else "") for c in value
    )


def _row_pdf_pattern(label: str, value: str) -> re.Pattern[str]:
    direct = _literal_pdf_pattern(label) + _GAP + _literal_pdf_pattern(value)
    # Native table rows can split across pages. The digest/value is emitted
    # on the first page while the label continues on the next. Permit only
    # this specific permutation, with the actual native footer between
    # fragments, and match both fragments and value exactly.
    splits: list[str] = []
    for i in range(1, len(label)):
        if label[i - 1] not in "-/ " and label[i] != " ":
            continue
        left, right = label[:i].rstrip(), label[i:].lstrip()
        if left and right:
            splits.append(
                _literal_pdf_pattern(left)
                + _GAP
                + _literal_pdf_pattern(value)
                + _PAGE_FOOTER
                + r"[ \t]*"
                + _literal_pdf_pattern(right)
            )
    return re.compile("(?:" + "|".join([direct, *splits]) + r")(?=\s|$)")


def _skip_pdf_gap(text: str, pos: int) -> int:
    while True:
        footer = _FOOTER_RE.match(text, pos)
        if footer:
            pos = footer.end()
            continue
        if pos < len(text) and text[pos].isspace():
            pos += 1
            continue
        return pos


def _outside_pdf_rows(text: str) -> bool:
    lines = [
        line.strip() for line in _FOOTER_RE.sub("\n", text).splitlines() if line.strip()
    ]
    for i, line in enumerate(lines):
        if _row_like_text(line, following=lines[i + 1] if i + 1 < len(lines) else ""):
            return True
    return False


def _verify_pdf_rows(pdf_text: str, expected: list[tuple[str, str]]) -> None:
    # This is the native reading-order text grammar, not a PDF parser,
    # arbitrary extractor compatibility promise, or visual verification.
    text = pdf_text.replace("\r\n", "\n")
    heading = re.compile(_literal_pdf_pattern(_PROVENANCE_HEADING), re.IGNORECASE)
    matches = list(heading.finditer(text))
    # Normalize only for duplicate detection, never for expected values.
    if (
        len(matches) != 1
        or _label_text(text).count(_label_text(_PROVENANCE_HEADING)) != 1
    ):
        raise ProvenanceMismatchError(
            "PDF report must contain exactly one provenance heading"
        )
    if _outside_pdf_rows(text[: matches[0].start()]):
        raise ProvenanceMismatchError(
            "PDF report contains unexpected prefix provenance row"
        )
    pos = matches[0].end()
    for label, value in expected:
        pos = _skip_pdf_gap(text, pos)
        match = _row_pdf_pattern(label, value).match(text, pos)
        if match is None:
            raise ProvenanceMismatchError(
                "PDF report labelled provenance rows disagree with expected identity"
            )
        pos = match.end()
    if _outside_pdf_rows(text[pos:]):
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
    normalization to accommodate line wrapping. Workbook metadata is the closed dedicated Provenance mapping, not general workbook metadata. PDF input must retain native reading-order line boundaries; only the known native footer and specific page-split row order are tolerated. This is presentation
    reconciliation, not authentication of source bytes or HTML/PDF visual appearance.
    Explicit hidden/inert HTML markup is rejected; computed CSS visibility,
    browser behavior, PDF page layout, and artifact-byte verification are
    outside this text/mapping interface.
    """
    if html_text is None and pdf_text is None and workbook_meta is None:
        raise ProvenanceMismatchError("at least one provenance surface is required")
    expected = _provenance_rows(provenance)
    if html_text is not None:
        _verify_html_rows(html_text, expected)
    if pdf_text is not None:
        _verify_pdf_rows(pdf_text, expected)
    if workbook_meta is not None:
        if not isinstance(workbook_meta, Mapping):
            raise ProvenanceMismatchError("workbook provenance must be a mapping")
        expected_meta = workbook_provenance_metadata(provenance)
        for key, want in expected_meta.items():
            got = workbook_meta.get(key)
            if got != want or type(got) is not str:
                raise ProvenanceMismatchError(
                    f"workbook metadata {key!r} mismatch: expected {want!r}, got {got!r}"
                )
        if any(
            type(key) is not str or key not in expected_meta for key in workbook_meta
        ):
            raise ProvenanceMismatchError(
                "workbook metadata has undeclared provenance field"
            )
