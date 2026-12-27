"""Fail-closed ANN-C.COST.01-15 evidence-linked bottom-up WBS & lifecycle cost verifier (#2226).

Verifies bottom-up WBS line items linked to explicit evidence IDs, exact native
currency conservation (USD/LKR), common FX/price-vintage date binding, USD rollup
parity, financed-CAPEX over-attribution bounds, and file-level symlink/JSON custody.

Verification proves internal WBS conservation and evidence linkage ONLY; it never
grants bankable cost certification or independent R3 approval.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Final, Mapping

EXPECTED_SCHEMA_VERSION: Final[str] = "ann-c-wbs-lifecycle-v1"
SUPPORTED_CURRENCIES: Final[frozenset[str]] = frozenset({"USD", "LKR"})
SUPPORTED_CATEGORIES: Final[frozenset[str]] = frozenset(
    {"capex", "opex_annual", "replacement", "decommissioning"}
)
DEFAULT_MAX_LEDGER_BYTES: Final[int] = 10 * 1024 * 1024


class WbsLifecycleCostError(ValueError):
    """Raised when an ANN-C bottom-up WBS & lifecycle cost ledger fails verification."""


@dataclass(frozen=True, slots=True)
class WbsLineReceipt:
    """Validated evidence-linked WBS line item."""

    wbs_code: str
    asset_id: str
    component_id: str
    cost_category: str
    currency: str
    native_amount: Decimal
    usd_amount: float
    evidence_id: str


@dataclass(frozen=True, slots=True)
class WbsLifecycleCostReceipt:
    """Immutable receipt returned after verifying an ANN-C WBS lifecycle cost ledger."""

    schema_version: str
    price_basis_id: str
    price_vintage_date: str
    fx_lkr_per_usd: Decimal
    line_count: int
    capex_usd: float
    opex_annual_usd: float
    replacement_usd: float
    decommissioning_usd: float
    lifecycle_total_usd: float
    capex_residual_usd: float | None
    ledger_sha256: str
    bankable_cost_certified: bool = False
    independent_r3_approved: bool = False


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise WbsLifecycleCostError(f"Duplicate JSON key detected: {key!r}")
        out[key] = value
    return out


def _reject_nonfinite_constant(token: str) -> object:
    raise WbsLifecycleCostError(f"Non-finite JSON constant not permitted: {token!r}")


def _require_nonempty_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WbsLifecycleCostError(f"{name} must be a non-empty string")
    return value


def _require_iso_date(value: object, name: str) -> str:
    raw = _require_nonempty_str(value, name)
    try:
        parsed = date.fromisoformat(raw)
    except ValueError as exc:
        raise WbsLifecycleCostError(f"{name} must be YYYY-MM-DD (got {raw!r})") from exc
    if parsed.isoformat() != raw:
        raise WbsLifecycleCostError(
            f"{name} must be canonical YYYY-MM-DD (got {raw!r})"
        )
    return raw


def _canonicalize_for_json(obj: object) -> object:
    """Normalize programmatic payloads (including Decimal leaves) for canonical JSON hashing."""
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise WbsLifecycleCostError(
                f"Non-finite float {obj!r} cannot be hashed in WBS lifecycle cost ledger"
            )
        return obj
    if isinstance(obj, Decimal):
        if not obj.is_finite():
            raise WbsLifecycleCostError(
                f"Non-finite Decimal {obj!r} cannot be hashed in WBS lifecycle cost ledger"
            )
        return format(obj, "f")
    if isinstance(obj, Mapping):
        return {str(k): _canonicalize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_canonicalize_for_json(v) for v in obj]
    raise WbsLifecycleCostError(
        f"Unsupported non-JSON value type {type(obj).__name__} in WBS lifecycle cost ledger"
    )


def _require_decimal(
    value: object,
    name: str,
    *,
    strictly_positive: bool = False,
    min_zero: bool = True,
) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise WbsLifecycleCostError(
            f"{name} must be a numeric/decimal value (got {type(value).__name__})"
        )
    try:
        dec = Decimal(str(value))
    except InvalidOperation as exc:
        raise WbsLifecycleCostError(
            f"{name} is not a valid decimal: {value!r}"
        ) from exc
    if not dec.is_finite():
        raise WbsLifecycleCostError(f"{name} must be finite (got {value!r})")
    if strictly_positive and dec <= 0:
        raise WbsLifecycleCostError(f"{name} must be > 0 (got {dec})")
    if min_zero and dec < 0:
        raise WbsLifecycleCostError(f"{name} must be >= 0 (got {dec})")
    return dec


def _require_finite_float(
    value: object,
    name: str,
    *,
    min_value: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WbsLifecycleCostError(
            f"{name} must be a finite number (got {type(value).__name__})"
        )
    try:
        numeric = float(value)
    except OverflowError as exc:
        raise WbsLifecycleCostError(f"{name} overflows float") from exc
    if not math.isfinite(numeric):
        raise WbsLifecycleCostError(f"{name} must be finite (got {value!r})")
    if min_value is not None and numeric < min_value:
        raise WbsLifecycleCostError(f"{name} must be >= {min_value} (got {numeric})")
    return numeric


def _require_close(
    actual: float,
    expected: float,
    name: str,
    *,
    rel_tol: float,
    abs_tol: float,
) -> None:
    if not math.isclose(actual, expected, rel_tol=rel_tol, abs_tol=abs_tol):
        raise WbsLifecycleCostError(
            f"{name} mismatch: actual={actual!r}, expected={expected!r}"
        )


def verify_wbs_lifecycle_cost_ledger(
    payload: Mapping[str, object],
    *,
    over_attribution_tolerance_pct: float = 1.0,
    abs_tol: float = 1e-6,
    rel_tol: float = 1e-9,
) -> WbsLifecycleCostReceipt:
    """Verify an ANN-C.COST.01-15 evidence-linked bottom-up WBS lifecycle cost ledger."""
    if not isinstance(payload, Mapping):
        raise WbsLifecycleCostError("payload must be a mapping")
    tol_pct = _require_finite_float(
        over_attribution_tolerance_pct,
        "over_attribution_tolerance_pct",
        min_value=0.0,
    )
    checked_abs = _require_finite_float(abs_tol, "abs_tol", min_value=0.0)
    checked_rel = _require_finite_float(rel_tol, "rel_tol", min_value=0.0)

    schema_version = _require_nonempty_str(
        payload.get("schema_version"), "schema_version"
    )
    if schema_version != EXPECTED_SCHEMA_VERSION:
        raise WbsLifecycleCostError(
            f"schema_version must be {EXPECTED_SCHEMA_VERSION!r} (got {schema_version!r})"
        )
    price_basis_id = _require_nonempty_str(
        payload.get("price_basis_id"), "price_basis_id"
    )
    price_vintage_date = _require_iso_date(
        payload.get("price_vintage_date"), "price_vintage_date"
    )
    fx_date = _require_iso_date(payload.get("fx_date"), "fx_date")
    if fx_date != price_vintage_date:
        raise WbsLifecycleCostError(
            f"fx_date ({fx_date}) must match price_vintage_date ({price_vintage_date})"
        )
    _require_nonempty_str(payload.get("fx_source"), "fx_source")
    fx_rate = _require_decimal(
        payload.get("fx_lkr_per_usd"), "fx_lkr_per_usd", strictly_positive=True
    )
    fx_frac = Fraction(fx_rate)

    raw_lines = payload.get("lines")
    if not isinstance(raw_lines, list) or not raw_lines:
        raise WbsLifecycleCostError("lines must be a non-empty list")

    seen_keys: set[tuple[str, str, str]] = set()
    usd_by_cat: dict[str, Fraction] = {cat: Fraction(0) for cat in SUPPORTED_CATEGORIES}
    lines: list[WbsLineReceipt] = []

    for idx, raw_line in enumerate(raw_lines):
        prefix = f"lines[{idx}]"
        if not isinstance(raw_line, Mapping):
            raise WbsLifecycleCostError(f"{prefix} must be a mapping")
        wbs_code = _require_nonempty_str(raw_line.get("wbs_code"), f"{prefix}.wbs_code")
        asset_id = _require_nonempty_str(raw_line.get("asset_id"), f"{prefix}.asset_id")
        component_id = _require_nonempty_str(
            raw_line.get("component_id"), f"{prefix}.component_id"
        )
        key = (wbs_code.strip(), asset_id.strip(), component_id.strip())
        if key in seen_keys:
            raise WbsLifecycleCostError(
                f"{prefix} duplicates WBS line key (wbs_code, asset_id, component_id)={key!r}"
            )
        seen_keys.add(key)

        category = _require_nonempty_str(
            raw_line.get("cost_category"), f"{prefix}.cost_category"
        )
        if category not in SUPPORTED_CATEGORIES:
            raise WbsLifecycleCostError(
                f"{prefix}.cost_category must be one of {sorted(SUPPORTED_CATEGORIES)} "
                f"(got {category!r})"
            )
        currency = _require_nonempty_str(raw_line.get("currency"), f"{prefix}.currency")
        if currency not in SUPPORTED_CURRENCIES:
            raise WbsLifecycleCostError(
                f"{prefix}.currency must be one of {sorted(SUPPORTED_CURRENCIES)} "
                f"(got {currency!r})"
            )
        evidence_id = _require_nonempty_str(
            raw_line.get("evidence_id"), f"{prefix}.evidence_id"
        )
        native_amt = _require_decimal(
            raw_line.get("native_amount"), f"{prefix}.native_amount", min_zero=True
        )
        usd_frac = (
            Fraction(native_amt)
            if currency == "USD"
            else Fraction(native_amt) / fx_frac
        )
        usd_val = float(usd_frac)
        if not math.isfinite(usd_val):
            raise WbsLifecycleCostError(f"{prefix} USD projection is non-finite")
        usd_by_cat[category] += usd_frac
        lines.append(
            WbsLineReceipt(
                wbs_code=wbs_code,
                asset_id=asset_id,
                component_id=component_id,
                cost_category=category,
                currency=currency,
                native_amount=native_amt,
                usd_amount=usd_val,
                evidence_id=evidence_id,
            )
        )

    capex_usd = float(usd_by_cat["capex"])
    opex_annual_usd = float(usd_by_cat["opex_annual"])
    replacement_usd = float(usd_by_cat["replacement"])
    decommissioning_usd = float(usd_by_cat["decommissioning"])
    lifecycle_total_usd = float(
        usd_by_cat["capex"]
        + usd_by_cat["opex_annual"]
        + usd_by_cat["replacement"]
        + usd_by_cat["decommissioning"]
    )

    summary = payload.get("summary")
    if not isinstance(summary, Mapping):
        raise WbsLifecycleCostError("summary must be a mapping")
    _require_close(
        _require_finite_float(
            summary.get("capex_usd"), "summary.capex_usd", min_value=0.0
        ),
        capex_usd,
        "summary.capex_usd",
        rel_tol=checked_rel,
        abs_tol=checked_abs,
    )
    _require_close(
        _require_finite_float(
            summary.get("opex_annual_usd"), "summary.opex_annual_usd", min_value=0.0
        ),
        opex_annual_usd,
        "summary.opex_annual_usd",
        rel_tol=checked_rel,
        abs_tol=checked_abs,
    )
    _require_close(
        _require_finite_float(
            summary.get("replacement_usd"), "summary.replacement_usd", min_value=0.0
        ),
        replacement_usd,
        "summary.replacement_usd",
        rel_tol=checked_rel,
        abs_tol=checked_abs,
    )
    _require_close(
        _require_finite_float(
            summary.get("decommissioning_usd"),
            "summary.decommissioning_usd",
            min_value=0.0,
        ),
        decommissioning_usd,
        "summary.decommissioning_usd",
        rel_tol=checked_rel,
        abs_tol=checked_abs,
    )
    _require_close(
        _require_finite_float(
            summary.get("lifecycle_total_usd"),
            "summary.lifecycle_total_usd",
            min_value=0.0,
        ),
        lifecycle_total_usd,
        "summary.lifecycle_total_usd",
        rel_tol=checked_rel,
        abs_tol=checked_abs,
    )

    capex_residual_usd: float | None = None
    raw_financed = payload.get("financed_capex_usd")
    if raw_financed is not None:
        financed_capex = _require_finite_float(
            raw_financed, "financed_capex_usd", min_value=0.0
        )
        if financed_capex <= 0.0:
            raise WbsLifecycleCostError("financed_capex_usd must be > 0 when provided")
        allowed_over = financed_capex * (tol_pct / 100.0)
        if capex_usd - financed_capex > allowed_over + checked_abs:
            raise WbsLifecycleCostError(
                f"Bottom-up CAPEX ({capex_usd:,.2f} USD) over-attributes financed_capex_usd "
                f"({financed_capex:,.2f} USD) beyond {tol_pct:g}% tolerance"
            )
        capex_residual_usd = financed_capex - capex_usd

    canonical_bytes = json.dumps(
        _canonicalize_for_json(payload),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    ledger_sha256 = hashlib.sha256(canonical_bytes).hexdigest()

    return WbsLifecycleCostReceipt(
        schema_version=schema_version,
        price_basis_id=price_basis_id,
        price_vintage_date=price_vintage_date,
        fx_lkr_per_usd=fx_rate,
        line_count=len(lines),
        capex_usd=capex_usd,
        opex_annual_usd=opex_annual_usd,
        replacement_usd=replacement_usd,
        decommissioning_usd=decommissioning_usd,
        lifecycle_total_usd=lifecycle_total_usd,
        capex_residual_usd=capex_residual_usd,
        ledger_sha256=ledger_sha256,
        bankable_cost_certified=False,
        independent_r3_approved=False,
    )


def verify_wbs_lifecycle_cost_file(
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_LEDGER_BYTES,
    over_attribution_tolerance_pct: float = 1.0,
    abs_tol: float = 1e-6,
    rel_tol: float = 1e-9,
) -> WbsLifecycleCostReceipt:
    """Verify an ANN-C WBS lifecycle cost JSON file with fail-closed custody."""
    if type(max_bytes) is not int or max_bytes < 1:
        raise WbsLifecycleCostError("max_bytes must be a positive int")
    file_path = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(file_path, flags)
    except OSError as exc:
        raise WbsLifecycleCostError(
            f"Refused to open WBS ledger file {file_path}: {exc}"
        ) from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise WbsLifecycleCostError(
                f"WBS ledger path is not a regular file: {file_path}"
            )
        if st.st_size > max_bytes:
            raise WbsLifecycleCostError(
                f"WBS ledger file exceeds {max_bytes} bytes ({st.st_size} bytes)"
            )
        with os.fdopen(fd, "rb", closefd=True) as handle:
            fd = -1
            raw_bytes = handle.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)

    if len(raw_bytes) > max_bytes:
        raise WbsLifecycleCostError(
            f"WBS ledger file exceeded {max_bytes} bytes while reading"
        )

    try:
        parsed = json.loads(
            raw_bytes.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonfinite_constant,
        )
    except WbsLifecycleCostError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WbsLifecycleCostError(
            f"Malformed UTF-8 or JSON in WBS ledger file: {exc}"
        ) from exc

    if not isinstance(parsed, dict):
        raise WbsLifecycleCostError("WBS ledger JSON root must be an object")

    return verify_wbs_lifecycle_cost_ledger(
        parsed,
        over_attribution_tolerance_pct=over_attribution_tolerance_pct,
        abs_tol=abs_tol,
        rel_tol=rel_tol,
    )


__all__ = [
    "DEFAULT_MAX_LEDGER_BYTES",
    "EXPECTED_SCHEMA_VERSION",
    "SUPPORTED_CATEGORIES",
    "SUPPORTED_CURRENCIES",
    "WbsLifecycleCostError",
    "WbsLifecycleCostReceipt",
    "WbsLineReceipt",
    "verify_wbs_lifecycle_cost_file",
    "verify_wbs_lifecycle_cost_ledger",
]
