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
import json
import re
from html.parser import HTMLParser
from types import MappingProxyType
from typing import (
    Annotated,
    Any,
    Dict,
    Iterable,
    Iterator,
    Literal,
    Mapping,
    Optional,
    cast,
)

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
_DBPL_ARTIFACT_ID_RE = re.compile(r"(?:artifact:)?[A-Za-z0-9][A-Za-z0-9_-]*")

ASSEMBLY_PROVENANCE_CONTRACT = "dutchbay.report.assembly-provenance.v1"
ASSEMBLY_PROVENANCE_ATTACHMENT = "dutchbay-assembly-provenance.json"
_CONTRACT_ATTR = "data-dutchbay-provenance-contract"
_DIGEST_ATTR = "data-dutchbay-provenance-sha256"
_PAYLOAD_SCRIPT_ID = "dutchbay-assembly-provenance"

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
                    f"input_artifact_digests has a duplicate artifact name after stripping: {key!r}"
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


def assembly_provenance_payload(provenance: AssemblyProvenance) -> dict[str, Any]:
    """Return the closed v1 contract with the stored model values and sorted artifacts."""
    orig = provenance.original_run
    return {
        "contract": ASSEMBLY_PROVENANCE_CONTRACT,
        "run_id": orig.run_id,
        "computed_at": orig.computed_at,
        "config_sha256": orig.config_sha256,
        "scenario_variant": orig.scenario_variant,
        "model_version": orig.model_version,
        "source_digest": orig.source_digest,
        "assembly_id": provenance.assembly_id,
        "assembled_at": provenance.assembled_at,
        "assembler_version": provenance.assembler_version,
        "assembly_method": provenance.assembly_method,
        "is_replay": provenance.is_replay,
        "input_artifact_digests": [
            {"name": name, "sha256": digest}
            for name, digest in sorted(provenance.input_artifact_digests.items())
        ],
    }


def validate_dbpl_artifact_ids(artifact_ids: Iterable[str]) -> None:
    """Admit symbolic producer IDs, including the artifact: namespace."""
    if any(
        len(name) > 200 or not _DBPL_ARTIFACT_ID_RE.fullmatch(name)
        for name in artifact_ids
    ):
        raise ProvenanceMismatchError(
            "DBPL provenance artifact labels must be symbolic producer IDs"
        )


def _canonical_json(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")


def canonical_assembly_provenance(provenance: AssemblyProvenance) -> bytes:
    """Serialize the v1 contract to canonical bytes for hashing or embedding."""
    return _canonical_json(assembly_provenance_payload(provenance))


def assembly_provenance_script_json(payload: bytes) -> str:
    """Encode canonical JSON for a script element without changing its JSON values."""
    return payload.decode("ascii").replace("<", r"\u003c")


def workbook_provenance_metadata(provenance: AssemblyProvenance) -> Dict[str, str]:
    """Return the closed key/value mapping for an Excel/workbook provenance sheet."""
    payload = assembly_provenance_payload(provenance)
    artifacts = payload.pop("input_artifact_digests")
    payload.pop("contract")
    payload["is_replay"] = str(provenance.is_replay).lower()
    meta = {key: str(value) for key, value in payload.items() if value is not None}
    meta.update(
        (f"input_artifact_sha256:{artifact['name']}", artifact["sha256"])
        for artifact in artifacts
    )
    return meta


class _ProvenanceHTMLParser(HTMLParser):
    """Locate the unique marked element and its inline JSON script."""

    _VOID = frozenset(
        "area base br col embed hr img input link meta param source track wbr".split()
    )

    def __init__(self) -> None:
        super().__init__()
        self.markers: list[tuple[str | None, str | None]] = []
        self.script_count = 0
        self.script_in_marker = False
        self.script_closed = False
        self.script_parts: list[str] = []
        self._open_tags: list[str] = []
        self._marker_index: int | None = None
        self._reading_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if _CONTRACT_ATTR in attributes:
            if len(attributes) != len(attrs):
                raise ProvenanceMismatchError(
                    "HTML provenance marker has duplicate attributes"
                )
            self.markers.append(
                (attributes[_CONTRACT_ATTR], attributes.get(_DIGEST_ATTR))
            )
            if tag not in self._VOID:
                self._marker_index = len(self._open_tags)
        if tag == "script" and ("id", _PAYLOAD_SCRIPT_ID) in attrs:
            self.script_count += 1
            if (
                len(attributes) != len(attrs)
                or attributes.get("type") != "application/json"
            ):
                raise ProvenanceMismatchError(
                    "HTML provenance payload script must have unique attributes and type application/json"
                )
            self.script_in_marker = (
                self._marker_index is not None
                and self._marker_index < len(self._open_tags)
                and not {"template", "svg", "math", "noscript"}.intersection(
                    self._open_tags
                )
            )
            self._reading_script = True
        if tag not in self._VOID:
            self._open_tags.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in self._VOID and (
            any(name == _CONTRACT_ATTR for name, _ in attrs)
            or (tag == "script" and ("id", _PAYLOAD_SCRIPT_ID) in attrs)
        ):
            raise ProvenanceMismatchError(
                "HTML provenance elements must have closing tags"
            )
        super().handle_startendtag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._reading_script:
            self._reading_script = False
            self.script_closed = True
        if tag in self._open_tags:
            index = len(self._open_tags) - 1 - self._open_tags[::-1].index(tag)
            del self._open_tags[index:]
            if self._marker_index is not None and index <= self._marker_index:
                self._marker_index = None

    def handle_data(self, data: str) -> None:
        if self._reading_script:
            self.script_parts.append(data)


def _read_html_contract(html_text: str) -> tuple[bytes, str]:
    parser = _ProvenanceHTMLParser()
    parser.feed(html_text)
    parser.close()
    if len(parser.markers) != 1:
        raise ProvenanceMismatchError(
            "HTML report must have exactly one provenance marker"
        )
    if parser.script_count != 1 or not parser.script_closed:
        raise ProvenanceMismatchError(
            "HTML report must have exactly one complete provenance script"
        )
    if not parser.script_in_marker:
        raise ProvenanceMismatchError(
            "HTML provenance script must be inside the marked element"
        )
    version, digest = parser.markers[0]
    if version != ASSEMBLY_PROVENANCE_CONTRACT:
        raise ProvenanceMismatchError(
            "HTML provenance marker has an unknown contract version"
        )
    if digest is None or not _SHA256_RE.fullmatch(digest):
        raise ProvenanceMismatchError(
            "HTML provenance marker requires a SHA-256 digest"
        )
    try:
        return "".join(parser.script_parts).encode("ascii"), digest
    except UnicodeEncodeError as exc:
        raise ProvenanceMismatchError(
            "HTML provenance script must use canonical ASCII JSON"
        ) from exc


def _pdf_embedded_file_entries(mupdf: Any, root: Any) -> Iterator[tuple[str, Any]]:
    # PyMuPDF's embfile_names() exposes only the root Names array. Walk Kids as
    # well and preserve each entry, including repeated keys.
    pending = [root]
    visited_refs: set[int] = set()
    while pending:
        node = pending.pop()
        if mupdf.pdf_is_indirect(node):
            ref = mupdf.pdf_to_num(node)
            if ref in visited_refs:
                raise ProvenanceMismatchError(
                    "PDF embedded-file name tree repeats a node"
                )
            visited_refs.add(ref)
        names = mupdf.pdf_dict_gets(node, "Names")
        length = mupdf.pdf_array_len(names)
        if length % 2:
            raise ProvenanceMismatchError(
                "PDF embedded-file name tree has an unpaired entry"
            )
        for index in range(0, length, 2):
            key = mupdf.pdf_to_text_string(mupdf.pdf_array_get(names, index))
            yield key, mupdf.pdf_array_get(names, index + 1)
        kids = mupdf.pdf_dict_gets(node, "Kids")
        pending.extend(
            mupdf.pdf_array_get(kids, index)
            for index in range(mupdf.pdf_array_len(kids))
        )


def require_pdf_provenance_verifier() -> tuple[Any, Any]:
    """Load the optional native PDF inspector before a provenance-bearing render."""
    try:
        from pymupdf import mupdf
        from pymupdf import open as open_pdf
    except (ImportError, OSError, RuntimeError) as exc:
        raise ProvenanceMismatchError(
            "PDF provenance verification requires PyMuPDF from the [ingestion] extra"
        ) from exc
    return mupdf, open_pdf


def _pdf_file_names(mupdf: Any, spec: Any) -> tuple[str, ...]:
    return (
        mupdf.pdf_to_text_string(spec),
        *(
            mupdf.pdf_to_text_string(mupdf.pdf_dict_gets(spec, key))
            for key in ("F", "UF", "DOS", "Mac", "Unix")
        ),
    )


def _verify_pdf_attachment_routes(
    mupdf: Any, root: Any, contract_file: Any, *, exclusive: bool, error: str
) -> None:
    # AF is allowed on the catalog and on objects within the document, including
    # pages, annotations, XObjects and structure elements. Inspect reachable
    # dictionaries (including inline ones), with cycle protection for PDF refs.
    pending = [root]
    seen: set[tuple[int, int]] = set()
    canonical_ref = (
        (mupdf.pdf_to_num(contract_file), mupdf.pdf_to_gen(contract_file))
        if mupdf.pdf_is_indirect(contract_file)
        else None
    )
    canonical_streams: set[tuple[int, int]] = set()
    if exclusive:
        if canonical_ref is None:
            raise ProvenanceMismatchError(error)
        streams = mupdf.pdf_dict_gets(contract_file, "EF")
        for index in range(mupdf.pdf_dict_len(streams)):
            stream = mupdf.pdf_dict_get_val(streams, index)
            if mupdf.pdf_is_indirect(stream):
                canonical_streams.add(
                    (mupdf.pdf_to_num(stream), mupdf.pdf_to_gen(stream))
                )
    while pending:
        obj = pending.pop()
        ref = None
        if mupdf.pdf_is_indirect(obj):
            ref = (mupdf.pdf_to_num(obj), mupdf.pdf_to_gen(obj))
            if ref in seen:
                continue
            seen.add(ref)
        if mupdf.pdf_is_array(obj):
            pending.extend(
                mupdf.pdf_array_get(obj, i) for i in range(mupdf.pdf_array_len(obj))
            )
        elif mupdf.pdf_is_dict(obj):
            if exclusive:
                kind = mupdf.pdf_to_name(mupdf.pdf_dict_gets(obj, "Type"))
                # Filespecs and embedded streams can also be reachable through
                # RichMedia assets and other routes without an AF or FS key.
                if (
                    ref != canonical_ref
                    and (
                        kind == "Filespec"
                        or not mupdf.pdf_is_null(mupdf.pdf_dict_gets(obj, "EF"))
                    )
                ) or (
                    kind == "EmbeddedFile"
                    and mupdf.pdf_is_stream(obj)
                    and ref not in canonical_streams
                ):
                    raise ProvenanceMismatchError(error)
            af = mupdf.pdf_dict_gets(obj, "AF")
            if not mupdf.pdf_is_null(af):
                if not mupdf.pdf_is_array(af):
                    raise ProvenanceMismatchError(
                        "PDF associated files must be an array"
                    )
                for index in range(mupdf.pdf_array_len(af)):
                    spec = mupdf.pdf_array_get(af, index)
                    if (
                        mupdf.pdf_is_indirect(spec)
                        and (mupdf.pdf_to_num(spec), mupdf.pdf_to_gen(spec))
                        == canonical_ref
                    ):
                        continue
                    if exclusive or ASSEMBLY_PROVENANCE_ATTACHMENT in _pdf_file_names(
                        mupdf, spec
                    ):
                        raise ProvenanceMismatchError(error)
            if (
                mupdf.pdf_to_name(mupdf.pdf_dict_gets(obj, "Subtype"))
                == "FileAttachment"
            ):
                spec = mupdf.pdf_dict_gets(obj, "FS")
                if exclusive or ASSEMBLY_PROVENANCE_ATTACHMENT in _pdf_file_names(
                    mupdf, spec
                ):
                    raise ProvenanceMismatchError(error)
            pending.extend(
                mupdf.pdf_dict_get_val(obj, i) for i in range(mupdf.pdf_dict_len(obj))
            )


def _read_pdf_contract(pdf_bytes: bytes, *, exclusive: bool) -> bytes:
    if not isinstance(pdf_bytes, bytes):
        raise ProvenanceMismatchError("pdf_bytes must be bytes")
    # Use the generated bindings to inspect every filename and stream route.
    mupdf, open_pdf = require_pdf_provenance_verifier()
    contract_name = ASSEMBLY_PROVENANCE_ATTACHMENT
    uniqueness_error = f"PDF report must have exactly one {contract_name} attachment with matching filenames"
    try:
        with open_pdf(stream=pdf_bytes, filetype="pdf") as document:
            if not document.is_pdf:
                raise ProvenanceMismatchError(uniqueness_error)
            pdf = document.this
            if isinstance(pdf, mupdf.FzDocument):
                pdf = mupdf.PdfDocument(pdf)
            trailer = mupdf.pdf_trailer(pdf)
            catalog = mupdf.pdf_dict_gets(trailer, "Root")
            root = mupdf.pdf_dict_getp(catalog, "Names/EmbeddedFiles")
            contract_file = None
            for key, file_spec in _pdf_embedded_file_entries(mupdf, root):
                direct_name, filename, unicode_name, *alternate_names = _pdf_file_names(
                    mupdf, file_spec
                )
                names = (key, filename, unicode_name)
                if contract_name in (*names, direct_name, *alternate_names):
                    if (
                        contract_file is not None
                        or names != (contract_name,) * 3
                        or any(
                            name and name != contract_name for name in alternate_names
                        )
                    ):
                        raise ProvenanceMismatchError(uniqueness_error)
                    contract_file = file_spec
                elif exclusive:
                    raise ProvenanceMismatchError(uniqueness_error)
            if contract_file is None:
                raise ProvenanceMismatchError(uniqueness_error)

            for index in range(document.page_count):
                mupdf.pdf_lookup_page_obj(pdf, index)
            _verify_pdf_attachment_routes(
                mupdf,
                trailer if exclusive else catalog,
                contract_file,
                exclusive=exclusive,
                error=uniqueness_error,
            )

            streams = mupdf.pdf_dict_gets(contract_file, "EF")
            primary = mupdf.pdf_dict_gets(streams, "F")
            payload = cast(
                bytes, mupdf.fz_buffer_extract(mupdf.pdf_load_stream(primary))
            )
            for index in range(mupdf.pdf_dict_len(streams)):
                if mupdf.pdf_to_name(mupdf.pdf_dict_get_key(streams, index)) == "F":
                    continue
                stream = mupdf.pdf_dict_get_val(streams, index)
                if (
                    not mupdf.pdf_is_stream(stream)
                    or mupdf.fz_buffer_extract(mupdf.pdf_load_stream(stream)) != payload
                ):
                    raise ProvenanceMismatchError(
                        "PDF provenance attachment has a conflicting alternate stream"
                    )
            return payload
    except ProvenanceMismatchError:
        raise
    except (RuntimeError, ValueError, OSError, mupdf.FzErrorBase) as exc:
        raise ProvenanceMismatchError(
            "Cannot read the PDF provenance attachment"
        ) from exc


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ProvenanceMismatchError(
                f"Provenance payload has a duplicate JSON key {key!r}"
            )
        result[key] = value
    return result


def _verify_contract_payload(
    payload: bytes,
    expected: dict[str, Any],
    surface: str,
    *,
    html_digest: str | None = None,
) -> None:
    try:
        actual = json.loads(payload, object_pairs_hook=_unique_json_object)
    except ProvenanceMismatchError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ProvenanceMismatchError(
            f"{surface} provenance payload is not valid JSON"
        ) from exc
    if not isinstance(actual, dict) or actual.keys() != expected.keys():
        raise ProvenanceMismatchError(
            f"{surface} provenance payload does not have the v1 key set"
        )
    if actual["contract"] != ASSEMBLY_PROVENANCE_CONTRACT:
        raise ProvenanceMismatchError(
            f"{surface} provenance payload has an unknown contract version"
        )
    canonical = _canonical_json(actual)
    # Re-escaping verifies the wire form and recovers the exact canonical bytes
    # without mistaking a literal backslash-u sequence for an HTML escape.
    wire = canonical
    if html_digest is not None:
        wire = assembly_provenance_script_json(canonical).encode("ascii")
    if payload != wire:
        raise ProvenanceMismatchError(
            f"{surface} provenance payload must use canonical JSON"
        )
    if html_digest is not None and sha256_bytes(canonical) != html_digest:
        raise ProvenanceMismatchError(
            "HTML provenance payload SHA-256 disagrees with its marker"
        )
    # Comparing canonical bytes also distinguishes JSON types that compare equal
    # in Python (for example true and 1).
    if canonical != _canonical_json(expected):
        raise ProvenanceMismatchError(
            f"{surface} provenance payload disagrees with expected provenance"
        )


def verify_surface_provenance_alignment(
    provenance: AssemblyProvenance,
    *,
    html_text: Optional[str] = None,
    pdf_bytes: Optional[bytes] = None,
    pdf_text: Optional[str] = None,
    workbook_meta: Optional[Mapping[str, Any]] = None,
    exclusive_pdf_attachment: bool = False,
) -> None:
    """Verify at least one supplied surface against the expected provenance record.

    A pass establishes only that the supplied embedded payload (HTML JSON or PDF
    attachment) and workbook mapping agree with the expected record. The visible
    table and PDF page text are not verified. The exclusive PDF profile also
    refuses other embedded or associated files and file attachment annotations.
    """
    if pdf_text is not None:
        raise ProvenanceMismatchError(
            "Extracted PDF text is not a provenance contract. Pass pdf_bytes instead."
        )
    if html_text is None and pdf_bytes is None and workbook_meta is None:
        raise ProvenanceMismatchError("Supply at least one provenance surface")
    if html_text is not None:
        raw, digest = _read_html_contract(html_text)
        _verify_contract_payload(
            raw, assembly_provenance_payload(provenance), "HTML", html_digest=digest
        )
    if pdf_bytes is not None:
        _verify_contract_payload(
            _read_pdf_contract(pdf_bytes, exclusive=exclusive_pdf_attachment),
            assembly_provenance_payload(provenance),
            "PDF",
        )
    if workbook_meta is not None:
        if not isinstance(workbook_meta, Mapping) or any(
            not isinstance(key, str) for key in workbook_meta
        ):
            raise ProvenanceMismatchError(
                "Workbook metadata must be a mapping with string keys"
            )
        expected = workbook_provenance_metadata(provenance)
        if workbook_meta.keys() != expected.keys():
            raise ProvenanceMismatchError(
                "Workbook metadata disagrees with the expected key set"
            )
        for key, want in expected.items():
            got = workbook_meta[key]
            if not isinstance(got, str) or got != want:
                raise ProvenanceMismatchError(
                    f"workbook metadata {key!r} mismatch: expected {want!r}, got {got!r}"
                )
