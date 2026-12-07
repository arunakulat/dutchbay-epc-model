"""CI-collected selective OCR provenance and synthetic coverage controls (#2133)."""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
from typing import Any

import pymupdf
import pytest

TOOLS_DIR = (
    Path(__file__).resolve().parents[2]
    / "docs/research/envision14_wariyapola_2026_11_24/tools"
)


@pytest.fixture
def verifier(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(TOOLS_DIR))
    spec = importlib.util.spec_from_file_location(
        "validate_selective_eia_ocr_2133", TOOLS_DIR / "validate_selective_eia_ocr.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("bad", [True, False, 1.0, 1.5, "1", None, 0, 293])
def test_invalid_page_id_refused_before_pdf_open(
    verifier: Any, tmp_path: Path, bad: object
) -> None:
    with pytest.raises(ValueError, match="98 unique integer PDF pages"):
        verifier.verify(
            tmp_path / "absent.pdf", tmp_path / "absent_ocr.pdf", [bad, *range(2, 99)]
        )


@pytest.mark.parametrize(
    "selection", [tuple(range(1, 99)), list(range(1, 98)), [1, *range(1, 98)]]
)
def test_invalid_selection_refused_before_pdf_open(
    verifier: Any, tmp_path: Path, selection: object
) -> None:
    with pytest.raises(ValueError, match="98 unique integer PDF pages"):
        verifier.verify(tmp_path / "absent.pdf", tmp_path / "absent_ocr.pdf", selection)


def _synthetic_pdf(
    path: Path, *, improved: bool = False, drift: bool = False, pages: int = 292
) -> None:
    with pymupdf.open() as pdf:  # type: ignore[no-untyped-call]
        for n in range(1, pages + 1):
            page = pdf.new_page()
            if improved and n <= 93:
                page.insert_text(
                    (35, 35),
                    "Invented synthetic coverage regression; no source evidence.\n" * 4,
                )
            if drift and n == 99:
                page.insert_text((35, 35), "Invented untargeted change")
        pdf.save(path)


@pytest.mark.parametrize(
    "mode,error",
    [
        ("valid", None),
        ("short", "page count"),
        ("drift", "frozen 93/5/194 reference"),
        ("unchanged", "No meaningful new text"),
    ],
)
def test_synthetic_ocr_coverage_and_source_nonmutation(
    verifier: Any, tmp_path: Path, mode: str, error: str | None
) -> None:
    source, ocr = tmp_path / "invented_source.pdf", tmp_path / "invented_ocr.pdf"
    _synthetic_pdf(source, improved=mode == "unchanged")
    _synthetic_pdf(
        ocr, improved=True, drift=mode == "drift", pages=291 if mode == "short" else 292
    )
    digests = [hashlib.sha256(p.read_bytes()).hexdigest() for p in (source, ocr)]
    if error:
        with pytest.raises(ValueError, match=error):
            verifier.verify(source, ocr, list(range(1, 99)))
    else:
        result = verifier.verify(source, ocr, list(range(1, 99)))
        assert result["status"] == "PRIVATE_SOURCE_QC_ONLY"
        assert result["source_annex_pages"] == 292
        assert result["selected_pages"] == 98
        assert result["pages_with_substantial_text"] == 93
        assert result["weak_page_count"] == 5
        assert result["untargeted_pages_retained"] == 194
        assert result["pages_with_more_than_20_new_characters"] == 93
        assert result["reference_match_enforced"] is True
    assert [
        hashlib.sha256(p.read_bytes()).hexdigest() for p in (source, ocr)
    ] == digests
