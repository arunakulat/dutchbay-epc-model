"""Ask for a supporting document, or use a labelled placeholder (#2060).

One shared pattern for every run questionnaire question whose answer is a document and
the terms it states, such as a bank quotation. An answer is one of:

* the document: issuer, date, validity, file, SHA-256 and the terms read from it;
* ``not_available``: the person has looked and has no document;
* ``unanswered``: nobody has answered yet, so the question is still open.

Both of the last two use the committed placeholder, and :func:`document_source` gives each
a different label. A faulty document is refused. It is never replaced by the placeholder.

A matching SHA-256 shows only that the file has not changed. It does not show that the
issuer wrote it, so a supplied document is always labelled as not authenticated (#2679).
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

import yaml

UNANSWERED: Final = "unanswered"
NOT_AVAILABLE: Final = "not_available"

SUPPLIED: Final = "supplied_not_authenticated"
PLACEHOLDER_NOT_AVAILABLE: Final = "placeholder_not_available"
PLACEHOLDER_OPEN: Final = "placeholder_question_open"
#: The words shown beside every result that used the answer.
SOURCE_TEXT: Final[Mapping[str, str]] = MappingProxyType(
    {
        SUPPLIED: "Supplied document, not authenticated",
        PLACEHOLDER_NOT_AVAILABLE: "PLACEHOLDER: document not available",
        PLACEHOLDER_OPEN: "PLACEHOLDER: question still open",
    }
)

MAX_DOCUMENT_BYTES: Final = 50 * 1024 * 1024
TERM_KINDS: Final = ("number", "integer")
DOCUMENT_FIELDS: Final = (
    "issuer",
    "issue_date",
    "valid_until",
    "path",
    "sha256",
    "terms",
)
_ISO_DATE: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_SHA256: Final = re.compile(r"[0-9a-f]{64}")


class EvidenceDocumentError(ValueError):
    """A document is incomplete, out of date or does not match its file."""


@dataclass(frozen=True, slots=True)
class TermSpec:
    """One term that the document must state. ``number`` or ``integer``, never negative."""

    name: str
    label: str
    kind: str
    maximum: float | None = None

    def __post_init__(self) -> None:
        if self.kind not in TERM_KINDS:
            raise EvidenceDocumentError(
                f"{self.name}: kind must be one of {TERM_KINDS}"
            )


@dataclass(frozen=True, slots=True)
class EvidenceDocument:
    """One document as the person entered it. Parsing does not read its file."""

    issuer: str
    issue_date: date
    valid_until: date
    path: str
    sha256: str
    terms: Mapping[str, float]

    def as_answer(self) -> dict[str, Any]:
        """The plain form kept in the intake record."""
        return {
            "issuer": self.issuer,
            "issue_date": self.issue_date.isoformat(),
            "valid_until": self.valid_until.isoformat(),
            "path": self.path,
            "sha256": self.sha256,
            "terms": dict(self.terms),
        }


def _date(where: str, name: str, value: Any) -> date:
    if isinstance(value, str) and _ISO_DATE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise EvidenceDocumentError(f"{where}: {name} needs a YYYY-MM-DD date")


def _term(where: str, spec: TermSpec, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EvidenceDocumentError(f"{where}: {spec.name} needs a number")
    if spec.kind == "integer" and not isinstance(value, int):
        raise EvidenceDocumentError(f"{where}: {spec.name} needs a whole number")
    if not math.isfinite(value) or value < 0:
        raise EvidenceDocumentError(
            f"{where}: {spec.name} must be finite and not negative"
        )
    if spec.maximum is not None and value > spec.maximum:
        raise EvidenceDocumentError(
            f"{where}: {spec.name} is above its maximum {spec.maximum}"
        )
    number: float = value
    return number


def parse_document(
    where: str, raw: Any, terms: tuple[TermSpec, ...]
) -> EvidenceDocument:
    """Check one document answer. A missing part is an error, never a default."""
    if not isinstance(raw, Mapping):
        raise EvidenceDocumentError(f"{where}: the document must be an object")
    keys = {str(key) for key in raw}
    if keys != set(DOCUMENT_FIELDS):
        raise EvidenceDocumentError(
            f"{where}: the document has missing={sorted(set(DOCUMENT_FIELDS) - keys)} "
            f"unknown={sorted(keys - set(DOCUMENT_FIELDS))}"
        )
    for name in ("issuer", "path"):
        if not isinstance(raw[name], str) or not raw[name].strip():
            raise EvidenceDocumentError(f"{where}: {name} must not be empty")
    path = raw["path"].strip()
    if not Path(path).is_absolute():
        raise EvidenceDocumentError(f"{where}: path must be absolute")
    if not isinstance(raw["sha256"], str) or not _SHA256.fullmatch(raw["sha256"]):
        raise EvidenceDocumentError(f"{where}: sha256 must be 64 lowercase hex")
    issued = _date(where, "issue_date", raw["issue_date"])
    until = _date(where, "valid_until", raw["valid_until"])
    if until < issued:
        raise EvidenceDocumentError(f"{where}: valid_until is before issue_date")
    values, wanted = raw["terms"], [spec.name for spec in terms]
    if not isinstance(values, Mapping) or {str(k) for k in values} != set(wanted):
        raise EvidenceDocumentError(f"{where}: terms must be exactly {wanted}")
    return EvidenceDocument(
        issuer=raw["issuer"].strip(),
        issue_date=issued,
        valid_until=until,
        path=path,
        sha256=raw["sha256"],
        terms=MappingProxyType(
            {spec.name: _term(where, spec, values[spec.name]) for spec in terms}
        ),
    )


def document_source(answer: Any) -> str:
    """Label an answer: supplied, placeholder, or placeholder with an open question."""
    if answer == UNANSWERED:
        return PLACEHOLDER_OPEN
    if answer == NOT_AVAILABLE:
        return PLACEHOLDER_NOT_AVAILABLE
    return SUPPLIED


def _read_file(where: str, path: Path, repo_root: Path) -> bytes:
    """Read a regular file that is kept outside the repository, once."""
    if path.resolve().is_relative_to(repo_root.resolve()):
        raise EvidenceDocumentError(
            f"{where}: keep the file outside the repository, which is public"
        )
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise EvidenceDocumentError(f"{where}: the file must be a regular file")
            raw = handle.read(MAX_DOCUMENT_BYTES + 1)
    except OSError as exc:
        raise EvidenceDocumentError(f"{where}: cannot read the file") from exc
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise EvidenceDocumentError(f"{where}: the file is too large")
    if not raw:
        raise EvidenceDocumentError(f"{where}: the file is empty")
    return raw


def verify_file(where: str, path: Path, sha256: str, *, repo_root: Path) -> bytes:
    """Return the bytes of a file, or refuse one that does not match its SHA-256."""
    raw = _read_file(where, path, repo_root)
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise EvidenceDocumentError(f"{where}: the file does not match its SHA-256")
    return raw


class _UniqueKeyLoader(yaml.SafeLoader):
    """Refuses a key that is written twice."""


def _unique_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in out:
            raise EvidenceDocumentError(f"the file lists {key!r} twice")
        out[key] = loader.construct_object(value_node, deep=True)
    return out


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping
)


def read_answer_file(where: str, path: Path, sha256: str, *, repo_root: Path) -> Any:
    """The content of a filled-in YAML file, read once and checked against its SHA-256."""
    raw = verify_file(where, path, sha256, repo_root=repo_root)
    try:
        # _UniqueKeyLoader is a SafeLoader, so this builds plain values only.
        return yaml.load(raw, Loader=_UniqueKeyLoader)  # nosec B506
    except (yaml.YAMLError, UnicodeDecodeError, TypeError) as exc:
        raise EvidenceDocumentError(f"{where}: the file is not usable YAML") from exc


def verify_document(
    where: str, document: EvidenceDocument, *, on: date, repo_root: Path
) -> None:
    """Refuse a document that is not valid on ``on`` or does not match its file."""
    if on < document.issue_date:
        raise EvidenceDocumentError(f"{where}: the document is dated after {on}")
    if on > document.valid_until:
        raise EvidenceDocumentError(
            f"{where}: the document expired on {document.valid_until}"
        )
    verify_file(where, Path(document.path), document.sha256, repo_root=repo_root)


__all__ = [
    "DOCUMENT_FIELDS",
    "EvidenceDocument",
    "EvidenceDocumentError",
    "NOT_AVAILABLE",
    "PLACEHOLDER_NOT_AVAILABLE",
    "PLACEHOLDER_OPEN",
    "SOURCE_TEXT",
    "SUPPLIED",
    "TERM_KINDS",
    "TermSpec",
    "UNANSWERED",
    "document_source",
    "parse_document",
    "read_answer_file",
    "verify_document",
    "verify_file",
]
