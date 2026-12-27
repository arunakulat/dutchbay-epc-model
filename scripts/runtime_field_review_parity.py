"""Read-only parity of held field review observations and typed runtime lineage."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

if not TYPE_CHECKING and __package__:
    from scripts.verify_native_artifact_receipt import ArtifactReceiptError, _json
else:
    from verify_native_artifact_receipt import ArtifactReceiptError, _json

_LIMIT = 32 * 1024 * 1024
_UNBOUND = {"REPRICE_REQUALIFY_OR_CONFIRM", "METADATA_OR_EXECUTION_CONTROL_REVIEW"}
_COMPARE = {
    "MATCH_SCREENING_ONLY",
    "CONTRADICTS_OWNER_SCREENING_OR_POLICY",
    "MATCH_UNSELECTED_CANDIDATE",
}
_PROXY = "BLENDED_PROXY_MUST_REPLACE"


class ReviewPins(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    lineage_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    review_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ArtifactReceiptError(message)


def _object(v: Any) -> dict[str, Any]:
    _require(isinstance(v, dict), "expected object")
    return dict(v)


def _rows(v: Any) -> list[Any]:
    _require(
        isinstance(v, list)
        and 0 < len(v) <= 50000,  # arch01: operational review population row cap
        "invalid population",
    )
    return list(v)


def _read(path: Path, pin: str) -> Any:
    with path.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    _require(0 < len(raw) <= _LIMIT, "byte bound")
    _require(hashlib.sha256(raw).hexdigest() == pin, "digest mismatch")
    return _json(raw)


def _legacy(path: Any) -> str:
    parts = _rows(path)
    result = ""
    for part in parts:
        if type(part) is str:
            _require(
                bool(re.fullmatch(r"[A-Za-z0-9_-]+", part)), "ambiguous legacy path"
            )
            result += ("." if result else "") + part
        elif type(part) is int:
            _require(bool(result) and part >= 0, "invalid index")
            result += f"[{part}]"
        else:
            raise ArtifactReceiptError("invalid path segment")
    return result


def _scalar(v: Any) -> str:
    _require(type(v) in (str, bool, int, float, type(None)), "non-scalar observation")
    if type(v) is float:
        _require(math.isfinite(v), "nonfinite observation")
    return json.dumps(v, allow_nan=False, ensure_ascii=True)


def _leaf(v: Any) -> tuple[bool, Any]:
    if v is None:
        return False, None
    obj = _object(v)
    value = obj.get("value")
    kinds = {
        str: "string",
        bool: "boolean",
        int: "integer",
        float: "float",
        type(None): "null",
    }
    _scalar(value)
    _require(
        set(obj) == {"kind", "value"} and obj["kind"] == kinds[type(value)],
        "typed leaf mismatch",
    )
    return True, value


def _matches(a: Any, b: Any) -> bool:
    # Historical screening comparisons allowed numeric int/float equivalence.
    # Observation parity above/below remains strictly typed.
    if type(a) in (int, float) and type(b) in (int, float):
        return bool(a == b)
    return _scalar(a) == _scalar(b)


def verify_field_review(
    lineage: Path, review: Path, *, pins: ReviewPins
) -> dict[str, Any]:
    """Compare independently pinned artifacts; never establish decision authority."""
    source = _object(_read(lineage, pins.lineage_sha256))
    expected: dict[tuple[str, str], tuple[bool, Any, bool, Any]] = {}
    for profile in _rows(source.get("profiles")):
        p = _object(profile)
        case = p.get("case")
        _require(type(case) is str and bool(case), "invalid case")
        assert isinstance(case, str)
        r = _object(p.get("result"))
        _require(
            r.get("schema") == "dutchbay.runtime-config-lineage.v1"
            and r.get("owner_authority_established") is False
            and type(r.get("effective_values_admitted")) is int
            and r["effective_values_admitted"] == 0,
            "lineage not held",
        )
        fields = _rows(r.get("fields"))
        for item in fields:
            field = _object(item)
            key = (case, _legacy(field.get("path")))
            _require(key not in expected, "duplicate lineage path")
            old, a = _leaf(field.get("submitted"))
            new, b = _leaf(field.get("resolved"))
            _require(old or new, "empty field")
            change = (
                "added"
                if not old
                else (
                    "removed"
                    if not new
                    else "unchanged" if _scalar(a) == _scalar(b) else "changed"
                )
            )
            _require(field.get("change") == change, "lineage change mismatch")
            expected[key] = (old, a, new, b)
    seen: set[tuple[str, str]] = set()
    statuses: Counter[str] = Counter()
    labels = 0
    for raw in _rows(_read(review, pins.review_sha256)):
        row = _object(raw)
        case, path = row.get("case"), row.get("path")
        _require(type(case) is str and type(path) is str, "invalid review identity")
        assert isinstance(case, str) and isinstance(path, str)
        key = (case, path)
        _require(
            key in expected and key not in seen, "missing or duplicate review path"
        )
        seen.add(key)
        old, a, new, b = expected[key]
        _require(
            row.get("raw_present") is old and row.get("resolved_present") is new,
            "presence mismatch",
        )
        _require(
            "raw" in row
            and "resolved" in row
            and _scalar(row["raw"]) == _scalar(a)
            and _scalar(row["resolved"]) == _scalar(b),
            "observation mismatch",
        )
        _require(
            "effective_value" in row and row["effective_value"] is None,
            "effective admission forbidden",
        )
        status, authority, target = (
            row.get("status"),
            row.get("authority"),
            row.get("target"),
        )
        _require(type(status) is str, "invalid status")
        assert isinstance(status, str)
        if status in _UNBOUND:
            _require(
                authority is None and target is None,
                "unbound row has target or authority",
            )
        elif status in _COMPARE or status == _PROXY:
            _require(
                type(authority) is str and bool(authority.strip()) and new,
                "missing screening reference",
            )
            labels += 1
            if status == _PROXY:
                _require(
                    isinstance(target, dict)
                    and len(target) >= 2
                    and all(
                        type(k) is str and type(v) in (int, float)
                        for k, v in target.items()
                    ),
                    "invalid proxy target",
                )
            else:
                _require(target is not None, "missing target")
                _scalar(target)
                _require(
                    _matches(b, target)
                    == (status != "CONTRADICTS_OWNER_SCREENING_OR_POLICY"),
                    "screening status mismatch",
                )
        else:
            raise ArtifactReceiptError("unknown review status")
        statuses[status] += 1
    _require(seen == set(expected), "incomplete review census")
    return {
        "schema": "dutchbay.runtime-field-review-parity.v1",
        "fields": len(seen),
        "statuses": dict(statuses),
        "textual_authority_labels": labels,
        "exact_source_bindings_established": 0,
        "unit_approvals_established": 0,
        "owner_authority_established": False,
        "effective_values_admitted": 0,
        "release": "HOLD",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lineage", type=Path, required=True)
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--lineage-sha256", required=True)
    parser.add_argument("--review-sha256", required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            verify_field_review(
                args.lineage,
                args.review,
                pins=ReviewPins(
                    lineage_sha256=args.lineage_sha256, review_sha256=args.review_sha256
                ),
            ),
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
