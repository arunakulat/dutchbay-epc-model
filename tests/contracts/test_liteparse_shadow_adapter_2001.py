"""Negative-control and contract tests for LP05/LP06 LiteParse shadow adapter (#2001)."""

from __future__ import annotations

import ast
import hashlib
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import replace
from itertools import repeat
from pathlib import Path
from typing import Any, cast

import pytest

from analytics.contracts.liteparse_shadow_adapter import (
    AUTHORITY_STATUS,
    CONTRACT_SCHEMA,
    DEFAULT_ENABLED,
    GATE_CHECK_ORDER,
    MAX_BLOCKS_PER_PAGE,
    MAX_PAGES,
    MAX_TABLE_CELLS,
    MAX_TEXT_CHARS,
    MAX_TOTAL_BLOCKS,
    OCRIA_COMMERCIAL_LICENCE_GATED,
    REASON_CODES,
    BoundingBox,
    LiteParseShadowConfig,
    LiteParseShadowError,
    PageFrame,
    ShadowExtractionEnvelope,
    SpatialSpanBlock,
    evaluate_dual_backend_discrepancy,
    validate_shadow_extraction,
)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def test_default_off_licence_gate_and_production_write_refusal() -> None:
    assert DEFAULT_ENABLED is False
    assert OCRIA_COMMERCIAL_LICENCE_GATED is True

    default_cfg = LiteParseShadowConfig()
    assert default_cfg.enabled is False
    assert default_cfg.backend == "tesseract"
    assert default_cfg.allow_production_index_write is False

    with pytest.raises(LiteParseShadowError) as exc_prod:
        LiteParseShadowConfig(enabled=True, allow_production_index_write=True)
    assert exc_prod.value.reason_code == "production_write_prohibited"

    with pytest.raises(LiteParseShadowError) as exc_lic:
        LiteParseShadowConfig(
            enabled=True,
            backend="ocria-nano-1",
            ocria_commercial_licence_cleared=False,
        )
    assert exc_lic.value.reason_code == "ocria_licence_gated"

    with pytest.raises(LiteParseShadowError) as exc_dis:
        validate_shadow_extraction(
            config=default_cfg,
            source_sha256=_sha(b"pdf"),
            page_frames=(PageFrame(page_number=1, width_pt=612.0, height_pt=792.0),),
            page_texts={1: "Tariff LKR 26.00"},
            blocks=(),
        )
    assert exc_dis.value.reason_code == "shadow_adapter_disabled"


def test_valid_shadow_extraction_binds_exact_spans_and_quarantined_authority() -> None:
    cfg = LiteParseShadowConfig(enabled=True, backend="tesseract")
    page_text = "Row1 | DSCR | 1.35"
    blocks = (
        SpatialSpanBlock(
            block_id="p1:b0",
            page_number=1,
            kind="text",
            text="Row1",
            start_offset=0,
            end_offset=4,
            bbox=BoundingBox(x_pt=10.0, y_pt=20.0, width_pt=50.0, height_pt=12.0),
        ),
        SpatialSpanBlock(
            block_id="p1:c0",
            page_number=1,
            kind="table_cell",
            text="1.35",
            start_offset=14,
            end_offset=18,
            bbox=BoundingBox(x_pt=120.0, y_pt=20.0, width_pt=40.0, height_pt=12.0),
            row_index=0,
            col_index=2,
        ),
    )
    env = validate_shadow_extraction(
        config=cfg,
        source_sha256=_sha(b"financial-fixture"),
        page_frames=(PageFrame(page_number=1, width_pt=612.0, height_pt=792.0),),
        page_texts={1: page_text},
        blocks=blocks,
    )
    assert env.schema == CONTRACT_SCHEMA
    assert env.authority_status == AUTHORITY_STATUS
    assert env.page_count == 1
    assert env.block_count == 2
    assert env.table_cell_count == 1


def test_negative_controls_reject_rotated_out_of_bounds_mismatched_and_bool_coords() -> (
    None
):
    cfg = LiteParseShadowConfig(enabled=True, backend="tesseract")
    frame = PageFrame(page_number=1, width_pt=612.0, height_pt=792.0)

    with pytest.raises(LiteParseShadowError) as exc_rot:
        PageFrame(page_number=1, width_pt=612.0, height_pt=792.0, rotation_deg=90)
    assert exc_rot.value.reason_code == "rotated_page_refused"

    with pytest.raises(LiteParseShadowError) as exc_bool:
        BoundingBox(x_pt=True, y_pt=0.0, width_pt=10.0, height_pt=10.0)
    assert exc_bool.value.reason_code == "invalid_geometry"

    with pytest.raises(LiteParseShadowError) as exc_oob:
        validate_shadow_extraction(
            config=cfg,
            source_sha256=_sha(b"pdf"),
            page_frames=(frame,),
            page_texts={1: "hello"},
            blocks=(
                SpatialSpanBlock(
                    block_id="oob:1",
                    page_number=1,
                    kind="text",
                    text="hello",
                    start_offset=0,
                    end_offset=5,
                    bbox=BoundingBox(
                        x_pt=600.0, y_pt=10.0, width_pt=20.0, height_pt=10.0
                    ),
                ),
            ),
        )
    assert exc_oob.value.reason_code == "out_of_page_geometry"

    with pytest.raises(LiteParseShadowError) as exc_mismatch:
        validate_shadow_extraction(
            config=cfg,
            source_sha256=_sha(b"pdf"),
            page_frames=(frame,),
            page_texts={1: "hello world"},
            blocks=(
                SpatialSpanBlock(
                    block_id="tamper:1",
                    page_number=1,
                    kind="text",
                    text="HELLO",
                    start_offset=0,
                    end_offset=5,
                    bbox=BoundingBox(
                        x_pt=10.0, y_pt=10.0, width_pt=20.0, height_pt=10.0
                    ),
                ),
            ),
        )
    assert exc_mismatch.value.reason_code == "span_text_mismatch"


def test_dual_backend_discrepancy_gate_flags_ocria_table_block_regression() -> None:
    digest = _sha(b"mixed-financial-fixture")
    frame = (PageFrame(page_number=1, width_pt=612.0, height_pt=792.0),)
    page_text = "DSCR 1.35 IRR 14.2%"

    tess_env = validate_shadow_extraction(
        config=LiteParseShadowConfig(enabled=True, backend="tesseract"),
        source_sha256=digest,
        page_frames=frame,
        page_texts={1: page_text},
        blocks=(
            SpatialSpanBlock(
                block_id="t:c1",
                page_number=1,
                kind="table_cell",
                text="1.35",
                start_offset=5,
                end_offset=9,
                bbox=BoundingBox(x_pt=10.0, y_pt=10.0, width_pt=30.0, height_pt=10.0),
                row_index=0,
                col_index=1,
            ),
        ),
    )
    ocria_env = validate_shadow_extraction(
        config=LiteParseShadowConfig(
            enabled=True,
            backend="ocria-nano-1",
            ocria_commercial_licence_cleared=True,
        ),
        source_sha256=digest,
        page_frames=frame,
        page_texts={1: page_text},
        blocks=(
            SpatialSpanBlock(
                block_id="o:t1",
                page_number=1,
                kind="text",
                text="1.35",
                start_offset=5,
                end_offset=9,
                bbox=BoundingBox(x_pt=10.0, y_pt=10.0, width_pt=30.0, height_pt=10.0),
            ),
        ),
    )

    gate = evaluate_dual_backend_discrepancy(tess_env, ocria_env)
    assert gate.passed is False
    assert gate.reason_code == "table_block_regression"
    assert gate.baseline_table_cells == 1
    assert gate.candidate_table_cells == 0

    same_gate = evaluate_dual_backend_discrepancy(tess_env, tess_env)
    assert same_gate.passed is True
    assert same_gate.reason_code == "baseline_coverage_preserved"


def _frame(page: int = 1) -> PageFrame:
    return PageFrame(page, 612, 792)


def _block(
    text: str = "A",
    *,
    page: int = 1,
    start: int = 0,
    identifier: str = "b",
    cell: tuple[int, int] | None = None,
) -> SpatialSpanBlock:
    return SpatialSpanBlock(
        identifier,
        page,
        "table_cell" if cell is not None else "text",
        text,
        start,
        start + len(text),
        BoundingBox(10, 10, 10, 10),
        None if cell is None else cell[0],
        None if cell is None else cell[1],
    )


def _env(
    blocks: Iterable[SpatialSpanBlock] = (),
    *,
    frames: Iterable[PageFrame] = (_frame(),),
    texts: Mapping[int, str] | None = None,
    config: LiteParseShadowConfig | None = None,
    digest: str = "a" * 64,
) -> ShadowExtractionEnvelope:
    return validate_shadow_extraction(
        config=LiteParseShadowConfig(enabled=True) if config is None else config,
        source_sha256=digest,
        page_frames=frames,
        page_texts={1: "A B A"} if texts is None else texts,
        blocks=blocks,
    )


def _refuse(reason: str, call: Callable[[], object]) -> None:
    with pytest.raises(LiteParseShadowError) as exc:
        call()
    assert exc.value.reason_code == reason


def _tamper(value: Any, name: str, replacement: object) -> Any:
    object.__setattr__(value, name, replacement)
    return value


class _ChangingIterable:
    def __init__(self, first: tuple[SpatialSpanBlock, ...]) -> None:
        self.first = first
        self.calls = 0

    def __iter__(self) -> Iterator[SpatialSpanBlock]:
        self.calls += 1
        if self.calls != 1:
            yield cast(SpatialSpanBlock, "unvalidated")
        else:
            yield from self.first


class _DuplicateMapping(dict[int, str]):
    def items(self) -> Any:
        return ((1, "A B A"), (1, "A B A"))


class _BrokenIterator:
    def __iter__(self) -> Iterator[SpatialSpanBlock]:
        raise RuntimeError("cannot obtain iterator")


class _BrokenItems(dict[int, str]):
    def items(self) -> Any:
        raise RuntimeError("cannot obtain items")


class _LyingStr(str):
    def __getitem__(self, index: Any) -> Any:
        return "forged"


def test_single_snapshot_and_caller_alias_isolation() -> None:
    frame = _frame()
    cfg = LiteParseShadowConfig(enabled=True)
    block = _block()
    changing = _ChangingIterable((block,))
    result = _env(changing, frames=(f for f in (frame,)), config=cfg)
    assert changing.calls == 1
    assert result.blocks == (block,)
    assert result.page_count == 1
    _tamper(block, "text", "forged")
    _tamper(frame, "width_pt", 0)
    _tamper(cfg, "allow_production_index_write", True)
    assert result.blocks[0].text == "A"
    assert result.page_frames[0].width_pt == 612
    assert not result.config.allow_production_index_write
    assert evaluate_dual_backend_discrepancy(result, result).passed


def test_gate_cell_identity_and_non_whitespace_coverage() -> None:
    original = _env((_block(cell=(0, 0)),))
    swapped = _env(
        (_block("A", start=4, cell=(0, 0)), _block(identifier="unstructured"))
    )
    r = evaluate_dual_backend_discrepancy(original, swapped)
    assert (r.passed, r.reason_code, r.missing_table_cells) == (
        False,
        "table_block_regression",
        1,
    )
    same_count = _env((_block("B", start=2, cell=(4, 9)),))
    assert (
        evaluate_dual_backend_discrepancy(original, same_count).reason_code
        == "table_block_regression"
    )
    whole = _env((_block("A B A"),))
    split = _env(
        (
            _block(identifier="left"),
            _block("B", start=2, identifier="mid"),
            _block("A", start=4, identifier="right"),
        )
    )
    assert evaluate_dual_backend_discrepancy(whole, split).passed
    loss = evaluate_dual_backend_discrepancy(whole, _env((_block(),)))
    assert (loss.passed, loss.reason_code, loss.missing_covered_chars) == (
        False,
        "text_coverage_regression",
        2,
    )
    frames = (_frame(), _frame(2))
    texts = {1: "A", 2: "A"}
    full = _env((_block(), _block(page=2, identifier="p2")), frames=frames, texts=texts)
    partial = _env((_block(),), frames=frames, texts=texts)
    lost_page = evaluate_dual_backend_discrepancy(full, partial)
    assert (lost_page.passed, lost_page.reason_code, lost_page.missing_pages) == (
        False,
        "page_coverage_regression",
        (2,),
    )
    assert (
        evaluate_dual_backend_discrepancy(original, _env()).reason_code
        == "empty_candidate_output"
    )
    assert (
        evaluate_dual_backend_discrepancy(_env(), original).reason_code
        == "empty_baseline_output"
    )
    assert (
        evaluate_dual_backend_discrepancy(_env(), _env()).reason_code
        == "empty_baseline_output"
    )
    assert set(GATE_CHECK_ORDER) == {
        "empty_baseline_output",
        "empty_candidate_output",
        "page_coverage_regression",
        "table_block_regression",
        "text_coverage_regression",
    }


def test_unicode_codepoint_offsets() -> None:
    text = "A😀é"
    assert _env((_block("é", start=2),), texts={1: text}).blocks[0].text == "é"
    _refuse("span_out_of_range", lambda: _env((_block("é", start=3),), texts={1: text}))
    _refuse(
        "span_text_mismatch", lambda: _env((_block("e", start=2),), texts={1: text})
    )
    _refuse(
        "span_out_of_range",
        lambda: _env((_block("e\u0301", start=2),), texts={1: text}),
    )


@pytest.mark.parametrize("key", [True, 1.0])
def test_page_key_exact_type(key: Any) -> None:
    _refuse("invalid_page_key", lambda: _env(texts={key: "A B A"}))


def _capacity_envelope(count: int, *, cells: bool) -> ShadowExtractionEnvelope:
    frames = tuple(_frame(i + 1) for i in range((count + 499) // 500))
    texts = {f.page_number: "A" * 500 for f in frames}
    return _env(
        (
            _block(
                page=i // 500 + 1,
                start=i % 500,
                identifier=f"b{i}",
                cell=(i % 500, 0) if cells else None,
            )
            for i in range(count)
        ),
        frames=frames,
        texts=texts,
    )


def test_registered_error_catalog_has_executed_negative_controls() -> None:
    base = _env((_block(),))
    wrong_backend = _env((_block(),), config=LiteParseShadowConfig(True, "native"))
    other_frame = _env((_block(),), frames=(PageFrame(1, 613, 792),))
    other_text = _env((_block(),), texts={1: "ABC"})
    valid_gate = evaluate_dual_backend_discrepancy(base, base)
    controls: dict[str, Callable[[], object]] = {
        "invalid_config": lambda: _env(config=cast(LiteParseShadowConfig, object())),
        "invalid_bool": lambda: LiteParseShadowConfig(enabled=cast(bool, 1)),
        "unsupported_backend": lambda: LiteParseShadowConfig(
            backend=cast(Any, "other")
        ),
        "production_write_prohibited": lambda: _env(
            config=_tamper(
                LiteParseShadowConfig(True), "allow_production_index_write", True
            )
        ),
        "ocria_licence_gated": lambda: LiteParseShadowConfig(True, "ocria-nano-1"),
        "shadow_adapter_disabled": lambda: _env(config=LiteParseShadowConfig()),
        "invalid_int": lambda: PageFrame(True, 612, 792),
        "int_out_of_range": lambda: PageFrame(10**400, 612, 792),
        "invalid_geometry": lambda: BoundingBox(10**400, 0, 1, 1),
        "invalid_sha256": lambda: _env(digest="Z" * 64),
        "invalid_page_number": lambda: PageFrame(0, 612, 792),
        "invalid_page_frame": lambda: PageFrame(1, 0, 792),
        "rotated_page_refused": lambda: PageFrame(1, 612, 792, 90),
        "invalid_bbox": lambda: BoundingBox(-1, 0, 1, 1),
        "invalid_block_id": lambda: _block(identifier="bad\n"),
        "invalid_block_kind": lambda: replace(_block(), kind=cast(Any, "other")),
        "invalid_block_text": lambda: _block(""),
        "invalid_span_offsets": lambda: replace(_block(), end_offset=2),
        "missing_table_coordinates": lambda: replace(_block(), kind="table_cell"),
        "invalid_table_coordinates": lambda: _block(cell=(-1, 0)),
        "unexpected_table_coordinates": lambda: replace(_block(), row_index=0),
        "invalid_input_container": lambda: _env(blocks=cast(Any, "A")),
        "input_iteration_failed": lambda: _env(blocks=_BrokenIterator()),
        "invalid_page_texts": lambda: _env(texts=cast(Any, [(1, "A")])),
        "invalid_page_key": lambda: _env(texts={True: "A"}),
        "invalid_page_text": lambda: _env(texts={1: _LyingStr("A")}),
        "page_count_out_of_bounds": lambda: _env(frames=()),
        "duplicate_page_frame": lambda: _env(frames=(_frame(), _frame())),
        "duplicate_page_text": lambda: _env(texts=_DuplicateMapping()),
        "unknown_page_text": lambda: _env(texts={1: "A", 2: "B"}),
        "missing_page_text": lambda: _env(texts={}),
        "text_limit_exceeded": lambda: _env(texts={1: "A" * (MAX_TEXT_CHARS + 1)}),
        "invalid_block": lambda: _env((cast(SpatialSpanBlock, "forged"),)),
        "duplicate_block_id": lambda: _env((_block(), _block("B", start=2))),
        "unknown_page_number": lambda: _env((_block(page=2),)),
        "block_limit_exceeded": lambda: _env(repeat(_block(), MAX_TOTAL_BLOCKS + 1)),
        "out_of_page_geometry": lambda: _env(
            (replace(_block(), bbox=BoundingBox(612.2, 0, 0.1, 1)),)
        ),
        "span_out_of_range": lambda: _env((_block(start=5),)),
        "span_text_mismatch": lambda: _env((_block("Z"),)),
        "duplicate_span": lambda: _env((_block(), _block(identifier="other"))),
        "duplicate_table_cell": lambda: _env(
            (_block(cell=(0, 0)), _block("B", start=2, identifier="other", cell=(0, 0)))
        ),
        "table_cell_limit_exceeded": lambda: _capacity_envelope(
            MAX_TABLE_CELLS + 1, cells=True
        ),
        "invalid_envelope": lambda: evaluate_dual_backend_discrepancy(
            cast(ShadowExtractionEnvelope, object()), base
        ),
        "invalid_envelope_schema": lambda: replace(base, schema="FORGED"),
        "invalid_authority_status": lambda: replace(
            base, authority_status="production"
        ),
        "source_digest_mismatch": lambda: evaluate_dual_backend_discrepancy(
            base, _env((_block(),), digest="b" * 64)
        ),
        "baseline_backend_not_tesseract": lambda: evaluate_dual_backend_discrepancy(
            wrong_backend, base
        ),
        "page_frame_mismatch": lambda: evaluate_dual_backend_discrepancy(
            base, other_frame
        ),
        "page_text_mismatch": lambda: evaluate_dual_backend_discrepancy(
            base, other_text
        ),
        "invalid_gate_result": lambda: replace(valid_gate, passed=False),
    }
    assert controls.keys() == REASON_CODES
    for reason, call in controls.items():
        _refuse(reason, call)


def test_resource_caps_exact_boundaries_and_bounded_consumption() -> None:
    assert (
        MAX_PAGES,
        MAX_BLOCKS_PER_PAGE,
        MAX_TABLE_CELLS,
        MAX_TEXT_CHARS,
        MAX_TOTAL_BLOCKS,
    ) == (20, 500, 1000, 200_000, 10_000)
    frames = tuple(_frame(i + 1) for i in range(20))
    texts = {i + 1: "" for i in range(20)}
    assert _env(frames=frames, texts=texts).page_count == 20
    _refuse("page_count_out_of_bounds", lambda: _env(frames=(*frames, _frame(21))))
    _refuse(
        "page_count_out_of_bounds", lambda: _env(texts={i + 1: "" for i in range(21)})
    )
    assert len(_env(texts={1: "A" * 200_000}).page_texts[0][1]) == 200_000
    _refuse("text_limit_exceeded", lambda: _env(texts={1: "A" * 200_001}))
    assert _capacity_envelope(10_000, cells=False).block_count == 10_000
    assert _capacity_envelope(1000, cells=True).table_cell_count == 1000
    _refuse("table_cell_limit_exceeded", lambda: _capacity_envelope(1001, cells=True))
    blocks = tuple(_block(identifier=f"b{i}", start=i) for i in range(501))
    assert _env(blocks[:500], texts={1: "A" * 501}).block_count == 500
    _refuse("block_limit_exceeded", lambda: _env(blocks, texts={1: "A" * 501}))
    pulled = 0

    def endless() -> Iterator[SpatialSpanBlock]:
        nonlocal pulled
        while True:
            pulled += 1
            if pulled > 10_001:
                pytest.fail("iterator consumed beyond contractual bound")
            yield _block()

    _refuse("block_limit_exceeded", lambda: _env(endless()))
    assert pulled == 10_001


@pytest.mark.parametrize(
    "value", [float("nan"), float("inf"), float("-inf"), 10**400, True]
)
def test_nonfinite_and_oversized_geometry(value: float) -> None:
    _refuse("invalid_geometry", lambda: PageFrame(1, value, 792))
    _refuse("invalid_geometry", lambda: BoundingBox(value, 0, 1, 1))


def test_tamper_and_geometry_controls() -> None:
    base = _env((_block(),))
    _refuse(
        "invalid_envelope",
        lambda: evaluate_dual_backend_discrepancy(
            object.__new__(ShadowExtractionEnvelope), base
        ),
    )
    _refuse(
        "span_text_mismatch",
        lambda: evaluate_dual_backend_discrepancy(
            _tamper(base, "blocks", (_block("Z"),)), base
        ),
    )
    base = _env((_block(),))
    _refuse(
        "invalid_authority_status",
        lambda: evaluate_dual_backend_discrepancy(
            _tamper(base, "authority_status", "production"), base
        ),
    )
    base = _env((_block(),))
    _refuse(
        "production_write_prohibited",
        lambda: evaluate_dual_backend_discrepancy(
            _tamper(
                base,
                "config",
                _tamper(base.config, "allow_production_index_write", True),
            ),
            base,
        ),
    )
    _refuse("input_iteration_failed", lambda: _env(texts=_BrokenItems()))
    edge = replace(_block(), bbox=BoundingBox(611.9, 10, 0.6, 1))
    assert _env((edge,)).block_count == 1
    _refuse(
        "out_of_page_geometry",
        lambda: _env((replace(edge, bbox=BoundingBox(611.9, 10, 0.61, 1)),)),
    )
    _refuse(
        "out_of_page_geometry",
        lambda: _env((replace(edge, bbox=BoundingBox(612.0, 10, 0.1, 1)),)),
    )
    _refuse("invalid_sha256", lambda: _env(digest="a" * 64 + "\n"))
    _refuse("invalid_geometry", lambda: BoundingBox(100_001, 0, 1, 1))


def test_module_file_has_only_standard_library_imports() -> None:
    source = Path(sys.modules[ShadowExtractionEnvelope.__module__].__file__ or "")
    imports: set[str] = set()
    for node in ast.walk(ast.parse(source.read_text())):
        if isinstance(node, ast.Import):
            imports.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imports.add((node.module or "").split(".")[0])
    assert imports <= sys.stdlib_module_names


@pytest.mark.parametrize("phase", ["iter", "resume"])
def test_yield_snapshot_config_precedes_frame_callbacks(phase: str) -> None:
    config = LiteParseShadowConfig(True, "tesseract")

    class Frames:
        def __iter__(self) -> Iterator[PageFrame]:
            if phase == "iter":
                _tamper(config, "backend", "native")
                return iter((_frame(),))

            def values() -> Iterator[PageFrame]:
                yield _frame()
                _tamper(config, "backend", "native")

            return values()

    result = _env(frames=Frames(), config=config)
    assert result.config.backend == "tesseract"
    assert config.backend == "native"
    assert result.config is not config


@pytest.mark.parametrize("phase", ["frames", "texts", "blocks"])
def test_yield_snapshot_frame_geometry_cannot_expand(phase: str) -> None:
    frame = PageFrame(1, 80, 792)
    outside = replace(_block(), bbox=BoundingBox(90, 10, 5, 5))

    def frames() -> Iterator[PageFrame]:
        yield frame
        if phase == "frames":
            _tamper(frame, "width_pt", 612)

    class Texts(dict[int, str]):
        def items(self) -> Any:
            if phase == "texts":
                _tamper(frame, "width_pt", 612)
            return super().items()

    def blocks() -> Iterator[SpatialSpanBlock]:
        if phase == "blocks":
            _tamper(frame, "width_pt", 612)
        yield outside

    _refuse(
        "out_of_page_geometry",
        lambda: _env(blocks(), frames=frames(), texts=Texts({1: "A"})),
    )


def test_yield_snapshot_reused_frame_alias_is_independent() -> None:
    frame = PageFrame(1, 80, 792)

    def frames() -> Iterator[PageFrame]:
        yield frame
        _tamper(frame, "page_number", 2)
        _tamper(frame, "width_pt", 90)
        yield frame

    result = _env(frames=frames(), texts={1: "", 2: ""})
    assert [(f.page_number, f.width_pt) for f in result.page_frames] == [
        (1, 80),
        (2, 90),
    ]
    assert result.page_frames[0] is not result.page_frames[1]


def test_yield_snapshot_reused_block_and_nested_bbox_are_independent() -> None:
    block = _block(identifier="first", cell=(0, 0))
    box = block.bbox

    def blocks() -> Iterator[SpatialSpanBlock]:
        yield block
        _tamper(block, "block_id", "second")
        _tamper(block, "text", "B")
        _tamper(block, "start_offset", 2)
        _tamper(block, "end_offset", 3)
        _tamper(block, "col_index", 1)
        _tamper(box, "x_pt", 40)
        yield block
        _tamper(box, "x_pt", 60)

    result = _env(blocks())
    assert [
        (b.block_id, b.text, b.start_offset, b.col_index, b.bbox.x_pt)
        for b in result.blocks
    ] == [("first", "A", 0, 0, 10), ("second", "B", 2, 1, 40)]
    assert result.blocks[0].bbox is not result.blocks[1].bbox
    assert result.blocks[0].bbox is not box


@pytest.mark.parametrize("target", ["frame", "block", "bbox"])
def test_yield_snapshot_invalid_first_value_cannot_be_repaired(target: str) -> None:
    frame = _frame()
    block = _block()
    resumed = False

    def frames() -> Iterator[PageFrame]:
        nonlocal resumed
        if target == "frame":
            _tamper(frame, "width_pt", 0)
        yield frame
        if target == "frame":
            resumed = True
            _tamper(frame, "width_pt", 612)

    def blocks() -> Iterator[SpatialSpanBlock]:
        nonlocal resumed
        if target == "block":
            _tamper(block, "text", "")
        elif target == "bbox":
            _tamper(block.bbox, "width_pt", 0)
        yield block
        resumed = True
        _tamper(block, "text", "A")
        _tamper(block.bbox, "width_pt", 10)

    reason = {
        "frame": "invalid_page_frame",
        "block": "invalid_block_text",
        "bbox": "invalid_bbox",
    }[target]
    _refuse(reason, lambda: _env(blocks(), frames=frames()))
    assert not resumed


def test_yield_snapshot_later_block_cannot_rewrite_earlier_bbox() -> None:
    first = _block(identifier="first")
    second = _block("B", start=2, identifier="second")

    def blocks() -> Iterator[SpatialSpanBlock]:
        yield first
        _tamper(first.bbox, "x_pt", 900)
        _tamper(first, "text", "Z")
        yield second

    result = _env(blocks())
    assert result.blocks[0].text == "A"
    assert result.blocks[0].bbox.x_pt == 10
    assert result.blocks[1] == second
    assert evaluate_dual_backend_discrepancy(result, result).passed
