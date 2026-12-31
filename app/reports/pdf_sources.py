"""Where a printed report may take its pictures, fonts and styles from.

WeasyPrint opens each address that a document names. A report needs only what is written in
the document itself (``data:``), its own files and, when asked for, the house fonts from
Google. :func:`pdf_sources` gives WeasyPrint a fetcher that opens nothing else.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_FONT_HOSTS = frozenset({"fonts.googleapis.com", "fonts.gstatic.com"})


class PdfSourceError(RuntimeError):
    """The document names something that the report may not open, or that is missing."""


def _narrow_folder(folder: Path) -> Path:
    """Return the real folder, or refuse one that holds more than a report's own files."""
    real = folder.resolve()
    if not real.is_dir():
        raise PdfSourceError("a report's folder must be an existing folder")
    if REPO_ROOT.is_relative_to(real) or Path.home().resolve().is_relative_to(real):
        raise PdfSourceError("a report's folder must hold only the report's own files")
    return real


def _own_file(url: str, folders: tuple[Path, ...]) -> Path:
    """Return the real path of a ``file:`` address inside one of the folders."""
    parts = urlsplit(url)
    if parts.netloc not in {"", "localhost"}:
        raise PdfSourceError("the document names a file on another computer")
    try:
        path = Path(unquote(parts.path)).resolve(strict=True)
    except (OSError, ValueError, RuntimeError) as exc:
        raise PdfSourceError("a file that the document names is missing") from exc
    if not path.is_file() or not any(path.is_relative_to(f) for f in folders):
        raise PdfSourceError("the document names a file outside the report's own files")
    return path


@contextmanager
def pdf_sources(*folders: Path, allow_web_fonts: bool = False) -> Iterator[Any]:
    """Give the ``url_fetcher`` for every ``HTML`` and ``CSS`` of one report.

    Args:
        folders: the folders with the report's own files; subfolders count as well. The
            project folder and the folders above it are refused.
        allow_web_fonts: also open the two Google font hosts, over https only.

    Raises:
        PdfSourceError: the document names anything else, or one of its files can't be read.
            WeasyPrint alone would print the page without the picture.
    """
    from weasyprint.urls import FatalURLFetchingError, URLFetcher

    allowed = tuple(_narrow_folder(folder) for folder in folders)

    refused: list[str] = []

    class ReportFetcher(URLFetcher):  # type: ignore[misc]  # WeasyPrint is untyped
        """Refuse before anything is opened; a redirect comes through here again."""

        def fetch(self, url: str, headers: Any = None) -> Any:
            scheme = url.partition(":")[0].lower()
            try:
                if scheme == "file":
                    url = _own_file(url, allowed).as_uri()
                elif scheme == "https" and allow_web_fonts:
                    if urlsplit(url).netloc not in WEB_FONT_HOSTS:
                        raise PdfSourceError("the document names a web page")
                    # A font that can't be fetched falls back to another one, as before.
                    return super().fetch(url, headers)
                elif scheme != "data":
                    raise PdfSourceError(f"the document names a {scheme!r:.20} address")
                return super().fetch(url, headers)
            except PdfSourceError as exc:
                refused.append(str(exc))
                raise FatalURLFetchingError(refused[-1]) from exc
            except Exception as exc:
                if scheme == "https":
                    raise
                refused.append(f"a {scheme} address in the document can't be read")
                raise FatalURLFetchingError(refused[-1]) from exc

    try:
        yield ReportFetcher()
    except FatalURLFetchingError as exc:
        # WeasyPrint's error is no Exception, so a web server would not answer it.
        raise PdfSourceError(f"The report was not printed: {exc}.") from exc
    if refused:
        # WeasyPrint drops an error that comes from a picture inside a picture.
        raise PdfSourceError(f"The report was not printed: {refused[0]}.")
