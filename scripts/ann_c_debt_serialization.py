"""Versioned debt wire identity and strict historical ANN-C receipt readback.

The legacy producer hashes Python numeric DSCR year keys before JSON export.
JSON reload changes them to strings and therefore changes sort order. Restore
only this explicitly declared mapping using the annual row map, never guess
numeric keys globally or rewrite an existing receipt. The legacy digest must
be independently retained. New wire digests are separate from legacy receipts.
"""

import json
import math
import re
from hashlib import sha256
from typing import Any, Literal, Mapping

from analytics.run_manifest import config_sha256

SCHEMA = "dutchbay.ann_c.debt_wire.v1"
LegacyField = Literal["debt_result", "debt"]


def _require(condition: bool, label: str) -> None:
    if not condition:
        raise ValueError(f"debt serialization consumer: {label}")


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        _require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise ValueError(f"debt serialization consumer: non-finite JSON token {value}")


def _plain(value: Any) -> Any:
    """Allow only lossless JSON primitives; no default=str fallback."""
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float:
        _require(math.isfinite(value), "non-finite value")
        return value
    if type(value) in (list, tuple):
        return [_plain(item) for item in value]
    if isinstance(value, Mapping):
        _require(all(type(k) is str for k in value), "unexpected non-string key")
        return {k: _plain(v) for k, v in value.items()}
    raise ValueError("debt serialization consumer: unsupported value type")


def _restore(debt: Mapping[str, Any]) -> dict[str, Any]:
    _require(isinstance(debt, Mapping), "debt object required")
    row_map = debt.get("annual_row_debt_period_map")
    folded = debt.get("dscr_by_year")
    _require(
        isinstance(row_map, list) and bool(row_map) and isinstance(folded, Mapping),
        "annual row map and DSCR required",
    )
    assert isinstance(row_map, list) and isinstance(folded, Mapping)
    years: list[int | float] = []
    seen: set[int | float] = set()
    for i, row in enumerate(row_map):
        _require(isinstance(row, Mapping), "invalid annual row")
        year = row.get("year")
        idx = row.get("annual_row_index")
        _require(
            type(idx) is int and idx == i and type(year) in (int, float),
            "invalid year or row index",
        )
        _require(type(year) is int or math.isfinite(year), "non-finite year")
        _require(year > 0 and year not in seen, "duplicate or invalid year")
        seen.add(year)
        years.append(year)
    _require(len(folded) == len(years), "year census mismatch")
    wire = all(type(k) is str for k in folded)
    native = all(type(k) in (int, float) for k in folded)
    _require(wire or native, "mixed or invalid year key types")
    expected = {str(y): y for y in years}
    restored: dict[int | float, Any] = {}
    for key, value in folded.items():
        label = str(key)
        _require(label in expected, "year key spelling or census mismatch")
        year = expected[label]
        _require(wire or type(key) is type(year), "native year key type mismatch")
        _require(value is None or type(value) in (float, int), "invalid DSCR value")
        restored[year] = _plain(value)
    result: dict[str, Any] = _plain(
        {k: v for k, v in debt.items() if k != "dscr_by_year"}
    )
    result["dscr_by_year"] = restored
    return result


def canonical_debt_bytes(debt: Mapping[str, Any]) -> bytes:
    """Stable, explicitly versioned JSON wire bytes for native or reloaded debt."""
    restored = _restore(debt)
    restored["dscr_by_year"] = {str(k): v for k, v in restored["dscr_by_year"].items()}
    return json.dumps(
        {"schema": SCHEMA, "debt_result": restored},
        sort_keys=True,
        ensure_ascii=True,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def verify_debt_json(
    raw: bytes, *, trusted_legacy_sha256: str, legacy_field: LegacyField = "debt_result"
) -> dict[str, str]:
    """Verify bare debt JSON against a legacy native receipt digest.

    Callers explicitly choose the original producer's wrapper: ANN-C native
    and tower MC use debt_result, joint ANN uses debt. This verifies content,
    not the original artifact byte identity or the authority of the receipt.
    No financial values are modified or recalculated.
    """
    _require(legacy_field in ("debt_result", "debt"), "unknown legacy wrapper")
    _require(
        type(trusted_legacy_sha256) is str
        and bool(re.fullmatch(r"[0-9a-f]{64}", trusted_legacy_sha256)),
        "invalid trusted legacy digest",
    )
    parsed = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_reject_constant)
    native = _restore(parsed)
    actual = config_sha256({legacy_field: native})
    _require(actual == trusted_legacy_sha256, "legacy receipt digest mismatch")
    return {
        "schema": SCHEMA,
        "legacy_field": legacy_field,
        "legacy_sha256": actual,
        "wire_sha256": sha256(canonical_debt_bytes(native)).hexdigest(),
    }
