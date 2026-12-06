"""Bound PDF snapshot and strict PNG structural screening regressions for #2005."""

from __future__ import annotations

import hashlib
import importlib.util
import struct
import sys
import zlib
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
VERIFIER_PATH = (
    REPO_ROOT
    / "docs"
    / "research"
    / "envision14_wariyapola_2026_11_24"
    / "tools"
    / "verify_public_package.py"
)


def _load_verifier() -> Any:
    spec = importlib.util.spec_from_file_location(
        "verify_public_package_2005", VERIFIER_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    prev_dont_write_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = prev_dont_write_bytecode
    return module


def _chunk(ctype: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)


def _make_valid_png(
    *,
    width: int = 2,
    height: int = 2,
    extra_chunks: list[tuple[bytes, bytes]] | None = None,
    trailing: bytes = b"",
    corrupt_crc: bool = False,
    raw_scanlines: bytes | None = None,
) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    scanlines = (
        raw_scanlines
        if raw_scanlines is not None
        else b"".join(b"\x00" + b"\x01\x02\x03\x04" * width for _ in range(height))
    )
    idat = zlib.compress(scanlines)
    parts = [b"\x89PNG\r\n\x1a\n", _chunk(b"IHDR", ihdr)]
    for ct, pl in extra_chunks or []:
        parts.append(_chunk(ct, pl))
    idat_chunk = _chunk(b"IDAT", idat)
    if corrupt_crc:
        idat_chunk = idat_chunk[:-1] + bytes([idat_chunk[-1] ^ 0xFF])
    parts.append(idat_chunk)
    parts.append(_chunk(b"IEND", b""))
    return b"".join(parts) + trailing


def test_tracked_site_package_passes_bound_pdf_and_strict_png() -> None:
    mod = _load_verifier()
    result = mod.verify()
    assert result["status"] == "PASS_SAFE_INVENTORY_AND_R3_SCREENING"
    assert result["derived_pngs"] == 2
    assert result["F5_hold"] is True


def test_verify_png_bytes_accepts_valid_synthetic_png_with_digest() -> None:
    mod = _load_verifier()
    png = _make_valid_png(
        extra_chunks=[
            (b"tEXt", b"Software\x00Matplotlib version3.11.1, https://matplotlib.org/")
        ]
    )
    digest = hashlib.sha256(png).hexdigest()
    info = mod.verify_png_bytes(png, expected_sha256=digest)
    assert info["width"] == 2
    assert info["height"] == 2
    assert info["decoded_bytes"] == 2 * (1 + 2 * 4)


def test_verify_png_bytes_rejects_signature_only_malformed_remainder() -> None:
    mod = _load_verifier()
    with pytest.raises(ValueError, match="truncated PNG chunk"):
        mod.verify_png_bytes(b"\x89PNG\r\n\x1a\nnot-valid-chunks")


def test_verify_png_bytes_rejects_bad_crc() -> None:
    mod = _load_verifier()
    with pytest.raises(ValueError, match="CRC mismatch"):
        mod.verify_png_bytes(_make_valid_png(corrupt_crc=True))


def test_verify_png_bytes_rejects_trailing_bytes_after_iend() -> None:
    mod = _load_verifier()
    with pytest.raises(ValueError, match="trailing bytes"):
        mod.verify_png_bytes(_make_valid_png(trailing=b"EXTRA"))


@pytest.mark.parametrize(
    "bad_chunk",
    [
        (b"eXIf", b"Exif\x00\x00"),
        (b"iTXt", b"Comment\x00\x00\x00\x00\x00secret"),
        (b"tEXt", b"Author\x00someone"),
        (b"tEXt", b"Software\x00/Users/aruna/secret"),
    ],
)
def test_verify_png_bytes_rejects_disallowed_metadata_chunks(
    bad_chunk: tuple[bytes, bytes],
) -> None:
    mod = _load_verifier()
    with pytest.raises(ValueError):
        mod.verify_png_bytes(_make_valid_png(extra_chunks=[bad_chunk]))


def test_verify_png_bytes_rejects_scanline_dimension_mismatch() -> None:
    mod = _load_verifier()
    with pytest.raises(ValueError, match="disagrees with IHDR dimensions"):
        mod.verify_png_bytes(
            _make_valid_png(width=2, height=2, raw_scanlines=b"\x00\x01")
        )


def test_verify_png_bytes_rejects_digest_mismatch() -> None:
    mod = _load_verifier()
    png = _make_valid_png()
    with pytest.raises(ValueError, match="PNG SHA256 digest mismatch"):
        mod.verify_png_bytes(png, expected_sha256="0" * 64)


def test_sibling_bound_pdf_profile_rejects_appended_trailing_bytes() -> None:
    mod = _load_verifier()
    pdf_path = (
        REPO_ROOT
        / "docs"
        / "research"
        / "envision14_wariyapola_2026_11_24"
        / "report"
        / "DBPL_Envision14_Wariyapola_SourceSafe_R3_P05.pdf"
    )
    tampered = pdf_path.read_bytes() + b"\n%trailing-payload\n"
    tampered_sha = hashlib.sha256(tampered).hexdigest()
    profile = mod._load_sibling_pdf_profile()
    with pytest.raises(ValueError):
        profile.verify_bound_generated_pdf(tampered, tampered_sha)


def test_inventory_ignores_allowlisted_tool_bytecode_only() -> None:
    mod = _load_verifier()
    assert mod._is_allowlisted_tool_bytecode(
        Path("tools/__pycache__/reproduce_grid_screening.cpython-312.pyc")
    )
    assert not mod._is_allowlisted_tool_bytecode(
        Path("tools/__pycache__/unlisted_script.cpython-312.pyc")
    )
    assert not mod._is_allowlisted_tool_bytecode(
        Path("tools/__pycache__/reproduce_grid_screening.bin")
    )
    assert not mod._is_allowlisted_tool_bytecode(
        Path("evidence/__pycache__/reproduce_grid_screening.cpython-312.pyc")
    )


@pytest.mark.parametrize("filter_code", range(5))
def test_png_accepts_each_defined_scanline_filter_code(filter_code: int) -> None:
    """Each 2×2 RGBA row has its own filter byte; valid filters are 0–4."""
    mod = _load_verifier()
    row = bytes([filter_code]) + bytes([1, 2, 3, 255] * 2)
    png = _make_valid_png(raw_scanlines=row * 2)
    assert mod.verify_png_bytes(png)["decoded_bytes"] == len(row) * 2


@pytest.mark.parametrize("filter_code", [5, 6, 255])
@pytest.mark.parametrize("bad_row", [0, 1])
def test_png_refuses_crc_valid_invalid_scanline_filter(
    filter_code: int, bad_row: int
) -> None:
    """#2131: invalid filters in any row cannot pass merely by matching length."""
    mod = _load_verifier()
    row = bytes([0]) + bytes([1, 2, 3, 255] * 2)
    bad = bytes([filter_code]) + row[1:]
    scanlines = (bad + row) if bad_row == 0 else (row + bad)
    with pytest.raises(ValueError, match="scanline filter"):
        mod.verify_png_bytes(_make_valid_png(raw_scanlines=scanlines))


@pytest.mark.parametrize(
    "color_type,bit_depth",
    [(3, 8), (2, 1), (2, 4), (4, 1), (6, 2), (6, 4), (6, 16 + 1)],
)
def test_png_refuses_unverifiable_ihdr_mode(color_type: int, bit_depth: int) -> None:
    """Malformed but fully CRC-correct IHDR cannot be admitted.

    The scanline is sized for the declared mode, so the only defect left is the
    unsupported IHDR itself; a length mismatch cannot satisfy this test (A2132-01).
    """
    mod = _load_verifier()
    samples_per_pixel = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    row_bytes = -(-samples_per_pixel * bit_depth // 8)
    original = _make_valid_png(
        width=1, height=1, raw_scanlines=b"\x00" + b"\x01" * row_bytes
    )
    replacement = _chunk(
        b"IHDR",
        struct.pack(">IIBBBBB", 1, 1, bit_depth, color_type, 0, 0, 0),
    )
    with pytest.raises(ValueError, match="unsupported or invalid PNG IHDR parameters"):
        mod.verify_png_bytes(original[:8] + replacement + original[33:])


@pytest.mark.parametrize(
    "color_type,bit_depth,pixel_count",
    [(0, 1, 1), (0, 16, 2), (2, 8, 3), (4, 8, 2), (6, 8, 4), (6, 16, 8)],
)
def test_png_supported_ihdr_modes_remain_decodable(
    color_type: int, bit_depth: int, pixel_count: int
) -> None:
    """Conservative parser still admits its explicitly supported color modes."""
    mod = _load_verifier()
    original = _make_valid_png(
        width=1, height=1, raw_scanlines=b"\x00" + b"\x01" * pixel_count
    )
    replacement = _chunk(
        b"IHDR",
        struct.pack(">IIBBBBB", 1, 1, bit_depth, color_type, 0, 0, 0),
    )
    assert (
        mod.verify_png_bytes(original[:8] + replacement + original[33:])["width"] == 1
    )


def test_png_rejects_interleaved_idat_and_late_physical_resolution() -> None:
    """PNG IDAT stream must be contiguous; pHYs must be ahead of image data."""
    mod = _load_verifier()
    original = _make_valid_png(width=1, height=1, raw_scanlines=b"\x00\x01\x02\x03\xff")
    # Independently rebuild CRC-correct structure with two separated IDAT chunks.
    header = original[:33]
    packed = zlib.compress(b"\x00\x01\x02\x03\xff")
    idat_first = _chunk(b"IDAT", packed[:5])
    idat_rest = _chunk(b"IDAT", packed[5:])
    software = _chunk(b"tEXt", b"Software\x00Matplotlib test")
    end = _chunk(b"IEND", b"")
    with pytest.raises(ValueError, match="nonconsecutive"):
        mod.verify_png_bytes(header + idat_first + software + idat_rest + end)
    resolution = _chunk(b"pHYs", struct.pack(">IIB", 1000, 1000, 1))
    with pytest.raises(ValueError, match="must precede IDAT"):
        mod.verify_png_bytes(header + idat_first + idat_rest + resolution + end)
    # The same IDAT fragments are valid when adjacent.
    assert mod.verify_png_bytes(header + idat_first + idat_rest + end)["width"] == 1
