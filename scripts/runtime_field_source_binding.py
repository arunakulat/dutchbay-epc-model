"""Verify held field/source excerpt references without granting decision authority."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from analytics.feasibility_report_contract.records import Digest, SourceLocator

if not TYPE_CHECKING and __package__:
    from scripts.verify_native_artifact_receipt import ArtifactReceiptError, _json
else:
    from verify_native_artifact_receipt import ArtifactReceiptError, _json

_LIMIT = 16 * 1024 * 1024


class StrictRecord(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class SourcePin(StrictRecord):
    id: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    url: str
    updated_at: str


class Expectation(StrictRecord):
    schema_id: Literal["dutchbay.runtime-field-source-expectation.v1"]
    review_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    binding_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    owner_login: str = Field(min_length=1)
    issue_url: str
    sources: list[SourcePin] = Field(min_length=1, max_length=1000)


class Excerpt(StrictRecord):
    source_id: int = Field(gt=0)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    quote: str = Field(min_length=1, max_length=10000)


class Binding(StrictRecord):
    case: str = Field(min_length=1)
    path: list[str | int] = Field(min_length=1, max_length=64)
    recorded_authority: str = Field(min_length=1)
    target: Any
    subject: str = Field(min_length=1)
    candidate_unit: str = Field(min_length=1)
    basis: Literal[
        "DIRECT_SCREENING", "DERIVED_CANDIDATE", "METHOD_ONLY", "SCOPE_REVIEW"
    ]
    excerpt: Excerpt
    earlier_context: Excerpt | None = None
    unit_approved: Literal[False] = False
    effective_value: None = None


class BindingRegister(StrictRecord):
    schema_id: Literal["dutchbay.runtime-field-source-binding.v1"]
    bindings: list[Binding] = Field(
        min_length=1, max_length=50000  # arch01: operational binding register row cap
    )


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ArtifactReceiptError(message)


def _object(value: Any) -> dict[str, Any]:
    _require(isinstance(value, dict), "expected object")
    return dict(value)


def _read(path: Path, pin: str) -> Any:
    with path.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    _require(0 < len(raw) <= _LIMIT, "archive byte bound")
    _require(hashlib.sha256(raw).hexdigest() == pin, "archive digest mismatch")
    return _json(raw)


def _legacy(parts: list[str | int]) -> str:
    result = ""
    for part in parts:
        if type(part) is str:
            _require(bool(re.fullmatch(r"[A-Za-z0-9_-]+", part)), "ambiguous path")
            result += ("." if result else "") + part
        elif type(part) is int:
            _require(bool(result) and part >= 0, "invalid index")
            result += f"[{part}]"
        else:
            raise ArtifactReceiptError("invalid path segment")
    return result


def _identity(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False)


def _utc(value: str) -> datetime:
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ArtifactReceiptError("invalid source timestamp") from exc
    _require(result.utcoffset() is not None, "naive source timestamp")
    return result


def verify_field_source_bindings(
    review: Path, bindings: Path, root: Path, *, expected: Expectation
) -> dict[str, Any]:
    """Validate a held candidate crosswalk's exact evidence references.

    Independent semantic review, unit signoff and authority are separate.
    """
    _require(
        bool(
            re.fullmatch(
                r"https://github\.com/[^/]+/[^/]+/issues/[1-9][0-9]*",
                expected.issue_url,
            )
        ),
        "invalid issue URL",
    )
    pins = {p.id: p for p in expected.sources}
    _require(len(pins) == len(expected.sources), "duplicate source IDs")
    snapshots: dict[int, tuple[str, datetime]] = {}
    for ident, pin in pins.items():
        _require(
            pin.url == f"{expected.issue_url}#issuecomment-{ident}",
            "source URL mismatch",
        )
        snap = _object(_read(root / f"owner-source-{ident}.json", pin.sha256))
        user = _object(snap.get("user"))
        _require(
            type(snap.get("id")) is int
            and snap["id"] == ident
            and snap.get("html_url") == pin.url
            and snap.get("updated_at") == pin.updated_at,
            "snapshot identity mismatch",
        )
        _require(
            snap.get("author_association") == "OWNER"
            and user.get("login") == expected.owner_login,
            "snapshot owner claim mismatch",
        )
        body = snap.get("body")
        _require(type(body) is str and bool(body.strip()), "invalid source body")
        assert isinstance(body, str)
        snapshots[ident] = (body, _utc(pin.updated_at))

    def check_excerpt(e: Excerpt) -> datetime:
        _require(e.source_id in snapshots, "unknown source")
        body, stamp = snapshots[e.source_id]
        _require(
            e.start < e.end <= len(body) and body[e.start : e.end] == e.quote,
            "excerpt mismatch",
        )
        return stamp

    rows = _read(review, expected.review_sha256)
    _require(
        isinstance(rows, list)
        and 0 < len(rows) <= 50000,  # arch01: operational review census row cap
        "invalid review census",
    )
    observed: dict[tuple[str, str], dict[str, Any]] = {}
    all_keys: set[tuple[str, str]] = set()
    for raw in rows:
        row = _object(raw)
        case, path = row.get("case"), row.get("path")
        _require(type(case) is str and type(path) is str, "invalid review identity")
        assert isinstance(case, str) and isinstance(path, str)
        key = (case, path)
        _require(key not in all_keys, "duplicate review row")
        all_keys.add(key)
        _require(
            "effective_value" in row and row["effective_value"] is None,
            "effective review value forbidden",
        )
        label = row.get("authority")
        if label is not None:
            _require(
                type(label) is str
                and bool(label.strip())
                and "target" in row
                and row["target"] is not None,
                "invalid labelled review",
            )
            observed[key] = row
    register = BindingRegister.model_validate(_read(bindings, expected.binding_sha256))
    seen: set[tuple[str, str]] = set()
    basis: Counter[str] = Counter()
    used: set[int] = set()
    context_count = 0
    for b in register.bindings:
        key = (b.case, _legacy(b.path))
        _require(key in observed and key not in seen, "unknown or duplicate binding")
        seen.add(key)
        row = observed[key]
        _require(
            b.recorded_authority == row["authority"]
            and _identity(b.target) == _identity(row["target"]),
            "review target or authority mismatch",
        )
        _require(
            bool(b.subject.strip())
            and bool(b.candidate_unit.strip())
            and b.unit_approved is False
            and b.effective_value is None,
            "invalid held disposition",
        )
        stamp = check_excerpt(b.excerpt)
        used.add(b.excerpt.source_id)
        if b.earlier_context is not None:
            old = check_excerpt(b.earlier_context)
            _require(
                b.earlier_context.source_id != b.excerpt.source_id and old < stamp,
                "context chronology mismatch",
            )
            used.add(b.earlier_context.source_id)
            context_count += 1
        basis[b.basis] += 1
    _require(seen == set(observed), "incomplete labelled field census")
    return {
        "schema": "dutchbay.runtime-field-source-parity.v1",
        "review_rows": len(all_keys),
        "candidate_bindings": len(seen),
        "unlabelled_rows": len(all_keys) - len(seen),
        "basis": dict(basis),
        "earlier_context_links": context_count,
        "source_observations": [
            {
                "source_id": i,
                "digest": Digest(value=pins[i].sha256).model_dump(mode="json"),
                "locator": SourceLocator(
                    url=pins[i].url, pinpoint=f"issuecomment-{i}"
                ).model_dump(mode="json"),
            }
            for i in sorted(used)
        ],
        "semantic_approvals_established": 0,
        "unit_approvals_established": 0,
        "owner_authority_established": False,
        "effective_values_admitted": 0,
        "release": "HOLD",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--bindings", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--expectation", type=Path, required=True)
    args = parser.parse_args()
    with args.expectation.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    _require(len(raw) <= _LIMIT, "expectation byte bound")
    expected = Expectation.model_validate(_json(raw))
    print(
        json.dumps(
            verify_field_source_bindings(
                args.review, args.bindings, args.source_root, expected=expected
            ),
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
