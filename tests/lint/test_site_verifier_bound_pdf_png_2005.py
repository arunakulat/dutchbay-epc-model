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
