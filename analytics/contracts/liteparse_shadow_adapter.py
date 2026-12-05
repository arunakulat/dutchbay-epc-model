"""Default-off LP05/LP06 LiteParse spatial shadow-adapter contract (#2001).

Defines pure-data contracts, geometry/span validation, and a dual-backend
discrepancy gate for quarantined LiteParse spatial ingestion alongside
mandatory MarkItDown (R26) and PyMuPDF (DATA-01).

Boundaries:
- Default-off (``DEFAULT_ENABLED = False``) and strictly shadow-only
  (``allow_production_index_write`` is refused if enabled).
- Zero external runtime dependencies (no LiteParse, ONNX, or OCRia imports).
- OCRia-nano-1 remains licence-gated (``OCRIA_COMMERCIAL_LICENCE_GATED = True``)
  and cannot replace structured table evidence when table blocks regress.
- Rotated pages, out-of-page geometry, non-exact spans, and oversized payloads
  fail closed.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal, Mapping, Sequence

CONTRACT_SCHEMA = "dutchbay.liteparse.shadow_adapter.v1"
DEFAULT_ENABLED = False
OCRIA_COMMERCIAL_LICENCE_GATED = True
AUTHORITY_STATUS = "quarantined_shadow_only"

MAX_PAGES = 20
MAX_BLOCKS_PER_PAGE = 500
MAX_TABLE_CELLS = 1000
MAX_TEXT_CHARS = 200_000
MAX_COORD_MAGNITUDE = 100_000.0
PAGE_BOUND_TOLERANCE_PT = 0.5

SpatialBackend = Literal["native", "tesseract", "ocria-nano-1"]
BlockKind = Literal["text", "table_cell"]

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


class LiteParseShadowError(ValueError):
    """Raised when a LiteParse shadow-adapter config or payload fails closed."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _strict_int(value: object, field: str) -> int:
    if type(value) is not int:
        raise LiteParseShadowError(
            "invalid_int", f"{field} must be int, got {type(value).__name__}"
        )
    return value


def _strict_bool(value: object, field: str) -> bool:
    if type(value) is not bool:
        raise LiteParseShadowError(
            "invalid_bool", f"{field} must be bool, got {type(value).__name__}"
        )
    return value


def _strict_coord(value: object, field: str) -> float:
    if type(value) not in (int, float):
        raise LiteParseShadowError(
            "invalid_geometry",
            f"{field} must be int or float, got {type(value).__name__}",
        )
    num = float(value)  # type: ignore[arg-type]
    if not math.isfinite(num) or abs(num) > MAX_COORD_MAGNITUDE:
        raise LiteParseShadowError(
            "invalid_geometry",
            f"{field} must be finite within +/-{MAX_COORD_MAGNITUDE}",
        )
    return num


def _require_sha256(value: object, field: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise LiteParseShadowError(
            "invalid_sha256", f"{field} must be a 64-char lowercase hex SHA-256"
        )
    return value


@dataclass(frozen=True)
class LiteParseShadowConfig:
    """Explicit default-off configuration for LP05/LP06 shadow ingestion (#2001)."""

    enabled: bool = DEFAULT_ENABLED
    backend: SpatialBackend = "tesseract"
    ocria_commercial_licence_cleared: bool = False
    allow_production_index_write: bool = False

    def __post_init__(self) -> None:
        _strict_bool(self.enabled, "enabled")
        _strict_bool(
            self.ocria_commercial_licence_cleared,
            "ocria_commercial_licence_cleared",
        )
        _strict_bool(
            self.allow_production_index_write,
            "allow_production_index_write",
        )
        if self.backend not in ("native", "tesseract", "ocria-nano-1"):
            raise LiteParseShadowError(
                "unsupported_backend", f"unsupported spatial backend {self.backend!r}"
            )
        if self.allow_production_index_write:
            raise LiteParseShadowError(
                "production_write_prohibited",
                "LP05/LP06 shadow adapter cannot write to production indexes",
            )
        if (
            self.enabled
            and self.backend == "ocria-nano-1"
            and not self.ocria_commercial_licence_cleared
        ):
            raise LiteParseShadowError(
                "ocria_licence_gated",
                "OCRia-nano-1 backend requires explicit commercial licence clearance",
            )


@dataclass(frozen=True)
class PageFrame:
    """Trusted page frame geometry (points) from upstream PDF inspection."""

    page_number: int
    width_pt: float
    height_pt: float
    rotation_deg: int = 0

    def __post_init__(self) -> None:
        page = _strict_int(self.page_number, "page_number")
        if page < 1:
            raise LiteParseShadowError(
                "invalid_page_number", "page_number must be >= 1"
            )
        width = _strict_coord(self.width_pt, "width_pt")
        height = _strict_coord(self.height_pt, "height_pt")
        if width <= 0.0 or height <= 0.0:
            raise LiteParseShadowError(
                "invalid_page_frame", "page width_pt and height_pt must be > 0"
            )
        rot = _strict_int(self.rotation_deg, "rotation_deg")
        if rot != 0:
            raise LiteParseShadowError(
                "rotated_page_refused",
                f"page {page} rotation {rot} deg is refused until separately qualified",
            )


@dataclass(frozen=True)
class BoundingBox:
    """Axis-aligned bounding box in page points."""

    x_pt: float
    y_pt: float
    width_pt: float
    height_pt: float

    def __post_init__(self) -> None:
        x = _strict_coord(self.x_pt, "x_pt")
        y = _strict_coord(self.y_pt, "y_pt")
        w = _strict_coord(self.width_pt, "width_pt")
        h = _strict_coord(self.height_pt, "height_pt")
        if x < 0.0 or y < 0.0 or w <= 0.0 or h <= 0.0:
            raise LiteParseShadowError(
                "invalid_bbox",
                "bbox requires x_pt>=0, y_pt>=0, width_pt>0, height_pt>0",
            )


@dataclass(frozen=True)
class SpatialSpanBlock:
    """One validated spatial block bound to exact page text offsets."""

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
        if not isinstance(self.block_id, str) or not _ID_RE.fullmatch(self.block_id):
            raise LiteParseShadowError("invalid_block_id", "invalid block_id format")
        page = _strict_int(self.page_number, "page_number")
        if page < 1:
            raise LiteParseShadowError(
                "invalid_page_number", "page_number must be >= 1"
            )
        if self.kind not in ("text", "table_cell"):
            raise LiteParseShadowError(
                "invalid_block_kind", f"invalid kind {self.kind!r}"
            )
        if not isinstance(self.text, str) or not self.text:
            raise LiteParseShadowError(
                "invalid_block_text", "block text must be non-empty"
            )
        start = _strict_int(self.start_offset, "start_offset")
        end = _strict_int(self.end_offset, "end_offset")
        if start < 0 or end <= start:
            raise LiteParseShadowError(
                "invalid_span_offsets",
                "offsets must satisfy 0 <= start_offset < end_offset",
            )
        if not isinstance(self.bbox, BoundingBox):
            raise LiteParseShadowError("invalid_bbox", "bbox must be a BoundingBox")
        if self.kind == "table_cell":
            if self.row_index is None or self.col_index is None:
                raise LiteParseShadowError(
                    "missing_table_coordinates",
                    "table_cell blocks require row_index and col_index",
                )
            row = _strict_int(self.row_index, "row_index")
            col = _strict_int(self.col_index, "col_index")
            if row < 0 or col < 0:
                raise LiteParseShadowError(
                    "invalid_table_coordinates", "row_index and col_index must be >= 0"
                )
        elif self.row_index is not None or self.col_index is not None:
            raise LiteParseShadowError(
                "unexpected_table_coordinates",
                "non-table blocks must not set row_index or col_index",
            )


@dataclass(frozen=True)
class ShadowExtractionEnvelope:
    """Quarantined shadow-adapter output envelope carrying zero production authority."""

    schema: str
    authority_status: str
    source_sha256: str
    backend: SpatialBackend
    page_count: int
    block_count: int
    table_cell_count: int
    blocks: tuple[SpatialSpanBlock, ...]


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


def validate_shadow_extraction(
    *,
    config: LiteParseShadowConfig,
    source_sha256: str,
    page_frames: Sequence[PageFrame],
    page_texts: Mapping[int, str],
    blocks: Sequence[SpatialSpanBlock],
) -> ShadowExtractionEnvelope:
    """Validate a quarantined shadow spatial extraction against page frames and text.

    Args:
        config: Validated ``LiteParseShadowConfig`` (must be explicitly enabled).
        source_sha256: 64-hex SHA-256 digest of the raw source PDF bytes.
        page_frames: Trusted page geometry for each page (non-rotated).
        page_texts: Exact per-page text keyed by 1-based page number.
        blocks: Candidate spatial blocks to validate.

    Returns:
        Immutable ``ShadowExtractionEnvelope`` marked ``quarantined_shadow_only``.
    """
    if not isinstance(config, LiteParseShadowConfig):
        raise LiteParseShadowError(
            "invalid_config", "config must be LiteParseShadowConfig"
        )
    if not config.enabled:
        raise LiteParseShadowError(
            "shadow_adapter_disabled",
            "LiteParse shadow adapter is default-off and must be explicitly enabled",
        )
    digest = _require_sha256(source_sha256, "source_sha256")
    if not page_frames or len(page_frames) > MAX_PAGES:
        raise LiteParseShadowError(
            "page_count_out_of_bounds",
            f"page_frames count must be within [1, {MAX_PAGES}]",
        )

    frame_by_page: dict[int, PageFrame] = {}
    for frame in page_frames:
        if not isinstance(frame, PageFrame):
            raise LiteParseShadowError("invalid_page_frame", "expected PageFrame")
        if frame.page_number in frame_by_page:
            raise LiteParseShadowError(
                "duplicate_page_frame", f"duplicate page_number {frame.page_number}"
            )
        frame_by_page[frame.page_number] = frame

    total_chars = 0
    for page_no, text in page_texts.items():
        if page_no not in frame_by_page:
            raise LiteParseShadowError(
                "unknown_page_text", f"page_texts contains unknown page {page_no}"
            )
        if not isinstance(text, str):
            raise LiteParseShadowError("invalid_page_text", "page text must be str")
        total_chars += len(text)
    if total_chars > MAX_TEXT_CHARS:
        raise LiteParseShadowError(
            "text_limit_exceeded", f"total text exceeds {MAX_TEXT_CHARS} chars"
        )

    seen_block_ids: set[str] = set()
    blocks_per_page: dict[int, int] = {}
    table_cells = 0

    for block in blocks:
        if not isinstance(block, SpatialSpanBlock):
            raise LiteParseShadowError("invalid_block", "expected SpatialSpanBlock")
        if block.block_id in seen_block_ids:
            raise LiteParseShadowError(
                "duplicate_block_id", f"duplicate block_id {block.block_id!r}"
            )
        seen_block_ids.add(block.block_id)

        if block.page_number not in frame_by_page:
            raise LiteParseShadowError(
                "unknown_page_number",
                f"block references unknown page {block.page_number}",
            )
        frame = frame_by_page[block.page_number]
        blocks_per_page[block.page_number] = (
            blocks_per_page.get(block.page_number, 0) + 1
        )
        if blocks_per_page[block.page_number] > MAX_BLOCKS_PER_PAGE:
            raise LiteParseShadowError(
                "block_limit_exceeded",
                f"page {block.page_number} exceeds {MAX_BLOCKS_PER_PAGE} blocks",
            )

        if (
            block.bbox.x_pt + block.bbox.width_pt
            > frame.width_pt + PAGE_BOUND_TOLERANCE_PT
            or block.bbox.y_pt + block.bbox.height_pt
            > frame.height_pt + PAGE_BOUND_TOLERANCE_PT
        ):
            raise LiteParseShadowError(
                "out_of_page_geometry",
                f"block {block.block_id!r} exceeds page {block.page_number} bounds",
            )

        page_text = page_texts.get(block.page_number)
        if page_text is None:
            raise LiteParseShadowError(
                "missing_page_text",
                f"missing page_texts entry for page {block.page_number}",
            )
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

        if block.kind == "table_cell":
            table_cells += 1
            if table_cells > MAX_TABLE_CELLS:
                raise LiteParseShadowError(
                    "table_cell_limit_exceeded",
                    f"table_cell count exceeds {MAX_TABLE_CELLS}",
                )

    return ShadowExtractionEnvelope(
        schema=CONTRACT_SCHEMA,
        authority_status=AUTHORITY_STATUS,
        source_sha256=digest,
        backend=config.backend,
        page_count=len(frame_by_page),
        block_count=len(blocks),
        table_cell_count=table_cells,
        blocks=tuple(blocks),
    )


def evaluate_dual_backend_discrepancy(
    baseline: ShadowExtractionEnvelope,
    candidate: ShadowExtractionEnvelope,
) -> DiscrepancyGateResult:
    """Compare candidate backend output against the Tesseract baseline (#2001).

    Fails closed when source digests differ or when a candidate backend drops
    structured table cells present in the baseline (e.g., OCRia-nano-1 emitting
    0 table blocks vs. Tesseract recovering 12/12 cells).
    """
    if baseline.source_sha256 != candidate.source_sha256:
        raise LiteParseShadowError(
            "source_digest_mismatch",
            "cannot compare envelopes from different source_sha256 documents",
        )
    if (
        baseline.table_cell_count > 0
        and candidate.table_cell_count < baseline.table_cell_count
    ):
        return DiscrepancyGateResult(
            passed=False,
            reason_code="table_block_regression",
            baseline_backend=baseline.backend,
            candidate_backend=candidate.backend,
            baseline_table_cells=baseline.table_cell_count,
            candidate_table_cells=candidate.table_cell_count,
            baseline_blocks=baseline.block_count,
            candidate_blocks=candidate.block_count,
        )
    if baseline.block_count > 0 and candidate.block_count == 0:
        return DiscrepancyGateResult(
            passed=False,
            reason_code="empty_candidate_output",
            baseline_backend=baseline.backend,
            candidate_backend=candidate.backend,
            baseline_table_cells=baseline.table_cell_count,
            candidate_table_cells=candidate.table_cell_count,
            baseline_blocks=baseline.block_count,
            candidate_blocks=candidate.block_count,
        )
    return DiscrepancyGateResult(
        passed=True,
        reason_code="parity_ok",
        baseline_backend=baseline.backend,
        candidate_backend=candidate.backend,
        baseline_table_cells=baseline.table_cell_count,
        candidate_table_cells=candidate.table_cell_count,
        baseline_blocks=baseline.block_count,
        candidate_blocks=candidate.block_count,
    )
