"""Default-off LP05/LP06 LiteParse spatial shadow-adapter contract (#2001).

Defines pure-data contracts, geometry/span validation, and a dual-backend
discrepancy gate for quarantined LiteParse spatial ingestion alongside
mandatory MarkItDown (R26) and PyMuPDF (DATA-01).

Boundaries:
- Default-off (``DEFAULT_ENABLED = False``) and strictly shadow-only
  (``allow_production_index_write`` is refused if enabled).
- OCRia-nano-1 remains licence-gated (``OCRIA_COMMERCIAL_LICENCE_GATED = True``).
  ``ocria_commercial_licence_cleared`` is a caller attestation, not evidence of
  clearance; it lifts no commercial-licence HOLD.
- Rotated pages, out-of-page geometry, non-exact spans, oversized payloads,
  forged or tampered envelopes and loosely typed inputs fail closed with a
  ``LiteParseShadowError`` whose ``reason_code`` is listed in ``REASON_CODES``.

Input contract:
- ``page_frames`` and ``blocks`` accept any iterable except ``str``, ``bytes``,
  ``bytearray`` and mappings; ``page_texts`` must be a ``Mapping``. Each input
  is read exactly once into a bounded snapshot (at most limit + 1 items are
  pulled). Configuration is owned before caller iteration; each frame and
  block (including its bounding box) is validated and copied at yield time,
  before the next caller-controlled callback. Only owned snapshots are emitted.
- ``page_texts`` keys are exact ``int`` page numbers (``bool`` and ``float``
  are refused) and must equal the set of frame page numbers; a page without
  text is supplied as ``""``.
- Span offsets are Python ``str`` code-point indices into the exact page text
  (not bytes, UTF-16 units or normalised text), with
  ``end_offset - start_offset == len(text)``.
- Text fields require exact ``str``; integers require exact ``int`` within
  ``+/-MAX_INT_MAGNITUDE``; coordinates require exact ``int`` or ``float``
  within ``+/-MAX_COORD_MAGNITUDE`` (huge integers fail closed before any
  float conversion).
- A page carries at most one table grid: two table cells on one page may not
  share ``(row_index, col_index)``. Two blocks of the same kind may not claim
  the same span, so counts cannot be inflated by repetition.

Envelope contract:
- ``ShadowExtractionEnvelope`` stores the validated config, page frames, page
  texts and blocks. Its counts are derived properties, never stored values,
  and every construction (including ``dataclasses.replace``) re-runs the full
  verifier. ``evaluate_dual_backend_discrepancy`` re-verifies both envelopes
  again, so state altered after construction fails closed.

Discrepancy-gate contract (``baseline_coverage_preserved`` means all hold):
- Both inputs are verified envelopes over the same ``source_sha256``, identical
  page frames and identical page texts; the baseline backend is Tesseract.
  Violations raise, because the envelopes are not comparable.
- Then, in ``GATE_CHECK_ORDER``: neither envelope has zero blocks; every page with a baseline block has a candidate block; every
  baseline table cell ``(page, row, col, start, end, exact text)`` appears among the
  candidate cells; and every non-whitespace code point covered by any
  baseline block is covered by some candidate block. Candidate surplus is
  permitted and not evaluated. The first failing check sets ``reason_code``.
  This is a relative coverage check, not proof of source completeness, OCR
  correctness, visual corroboration or actual source digest authenticity.

Import scope:
- This module file imports only the Python standard library and has no
  LiteParse, ONNX, OCRia, PDF, finance or evaluation dependency. Importing it
  through the package path ``analytics.contracts.liteparse_shadow_adapter``
  first executes the shared ``analytics/contracts/__init__.py`` initializer,
  which re-exports ``analytics.contracts_v14`` and so loads its third-party
  dependencies; that initializer is outside this contract and unchanged.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from itertools import islice
from typing import Literal, TypeVar, cast

CONTRACT_SCHEMA = "dutchbay.liteparse.shadow_adapter.v1"
DEFAULT_ENABLED = False
OCRIA_COMMERCIAL_LICENCE_GATED = True
AUTHORITY_STATUS = "quarantined_shadow_only"
BASELINE_BACKEND = "tesseract"

MAX_PAGES = 20
MAX_BLOCKS_PER_PAGE = 500
MAX_TOTAL_BLOCKS = MAX_PAGES * MAX_BLOCKS_PER_PAGE
MAX_TABLE_CELLS = 1000
MAX_TEXT_CHARS = 200_000
MAX_COORD_MAGNITUDE = 100_000.0
MAX_INT_MAGNITUDE = 2**31 - 1
PAGE_BOUND_TOLERANCE_PT = 0.5

SpatialBackend = Literal["native", "tesseract", "ocria-nano-1"]
BlockKind = Literal["text", "table_cell"]
SUPPORTED_BACKENDS: tuple[str, ...] = ("native", "tesseract", "ocria-nano-1")
BLOCK_KINDS: tuple[str, ...] = ("text", "table_cell")

COVERAGE_OK_REASON = "baseline_coverage_preserved"
GATE_CHECK_ORDER: tuple[str, ...] = (
    "empty_baseline_output",
    "empty_candidate_output",
    "page_coverage_regression",
    "table_block_regression",
    "text_coverage_regression",
)

REASON_CODES: frozenset[str] = frozenset(
    {
        # configuration
        "invalid_config",
        "invalid_bool",
        "unsupported_backend",
        "production_write_prohibited",
        "ocria_licence_gated",
        "shadow_adapter_disabled",
        # scalar typing and overflow
        "invalid_int",
        "int_out_of_range",
        "invalid_geometry",
        "invalid_sha256",
        # geometry and blocks
        "invalid_page_number",
        "invalid_page_frame",
        "rotated_page_refused",
        "invalid_bbox",
        "invalid_block_id",
        "invalid_block_kind",
        "invalid_block_text",
        "invalid_span_offsets",
        "missing_table_coordinates",
        "invalid_table_coordinates",
        "unexpected_table_coordinates",
        # input containers
        "invalid_input_container",
        "input_iteration_failed",
        "invalid_page_texts",
        "invalid_page_key",
        "invalid_page_text",
        # payload
        "page_count_out_of_bounds",
        "duplicate_page_frame",
        "duplicate_page_text",
        "unknown_page_text",
        "missing_page_text",
        "text_limit_exceeded",
        "invalid_block",
        "duplicate_block_id",
        "unknown_page_number",
        "block_limit_exceeded",
        "out_of_page_geometry",
        "span_out_of_range",
        "span_text_mismatch",
        "duplicate_span",
        "duplicate_table_cell",
        "table_cell_limit_exceeded",
        # envelope and gate inputs
        "invalid_envelope",
        "invalid_envelope_schema",
        "invalid_authority_status",
        "source_digest_mismatch",
        "baseline_backend_not_tesseract",
        "page_frame_mismatch",
        "page_text_mismatch",
        # gate result consistency
        "invalid_gate_result",
    }
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


class LiteParseShadowError(ValueError):
    """Raised when a LiteParse shadow-adapter config or payload fails closed."""

    def __init__(self, reason_code: str, message: str) -> None:
        if reason_code not in REASON_CODES:
            raise AssertionError(f"unregistered reason_code {reason_code!r}")
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _strict_int(value: object, field: str) -> int:
    if type(value) is not int:
        raise LiteParseShadowError(
            "invalid_int", f"{field} must be int, got {type(value).__name__}"
        )
    if abs(value) > MAX_INT_MAGNITUDE:
        raise LiteParseShadowError(
            "int_out_of_range", f"{field} must be within +/-{MAX_INT_MAGNITUDE}"
        )
    return value


def _strict_bool(value: object, field: str) -> bool:
    if type(value) is not bool:
        raise LiteParseShadowError(
            "invalid_bool", f"{field} must be bool, got {type(value).__name__}"
        )
    return value


def _strict_coord(value: object, field: str) -> float:
    if type(value) is int:
        # Compare exactly before float(): float(10**400) raises OverflowError.
        if abs(value) > MAX_COORD_MAGNITUDE:
            raise LiteParseShadowError(
                "invalid_geometry",
                f"{field} must be finite within +/-{MAX_COORD_MAGNITUDE}",
            )
        return float(value)
    if type(value) is not float:
        raise LiteParseShadowError(
            "invalid_geometry",
            f"{field} must be int or float, got {type(value).__name__}",
        )
    if not math.isfinite(value) or abs(value) > MAX_COORD_MAGNITUDE:
        raise LiteParseShadowError(
            "invalid_geometry",
            f"{field} must be finite within +/-{MAX_COORD_MAGNITUDE}",
        )
    return value


def _require_sha256(value: object, field: str) -> str:
    if type(value) is not str or not _SHA256_RE.fullmatch(value):
        raise LiteParseShadowError(
            "invalid_sha256", f"{field} must be a 64-char lowercase hex SHA-256"
        )
    return value


def _has_fields(value: object, *names: str) -> bool:
    return all(hasattr(value, name) for name in names)


def _check_config(config: object) -> LiteParseShadowConfig:
    if type(config) is not LiteParseShadowConfig or not _has_fields(
        config,
        "enabled",
        "backend",
        "ocria_commercial_licence_cleared",
        "allow_production_index_write",
    ):
        raise LiteParseShadowError(
            "invalid_config", "config must be LiteParseShadowConfig"
        )
    enabled = _strict_bool(config.enabled, "enabled")
    cleared = _strict_bool(
        config.ocria_commercial_licence_cleared, "ocria_commercial_licence_cleared"
    )
    if _strict_bool(
        config.allow_production_index_write, "allow_production_index_write"
    ):
        raise LiteParseShadowError(
            "production_write_prohibited",
            "LP05/LP06 shadow adapter cannot write to production indexes",
        )
    backend: object = config.backend
    if type(backend) is not str or backend not in SUPPORTED_BACKENDS:
        raise LiteParseShadowError("unsupported_backend", "unsupported spatial backend")
    if (
        OCRIA_COMMERCIAL_LICENCE_GATED
        and enabled
        and backend == "ocria-nano-1"
        and not cleared
    ):
        raise LiteParseShadowError(
            "ocria_licence_gated",
            "OCRia-nano-1 backend requires explicit commercial licence clearance",
        )
    return config


def _check_page_frame(frame: object) -> PageFrame:
    if type(frame) is not PageFrame or not _has_fields(
        frame, "page_number", "width_pt", "height_pt", "rotation_deg"
    ):
        raise LiteParseShadowError("invalid_page_frame", "expected PageFrame")
    page = _strict_int(frame.page_number, "page_number")
    if page < 1:
        raise LiteParseShadowError("invalid_page_number", "page_number must be >= 1")
    width = _strict_coord(frame.width_pt, "width_pt")
    height = _strict_coord(frame.height_pt, "height_pt")
    if width <= 0.0 or height <= 0.0:
        raise LiteParseShadowError(
            "invalid_page_frame", "page width_pt and height_pt must be > 0"
        )
    rot = _strict_int(frame.rotation_deg, "rotation_deg")
    if rot != 0:
        raise LiteParseShadowError(
            "rotated_page_refused",
            f"page {page} rotation {rot} deg is refused until separately qualified",
        )
    return frame


def _check_bbox(bbox: object) -> BoundingBox:
    if type(bbox) is not BoundingBox or not _has_fields(
        bbox, "x_pt", "y_pt", "width_pt", "height_pt"
    ):
        raise LiteParseShadowError("invalid_bbox", "bbox must be a BoundingBox")
    x = _strict_coord(bbox.x_pt, "x_pt")
    y = _strict_coord(bbox.y_pt, "y_pt")
    w = _strict_coord(bbox.width_pt, "width_pt")
    h = _strict_coord(bbox.height_pt, "height_pt")
    if x < 0.0 or y < 0.0 or w <= 0.0 or h <= 0.0:
        raise LiteParseShadowError(
            "invalid_bbox",
            "bbox requires x_pt>=0, y_pt>=0, width_pt>0, height_pt>0",
        )
    return bbox


def _check_block(block: object) -> SpatialSpanBlock:
    if type(block) is not SpatialSpanBlock or not _has_fields(
        block,
        "block_id",
        "page_number",
        "kind",
        "text",
        "start_offset",
        "end_offset",
        "bbox",
        "row_index",
        "col_index",
    ):
        raise LiteParseShadowError("invalid_block", "expected SpatialSpanBlock")
    block_id: object = block.block_id
    if type(block_id) is not str or not _ID_RE.fullmatch(block_id):
        raise LiteParseShadowError("invalid_block_id", "invalid block_id format")
    page = _strict_int(block.page_number, "page_number")
    if page < 1:
        raise LiteParseShadowError("invalid_page_number", "page_number must be >= 1")
    kind: object = block.kind
    if type(kind) is not str or kind not in BLOCK_KINDS:
        raise LiteParseShadowError("invalid_block_kind", "invalid block kind")
    text: object = block.text
    if type(text) is not str or not text:
        raise LiteParseShadowError(
            "invalid_block_text", "block text must be a non-empty str"
        )
    start = _strict_int(block.start_offset, "start_offset")
    end = _strict_int(block.end_offset, "end_offset")
    if start < 0 or end <= start or end - start != len(text):
        raise LiteParseShadowError(
            "invalid_span_offsets",
            "offsets must satisfy 0 <= start_offset < end_offset and "
            "end_offset - start_offset == len(text) (str code points)",
        )
    _check_bbox(block.bbox)
    if kind == "table_cell":
        if block.row_index is None or block.col_index is None:
            raise LiteParseShadowError(
                "missing_table_coordinates",
                "table_cell blocks require row_index and col_index",
            )
        row = _strict_int(block.row_index, "row_index")
        col = _strict_int(block.col_index, "col_index")
        if row < 0 or col < 0:
            raise LiteParseShadowError(
                "invalid_table_coordinates", "row_index and col_index must be >= 0"
            )
    elif block.row_index is not None or block.col_index is not None:
        raise LiteParseShadowError(
            "unexpected_table_coordinates",
            "non-table blocks must not set row_index or col_index",
        )
    return block


@dataclass(frozen=True)
class LiteParseShadowConfig:
    """Explicit default-off configuration for LP05/LP06 shadow ingestion (#2001).

    ``ocria_commercial_licence_cleared`` is a caller attestation only; it cannot
    evidence commercial clearance and lifts no licence HOLD.
    """

    enabled: bool = DEFAULT_ENABLED
    backend: SpatialBackend = "tesseract"
    ocria_commercial_licence_cleared: bool = False
    allow_production_index_write: bool = False

    def __post_init__(self) -> None:
        _check_config(self)


@dataclass(frozen=True)
class PageFrame:
    """Trusted page frame geometry (points) from upstream PDF inspection."""

    page_number: int
    width_pt: float
    height_pt: float
    rotation_deg: int = 0

    def __post_init__(self) -> None:
        _check_page_frame(self)


@dataclass(frozen=True)
class BoundingBox:
    """Axis-aligned bounding box in page points."""

    x_pt: float
    y_pt: float
    width_pt: float
    height_pt: float

    def __post_init__(self) -> None:
        _check_bbox(self)


@dataclass(frozen=True)
class SpatialSpanBlock:
    """One spatial block bound to exact page-text code-point offsets."""

    block_id: str
    page_number: int
    kind: BlockKind
    text: str
    start_offset: int
    end_offset: int
    bbox: BoundingBox
    row_index: int | None = None
    col_index: int | None = None

    def __post_init__(self) -> None:
        _check_block(self)


@dataclass(frozen=True)
class ShadowExtractionEnvelope:
    """Quarantined shadow-adapter output envelope carrying zero production authority.

    Every construction re-runs the full payload verifier; counts are derived.
    """

    schema: str
    authority_status: str
    source_sha256: str
    config: LiteParseShadowConfig
    page_frames: tuple[PageFrame, ...]
    page_texts: tuple[tuple[int, str], ...]
    blocks: tuple[SpatialSpanBlock, ...]

    def __post_init__(self) -> None:
        _verify_envelope(self)

    @property
    def backend(self) -> SpatialBackend:
        """Spatial backend that produced the blocks."""
        return self.config.backend

    @property
    def page_count(self) -> int:
        """Number of verified page frames."""
        return len(self.page_frames)

    @property
    def block_count(self) -> int:
        """Number of verified blocks."""
        return len(self.blocks)

    @property
    def table_cell_count(self) -> int:
        """Number of verified ``table_cell`` blocks."""
        return sum(1 for block in self.blocks if block.kind == "table_cell")


@dataclass(frozen=True)
class DiscrepancyGateResult:
    """Result of comparing a candidate shadow backend against the Tesseract baseline."""

    passed: bool
    reason_code: str
    baseline_backend: SpatialBackend
    candidate_backend: SpatialBackend
    baseline_table_cells: int
    candidate_table_cells: int
    baseline_blocks: int
    candidate_blocks: int
    missing_pages: tuple[int, ...]
    missing_table_cells: int
    missing_covered_chars: int

    def __post_init__(self) -> None:
        expected = self.reason_code == COVERAGE_OK_REASON
        if (
            type(self.passed) is not bool
            or self.passed is not expected
            or (self.reason_code not in GATE_CHECK_ORDER and not expected)
        ):
            raise LiteParseShadowError(
                "invalid_gate_result",
                "passed must be True exactly when reason_code is the pass reason",
            )


def _verify_envelope(env: ShadowExtractionEnvelope) -> None:
    """Verify every envelope invariant; shared by construction and the gate."""
    if not _has_fields(
        env,
        "schema",
        "authority_status",
        "source_sha256",
        "config",
        "page_frames",
        "page_texts",
        "blocks",
    ):
        raise LiteParseShadowError("invalid_envelope", "missing envelope fields")
    if type(env.schema) is not str or env.schema != CONTRACT_SCHEMA:
        raise LiteParseShadowError(
            "invalid_envelope_schema", f"schema must be {CONTRACT_SCHEMA!r}"
        )
    if (
        type(env.authority_status) is not str
        or env.authority_status != AUTHORITY_STATUS
    ):
        raise LiteParseShadowError(
            "invalid_authority_status", f"authority_status must be {AUTHORITY_STATUS!r}"
        )
    _require_sha256(env.source_sha256, "source_sha256")
    config = _check_config(env.config)
    if not config.enabled:
        raise LiteParseShadowError(
            "shadow_adapter_disabled",
            "LiteParse shadow adapter is default-off and must be explicitly enabled",
        )
    for name in ("page_frames", "page_texts", "blocks"):
        if type(getattr(env, name)) is not tuple:
            raise LiteParseShadowError(
                "invalid_input_container", f"envelope {name} must be a tuple"
            )

    frames: tuple[object, ...] = env.page_frames
    if not frames or len(frames) > MAX_PAGES:
        raise LiteParseShadowError(
            "page_count_out_of_bounds",
            f"page_frames count must be within [1, {MAX_PAGES}]",
        )
    frame_by_page: dict[int, PageFrame] = {}
    for item in frames:
        frame = _check_page_frame(item)
        if frame.page_number in frame_by_page:
            raise LiteParseShadowError(
                "duplicate_page_frame", f"duplicate page_number {frame.page_number}"
            )
        frame_by_page[frame.page_number] = frame

    pairs: tuple[object, ...] = env.page_texts
    if len(pairs) > MAX_PAGES:
        raise LiteParseShadowError(
            "page_count_out_of_bounds",
            f"page_texts count must be within [1, {MAX_PAGES}]",
        )
    text_by_page: dict[int, str] = {}
    total_chars = 0
    for pair in pairs:
        if type(pair) is not tuple or len(pair) != 2:
            raise LiteParseShadowError(
                "invalid_page_texts", "page_texts entries must be (page, text) tuples"
            )
        page_no, text = pair
        if type(page_no) is not int:
            raise LiteParseShadowError(
                "invalid_page_key",
                f"page_texts keys must be int, got {type(page_no).__name__}",
            )
        if type(text) is not str:
            raise LiteParseShadowError("invalid_page_text", "page text must be str")
        if page_no in text_by_page:
            raise LiteParseShadowError(
                "duplicate_page_text", "page_texts repeats a page number"
            )
        if page_no not in frame_by_page:
            raise LiteParseShadowError(
                "unknown_page_text", "page_texts contains a page without a frame"
            )
        text_by_page[page_no] = text
        total_chars += len(text)
    if total_chars > MAX_TEXT_CHARS:
        raise LiteParseShadowError(
            "text_limit_exceeded", f"total text exceeds {MAX_TEXT_CHARS} chars"
        )
    missing = sorted(set(frame_by_page) - set(text_by_page))
    if missing:
        raise LiteParseShadowError(
            "missing_page_text", f"missing page_texts entry for page {missing[0]}"
        )

    blocks: tuple[object, ...] = env.blocks
    if len(blocks) > MAX_TOTAL_BLOCKS:
        raise LiteParseShadowError(
            "block_limit_exceeded", f"block count exceeds {MAX_TOTAL_BLOCKS}"
        )
    seen_block_ids: set[str] = set()
    seen_spans: set[tuple[str, int, int, int]] = set()
    seen_cells: set[tuple[int, int, int]] = set()
    blocks_per_page: dict[int, int] = {}
    table_cells = 0
    for item in blocks:
        block = _check_block(item)
        if block.block_id in seen_block_ids:
            raise LiteParseShadowError(
                "duplicate_block_id", f"duplicate block_id {block.block_id!r}"
            )
        seen_block_ids.add(block.block_id)

        page = block.page_number
        if page not in frame_by_page:
            raise LiteParseShadowError(
                "unknown_page_number", f"block references unknown page {page}"
            )
        frame = frame_by_page[page]
        blocks_per_page[page] = blocks_per_page.get(page, 0) + 1
        if blocks_per_page[page] > MAX_BLOCKS_PER_PAGE:
            raise LiteParseShadowError(
                "block_limit_exceeded",
                f"page {page} exceeds {MAX_BLOCKS_PER_PAGE} blocks",
            )

        box = block.bbox
        if (
            box.x_pt >= frame.width_pt
            or box.y_pt >= frame.height_pt
            or box.x_pt + box.width_pt > frame.width_pt + PAGE_BOUND_TOLERANCE_PT
            or box.y_pt + box.height_pt > frame.height_pt + PAGE_BOUND_TOLERANCE_PT
        ):
            raise LiteParseShadowError(
                "out_of_page_geometry",
                f"block {block.block_id!r} exceeds page {page} bounds",
            )

        page_text = text_by_page[page]
        if block.end_offset > len(page_text):
            raise LiteParseShadowError(
                "span_out_of_range",
                f"block {block.block_id!r} end_offset exceeds page text length",
            )
        if page_text[block.start_offset : block.end_offset] != block.text:
            raise LiteParseShadowError(
                "span_text_mismatch",
                f"block {block.block_id!r} text does not match exact page span",
            )
        span_key = (block.kind, page, block.start_offset, block.end_offset)
        if span_key in seen_spans:
            raise LiteParseShadowError(
                "duplicate_span",
                f"block {block.block_id!r} repeats a span of the same kind",
            )
        seen_spans.add(span_key)

        if block.kind == "table_cell":
            cell_key = (page, cast(int, block.row_index), cast(int, block.col_index))
            if cell_key in seen_cells:
                raise LiteParseShadowError(
                    "duplicate_table_cell",
                    f"block {block.block_id!r} repeats table coordinates on page {page}",
                )
            seen_cells.add(cell_key)
            table_cells += 1
            if table_cells > MAX_TABLE_CELLS:
                raise LiteParseShadowError(
                    "table_cell_limit_exceeded",
                    f"table_cell count exceeds {MAX_TABLE_CELLS}",
                )


_SnapshotT = TypeVar("_SnapshotT")


def _own_frame(item: object) -> PageFrame:
    """Validate and copy the exact frame before advancing its iterator."""
    frame = _check_page_frame(item)
    return PageFrame(
        frame.page_number, frame.width_pt, frame.height_pt, frame.rotation_deg
    )


def _own_block(item: object) -> SpatialSpanBlock:
    """Validate and copy the block and its nested geometry at yield time."""
    block = _check_block(item)
    box = block.bbox
    return SpatialSpanBlock(
        block.block_id,
        block.page_number,
        block.kind,
        block.text,
        block.start_offset,
        block.end_offset,
        BoundingBox(box.x_pt, box.y_pt, box.width_pt, box.height_pt),
        block.row_index,
        block.col_index,
    )


def _snapshot_iterable(
    value: object,
    field: str,
    limit: int,
    limit_reason: str,
    own: Callable[[object], _SnapshotT],
) -> tuple[_SnapshotT, ...]:
    """Own each validated item before next(); pull at most limit + 1 items."""
    if isinstance(value, (str, bytes, bytearray, Mapping)):
        raise LiteParseShadowError(
            "invalid_input_container",
            f"{field} must be a non-string, non-mapping iterable",
        )
    try:
        iterator = iter(cast(Iterable[object], value))
    except TypeError as exc:
        raise LiteParseShadowError(
            "invalid_input_container", f"{field} must be iterable"
        ) from exc
    except Exception as exc:  # noqa: BLE001 - caller iterator failure
        raise LiteParseShadowError(
            "input_iteration_failed", f"{field} iterator raised {type(exc).__name__}"
        ) from exc
    owned: list[_SnapshotT] = []
    while True:
        try:
            item = next(iterator)
        except StopIteration:
            return tuple(owned)
        except Exception as exc:  # noqa: BLE001 - caller iteration failure
            raise LiteParseShadowError(
                "input_iteration_failed",
                f"{field} iteration raised {type(exc).__name__}",
            ) from exc
        if len(owned) == limit:
            raise LiteParseShadowError(limit_reason, f"{field} exceeds {limit} items")
        # Never retain a caller-owned mutable record across arbitrary next().
        # Keep validation outside the iterator exception handler for typed reasons.
        owned.append(own(item))


def _snapshot_page_texts(value: object) -> tuple[tuple[object, object], ...]:
    """Read a page-text mapping once, pulling at most ``MAX_PAGES + 1`` items."""
    if not isinstance(value, Mapping):
        raise LiteParseShadowError(
            "invalid_page_texts", "page_texts must be a Mapping[int, str]"
        )
    try:
        items = tuple(islice(iter(value.items()), MAX_PAGES + 1))
    except Exception as exc:  # noqa: BLE001 - any caller iterator failure fails closed
        raise LiteParseShadowError(
            "input_iteration_failed",
            f"page_texts iteration raised {type(exc).__name__}",
        ) from exc
    if len(items) > MAX_PAGES:
        raise LiteParseShadowError(
            "page_count_out_of_bounds", f"page_texts exceeds {MAX_PAGES} items"
        )
    pairs: list[tuple[object, object]] = []
    for item in items:
        if type(item) is not tuple or len(item) != 2:
            raise LiteParseShadowError(
                "invalid_page_texts", "page_texts items must be (key, value) pairs"
            )
        pairs.append((item[0], item[1]))
    return tuple(pairs)


def validate_shadow_extraction(
    *,
    config: LiteParseShadowConfig,
    source_sha256: str,
    page_frames: Iterable[PageFrame],
    page_texts: Mapping[int, str],
    blocks: Iterable[SpatialSpanBlock],
) -> ShadowExtractionEnvelope:
    """Validate a quarantined shadow spatial extraction against page frames and text.

    Args:
        config: ``LiteParseShadowConfig``; must be explicitly enabled. Its
            invariants are re-checked here, not trusted from construction.
        source_sha256: 64-hex lowercase SHA-256 digest of the raw source PDF bytes.
        page_frames: Trusted page geometry for each page (non-rotated), read once.
        page_texts: Exact text for every frame page keyed by exact ``int`` page
            number, read once.
        blocks: Candidate spatial blocks, read once.

    Returns:
        Immutable ``ShadowExtractionEnvelope`` marked ``quarantined_shadow_only``
        that holds exactly the validated snapshot.

    Raises:
        LiteParseShadowError: With a ``reason_code`` from ``REASON_CODES``.
    """
    checked = _check_config(config)
    if not checked.enabled:
        raise LiteParseShadowError(
            "shadow_adapter_disabled",
            "LiteParse shadow adapter is default-off and must be explicitly enabled",
        )
    digest = _require_sha256(source_sha256, "source_sha256")
    # Own configuration before obtaining any caller-controlled iterator.
    owned_config = LiteParseShadowConfig(
        checked.enabled,
        checked.backend,
        checked.ocria_commercial_licence_cleared,
        checked.allow_production_index_write,
    )
    owned_frames = _snapshot_iterable(
        page_frames, "page_frames", MAX_PAGES, "page_count_out_of_bounds", _own_frame
    )
    texts = _snapshot_page_texts(page_texts)
    owned_blocks = _snapshot_iterable(
        blocks, "blocks", MAX_TOTAL_BLOCKS, "block_limit_exceeded", _own_block
    )
    return ShadowExtractionEnvelope(
        schema=CONTRACT_SCHEMA,
        authority_status=AUTHORITY_STATUS,
        source_sha256=digest,
        config=owned_config,
        page_frames=owned_frames,
        page_texts=cast(tuple[tuple[int, str], ...], texts),  # verified by envelope
        blocks=owned_blocks,
    )


def _require_envelope(env: object, role: str) -> ShadowExtractionEnvelope:
    if type(env) is not ShadowExtractionEnvelope:
        raise LiteParseShadowError(
            "invalid_envelope", f"{role} must be a ShadowExtractionEnvelope"
        )
    _verify_envelope(env)
    return env


def _covered_mask(text: str, spans: list[tuple[int, int]]) -> bytearray:
    mask = bytearray(len(text))
    for start, end in spans:
        mask[start:end] = b"\x01" * (end - start)
    return mask


def evaluate_dual_backend_discrepancy(
    baseline: ShadowExtractionEnvelope,
    candidate: ShadowExtractionEnvelope,
) -> DiscrepancyGateResult:
    """Compare a candidate backend's coverage against the Tesseract baseline (#2001).

    See the module docstring for the full contract. Both envelopes are
    re-verified; incomparable inputs raise, and coverage regressions return a
    failed result (for example OCRia-nano-1 emitting a text block where the
    Tesseract baseline recovered a structured table cell).

    Raises:
        LiteParseShadowError: ``invalid_envelope`` (or any envelope invariant),
            ``source_digest_mismatch``, ``baseline_backend_not_tesseract``,
            ``page_frame_mismatch`` or ``page_text_mismatch``.
    """
    base = _require_envelope(baseline, "baseline")
    cand = _require_envelope(candidate, "candidate")
    if base.source_sha256 != cand.source_sha256:
        raise LiteParseShadowError(
            "source_digest_mismatch",
            "cannot compare envelopes from different source_sha256 documents",
        )
    if base.backend != BASELINE_BACKEND:
        raise LiteParseShadowError(
            "baseline_backend_not_tesseract",
            f"baseline backend must be {BASELINE_BACKEND!r}",
        )
    base_frames = {f.page_number: f for f in base.page_frames}
    if base_frames != {f.page_number: f for f in cand.page_frames}:
        raise LiteParseShadowError(
            "page_frame_mismatch", "envelopes must share identical page frames"
        )
    text_by_page = dict(base.page_texts)
    if text_by_page != dict(cand.page_texts):
        raise LiteParseShadowError(
            "page_text_mismatch", "envelopes must share identical page texts"
        )

    base_pages = {b.page_number for b in base.blocks}
    cand_pages = {b.page_number for b in cand.blocks}
    missing_pages = tuple(sorted(base_pages - cand_pages))

    def cells(
        env: ShadowExtractionEnvelope,
    ) -> set[tuple[int, int, int, int, int, str]]:
        identities: set[tuple[int, int, int, int, int, str]] = set()
        for b in env.blocks:
            if b.kind == "table_cell":
                identities.add(
                    (
                        b.page_number,
                        cast(int, b.row_index),
                        cast(int, b.col_index),
                        b.start_offset,
                        b.end_offset,
                        b.text,
                    )
                )
        return identities

    missing_cells = len(cells(base) - cells(cand))

    missing_chars = 0
    for page, text in text_by_page.items():
        base_spans = [
            (b.start_offset, b.end_offset) for b in base.blocks if b.page_number == page
        ]
        if not base_spans:
            continue
        base_mask = _covered_mask(text, base_spans)
        cand_mask = _covered_mask(
            text,
            [
                (b.start_offset, b.end_offset)
                for b in cand.blocks
                if b.page_number == page
            ],
        )
        missing_chars += sum(
            1
            for i, ch in enumerate(text)
            if base_mask[i] and not cand_mask[i] and not ch.isspace()
        )

    if base.block_count == 0:
        reason = "empty_baseline_output"
    elif cand.block_count == 0:
        reason = "empty_candidate_output"
    elif missing_pages:
        reason = "page_coverage_regression"
    elif missing_cells:
        reason = "table_block_regression"
    elif missing_chars:
        reason = "text_coverage_regression"
    else:
        reason = COVERAGE_OK_REASON
    return DiscrepancyGateResult(
        passed=reason == COVERAGE_OK_REASON,
        reason_code=reason,
        baseline_backend=base.backend,
        candidate_backend=cand.backend,
        baseline_table_cells=base.table_cell_count,
        candidate_table_cells=cand.table_cell_count,
        baseline_blocks=base.block_count,
        candidate_blocks=cand.block_count,
        missing_pages=missing_pages,
        missing_table_cells=missing_cells,
        missing_covered_chars=missing_chars,
    )
