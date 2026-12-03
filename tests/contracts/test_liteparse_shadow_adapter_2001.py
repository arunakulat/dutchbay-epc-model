"""Negative-control and contract tests for LP05/LP06 LiteParse shadow adapter (#2001)."""

from __future__ import annotations

import hashlib

import pytest

from analytics.contracts.liteparse_shadow_adapter import (
    AUTHORITY_STATUS,
    CONTRACT_SCHEMA,
    DEFAULT_ENABLED,
    OCRIA_COMMERCIAL_LICENCE_GATED,
    BoundingBox,
    LiteParseShadowConfig,
    LiteParseShadowError,
    PageFrame,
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
        BoundingBox(x_pt=True, y_pt=0.0, width_pt=10.0, height_pt=10.0)  # type: ignore[arg-type]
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
    assert same_gate.reason_code == "parity_ok"
