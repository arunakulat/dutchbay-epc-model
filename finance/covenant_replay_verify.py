"""Fail-closed R10 realized operating settlement & R03-R06 covenant replay verifier (#2049).

Verifies realized period-by-period CFADS, debt service, DSCR, covenant lock-up,
distribution leakage, and summary parity for R10 shared operating settlement ledgers.
Verification proves arithmetic and covenant-rule replay consistency ONLY; it never
grants a lender covenant waiver or independent R3 approval.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Mapping

EXPECTED_SCHEMA_VERSION: Final[str] = "r10-covenant-replay-v1"
DEFAULT_MAX_LEDGER_BYTES: Final[int] = 10 * 1024 * 1024
_REQUIRED_ROOT_KEYS: Final[frozenset[str]] = frozenset(
    {
        "schema_version",
        "scenario_id",
        "lockup_dscr_threshold",
        "default_dscr_threshold",
        "periods",
        "summary",
    }
)
_ALLOWED_ROOT_KEYS: Final[frozenset[str]] = _REQUIRED_ROOT_KEYS | frozenset(
    {"opening_reserve_balance_usd"}
)
_REQUIRED_PERIOD_KEYS: Final[frozenset[str]] = frozenset(
    {
        "period_index",
        "cfads_usd",
        "debt_service_usd",
        "dscr",
        "covenant_locked",
        "reserve_balance_usd",
        "distribution_usd",
    }
)
_REQUIRED_SUMMARY_KEYS: Final[frozenset[str]] = frozenset(
    {
        "period_count",
        "min_dscr",
        "lockup_period_count",
        "default_breach_count",
    }
)


class CovenantReplayError(ValueError):
    """Raised when an R10 covenant replay ledger fails custody or invariant checks."""


@dataclass(frozen=True, slots=True)
class RealizedPeriodRow:
    """Validated realized operating period row."""

    period_index: int
    cfads_usd: float
    debt_service_usd: float
    dscr: float | None
    covenant_locked: bool
    reserve_balance_usd: float
    distribution_usd: float


@dataclass(frozen=True, slots=True)
class CovenantReplayReceipt:
    """Immutable receipt returned after verifying an R10 covenant replay ledger."""

    schema_version: str
    scenario_id: str
    period_count: int
    lockup_dscr_threshold: float
    default_dscr_threshold: float
    min_dscr: float | None
    lockup_period_count: int
    default_breach_count: int
    ledger_sha256: str
    lender_covenant_waiver_granted: bool = False
    independent_r3_approved: bool = False


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise CovenantReplayError(f"Duplicate JSON key detected: {key!r}")
        out[key] = value
    return out


def _reject_nonfinite_constant(token: str) -> object:
    raise CovenantReplayError(f"Non-finite JSON constant not permitted: {token!r}")


def _is_boolean_scalar(value: object) -> bool:
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _require_closed_key_set(
    mapping: Mapping[Any, object],
    *,
    required_keys: frozenset[str],
    allowed_keys: frozenset[str],
    label: str,
) -> None:
    non_str = [repr(k) for k in mapping if not isinstance(k, str)]
    if non_str:
        raise CovenantReplayError(
            f"{label} keys must all be strings (got {', '.join(non_str)})"
        )
    actual = {str(k) for k in mapping}
    unknown = sorted(actual - allowed_keys)
    if unknown:
        raise CovenantReplayError(
            f"{label} contains unknown keys: {', '.join(repr(k) for k in unknown)}"
        )
    missing = sorted(required_keys - actual)
    if missing:
        raise CovenantReplayError(
            f"{label} is missing required keys: {', '.join(repr(k) for k in missing)}"
        )


def _require_strict_int(
    value: object,
    name: str,
    *,
    min_value: int | None = None,
) -> int:
    if _is_boolean_scalar(value) or type(value) is not int:
        raise CovenantReplayError(f"{name} must be an int (got {type(value).__name__})")
    if min_value is not None and value < min_value:
        raise CovenantReplayError(f"{name} must be >= {min_value} (got {value})")
    return value


def _require_strict_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise CovenantReplayError(f"{name} must be a bool (got {type(value).__name__})")
    return value


def _require_finite_float(
    value: object,
    name: str,
    *,
    min_value: float | None = None,
    strictly_positive: bool = False,
) -> float:
    if _is_boolean_scalar(value) or not isinstance(value, (int, float)):
        raise CovenantReplayError(
            f"{name} must be a finite number (got {type(value).__name__})"
        )
    try:
        numeric = float(value)
    except OverflowError as exc:
        raise CovenantReplayError(f"{name} overflows float") from exc
    if not math.isfinite(numeric):
        raise CovenantReplayError(f"{name} must be finite (got {value!r})")
    if strictly_positive and numeric <= 0.0:
        raise CovenantReplayError(f"{name} must be strictly positive (got {numeric})")
    if min_value is not None and numeric < min_value:
        raise CovenantReplayError(f"{name} must be >= {min_value} (got {numeric})")
    return numeric


def _require_nonempty_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CovenantReplayError(f"{name} must be a non-empty string")
    return value


def _require_close(
    actual: float,
    expected: float,
    name: str,
    *,
    rel_tol: float,
    abs_tol: float,
) -> None:
    if not math.isclose(actual, expected, rel_tol=rel_tol, abs_tol=abs_tol):
        raise CovenantReplayError(
            f"{name} mismatch: actual={actual!r}, expected={expected!r}"
        )


def _parse_period_row(
    raw: object,
    expected_index: int,
    *,
    lockup_threshold: float,
    abs_tol: float,
    rel_tol: float,
) -> RealizedPeriodRow:
    prefix = f"periods[{expected_index - 1}]"
    if not isinstance(raw, Mapping):
        raise CovenantReplayError(f"{prefix} must be a mapping")
    _require_closed_key_set(
        raw,
        required_keys=_REQUIRED_PERIOD_KEYS,
        allowed_keys=_REQUIRED_PERIOD_KEYS,
        label=prefix,
    )

    period_index = _require_strict_int(
        raw.get("period_index"), f"{prefix}.period_index", min_value=1
    )
    if period_index != expected_index:
        raise CovenantReplayError(
            f"{prefix}.period_index must be contiguous ({expected_index}, got {period_index})"
        )

    cfads = _require_finite_float(raw.get("cfads_usd"), f"{prefix}.cfads_usd")
    debt_service = _require_finite_float(
        raw.get("debt_service_usd"), f"{prefix}.debt_service_usd", min_value=0.0
    )
    reserve_balance = _require_finite_float(
        raw.get("reserve_balance_usd"), f"{prefix}.reserve_balance_usd", min_value=0.0
    )
    distribution = _require_finite_float(
        raw.get("distribution_usd"), f"{prefix}.distribution_usd", min_value=0.0
    )
    covenant_locked = _require_strict_bool(
        raw.get("covenant_locked"), f"{prefix}.covenant_locked"
    )

    raw_dscr = raw.get("dscr")
    dscr: float | None
    if debt_service == 0.0:
        if raw_dscr is not None:
            raise CovenantReplayError(
                f"{prefix}.dscr must be null when debt_service_usd == 0 (got {raw_dscr!r})"
            )
        dscr = None
    else:
        dscr = _require_finite_float(raw_dscr, f"{prefix}.dscr")
        _require_close(
            dscr,
            cfads / debt_service,
            f"{prefix}.dscr",
            rel_tol=rel_tol,
            abs_tol=abs_tol,
        )

    if dscr is not None and dscr < lockup_threshold - abs_tol and not covenant_locked:
        raise CovenantReplayError(
            f"{prefix}.covenant_locked must be True when dscr ({dscr:.6f}) "
            f"< lockup_dscr_threshold ({lockup_threshold:.6f})"
        )
    if covenant_locked and distribution > abs_tol:
        raise CovenantReplayError(
            f"{prefix}.distribution_usd ({distribution}) leaks positive equity cash "
            f"while covenant_locked is True"
        )

    return RealizedPeriodRow(
        period_index=period_index,
        cfads_usd=cfads,
        debt_service_usd=debt_service,
        dscr=dscr,
        covenant_locked=covenant_locked,
        reserve_balance_usd=reserve_balance,
        distribution_usd=distribution,
    )


def _require_funded_distributions(
    rows: list[RealizedPeriodRow],
    *,
    opening_reserve: float,
    abs_tol: float,
    rel_tol: float,
) -> None:
    """Refuse a payout larger than the cash the ledger shows up to that period.

    The cash is all CFADS less debt service so far, less earlier payouts and less what was
    added to the reserve since the ledger began.
    """
    cash = 0.0
    turnover = 0.0
    for row in rows:
        cash += row.cfads_usd - row.debt_service_usd
        turnover += abs(row.cfads_usd) + row.debt_service_usd
        available = cash - (row.reserve_balance_usd - opening_reserve)
        if row.distribution_usd > abs_tol and row.distribution_usd > available + max(
            abs_tol, rel_tol * turnover
        ):
            raise CovenantReplayError(
                f"periods[{row.period_index - 1}].distribution_usd "
                f"({row.distribution_usd}) is more than the cash available "
                f"({available}) after debt service, the reserve and earlier distributions; a "
                "reserve that was filled before the first period belongs in "
                "opening_reserve_balance_usd"
            )
        cash -= row.distribution_usd


def verify_covenant_replay_ledger(
    payload: Mapping[str, object],
    *,
    abs_tol: float = 1e-6,
    rel_tol: float = 1e-9,
) -> CovenantReplayReceipt:
    """Verify an R10 realized operating settlement & covenant replay payload."""
    if not isinstance(payload, Mapping):
        raise CovenantReplayError("payload must be a mapping")
    checked_abs = _require_finite_float(abs_tol, "abs_tol", min_value=0.0)
    checked_rel = _require_finite_float(rel_tol, "rel_tol", min_value=0.0)

    schema_version = _require_nonempty_str(
        payload.get("schema_version"), "schema_version"
    )
    if schema_version != EXPECTED_SCHEMA_VERSION:
        raise CovenantReplayError(
            f"schema_version must be {EXPECTED_SCHEMA_VERSION!r} "
            f"(got {schema_version!r})"
        )
    _require_closed_key_set(
        payload,
        required_keys=_REQUIRED_ROOT_KEYS,
        allowed_keys=_ALLOWED_ROOT_KEYS,
        label="payload",
    )
    scenario_id = _require_nonempty_str(payload.get("scenario_id"), "scenario_id")
    lockup_threshold = _require_finite_float(
        payload.get("lockup_dscr_threshold"),
        "lockup_dscr_threshold",
        strictly_positive=True,
    )
    default_threshold = _require_finite_float(
        payload.get("default_dscr_threshold"),
        "default_dscr_threshold",
        strictly_positive=True,
    )
    if default_threshold > lockup_threshold:
        raise CovenantReplayError(
            f"default_dscr_threshold ({default_threshold}) cannot exceed "
            f"lockup_dscr_threshold ({lockup_threshold})"
        )

    raw_periods = payload.get("periods")
    if not isinstance(raw_periods, list) or not raw_periods:
        raise CovenantReplayError("periods must be a non-empty list")

    rows: list[RealizedPeriodRow] = []
    for idx, raw_row in enumerate(raw_periods, start=1):
        rows.append(
            _parse_period_row(
                raw_row,
                idx,
                lockup_threshold=lockup_threshold,
                abs_tol=checked_abs,
                rel_tol=checked_rel,
            )
        )

    opening_reserve = _require_finite_float(
        payload.get("opening_reserve_balance_usd", 0.0),
        "opening_reserve_balance_usd",
        min_value=0.0,
    )
    _require_funded_distributions(
        rows,
        opening_reserve=opening_reserve,
        abs_tol=checked_abs,
        rel_tol=checked_rel,
    )

    dscrs = [row.dscr for row in rows if row.dscr is not None]
    min_dscr: float | None = min(dscrs) if dscrs else None
    lockup_count = sum(1 for row in rows if row.covenant_locked)
    default_breach_count = sum(
        1
        for row in rows
        if row.dscr is not None and row.dscr < default_threshold - checked_abs
    )

    summary = payload.get("summary")
    if not isinstance(summary, Mapping):
        raise CovenantReplayError("summary must be a mapping")
    _require_closed_key_set(
        summary,
        required_keys=_REQUIRED_SUMMARY_KEYS,
        allowed_keys=_REQUIRED_SUMMARY_KEYS,
        label="summary",
    )

    summary_periods = _require_strict_int(
        summary.get("period_count"), "summary.period_count", min_value=1
    )
    if summary_periods != len(rows):
        raise CovenantReplayError(
            f"summary.period_count ({summary_periods}) != len(periods) ({len(rows)})"
        )
    summary_lockups = _require_strict_int(
        summary.get("lockup_period_count"), "summary.lockup_period_count", min_value=0
    )
    if summary_lockups != lockup_count:
        raise CovenantReplayError(
            f"summary.lockup_period_count ({summary_lockups}) != replayed ({lockup_count})"
        )
    summary_breaches = _require_strict_int(
        summary.get("default_breach_count"),
        "summary.default_breach_count",
        min_value=0,
    )
    if summary_breaches != default_breach_count:
        raise CovenantReplayError(
            f"summary.default_breach_count ({summary_breaches}) != replayed ({default_breach_count})"
        )

    raw_min_dscr = summary.get("min_dscr")
    if min_dscr is None:
        if raw_min_dscr is not None:
            raise CovenantReplayError(
                f"summary.min_dscr must be null when no period has positive debt service (got {raw_min_dscr!r})"
            )
    else:
        claimed_min_dscr = _require_finite_float(raw_min_dscr, "summary.min_dscr")
        _require_close(
            claimed_min_dscr,
            min_dscr,
            "summary.min_dscr",
            rel_tol=checked_rel,
            abs_tol=checked_abs,
        )

    canonical_bytes = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    ledger_sha256 = hashlib.sha256(canonical_bytes).hexdigest()

    return CovenantReplayReceipt(
        schema_version=schema_version,
        scenario_id=scenario_id,
        period_count=len(rows),
        lockup_dscr_threshold=lockup_threshold,
        default_dscr_threshold=default_threshold,
        min_dscr=min_dscr,
        lockup_period_count=lockup_count,
        default_breach_count=default_breach_count,
        ledger_sha256=ledger_sha256,
        lender_covenant_waiver_granted=False,
        independent_r3_approved=False,
    )


def verify_covenant_replay_file(
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_LEDGER_BYTES,
    abs_tol: float = 1e-6,
    rel_tol: float = 1e-9,
) -> CovenantReplayReceipt:
    """Verify an R10 covenant replay JSON file with fail-closed symlink/size custody."""
    checked_max = _require_strict_int(max_bytes, "max_bytes", min_value=1)
    file_path = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(file_path, flags)
    except OSError as exc:
        raise CovenantReplayError(
            f"Refused to open covenant replay file {file_path}: {exc}"
        ) from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise CovenantReplayError(
                f"Covenant replay path is not a regular file: {file_path}"
            )
        if st.st_size > checked_max:
            raise CovenantReplayError(
                f"Covenant replay file exceeds {checked_max} bytes ({st.st_size} bytes)"
            )
        with os.fdopen(fd, "rb", closefd=True) as handle:
            fd = -1
            raw_bytes = handle.read(checked_max + 1)
    finally:
        if fd >= 0:
            os.close(fd)

    if len(raw_bytes) > checked_max:
        raise CovenantReplayError(
            f"Covenant replay file exceeded {checked_max} bytes while reading"
        )

    try:
        text = raw_bytes.decode("utf-8")
        parsed = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonfinite_constant,
        )
    except CovenantReplayError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CovenantReplayError(
            f"Malformed UTF-8 or JSON in covenant replay file: {exc}"
        ) from exc

    if not isinstance(parsed, dict):
        raise CovenantReplayError("Covenant replay JSON root must be an object")

    return verify_covenant_replay_ledger(parsed, abs_tol=abs_tol, rel_tol=rel_tol)


__all__ = [
    "CovenantReplayError",
    "CovenantReplayReceipt",
    "DEFAULT_MAX_LEDGER_BYTES",
    "EXPECTED_SCHEMA_VERSION",
    "RealizedPeriodRow",
    "verify_covenant_replay_file",
    "verify_covenant_replay_ledger",
]
