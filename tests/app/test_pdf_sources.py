"""A printed report opens only its own files, its inline data and the web fonts."""

from __future__ import annotations

import ast
import base64
import urllib.request
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import app.reports.assembly_provenance as assembly
import app.reports.renderer as renderer
import app.reports.synthetic_qsts_finance_report as qsts
from app.reports.dbpl.fonts import FONT_DIR
from app.reports.dbpl.print_core import render_dbpl_pdf
from app.reports.pdf_sources import REPO_ROOT, PdfSourceError, pdf_sources

pytest.importorskip("weasyprint")
fitz = pytest.importorskip("pymupdf")

SECRET = "words that belong to another file"
PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5E"
    "rkJggg=="
)


def _inline_svg(address: str) -> str:
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' width='9' height='9'>"
        f"<image href='{address}' width='9' height='9'/></svg>"
    )
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


#: Every way in which a document can name a file or an address.
WAYS: dict[str, Callable[[str], str]] = {
    "picture": lambda a: f"<img src='{a}'>",
    "attachment link": lambda a: f"<a rel=attachment href='{a}'>x</a>",
    "attachment in the head": lambda a: f"<link rel=attachment href='{a}'>x",
    "style sheet": lambda a: f"<link rel=stylesheet href='{a}'>x",
    "style import": lambda a: f"<style>@import url('{a}');</style>x",
    "background": lambda a: f"<p style=\"background: url('{a}')\">x</p>",
    "font": lambda a: (
        f"<style>@font-face {{font-family: Zed; src: url('{a}')}} p {{font-family: Zed}}"
        "</style><p>x</p>"
    ),
    "picture in a picture": lambda a: f"<img src='{_inline_svg(a)}'>",
    "object": lambda a: f"<object data='{a}'></object>",
}


def _report(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], bytes]:
    """The printer of the web service's report, given the finished document."""

    def show(html: str) -> bytes:
        monkeypatch.setattr(renderer, "render_report_html", lambda _: html)
        context: Any = SimpleNamespace(assembly_provenance=None)
        return renderer.render_report_pdf(context)

    return show


@pytest.fixture(params=["house style", "web report", "grid report"])
def show(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str], bytes]:
    """The three places that print a report."""
    return {
        "house style": lambda html: render_dbpl_pdf(html).pdf,
        "web report": _report(monkeypatch),
        "grid report": lambda html: qsts._render_pdf_weasyprint(html)[0],
    }[request.param]


@pytest.fixture()
def no_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    def connect(*_: Any, **__: Any) -> None:
        raise AssertionError("a connection was made")

    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", connect)
    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", connect)
    monkeypatch.setattr(urllib.request.FTPHandler, "ftp_open", connect)


@pytest.mark.parametrize("way", WAYS)
def test_another_file_is_refused(
    way: str, show: Callable[[str], bytes], tmp_path: Path
) -> None:
    other = tmp_path / "other.txt"
    other.write_text(SECRET, encoding="utf-8")
    with pytest.raises(PdfSourceError) as caught:
        show(WAYS[way](other.as_uri()))
    assert str(tmp_path) not in str(caught.value)


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize(
    "address",
    [
        "http://127.0.0.1:9/x",
        "https://example.org/x",
        "ftp://127.0.0.1/x",
        "file://elsewhere/x",
        "https://fonts.googleapis.com/x",
    ],
)
def test_a_web_address_is_refused_without_a_connection(
    way: str, address: str, show: Callable[[str], bytes], no_connection: None
) -> None:
    with pytest.raises(PdfSourceError):
        show(WAYS[way](address))


def test_a_style_given_by_the_caller_has_the_same_limits(tmp_path: Path) -> None:
    other = tmp_path / "other.css"
    other.write_text("p {color: red}", encoding="utf-8")
    with pytest.raises(PdfSourceError):
        render_dbpl_pdf("<p>x</p>", extra_css=f"@import url('{other.as_uri()}');")


def _pictures(pdf: bytes) -> int:
    with fitz.open(stream=pdf) as document:
        return sum(len(page.get_images()) for page in document)


def test_the_reports_own_pictures_are_printed(tmp_path: Path) -> None:
    own = tmp_path / "own charts"
    (own / "more").mkdir(parents=True)
    for place in (own / "a b.png", own / "more" / "c.png"):
        place.write_bytes(PIXEL)
    base = str(own) + "/"
    assert _pictures(render_dbpl_pdf("<img src='a b.png'>", base_url=base).pdf) == 1
    assert _pictures(render_dbpl_pdf("<img src='more/c.png'>", base_url=base).pdf) == 1


def test_inline_pictures_are_printed(show: Callable[[str], bytes]) -> None:
    inline = "data:image/png;base64," + base64.b64encode(PIXEL).decode()
    assert _pictures(show(f"<img src='{inline}'>")) == 1


def test_a_missing_picture_stops_the_report(tmp_path: Path) -> None:
    with pytest.raises(PdfSourceError, match="missing"):
        render_dbpl_pdf("<img src='gone.png'>", base_url=str(tmp_path) + "/")


def test_no_path_leads_out_of_the_reports_folder(tmp_path: Path) -> None:
    own = tmp_path / "own"
    own.mkdir()
    (tmp_path / "own-not").mkdir()
    for place in (tmp_path / "x.png", tmp_path / "own-not" / "x.png"):
        place.write_bytes(PIXEL)
    (own / "link.png").symlink_to(tmp_path / "x.png")
    (own / "folder").symlink_to(tmp_path / "own-not")
    for name in (
        "link.png",
        "folder/x.png",
        "../x.png",
        "%2e%2e/x.png",
        "../own-not/x.png",
    ):
        with pytest.raises(PdfSourceError, match="outside"):
            render_dbpl_pdf(f"<img src='{name}'>", base_url=str(own) + "/")


@pytest.mark.parametrize(
    "folder", [REPO_ROOT, REPO_ROOT.parent, Path("/"), Path.home(), Path("/none")]
)
def test_a_folder_that_holds_more_than_the_report_is_refused(folder: Path) -> None:
    with pytest.raises(PdfSourceError, match="folder"), pdf_sources(folder):
        raise AssertionError("the folder was accepted")


def test_web_fonts_come_from_the_two_font_hosts_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened = []

    def answer(_: Any, request: urllib.request.Request) -> Any:
        opened.append(request.full_url)
        raise OSError("no network")

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", answer)
    sheet = "<style>@import url('https://fonts.googleapis.com/css2?family=Z');</style>x"
    with pdf_sources(allow_web_fonts=True) as fetcher:
        from weasyprint import HTML

        assert HTML(string=sheet, url_fetcher=fetcher).write_pdf()[:5] == b"%PDF-"
    assert opened == ["https://fonts.googleapis.com/css2?family=Z"]
    for address in (
        "http://fonts.googleapis.com/x",
        "https://fonts.googleapis.com.example.org/x",
        "https://user@fonts.googleapis.com/x",
        "https://example.org/x",
    ):
        with (
            pytest.raises(PdfSourceError),
            pdf_sources(allow_web_fonts=True) as fetcher,
        ):
            HTML(string=f"<img src='{address}'>", url_fetcher=fetcher).write_pdf()
    assert len(opened) == 1


def test_a_redirect_leads_only_to_the_font_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from email.message import Message
    from io import BytesIO
    from urllib.response import addinfourl

    def answer(_: Any, request: urllib.request.Request) -> Any:
        headers = Message()
        headers["Location"] = "https://example.org/x"
        reply = addinfourl(BytesIO(b""), headers, request.full_url, 302)
        reply.msg = "Found"  # type: ignore[attr-defined]
        assert "example.org" not in request.full_url
        return reply

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", answer)
    with pytest.raises(PdfSourceError, match="web page"):
        with pdf_sources(allow_web_fonts=True) as fetcher:
            fetcher("https://fonts.gstatic.com/x")


#: What each part of the project that prints a report may open besides inline data.
PRINTERS = {
    "app/reports/dbpl/print_core.py": ["*own_files"],
    "app/reports/renderer.py": [],
    "app/reports/synthetic_qsts_finance_report.py": ["_TEMPLATE_DIR"],
}
#: Prints one fixed text of its own, to check the fonts of the image.
FIXED_TEXT = {"scripts/check_image_harfbuzz_subset.py"}
#: The folder that a report names, by the file that names it.
FOLDERS = {"app/reports/solar_assessment.py": ["str(charts) + '/'"]}


def _calls(path: Path) -> list[tuple[str, ast.Call]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        (getattr(node.func, "attr", getattr(node.func, "id", "")), node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    ]


def test_every_part_that_prints_has_the_limits() -> None:
    printers: dict[str, list[str]] = {}
    folders: dict[str, list[str]] = {}
    for part in ("app", "analytics", "api", "finance", "scripts"):
        for path in sorted((REPO_ROOT / part).rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            name = path.relative_to(REPO_ROOT).as_posix()
            if "render_dbpl_pdf" in text and name not in PRINTERS:
                for called, call in _calls(path):
                    given = {k.arg: k.value for k in call.keywords}
                    if called.endswith("render_dbpl_pdf") and "base_url" in given:
                        folders.setdefault(name, []).append(
                            ast.unparse(given["base_url"])
                        )
            if "weasyprint" not in text or name in FIXED_TEXT:
                continue
            for called, call in _calls(path):
                if called == "pdf_sources":
                    printers[name] = [ast.unparse(arg) for arg in call.args]
                elif called in {"HTML", "CSS", "html_renderer"}:
                    given = {k.arg: k.value for k in call.keywords}
                    assert "url_fetcher" in given, f"{name}:{call.lineno}"
    assert printers == PRINTERS
    assert folders == FOLDERS


@pytest.mark.parametrize("printer", ["house style", "web report"])
def test_the_attachment_that_a_report_adds_itself_is_kept(
    printer: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "the contract of this run"
    record: Any = SimpleNamespace(input_artifact_digests={})
    monkeypatch.setattr(assembly, "canonical_assembly_provenance", lambda _: text)
    monkeypatch.setattr(assembly, "validate_dbpl_artifact_ids", lambda _: None)
    monkeypatch.setattr(renderer, "canonical_assembly_provenance", lambda _: text)
    if printer == "house style":
        pdf = render_dbpl_pdf("<p>x</p>", assembly_provenance=record).pdf
    else:
        monkeypatch.setattr(renderer, "render_report_html", lambda _: "<p>x</p>")
        context: Any = SimpleNamespace(assembly_provenance=record)
        pdf = renderer.render_report_pdf(context)
    with fitz.open(stream=pdf) as document:
        assert document.embfile_names() == [assembly.ASSEMBLY_PROVENANCE_ATTACHMENT]
        assert document.embfile_get(0).decode() == text


def test_the_house_fonts_are_still_embedded() -> None:
    assert any(FONT_DIR.glob("*.ttf"))
    with fitz.open(stream=render_dbpl_pdf("<p>x</p>").pdf) as document:
        names = [font[3] for page in document for font in page.get_fonts()]
    assert any("Source" in name for name in names)
