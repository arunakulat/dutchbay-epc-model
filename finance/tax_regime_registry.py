"""Pluggable exact-rational tax-regime protocol, registry and statutory adapter (#2633).

Defines the canonical :class:`TaxRegime` protocol, YAML pack loader, strict
exact-rational :class:`TaxScheduleResult` ledger and verifier, and the
``lk_statutory_adapter`` implementation delegating all statutory computation to
:mod:`finance.lk_statutory_ledger`.

Design guardrails:
- Exact-rational ``fractions.Fraction`` arithmetic throughout (zero float64 loss
  across calculation or canonical JSON round-trips).
- Zero hardcoded statutory tax rates, loss windows, asset lives or ECA bands;
  every pack value is loaded from governed YAML with duplicate-key rejection and
  tamper-evident SHA-256 checks.
- Fail-closed governance: ``as_recorded_reference`` packs and all emitted
  schedules keep ``bankable=False`` and ``release_authorized=False``, carry
  ``HOLD_UNION`` and ``F5_NON_RELIANCE_NOTICE``, and never grant legal opinion
  or bankability status.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

import yaml

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from finance.lk_statutory_ledger import (
    AssessmentResult,
    CostLimitResult,
    EnhancedClaim,
    FinancialCostYear,
    ImportInvoice,
    ImportResult,
    ProjectTaxScope,
    StatutoryTerms,
    TaxAsset,
    TaxYear,
    assess,
    import_ledger,
    load_statutory_terms,
)

TAX_REGIME_PACK_SCHEMA_ID: Literal["dutchbay.tax_regime_pack.v1"] = (
    "dutchbay.tax_regime_pack.v1"
)
TAX_REGIME_SCHEDULE_SCHEMA_ID: Literal["dutchbay.tax_regime_schedule.v1"] = (
    "dutchbay.tax_regime_schedule.v1"
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGIMES_DIR = _REPO_ROOT / "config" / "tax_regimes"

_MAX_PACK_BYTES: int = 16 * 1024 * 1024  # arch01: bounded regular-file read cap
_MAX_RATIONAL_LEN: int = 256  # arch01: rational string length bound
_MONTHS_IN_YEAR: int = 12  # arch01: calendar months per year

_RATIONAL_RE = re.compile(r"-?[0-9]+(?:\.[0-9]+|/[1-9][0-9]*)?")
_CANONICAL_FRACTION_RE = re.compile(r"-?[0-9]+(?:/[1-9][0-9]*)?")
_REGIME_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,63}$")
_JURISDICTION_RE = re.compile(r"^[A-Z]{2,6}(?:_[A-Z]{2,6})?$")
_ISO4217_RE = re.compile(r"^[A-Z]{3}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

AssuranceStatus = Literal["as_recorded_reference", "counsel_verified"]
DepreciationMethod = Literal[
    "straight_line", "declining_balance_pool", "table_schedule"
]
CreditElection = Literal["none", "ptc", "itc"]
CreditMonetizationMode = Literal[
    "offset_only", "transferable_cash", "direct_pay_refundable"
]
ScheduleCreditMode = Literal[
    "none", "offset_only", "transferable_cash", "direct_pay_refundable"
]

_PACK_REQUIRED_KEYS = frozenset(
    {
        "schema_id",
        "regime_id",
        "engine_kind",
        "jurisdiction_code",
        "jurisdiction_name",
        "regime_version",
        "effective_date",
        "functional_currency",
        "assessment_year_start_month",
        "assurance_status",
        "bankable",
        "wht_rates",
        "primary_source_refs",
        "limitations",
    }
)
_PACK_OPTIONAL_KEYS = frozenset(
    {
        "statutory_terms_path",
        "statutory_terms_sha256",
        "counsel_opinion_sha256",
        "parametric_rules",
    }
)
_PARAMETRIC_RULE_KEYS = frozenset(
    {
        "statutory_cit_rate",
        "holiday_cit_rate",
        "holiday_years",
        "ebitda_interest_cap_fraction",
        "disallowed_interest_carryforward_years",
        "depreciation_method",
        "straight_line_life_years",
        "writing_down_rate",
        "depreciation_table_fractions",
        "loss_carryforward_years",
        "loss_offset_annual_allowance",
        "loss_offset_cap_fraction_above_allowance",
        "wht_gross_up_enabled",
        "indirect_non_recoverable_levy_rate_on_capex",
        "credits_enabled",
        "ptc_base_per_mwh",
        "ptc_window_years",
        "ptc_inflation_index_enabled",
        "itc_rate",
        "itc_depreciable_basis_reduction_fraction",
        "credit_monetization_mode",
        "transferability_price_per_credit_unit",
        "credit_carryforward_years",
    }
)
_WHT_KEYS = frozenset({"interest_wht_rate", "dividend_wht_rate", "service_wht_rate"})
_SOURCE_REF_REQUIRED_KEYS = frozenset({"instrument", "clause", "repository_record"})
_SOURCE_REF_OPTIONAL_KEYS = frozenset({"document_sha256"})
_ZERO = Fraction(0)
_ONE = Fraction(1)


class TaxRegimeError(ValueError):
    """Raised when a tax-regime pack, input, adapter, or schedule seal fails."""


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML loader rejecting duplicate or unhashable mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            exists = key in out
        except TypeError as exc:
            raise TaxRegimeError(
                f"unhashable YAML key in tax-regime pack: {key!r}"
            ) from exc
        if exists:
            raise TaxRegimeError(f"duplicate YAML key in tax-regime pack: {key!r}")
        out[key] = loader.construct_object(value_node, deep=deep)
    return out


_UniqueSafeLoader.add_constructor("tag:yaml.org,2002:map", _construct_unique_mapping)


def read_regular_file_bytes(
    path: Path,
    *,
    max_bytes: int = _MAX_PACK_BYTES,
    label: str = "file",
) -> bytes:
    """Read a regular non-symlink file safely via a single bounded file descriptor.

    Args:
        path: Target file path.
        max_bytes: Maximum permitted byte length.
        label: Human-readable label for error messages.

    Returns:
        Raw file bytes.

    Raises:
        TaxRegimeError: If the path is a symlink, non-regular file, or exceeds ``max_bytes``.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise TaxRegimeError(f"cannot open {label} {path}: {exc}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise TaxRegimeError(f"{label} must be a regular file: {path}")
        if info.st_size > max_bytes:
            raise TaxRegimeError(
                f"{label} exceeds size limit ({info.st_size} > {max_bytes}): {path}"
            )
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes - total + 1))  # arch01: IO chunk
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise TaxRegimeError(
                    f"{label} grew beyond size limit ({max_bytes}): {path}"
                )
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def write_regular_file_bytes(path: Path, payload: bytes) -> None:
    """Atomically write bytes to ``path``, refusing symlink targets."""
    if path.is_symlink():
        raise TaxRegimeError(f"refusing to overwrite symlink output path: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tax_regime_tmp_")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def _unique_json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise TaxRegimeError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def _reject_json_constant(token: str) -> Any:
    raise TaxRegimeError(f"non-finite JSON constant not permitted: {token!r}")


def parse_strict_json_object(raw: bytes, *, label: str = "JSON") -> dict[str, Any]:
    """Decode UTF-8 bytes into a JSON object, rejecting duplicates and non-finite tokens."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TaxRegimeError(f"{label} is not valid UTF-8") from exc
    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_unique_json_pairs,
            parse_constant=_reject_json_constant,
        )
    except json.JSONDecodeError as exc:
        raise TaxRegimeError(f"malformed {label}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise TaxRegimeError(f"{label} root must be a JSON object")
    return parsed


def _canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def _sha256_hex(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _require_non_blank(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TaxRegimeError(f"{label} must be a non-empty string")
    return value


def _require_strict_int(value: Any, label: str) -> int:
    if type(value) is not int:
        raise TaxRegimeError(
            f"{label} must be a strict int (got {type(value).__name__})"
        )
    return value


def _require_strict_bool(value: Any, label: str) -> bool:
    if type(value) is not bool:
        raise TaxRegimeError(
            f"{label} must be a strict bool (got {type(value).__name__})"
        )
    return value


def _validate_hex64(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _HEX64_RE.fullmatch(value):
        raise TaxRegimeError(f"{label} must be a 64-character lowercase hex SHA-256")
    return value


def _validate_iso4217(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _ISO4217_RE.fullmatch(value):
        raise TaxRegimeError(f"{label} must be a 3-letter uppercase ISO-4217 code")
    return value


def _validate_iso_date(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise TaxRegimeError(f"{label} must be an ISO YYYY-MM-DD string")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise TaxRegimeError(f"{label} is not a valid ISO date: {value!r}") from exc
    if parsed.isoformat() != value:
        raise TaxRegimeError(f"{label} must be canonical YYYY-MM-DD: {value!r}")
    return value


def parse_exact_rational(value: Any, label: str = "value") -> Fraction:
    """Parse an exact rational from ``Fraction``, strict ``int``, or canonical string.

    Args:
        value: ``Fraction``, non-bool ``int``, or decimal/fraction string.
        label: Field name for error messages.

    Returns:
        Exact :class:`fractions.Fraction`.

    Raises:
        TaxRegimeError: On ``bool``, ``float``, scientific notation, or malformed input.
    """
    if isinstance(value, Fraction):
        return value
    if type(value) is int:
        return Fraction(value)
    if (
        isinstance(value, str)
        and len(value) <= _MAX_RATIONAL_LEN
        and _RATIONAL_RE.fullmatch(value)
    ):
        return Fraction(value)
    raise TaxRegimeError(
        f"{label} must be an exact Fraction, strict int, or canonical rational string; "
        f"got {value!r}"
    )


def _require_fraction(
    value: Any, label: str, *, non_negative: bool = False
) -> Fraction:
    if not isinstance(value, Fraction):
        raise TaxRegimeError(
            f"{label} must be an exact Fraction (got {type(value).__name__})"
        )
    if non_negative and value < _ZERO:
        raise TaxRegimeError(f"{label} must be non-negative (got {value})")
    return value


def _require_canonical_fraction_str(value: Any, label: str) -> Fraction:
    if (
        not isinstance(value, str)
        or len(value) > _MAX_RATIONAL_LEN
        or not _CANONICAL_FRACTION_RE.fullmatch(value)
    ):
        raise TaxRegimeError(
            f"{label} must be a canonical fraction string; got {value!r}"
        )
    return Fraction(value)


def format_exact_rational(value: Fraction) -> str:
    """Serialize a :class:`Fraction` as its canonical exact rational string."""
    if not isinstance(value, Fraction):
        raise TaxRegimeError(f"expected Fraction, got {type(value).__name__}")
    return str(value)


def _require_exact_keys(
    mapping: Mapping[str, Any],
    *,
    required: frozenset[str],
    optional: frozenset[str] = frozenset(),
    label: str,
) -> None:
    keys = set(mapping)
    missing = sorted(required - keys)
    unknown = sorted(keys - required - optional)
    if missing or unknown:
        raise TaxRegimeError(
            f"{label} keys mismatch (missing={missing}, unknown={unknown})"
        )


@dataclass(frozen=True)
class PrimarySourceRef:
    """Structured primary-source statutory citation attached to a tax-regime pack."""

    instrument: str
    clause: str
    repository_record: str
    document_sha256: str | None = None

    def __post_init__(self) -> None:
        _require_non_blank(self.instrument, "instrument")
        _require_non_blank(self.clause, "clause")
        _require_non_blank(self.repository_record, "repository_record")
        if self.document_sha256 is not None:
            _validate_hex64(self.document_sha256, "document_sha256")

    def to_canonical_dict(self) -> dict[str, Any]:
        """Serialize source citation to a canonical JSON-safe mapping."""
        return {
            "instrument": self.instrument,
            "clause": self.clause,
            "repository_record": self.repository_record,
            "document_sha256": self.document_sha256,
        }

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> PrimarySourceRef:
        """Construct and validate a :class:`PrimarySourceRef` from a mapping."""
        _require_exact_keys(
            data,
            required=_SOURCE_REF_REQUIRED_KEYS,
            optional=_SOURCE_REF_OPTIONAL_KEYS,
            label="primary_source_ref",
        )
        return cls(
            instrument=data["instrument"],
            clause=data["clause"],
            repository_record=data["repository_record"],
            document_sha256=data.get("document_sha256"),
        )


@dataclass(frozen=True)
class WhtRates:
    """Exact-rational default withholding-tax rates declared by a regime pack."""

    interest_wht_rate: Fraction = _ZERO
    dividend_wht_rate: Fraction = _ZERO
    service_wht_rate: Fraction = _ZERO

    def __post_init__(self) -> None:
        for name in ("interest_wht_rate", "dividend_wht_rate", "service_wht_rate"):
            val = _require_fraction(getattr(self, name), name, non_negative=True)
            if val > _ONE:
                raise TaxRegimeError(f"{name} must lie in [0, 1]; got {val}")

    def to_canonical_dict(self) -> dict[str, str]:
        """Serialize WHT rates as canonical exact rational strings."""
        return {
            "interest_wht_rate": format_exact_rational(self.interest_wht_rate),
            "dividend_wht_rate": format_exact_rational(self.dividend_wht_rate),
            "service_wht_rate": format_exact_rational(self.service_wht_rate),
        }

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> WhtRates:
        """Parse and validate exact-rational WHT rates from a mapping."""
        _require_exact_keys(data, required=_WHT_KEYS, label="wht_rates")
        return cls(
            interest_wht_rate=parse_exact_rational(
                data["interest_wht_rate"], "wht_rates.interest_wht_rate"
            ),
            dividend_wht_rate=parse_exact_rational(
                data["dividend_wht_rate"], "wht_rates.dividend_wht_rate"
            ),
            service_wht_rate=parse_exact_rational(
                data["service_wht_rate"], "wht_rates.service_wht_rate"
            ),
        )


def _parse_optional_nonneg_int(value: Any, label: str) -> int | None:
    if value is None:
        return None
    parsed = _require_strict_int(value, label)
    if parsed < 0:
        raise TaxRegimeError(f"{label} must be non-negative; got {parsed}")
    return parsed


def _parse_optional_fraction(value: Any, label: str) -> Fraction | None:
    if value is None:
        return None
    return parse_exact_rational(value, label)


@dataclass(frozen=True)
class ParametricTaxRules:
    """Declarative exact-rational corporate-tax rules loaded strictly from YAML."""

    statutory_cit_rate: Fraction
    holiday_cit_rate: Fraction
    holiday_years: int
    ebitda_interest_cap_fraction: Fraction | None
    disallowed_interest_carryforward_years: int | None
    depreciation_method: DepreciationMethod
    straight_line_life_years: int | None
    writing_down_rate: Fraction | None
    depreciation_table_fractions: tuple[Fraction, ...] | None
    loss_carryforward_years: int | None
    loss_offset_annual_allowance: Fraction
    loss_offset_cap_fraction_above_allowance: Fraction
    wht_gross_up_enabled: bool
    indirect_non_recoverable_levy_rate_on_capex: Fraction
    credits_enabled: bool
    ptc_base_per_mwh: Fraction
    ptc_window_years: int
    ptc_inflation_index_enabled: bool
    itc_rate: Fraction
    itc_depreciable_basis_reduction_fraction: Fraction
    credit_monetization_mode: CreditMonetizationMode
    transferability_price_per_credit_unit: Fraction
    credit_carryforward_years: int | None

    def __post_init__(self) -> None:
        cit = _require_fraction(self.statutory_cit_rate, "statutory_cit_rate")
        if not _ZERO < cit < _ONE:
            raise TaxRegimeError(f"statutory_cit_rate must lie in (0, 1); got {cit}")
        hol = _require_fraction(
            self.holiday_cit_rate, "holiday_cit_rate", non_negative=True
        )
        if hol >= _ONE:
            raise TaxRegimeError(f"holiday_cit_rate must lie in [0, 1); got {hol}")
        if hol > cit:
            raise TaxRegimeError(
                f"holiday_cit_rate ({hol}) must not exceed statutory_cit_rate ({cit})"
            )
        if _require_strict_int(self.holiday_years, "holiday_years") < 0:
            raise TaxRegimeError("holiday_years must be non-negative")
        if self.ebitda_interest_cap_fraction is not None:
            cap = _require_fraction(
                self.ebitda_interest_cap_fraction, "ebitda_interest_cap_fraction"
            )
            if not _ZERO < cap <= _ONE:
                raise TaxRegimeError(
                    f"ebitda_interest_cap_fraction must lie in (0, 1]; got {cap}"
                )
        if (
            self.disallowed_interest_carryforward_years is not None
            and _require_strict_int(
                self.disallowed_interest_carryforward_years,
                "disallowed_interest_carryforward_years",
            )
            < 0
        ):
            raise TaxRegimeError(
                "disallowed_interest_carryforward_years must be non-negative"
            )
        if self.depreciation_method == "straight_line":
            life = _require_strict_int(
                self.straight_line_life_years, "straight_line_life_years"
            )
            if life < 1:
                raise TaxRegimeError("straight_line_life_years must be >= 1")
            if (
                self.writing_down_rate is not None
                or self.depreciation_table_fractions is not None
            ):
                raise TaxRegimeError(
                    "straight_line depreciation forbids writing_down_rate and depreciation_table_fractions"
                )
        elif self.depreciation_method == "declining_balance_pool":
            wdr = _require_fraction(self.writing_down_rate, "writing_down_rate")
            if not _ZERO < wdr <= _ONE:
                raise TaxRegimeError(f"writing_down_rate must lie in (0, 1]; got {wdr}")
            if (
                self.straight_line_life_years is not None
                or self.depreciation_table_fractions is not None
            ):
                raise TaxRegimeError(
                    "declining_balance_pool forbids straight_line_life_years and depreciation_table_fractions"
                )
        elif self.depreciation_method == "table_schedule":
            if (
                self.straight_line_life_years is not None
                or self.writing_down_rate is not None
            ):
                raise TaxRegimeError(
                    "table_schedule forbids straight_line_life_years and writing_down_rate"
                )
            table = self.depreciation_table_fractions
            if not isinstance(table, tuple) or not table:
                raise TaxRegimeError(
                    "depreciation_table_fractions must be a non-empty tuple"
                )
            for item in table:
                _require_fraction(
                    item, "depreciation_table_fractions[]", non_negative=True
                )
            if sum(table, _ZERO) != _ONE:
                raise TaxRegimeError(
                    f"depreciation_table_fractions must sum exactly to 1; got {sum(table, _ZERO)}"
                )
        else:
            raise TaxRegimeError(
                f"invalid depreciation_method: {self.depreciation_method!r}"
            )
        if (
            self.loss_carryforward_years is not None
            and _require_strict_int(
                self.loss_carryforward_years, "loss_carryforward_years"
            )
            < 0
        ):
            raise TaxRegimeError("loss_carryforward_years must be non-negative")
        _require_fraction(
            self.loss_offset_annual_allowance,
            "loss_offset_annual_allowance",
            non_negative=True,
        )
        loss_cap = _require_fraction(
            self.loss_offset_cap_fraction_above_allowance,
            "loss_offset_cap_fraction_above_allowance",
        )
        if not _ZERO < loss_cap <= _ONE:
            raise TaxRegimeError(
                f"loss_offset_cap_fraction_above_allowance must lie in (0, 1]; got {loss_cap}"
            )
        _require_strict_bool(self.wht_gross_up_enabled, "wht_gross_up_enabled")
        levy = _require_fraction(
            self.indirect_non_recoverable_levy_rate_on_capex,
            "indirect_non_recoverable_levy_rate_on_capex",
            non_negative=True,
        )
        if levy >= _ONE:
            raise TaxRegimeError(
                f"indirect_non_recoverable_levy_rate_on_capex must lie in [0, 1); got {levy}"
            )
        _require_strict_bool(self.credits_enabled, "credits_enabled")
        _require_fraction(self.ptc_base_per_mwh, "ptc_base_per_mwh", non_negative=True)
        if _require_strict_int(self.ptc_window_years, "ptc_window_years") < 0:
            raise TaxRegimeError("ptc_window_years must be non-negative")
        _require_strict_bool(
            self.ptc_inflation_index_enabled, "ptc_inflation_index_enabled"
        )
        itc = _require_fraction(self.itc_rate, "itc_rate", non_negative=True)
        if itc >= _ONE:
            raise TaxRegimeError(f"itc_rate must lie in [0, 1); got {itc}")
        basis_red = _require_fraction(
            self.itc_depreciable_basis_reduction_fraction,
            "itc_depreciable_basis_reduction_fraction",
            non_negative=True,
        )
        if basis_red > _ONE:
            raise TaxRegimeError(
                f"itc_depreciable_basis_reduction_fraction must lie in [0, 1]; got {basis_red}"
            )
        if self.credit_monetization_mode not in (
            "offset_only",
            "transferable_cash",
            "direct_pay_refundable",
        ):
            raise TaxRegimeError(
                f"invalid credit_monetization_mode: {self.credit_monetization_mode!r}"
            )
        t_price = _require_fraction(
            self.transferability_price_per_credit_unit,
            "transferability_price_per_credit_unit",
        )
        if not _ZERO < t_price <= _ONE:
            raise TaxRegimeError(
                f"transferability_price_per_credit_unit must lie in (0, 1]; got {t_price}"
            )
        if (
            self.credit_carryforward_years is not None
            and _require_strict_int(
                self.credit_carryforward_years, "credit_carryforward_years"
            )
            < 0
        ):
            raise TaxRegimeError("credit_carryforward_years must be non-negative")

    def to_canonical_dict(self) -> dict[str, Any]:
        """Serialize parametric tax rules using canonical exact rational strings."""
        return {
            "statutory_cit_rate": format_exact_rational(self.statutory_cit_rate),
            "holiday_cit_rate": format_exact_rational(self.holiday_cit_rate),
            "holiday_years": self.holiday_years,
            "ebitda_interest_cap_fraction": (
                None
                if self.ebitda_interest_cap_fraction is None
                else format_exact_rational(self.ebitda_interest_cap_fraction)
            ),
            "disallowed_interest_carryforward_years": (
                self.disallowed_interest_carryforward_years
            ),
            "depreciation_method": self.depreciation_method,
            "straight_line_life_years": self.straight_line_life_years,
            "writing_down_rate": (
                None
                if self.writing_down_rate is None
                else format_exact_rational(self.writing_down_rate)
            ),
            "depreciation_table_fractions": (
                None
                if self.depreciation_table_fractions is None
                else [
                    format_exact_rational(x) for x in self.depreciation_table_fractions
                ]
            ),
            "loss_carryforward_years": self.loss_carryforward_years,
            "loss_offset_annual_allowance": format_exact_rational(
                self.loss_offset_annual_allowance
            ),
            "loss_offset_cap_fraction_above_allowance": format_exact_rational(
                self.loss_offset_cap_fraction_above_allowance
            ),
            "wht_gross_up_enabled": self.wht_gross_up_enabled,
            "indirect_non_recoverable_levy_rate_on_capex": format_exact_rational(
                self.indirect_non_recoverable_levy_rate_on_capex
            ),
            "credits_enabled": self.credits_enabled,
            "ptc_base_per_mwh": format_exact_rational(self.ptc_base_per_mwh),
            "ptc_window_years": self.ptc_window_years,
            "ptc_inflation_index_enabled": self.ptc_inflation_index_enabled,
            "itc_rate": format_exact_rational(self.itc_rate),
            "itc_depreciable_basis_reduction_fraction": format_exact_rational(
                self.itc_depreciable_basis_reduction_fraction
            ),
            "credit_monetization_mode": self.credit_monetization_mode,
            "transferability_price_per_credit_unit": format_exact_rational(
                self.transferability_price_per_credit_unit
            ),
            "credit_carryforward_years": self.credit_carryforward_years,
        }

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> ParametricTaxRules:
        """Parse and validate parametric tax rules from a YAML/JSON mapping."""
        _require_exact_keys(
            data, required=_PARAMETRIC_RULE_KEYS, label="parametric_rules"
        )
        raw_table = data["depreciation_table_fractions"]
        table: tuple[Fraction, ...] | None
        if raw_table is None:
            table = None
        elif isinstance(raw_table, list):
            table = tuple(
                parse_exact_rational(item, "depreciation_table_fractions[]")
                for item in raw_table
            )
        else:
            raise TaxRegimeError("depreciation_table_fractions must be a list or null")
        return cls(
            statutory_cit_rate=parse_exact_rational(
                data["statutory_cit_rate"], "parametric_rules.statutory_cit_rate"
            ),
            holiday_cit_rate=parse_exact_rational(
                data["holiday_cit_rate"], "parametric_rules.holiday_cit_rate"
            ),
            holiday_years=_require_strict_int(
                data["holiday_years"], "parametric_rules.holiday_years"
            ),
            ebitda_interest_cap_fraction=_parse_optional_fraction(
                data["ebitda_interest_cap_fraction"],
                "parametric_rules.ebitda_interest_cap_fraction",
            ),
            disallowed_interest_carryforward_years=_parse_optional_nonneg_int(
                data["disallowed_interest_carryforward_years"],
                "parametric_rules.disallowed_interest_carryforward_years",
            ),
            depreciation_method=data["depreciation_method"],
            straight_line_life_years=_parse_optional_nonneg_int(
                data["straight_line_life_years"],
                "parametric_rules.straight_line_life_years",
            ),
            writing_down_rate=_parse_optional_fraction(
                data["writing_down_rate"], "parametric_rules.writing_down_rate"
            ),
            depreciation_table_fractions=table,
            loss_carryforward_years=_parse_optional_nonneg_int(
                data["loss_carryforward_years"],
                "parametric_rules.loss_carryforward_years",
            ),
            loss_offset_annual_allowance=parse_exact_rational(
                data["loss_offset_annual_allowance"],
                "parametric_rules.loss_offset_annual_allowance",
            ),
            loss_offset_cap_fraction_above_allowance=parse_exact_rational(
                data["loss_offset_cap_fraction_above_allowance"],
                "parametric_rules.loss_offset_cap_fraction_above_allowance",
            ),
            wht_gross_up_enabled=data["wht_gross_up_enabled"],
            indirect_non_recoverable_levy_rate_on_capex=parse_exact_rational(
                data["indirect_non_recoverable_levy_rate_on_capex"],
                "parametric_rules.indirect_non_recoverable_levy_rate_on_capex",
            ),
            credits_enabled=data["credits_enabled"],
            ptc_base_per_mwh=parse_exact_rational(
                data["ptc_base_per_mwh"], "parametric_rules.ptc_base_per_mwh"
            ),
            ptc_window_years=_require_strict_int(
                data["ptc_window_years"], "parametric_rules.ptc_window_years"
            ),
            ptc_inflation_index_enabled=data["ptc_inflation_index_enabled"],
            itc_rate=parse_exact_rational(
                data["itc_rate"], "parametric_rules.itc_rate"
            ),
            itc_depreciable_basis_reduction_fraction=parse_exact_rational(
                data["itc_depreciable_basis_reduction_fraction"],
                "parametric_rules.itc_depreciable_basis_reduction_fraction",
            ),
            credit_monetization_mode=data["credit_monetization_mode"],
            transferability_price_per_credit_unit=parse_exact_rational(
                data["transferability_price_per_credit_unit"],
                "parametric_rules.transferability_price_per_credit_unit",
            ),
            credit_carryforward_years=_parse_optional_nonneg_int(
                data["credit_carryforward_years"],
                "parametric_rules.credit_carryforward_years",
            ),
        )


@dataclass(frozen=True)
class TaxRegimeMetadata:
    """Validated metadata loaded from a ``dutchbay.tax_regime_pack.v1`` YAML pack."""

    schema_id: Literal["dutchbay.tax_regime_pack.v1"]
    regime_id: str
    engine_kind: str
    jurisdiction_code: str
    jurisdiction_name: str
    regime_version: str
    effective_date: str
    functional_currency: str
    primary_source_refs: tuple[PrimarySourceRef, ...]
    assurance_status: AssuranceStatus
    bankable: bool
    pack_sha256: str
    assessment_year_start_month: int
    wht_rates: WhtRates = WhtRates()
    statutory_terms_path: str | None = None
    statutory_terms_sha256: str | None = None
    counsel_opinion_sha256: str | None = None
    limitations: str = ""
    parametric_rules: ParametricTaxRules | None = None

    def __post_init__(self) -> None:
        if self.schema_id != TAX_REGIME_PACK_SCHEMA_ID:
            raise TaxRegimeError(
                f"schema_id must equal {TAX_REGIME_PACK_SCHEMA_ID!r}; "
                f"got {self.schema_id!r}"
            )
        if not isinstance(self.regime_id, str) or not _REGIME_ID_RE.fullmatch(
            self.regime_id
        ):
            raise TaxRegimeError(f"invalid regime_id: {self.regime_id!r}")
        _require_non_blank(self.engine_kind, "engine_kind")
        if not isinstance(
            self.jurisdiction_code, str
        ) or not _JURISDICTION_RE.fullmatch(self.jurisdiction_code):
            raise TaxRegimeError(
                f"invalid jurisdiction_code: {self.jurisdiction_code!r}"
            )
        _require_non_blank(self.jurisdiction_name, "jurisdiction_name")
        _require_non_blank(self.regime_version, "regime_version")
        _validate_iso_date(self.effective_date, "effective_date")
        _validate_iso4217(self.functional_currency, "functional_currency")
        if (
            not isinstance(self.primary_source_refs, tuple)
            or not self.primary_source_refs
        ):
            raise TaxRegimeError("primary_source_refs must be a non-empty tuple")
        for ref in self.primary_source_refs:
            if not isinstance(ref, PrimarySourceRef):
                raise TaxRegimeError(
                    "primary_source_refs entries must be PrimarySourceRef"
                )
        if self.assurance_status not in ("as_recorded_reference", "counsel_verified"):
            raise TaxRegimeError(f"invalid assurance_status: {self.assurance_status!r}")
        _require_strict_bool(self.bankable, "bankable")
        if self.bankable is not False:
            raise TaxRegimeError(
                "bankable must remain False in tax-regime packs pending owner/counsel authorization"
            )
        if self.assurance_status == "counsel_verified":
            _validate_hex64(self.counsel_opinion_sha256, "counsel_opinion_sha256")
        elif self.counsel_opinion_sha256 is not None:
            _validate_hex64(self.counsel_opinion_sha256, "counsel_opinion_sha256")
        _validate_hex64(self.pack_sha256, "pack_sha256")
        month = _require_strict_int(
            self.assessment_year_start_month, "assessment_year_start_month"
        )
        if not 1 <= month <= _MONTHS_IN_YEAR:
            raise TaxRegimeError(
                f"assessment_year_start_month must lie in [1, {_MONTHS_IN_YEAR}]; got {month}"
            )
        if not isinstance(self.wht_rates, WhtRates):
            raise TaxRegimeError("wht_rates must be a WhtRates instance")
        if (self.statutory_terms_path is None) != (self.statutory_terms_sha256 is None):
            raise TaxRegimeError(
                "statutory_terms_path and statutory_terms_sha256 must be supplied together"
            )
        if self.statutory_terms_path is not None:
            _require_non_blank(self.statutory_terms_path, "statutory_terms_path")
            _validate_hex64(self.statutory_terms_sha256, "statutory_terms_sha256")
        if not isinstance(self.limitations, str):
            raise TaxRegimeError("limitations must be a string")
        if self.parametric_rules is not None and not isinstance(
            self.parametric_rules, ParametricTaxRules
        ):
            raise TaxRegimeError(
                "parametric_rules must be a ParametricTaxRules instance or None"
            )
        if self.engine_kind == "parametric_corporate_tax":
            if self.parametric_rules is None:
                raise TaxRegimeError(
                    "parametric_corporate_tax requires parametric_rules"
                )
            if self.parametric_rules.wht_gross_up_enabled and any(
                rate >= _ONE
                for rate in (
                    self.wht_rates.interest_wht_rate,
                    self.wht_rates.dividend_wht_rate,
                    self.wht_rates.service_wht_rate,
                )
            ):
                raise TaxRegimeError(
                    "wht_gross_up_enabled=True requires all WHT rates strictly below 1"
                )
        elif self.engine_kind == "lk_statutory_adapter" and (
            self.parametric_rules is not None
        ):
            raise TaxRegimeError(
                "lk_statutory_adapter must not define parametric_rules"
            )

    def to_canonical_dict(self) -> dict[str, Any]:
        """Serialize metadata to a canonical JSON-safe mapping."""
        return {
            "schema_id": self.schema_id,
            "regime_id": self.regime_id,
            "engine_kind": self.engine_kind,
            "jurisdiction_code": self.jurisdiction_code,
            "jurisdiction_name": self.jurisdiction_name,
            "regime_version": self.regime_version,
            "effective_date": self.effective_date,
            "functional_currency": self.functional_currency,
            "assessment_year_start_month": self.assessment_year_start_month,
            "assurance_status": self.assurance_status,
            "bankable": self.bankable,
            "pack_sha256": self.pack_sha256,
            "wht_rates": self.wht_rates.to_canonical_dict(),
            "primary_source_refs": [
                ref.to_canonical_dict() for ref in self.primary_source_refs
            ],
            "statutory_terms_path": self.statutory_terms_path,
            "statutory_terms_sha256": self.statutory_terms_sha256,
            "counsel_opinion_sha256": self.counsel_opinion_sha256,
            "limitations": self.limitations,
            "parametric_rules": (
                None
                if self.parametric_rules is None
                else self.parametric_rules.to_canonical_dict()
            ),
        }

    @classmethod
    def from_canonical_dict(cls, data: Mapping[str, Any]) -> TaxRegimeMetadata:
        """Reconstruct and validate metadata from its canonical mapping form."""
        expected = _PACK_REQUIRED_KEYS | _PACK_OPTIONAL_KEYS | {"pack_sha256"}
        _require_exact_keys(data, required=expected, label="TaxRegimeMetadata")
        raw_refs = data["primary_source_refs"]
        if not isinstance(raw_refs, list):
            raise TaxRegimeError("primary_source_refs must be a list")
        refs = tuple(
            (
                PrimarySourceRef.from_mapping(item)
                if isinstance(item, Mapping)
                else (_ for _ in ()).throw(
                    TaxRegimeError("primary_source_ref entry must be a mapping")
                )
            )
            for item in raw_refs
        )
        raw_wht = data["wht_rates"]
        if not isinstance(raw_wht, Mapping):
            raise TaxRegimeError("wht_rates must be a mapping")
        raw_param = data["parametric_rules"]
        if raw_param is None:
            param_rules: ParametricTaxRules | None = None
        elif isinstance(raw_param, Mapping):
            param_rules = ParametricTaxRules.from_mapping(raw_param)
        else:
            raise TaxRegimeError("parametric_rules must be a mapping or null")
        return cls(
            schema_id=data["schema_id"],
            regime_id=data["regime_id"],
            engine_kind=data["engine_kind"],
            jurisdiction_code=data["jurisdiction_code"],
            jurisdiction_name=data["jurisdiction_name"],
            regime_version=data["regime_version"],
            effective_date=data["effective_date"],
            functional_currency=data["functional_currency"],
            assessment_year_start_month=data["assessment_year_start_month"],
            assurance_status=data["assurance_status"],
            bankable=data["bankable"],
            pack_sha256=data["pack_sha256"],
            wht_rates=WhtRates.from_mapping(raw_wht),
            primary_source_refs=refs,
            statutory_terms_path=data["statutory_terms_path"],
            statutory_terms_sha256=data["statutory_terms_sha256"],
            counsel_opinion_sha256=data["counsel_opinion_sha256"],
            limitations=data["limitations"],
            parametric_rules=param_rules,
        )


@dataclass(frozen=True)
class AnnualBookAndTaxPeriodInput:
    """One assessment year's exact-rational book and tax inputs."""

    year: int
    ebitda: Fraction
    interest_expense: Fraction
    debt_instrument_value: Fraction
    issued_capital_and_reserves: Fraction
    evidence_ref: str
    book_depreciation: Fraction = _ZERO
    cross_border_interest_paid: Fraction = _ZERO
    dividends_declared: Fraction = _ZERO
    cross_border_service_fees: Fraction = _ZERO
    capex_addition: Fraction = _ZERO
    generation_mwh: Fraction = _ZERO
    cpi_index: Fraction | None = None

    def __post_init__(self) -> None:
        _require_strict_int(self.year, "year")
        _require_fraction(self.ebitda, "ebitda", non_negative=False)
        for name in (
            "interest_expense",
            "debt_instrument_value",
            "issued_capital_and_reserves",
            "book_depreciation",
            "cross_border_interest_paid",
            "dividends_declared",
            "cross_border_service_fees",
            "capex_addition",
            "generation_mwh",
        ):
            _require_fraction(getattr(self, name), name, non_negative=True)
        if self.cpi_index is not None:
            cpi = _require_fraction(self.cpi_index, "cpi_index")
            if cpi <= _ZERO:
                raise TaxRegimeError(f"cpi_index must be positive; got {cpi}")
        _require_non_blank(self.evidence_ref, "evidence_ref")


@dataclass(frozen=True)
class TaxRegimeInput:
    """Canonical input container accepted by every :class:`TaxRegime` adapter."""

    project_id: str
    taxpayer_entity: str
    currency: str
    periods: tuple[AnnualBookAndTaxPeriodInput, ...]
    lk_assets: tuple[TaxAsset, ...] = ()
    lk_enhanced_claims: tuple[EnhancedClaim, ...] = ()
    lk_import_invoices: tuple[ImportInvoice, ...] = ()
    lk_scope: ProjectTaxScope | None = None
    credit_election: CreditElection = "none"
    credit_monetization_override: CreditMonetizationMode | None = None
    base_cpi_index: Fraction | None = None
    holiday_enabled: bool = False
    holiday_clawback_breach_year: int | None = None

    def __post_init__(self) -> None:
        _require_non_blank(self.project_id, "project_id")
        _require_non_blank(self.taxpayer_entity, "taxpayer_entity")
        _validate_iso4217(self.currency, "currency")
        if not isinstance(self.periods, tuple) or not self.periods:
            raise TaxRegimeError("periods must be a non-empty tuple")
        for period in self.periods:
            if not isinstance(period, AnnualBookAndTaxPeriodInput):
                raise TaxRegimeError(
                    "periods entries must be AnnualBookAndTaxPeriodInput"
                )
        for prev, curr in zip(self.periods, self.periods[1:], strict=False):
            if curr.year != prev.year + 1:
                raise TaxRegimeError(
                    f"periods must be strictly consecutive (got {prev.year} -> {curr.year})"
                )
        if not isinstance(self.lk_assets, tuple) or not all(
            isinstance(a, TaxAsset) for a in self.lk_assets
        ):
            raise TaxRegimeError("lk_assets must be a tuple of TaxAsset")
        if not isinstance(self.lk_enhanced_claims, tuple) or not all(
            isinstance(c, EnhancedClaim) for c in self.lk_enhanced_claims
        ):
            raise TaxRegimeError("lk_enhanced_claims must be a tuple of EnhancedClaim")
        if not isinstance(self.lk_import_invoices, tuple) or not all(
            isinstance(i, ImportInvoice) for i in self.lk_import_invoices
        ):
            raise TaxRegimeError("lk_import_invoices must be a tuple of ImportInvoice")
        if self.lk_scope is not None and not isinstance(self.lk_scope, ProjectTaxScope):
            raise TaxRegimeError("lk_scope must be a ProjectTaxScope or None")
        if self.credit_election not in ("none", "ptc", "itc"):
            raise TaxRegimeError(
                "PTC and ITC are mutually exclusive; credit_election must be "
                f"'none', 'ptc', or 'itc' (got {self.credit_election!r})"
            )
        if self.credit_monetization_override is not None and (
            self.credit_monetization_override
            not in ("offset_only", "transferable_cash", "direct_pay_refundable")
        ):
            raise TaxRegimeError(
                f"invalid credit_monetization_override: {self.credit_monetization_override!r}"
            )
        if self.base_cpi_index is not None:
            bcpi = _require_fraction(self.base_cpi_index, "base_cpi_index")
            if bcpi <= _ZERO:
                raise TaxRegimeError(f"base_cpi_index must be positive; got {bcpi}")
        _require_strict_bool(self.holiday_enabled, "holiday_enabled")
        if self.holiday_clawback_breach_year is not None:
            _require_strict_int(
                self.holiday_clawback_breach_year, "holiday_clawback_breach_year"
            )


@dataclass(frozen=True)
class AnnualTaxLedgerRow:
    """Exact-rational annual book-to-tax bridge row.

    Sign conventions:
    - ``deferred_tax_movement`` = ``cit_rate * (tax_depreciation - book_depreciation)``;
      positive denotes deferred-tax liability (DTL) creation when accelerated tax
      depreciation exceeds book depreciation, and negative denotes DTL reversal.
    - ``cash_tax_payable`` equals ``gross_cit - tax_credits_applied`` (non-negative
      in non-refundable regimes; negative values denote net monetized/refundable
      tax-credit cash inflows in credit-enabled parametric regimes).
    - ``total_tax_and_levy_cash_outflow`` equals ``cash_tax_payable + wht_interest +
      wht_dividends + wht_services + indirect_tax_non_recoverable``.
    - ``gross_cit`` includes any ``holiday_clawback_tax`` charged in a breach year.
    - ``disallowed_interest_expired``, ``closing_disallowed_interest_pool``, and
      ``credit_expired`` explicitly record expired carryforwards and closing pools so
      statutory carryforward conservation is auditable without silent expiry.
    """

    year: int
    ebitda: Fraction
    book_depreciation: Fraction
    tax_depreciation: Fraction
    enhanced_allowance: Fraction
    interest_expense: Fraction
    deductible_interest: Fraction
    disallowed_interest: Fraction
    loss_carryforward_used: Fraction
    loss_expired: Fraction
    closing_loss_pool: Fraction
    taxable_income: Fraction
    gross_cit: Fraction
    tax_credits_applied: Fraction
    cash_tax_payable: Fraction
    deferred_tax_movement: Fraction
    wht_interest: Fraction
    wht_dividends: Fraction
    indirect_tax_non_recoverable: Fraction
    total_tax_and_levy_cash_outflow: Fraction
    wht_services: Fraction = _ZERO
    holiday_clawback_tax: Fraction = _ZERO
    closing_credit_carryforward_pool: Fraction = _ZERO
    applied_cit_rate: Fraction | None = None
    disallowed_interest_expired: Fraction = _ZERO
    closing_disallowed_interest_pool: Fraction = _ZERO
    credit_expired: Fraction = _ZERO

    def __post_init__(self) -> None:
        _require_strict_int(self.year, "year")
        for signed in (
            "ebitda",
            "deferred_tax_movement",
            "cash_tax_payable",
            "total_tax_and_levy_cash_outflow",
        ):
            _require_fraction(getattr(self, signed), signed, non_negative=False)
        for non_neg in (
            "book_depreciation",
            "tax_depreciation",
            "enhanced_allowance",
            "interest_expense",
            "deductible_interest",
            "disallowed_interest",
            "loss_carryforward_used",
            "loss_expired",
            "closing_loss_pool",
            "taxable_income",
            "gross_cit",
            "tax_credits_applied",
            "wht_interest",
            "wht_dividends",
            "wht_services",
            "holiday_clawback_tax",
            "closing_credit_carryforward_pool",
            "indirect_tax_non_recoverable",
            "disallowed_interest_expired",
            "closing_disallowed_interest_pool",
            "credit_expired",
        ):
            _require_fraction(getattr(self, non_neg), non_neg, non_negative=True)
        if self.applied_cit_rate is not None:
            rate = _require_fraction(
                self.applied_cit_rate, "applied_cit_rate", non_negative=True
            )
            if rate >= _ONE:
                raise TaxRegimeError(f"applied_cit_rate must lie in [0, 1); got {rate}")

    def to_canonical_dict(self) -> dict[str, Any]:
        """Serialize row using exact rational strings."""
        return {
            "year": self.year,
            "ebitda": format_exact_rational(self.ebitda),
            "book_depreciation": format_exact_rational(self.book_depreciation),
            "tax_depreciation": format_exact_rational(self.tax_depreciation),
            "enhanced_allowance": format_exact_rational(self.enhanced_allowance),
            "interest_expense": format_exact_rational(self.interest_expense),
            "deductible_interest": format_exact_rational(self.deductible_interest),
            "disallowed_interest": format_exact_rational(self.disallowed_interest),
            "loss_carryforward_used": format_exact_rational(
                self.loss_carryforward_used
            ),
            "loss_expired": format_exact_rational(self.loss_expired),
            "closing_loss_pool": format_exact_rational(self.closing_loss_pool),
            "taxable_income": format_exact_rational(self.taxable_income),
            "gross_cit": format_exact_rational(self.gross_cit),
            "tax_credits_applied": format_exact_rational(self.tax_credits_applied),
            "cash_tax_payable": format_exact_rational(self.cash_tax_payable),
            "deferred_tax_movement": format_exact_rational(self.deferred_tax_movement),
            "wht_interest": format_exact_rational(self.wht_interest),
            "wht_dividends": format_exact_rational(self.wht_dividends),
            "wht_services": format_exact_rational(self.wht_services),
            "holiday_clawback_tax": format_exact_rational(self.holiday_clawback_tax),
            "closing_credit_carryforward_pool": format_exact_rational(
                self.closing_credit_carryforward_pool
            ),
            "applied_cit_rate": (
                None
                if self.applied_cit_rate is None
                else format_exact_rational(self.applied_cit_rate)
            ),
            "indirect_tax_non_recoverable": format_exact_rational(
                self.indirect_tax_non_recoverable
            ),
            "total_tax_and_levy_cash_outflow": format_exact_rational(
                self.total_tax_and_levy_cash_outflow
            ),
            "disallowed_interest_expired": format_exact_rational(
                self.disallowed_interest_expired
            ),
            "closing_disallowed_interest_pool": format_exact_rational(
                self.closing_disallowed_interest_pool
            ),
            "credit_expired": format_exact_rational(self.credit_expired),
        }

    @classmethod
    def from_canonical_dict(cls, data: Mapping[str, Any]) -> AnnualTaxLedgerRow:
        """Reconstruct a row from canonical exact rational strings."""
        expected = frozenset(
            {
                "year",
                "ebitda",
                "book_depreciation",
                "tax_depreciation",
                "enhanced_allowance",
                "interest_expense",
                "deductible_interest",
                "disallowed_interest",
                "loss_carryforward_used",
                "loss_expired",
                "closing_loss_pool",
                "taxable_income",
                "gross_cit",
                "tax_credits_applied",
                "cash_tax_payable",
                "deferred_tax_movement",
                "wht_interest",
                "wht_dividends",
                "wht_services",
                "holiday_clawback_tax",
                "closing_credit_carryforward_pool",
                "applied_cit_rate",
                "indirect_tax_non_recoverable",
                "total_tax_and_levy_cash_outflow",
            }
        )
        optional_expiry = frozenset(
            {
                "disallowed_interest_expired",
                "closing_disallowed_interest_pool",
                "credit_expired",
            }
        )
        if not isinstance(data, Mapping):
            raise TaxRegimeError("AnnualTaxLedgerRow must be a mapping")
        keys = set(data.keys())
        missing = sorted(expected - keys)
        extra = sorted(keys - (expected | optional_expiry))
        if missing or extra:
            raise TaxRegimeError(
                f"AnnualTaxLedgerRow key mismatch: missing={missing}, unexpected={extra}"
            )
        raw_rate = data["applied_cit_rate"]
        applied_rate = (
            None
            if raw_rate is None
            else _require_canonical_fraction_str(
                raw_rate, "annual_row.applied_cit_rate"
            )
        )
        return cls(
            year=_require_strict_int(data["year"], "annual_row.year"),
            applied_cit_rate=applied_rate,
            **{
                k: _require_canonical_fraction_str(data[k], f"annual_row.{k}")
                for k in expected - {"year", "applied_cit_rate"}
            },
            **{
                k: (
                    _require_canonical_fraction_str(data[k], f"annual_row.{k}")
                    if k in data
                    else _ZERO
                )
                for k in optional_expiry
            },
        )


def _validate_assessment_result(native: AssessmentResult) -> AssessmentResult:
    if not isinstance(native, AssessmentResult) or not isinstance(
        native.financial_cost, CostLimitResult
    ):
        raise TaxRegimeError("invalid AssessmentResult record")
    fc = native.financial_cost
    _require_strict_int(native.year, "assessment_row.year")
    _require_strict_int(fc.year, "financial_cost.year")
    if fc.year != native.year:
        raise TaxRegimeError(
            f"year {native.year} financial_cost.year ({fc.year}) disagrees with native year"
        )
    for fc_field in (
        "current_limit",
        "current_deduction",
        "prior_deduction",
        "current_denial",
        "expired",
    ):
        _require_fraction(
            getattr(fc, fc_field), f"financial_cost.{fc_field}", non_negative=True
        )
    if type(fc.closing_vintages) is not tuple:
        raise TaxRegimeError("closing_vintages must be a tuple")
    for entry in fc.closing_vintages:
        if type(entry) is not tuple or len(entry) != 2:  # arch01: (year, amount)
            raise TaxRegimeError("closing_vintages entry must be (year, amount)")
        _require_strict_int(entry[0], "closing_vintage.year")
        _require_fraction(entry[1], "closing_vintage.amount", non_negative=True)
    for row_field in (
        "ordinary_allowance",
        "enhanced_allowance",
        "ordinary_tax_basis_remaining",
        "loss_offset",
        "taxable_income",
        "current_tax",
        "loss_expired",
    ):
        _require_fraction(
            getattr(native, row_field), f"assessment_row.{row_field}", non_negative=True
        )
    if type(native.closing_losses) is not tuple:
        raise TaxRegimeError("closing_losses must be a tuple")
    for loss_entry in native.closing_losses:
        if (
            type(loss_entry) is not tuple or len(loss_entry) != 3
        ):  # arch01: (origin, expiry, amount)
            raise TaxRegimeError(
                "closing_losses entry must be (origin, expiry, amount)"
            )
        _require_strict_int(loss_entry[0], "closing_loss.origin")
        _require_strict_int(loss_entry[1], "closing_loss.expiry")
        _require_fraction(loss_entry[2], "closing_loss.amount", non_negative=True)
    return native


def _validate_import_result(imp: ImportResult) -> ImportResult:
    if not isinstance(imp, ImportResult):
        raise TaxRegimeError("invalid ImportResult record")
    _require_non_blank(imp.event_id, "import_row.event_id")
    _require_non_blank(imp.hs_code, "import_row.hs_code")
    for imp_field in (
        "tax_value_lkr",
        "vat_lkr",
        "sscl_lkr",
        "recoverable_vat_lkr",
        "gross_cash_lkr",
        "net_acquisition_cost_lkr",
    ):
        _require_fraction(
            getattr(imp, imp_field), f"import_row.{imp_field}", non_negative=True
        )
    if imp.recoverable_vat_lkr > imp.vat_lkr:
        raise TaxRegimeError(
            f"import row {imp.event_id!r} recoverable_vat_lkr exceeds vat_lkr"
        )
    if imp.gross_cash_lkr < imp.vat_lkr + imp.sscl_lkr:
        raise TaxRegimeError(
            f"import row {imp.event_id!r} gross_cash_lkr is below vat_lkr + sscl_lkr"
        )
    if imp.gross_cash_lkr - imp.recoverable_vat_lkr != imp.net_acquisition_cost_lkr:
        raise TaxRegimeError(
            f"import row {imp.event_id!r} net acquisition identity violated"
        )
    return imp


def _assessment_result_to_dict(row: AssessmentResult) -> dict[str, Any]:
    fc = row.financial_cost
    return {
        "year": row.year,
        "financial_cost": {
            "year": fc.year,
            "current_limit": format_exact_rational(fc.current_limit),
            "current_deduction": format_exact_rational(fc.current_deduction),
            "prior_deduction": format_exact_rational(fc.prior_deduction),
            "current_denial": format_exact_rational(fc.current_denial),
            "expired": format_exact_rational(fc.expired),
            "closing_vintages": [
                [y, format_exact_rational(val)] for y, val in fc.closing_vintages
            ],
        },
        "ordinary_allowance": format_exact_rational(row.ordinary_allowance),
        "enhanced_allowance": format_exact_rational(row.enhanced_allowance),
        "ordinary_tax_basis_remaining": format_exact_rational(
            row.ordinary_tax_basis_remaining
        ),
        "loss_offset": format_exact_rational(row.loss_offset),
        "taxable_income": format_exact_rational(row.taxable_income),
        "current_tax": format_exact_rational(row.current_tax),
        "loss_expired": format_exact_rational(row.loss_expired),
        "closing_losses": [
            [origin, expiry, format_exact_rational(val)]
            for origin, expiry, val in row.closing_losses
        ],
    }


def _assessment_result_from_dict(data: Mapping[str, Any]) -> AssessmentResult:
    _require_exact_keys(
        data,
        required=frozenset(
            {
                "year",
                "financial_cost",
                "ordinary_allowance",
                "enhanced_allowance",
                "ordinary_tax_basis_remaining",
                "loss_offset",
                "taxable_income",
                "current_tax",
                "loss_expired",
                "closing_losses",
            }
        ),
        label="AssessmentResult",
    )
    fc_raw = data["financial_cost"]
    if not isinstance(fc_raw, Mapping):
        raise TaxRegimeError("AssessmentResult.financial_cost must be a mapping")
    _require_exact_keys(
        fc_raw,
        required=frozenset(
            {
                "year",
                "current_limit",
                "current_deduction",
                "prior_deduction",
                "current_denial",
                "expired",
                "closing_vintages",
            }
        ),
        label="CostLimitResult",
    )
    raw_vintages = fc_raw["closing_vintages"]
    if not isinstance(raw_vintages, list):
        raise TaxRegimeError("closing_vintages must be a list")
    vintages: list[tuple[int, Fraction]] = []
    for entry in raw_vintages:
        if not isinstance(entry, list) or len(entry) != 2:  # arch01: (year, amount)
            raise TaxRegimeError("closing_vintages entry must be [year, amount]")
        vintages.append(
            (
                _require_strict_int(entry[0], "closing_vintage.year"),
                _require_canonical_fraction_str(entry[1], "closing_vintage.amount"),
            )
        )
    raw_losses = data["closing_losses"]
    if not isinstance(raw_losses, list):
        raise TaxRegimeError("closing_losses must be a list")
    losses: list[tuple[int, int, Fraction]] = []
    for entry in raw_losses:
        if (
            not isinstance(entry, list) or len(entry) != 3
        ):  # arch01: (origin, expiry, amount)
            raise TaxRegimeError(
                "closing_losses entry must be [origin, expiry, amount]"
            )
        losses.append(
            (
                _require_strict_int(entry[0], "closing_loss.origin"),
                _require_strict_int(entry[1], "closing_loss.expiry"),
                _require_canonical_fraction_str(entry[2], "closing_loss.amount"),
            )
        )
    fc = CostLimitResult(
        year=_require_strict_int(fc_raw["year"], "financial_cost.year"),
        current_limit=_require_canonical_fraction_str(
            fc_raw["current_limit"], "financial_cost.current_limit"
        ),
        current_deduction=_require_canonical_fraction_str(
            fc_raw["current_deduction"], "financial_cost.current_deduction"
        ),
        prior_deduction=_require_canonical_fraction_str(
            fc_raw["prior_deduction"], "financial_cost.prior_deduction"
        ),
        current_denial=_require_canonical_fraction_str(
            fc_raw["current_denial"], "financial_cost.current_denial"
        ),
        expired=_require_canonical_fraction_str(
            fc_raw["expired"], "financial_cost.expired"
        ),
        closing_vintages=tuple(vintages),
    )
    return _validate_assessment_result(
        AssessmentResult(
            year=_require_strict_int(data["year"], "assessment_row.year"),
            financial_cost=fc,
            ordinary_allowance=_require_canonical_fraction_str(
                data["ordinary_allowance"], "assessment_row.ordinary_allowance"
            ),
            enhanced_allowance=_require_canonical_fraction_str(
                data["enhanced_allowance"], "assessment_row.enhanced_allowance"
            ),
            ordinary_tax_basis_remaining=_require_canonical_fraction_str(
                data["ordinary_tax_basis_remaining"],
                "assessment_row.ordinary_tax_basis_remaining",
            ),
            loss_offset=_require_canonical_fraction_str(
                data["loss_offset"], "assessment_row.loss_offset"
            ),
            taxable_income=_require_canonical_fraction_str(
                data["taxable_income"], "assessment_row.taxable_income"
            ),
            current_tax=_require_canonical_fraction_str(
                data["current_tax"], "assessment_row.current_tax"
            ),
            loss_expired=_require_canonical_fraction_str(
                data["loss_expired"], "assessment_row.loss_expired"
            ),
            closing_losses=tuple(losses),
        )
    )


def _import_result_to_dict(row: ImportResult) -> dict[str, Any]:
    return {
        "event_id": row.event_id,
        "hs_code": row.hs_code,
        "tax_value_lkr": format_exact_rational(row.tax_value_lkr),
        "vat_lkr": format_exact_rational(row.vat_lkr),
        "sscl_lkr": format_exact_rational(row.sscl_lkr),
        "recoverable_vat_lkr": format_exact_rational(row.recoverable_vat_lkr),
        "gross_cash_lkr": format_exact_rational(row.gross_cash_lkr),
        "net_acquisition_cost_lkr": format_exact_rational(row.net_acquisition_cost_lkr),
    }


def _import_result_from_dict(data: Mapping[str, Any]) -> ImportResult:
    _require_exact_keys(
        data,
        required=frozenset(
            {
                "event_id",
                "hs_code",
                "tax_value_lkr",
                "vat_lkr",
                "sscl_lkr",
                "recoverable_vat_lkr",
                "gross_cash_lkr",
                "net_acquisition_cost_lkr",
            }
        ),
        label="ImportResult",
    )
    return _validate_import_result(
        ImportResult(
            event_id=_require_non_blank(data["event_id"], "import_row.event_id"),
            hs_code=_require_non_blank(data["hs_code"], "import_row.hs_code"),
            tax_value_lkr=_require_canonical_fraction_str(
                data["tax_value_lkr"], "import_row.tax_value_lkr"
            ),
            vat_lkr=_require_canonical_fraction_str(
                data["vat_lkr"], "import_row.vat_lkr"
            ),
            sscl_lkr=_require_canonical_fraction_str(
                data["sscl_lkr"], "import_row.sscl_lkr"
            ),
            recoverable_vat_lkr=_require_canonical_fraction_str(
                data["recoverable_vat_lkr"], "import_row.recoverable_vat_lkr"
            ),
            gross_cash_lkr=_require_canonical_fraction_str(
                data["gross_cash_lkr"], "import_row.gross_cash_lkr"
            ),
            net_acquisition_cost_lkr=_require_canonical_fraction_str(
                data["net_acquisition_cost_lkr"], "import_row.net_acquisition_cost_lkr"
            ),
        )
    )


def _schedule_unsigned_dict(result: TaxScheduleResult) -> dict[str, Any]:
    return {
        "schema_id": result.schema_id,
        "metadata": result.metadata.to_canonical_dict(),
        "project_id": result.project_id,
        "taxpayer_entity": result.taxpayer_entity,
        "currency": result.currency,
        "statutory_cit_rate": format_exact_rational(result.statutory_cit_rate),
        "annual_rows": [row.to_canonical_dict() for row in result.annual_rows],
        "lk_native_assessment_rows": [
            _assessment_result_to_dict(row) for row in result.lk_native_assessment_rows
        ],
        "lk_native_import_rows": [
            _import_result_to_dict(row) for row in result.lk_native_import_rows
        ],
        "total_gross_cit": format_exact_rational(result.total_gross_cit),
        "total_tax_credits_applied": format_exact_rational(
            result.total_tax_credits_applied
        ),
        "total_cash_tax_payable": format_exact_rational(result.total_cash_tax_payable),
        "total_wht_interest": format_exact_rational(result.total_wht_interest),
        "total_wht_dividends": format_exact_rational(result.total_wht_dividends),
        "total_wht_services": format_exact_rational(result.total_wht_services),
        "total_indirect_tax_non_recoverable": format_exact_rational(
            result.total_indirect_tax_non_recoverable
        ),
        "total_tax_and_levy_cash_outflow": format_exact_rational(
            result.total_tax_and_levy_cash_outflow
        ),
        "hold_union": list(result.hold_union),
        "non_reliance_notice": result.non_reliance_notice,
        "bankable": result.bankable,
        "release_authorized": result.release_authorized,
        "credit_monetization_mode": result.credit_monetization_mode,
    }


def _compute_schedule_sha256(unsigned_dict: Mapping[str, Any]) -> str:
    return _sha256_hex(_canonical_json_bytes(unsigned_dict))


@dataclass(frozen=True)
class TaxScheduleResult:
    """Sealed exact-rational tax-regime assessment result with tamper-evident SHA-256."""

    schema_id: Literal["dutchbay.tax_regime_schedule.v1"]
    metadata: TaxRegimeMetadata
    project_id: str
    taxpayer_entity: str
    currency: str
    statutory_cit_rate: Fraction
    annual_rows: tuple[AnnualTaxLedgerRow, ...]
    lk_native_assessment_rows: tuple[AssessmentResult, ...]
    lk_native_import_rows: tuple[ImportResult, ...]
    total_gross_cit: Fraction
    total_tax_credits_applied: Fraction
    total_cash_tax_payable: Fraction
    total_wht_interest: Fraction
    total_wht_dividends: Fraction
    total_indirect_tax_non_recoverable: Fraction
    total_tax_and_levy_cash_outflow: Fraction
    hold_union: tuple[str, ...]
    non_reliance_notice: str
    bankable: bool
    release_authorized: bool
    schedule_sha256: str
    total_wht_services: Fraction = _ZERO
    credit_monetization_mode: ScheduleCreditMode = "none"

    def __post_init__(self) -> None:
        if self.schema_id != TAX_REGIME_SCHEDULE_SCHEMA_ID:
            raise TaxRegimeError(
                f"schema_id must equal {TAX_REGIME_SCHEDULE_SCHEMA_ID!r}"
            )
        if not isinstance(self.metadata, TaxRegimeMetadata):
            raise TaxRegimeError("metadata must be a TaxRegimeMetadata instance")
        _require_non_blank(self.project_id, "project_id")
        _require_non_blank(self.taxpayer_entity, "taxpayer_entity")
        _validate_iso4217(self.currency, "currency")
        cit_rate = _require_fraction(
            self.statutory_cit_rate, "statutory_cit_rate", non_negative=False
        )
        if not _ZERO < cit_rate < _ONE:
            raise TaxRegimeError(
                f"statutory_cit_rate must lie in (0, 1); got {cit_rate}"
            )
        if not isinstance(self.annual_rows, tuple) or not self.annual_rows:
            raise TaxRegimeError("annual_rows must be a non-empty tuple")
        for row in self.annual_rows:
            if not isinstance(row, AnnualTaxLedgerRow):
                raise TaxRegimeError("annual_rows entries must be AnnualTaxLedgerRow")
        if type(self.lk_native_assessment_rows) is not tuple or not all(
            isinstance(item, AssessmentResult)
            for item in self.lk_native_assessment_rows
        ):
            raise TaxRegimeError(
                "lk_native_assessment_rows must be a tuple of AssessmentResult"
            )
        if type(self.lk_native_import_rows) is not tuple or not all(
            isinstance(item, ImportResult) for item in self.lk_native_import_rows
        ):
            raise TaxRegimeError(
                "lk_native_import_rows must be a tuple of ImportResult"
            )
        for name in (
            "total_gross_cit",
            "total_tax_credits_applied",
            "total_wht_interest",
            "total_wht_dividends",
            "total_wht_services",
            "total_indirect_tax_non_recoverable",
        ):
            _require_fraction(getattr(self, name), name, non_negative=True)
        for signed_name in (
            "total_cash_tax_payable",
            "total_tax_and_levy_cash_outflow",
        ):
            _require_fraction(
                getattr(self, signed_name), signed_name, non_negative=False
            )
        if not isinstance(self.hold_union, tuple) or not all(
            isinstance(item, str) for item in self.hold_union
        ):
            raise TaxRegimeError("hold_union must be a tuple of strings")
        if not isinstance(self.non_reliance_notice, str):
            raise TaxRegimeError("non_reliance_notice must be a string")
        _require_strict_bool(self.bankable, "bankable")
        _require_strict_bool(self.release_authorized, "release_authorized")
        _validate_hex64(self.schedule_sha256, "schedule_sha256")
        if self.credit_monetization_mode not in (
            "none",
            "offset_only",
            "transferable_cash",
            "direct_pay_refundable",
        ):
            raise TaxRegimeError(
                f"invalid credit_monetization_mode: {self.credit_monetization_mode!r}"
            )

    def to_canonical_dict(self) -> dict[str, Any]:
        """Serialize the sealed schedule to exact-rational canonical JSON-safe dict."""
        return _schedule_unsigned_dict(self) | {"schedule_sha256": self.schedule_sha256}

    @classmethod
    def from_canonical_dict(cls, data: Mapping[str, Any]) -> TaxScheduleResult:
        """Reconstruct a :class:`TaxScheduleResult` from canonical dict form."""
        expected = frozenset(
            {
                "schema_id",
                "metadata",
                "project_id",
                "taxpayer_entity",
                "currency",
                "statutory_cit_rate",
                "annual_rows",
                "lk_native_assessment_rows",
                "lk_native_import_rows",
                "total_gross_cit",
                "total_tax_credits_applied",
                "total_cash_tax_payable",
                "total_wht_interest",
                "total_wht_dividends",
                "total_wht_services",
                "total_indirect_tax_non_recoverable",
                "total_tax_and_levy_cash_outflow",
                "hold_union",
                "non_reliance_notice",
                "bankable",
                "release_authorized",
                "schedule_sha256",
                "credit_monetization_mode",
            }
        )
        _require_exact_keys(data, required=expected, label="TaxScheduleResult")
        raw_meta = data["metadata"]
        if not isinstance(raw_meta, Mapping):
            raise TaxRegimeError("metadata must be a mapping")
        raw_rows = data["annual_rows"]
        raw_native = data["lk_native_assessment_rows"]
        raw_imports = data["lk_native_import_rows"]
        raw_holds = data["hold_union"]
        if not isinstance(raw_rows, list) or not all(
            isinstance(item, Mapping) for item in raw_rows
        ):
            raise TaxRegimeError("annual_rows must be a list of mappings")
        if not isinstance(raw_native, list) or not all(
            isinstance(item, Mapping) for item in raw_native
        ):
            raise TaxRegimeError("lk_native_assessment_rows must be a list of mappings")
        if not isinstance(raw_imports, list) or not all(
            isinstance(item, Mapping) for item in raw_imports
        ):
            raise TaxRegimeError("lk_native_import_rows must be a list of mappings")
        if not isinstance(raw_holds, list) or not all(
            isinstance(item, str) for item in raw_holds
        ):
            raise TaxRegimeError("hold_union must be a list of strings")
        return cls(
            schema_id=data["schema_id"],
            metadata=TaxRegimeMetadata.from_canonical_dict(raw_meta),
            project_id=data["project_id"],
            taxpayer_entity=data["taxpayer_entity"],
            currency=data["currency"],
            statutory_cit_rate=_require_canonical_fraction_str(
                data["statutory_cit_rate"], "statutory_cit_rate"
            ),
            annual_rows=tuple(
                AnnualTaxLedgerRow.from_canonical_dict(r) for r in raw_rows
            ),
            lk_native_assessment_rows=tuple(
                _assessment_result_from_dict(r) for r in raw_native
            ),
            lk_native_import_rows=tuple(
                _import_result_from_dict(r) for r in raw_imports
            ),
            total_gross_cit=_require_canonical_fraction_str(
                data["total_gross_cit"], "total_gross_cit"
            ),
            total_tax_credits_applied=_require_canonical_fraction_str(
                data["total_tax_credits_applied"], "total_tax_credits_applied"
            ),
            total_cash_tax_payable=_require_canonical_fraction_str(
                data["total_cash_tax_payable"], "total_cash_tax_payable"
            ),
            total_wht_interest=_require_canonical_fraction_str(
                data["total_wht_interest"], "total_wht_interest"
            ),
            total_wht_dividends=_require_canonical_fraction_str(
                data["total_wht_dividends"], "total_wht_dividends"
            ),
            total_wht_services=_require_canonical_fraction_str(
                data["total_wht_services"], "total_wht_services"
            ),
            total_indirect_tax_non_recoverable=_require_canonical_fraction_str(
                data["total_indirect_tax_non_recoverable"],
                "total_indirect_tax_non_recoverable",
            ),
            total_tax_and_levy_cash_outflow=_require_canonical_fraction_str(
                data["total_tax_and_levy_cash_outflow"],
                "total_tax_and_levy_cash_outflow",
            ),
            hold_union=tuple(raw_holds),
            non_reliance_notice=data["non_reliance_notice"],
            bankable=data["bankable"],
            release_authorized=data["release_authorized"],
            schedule_sha256=data["schedule_sha256"],
            credit_monetization_mode=data["credit_monetization_mode"],
        )


def _seal_schedule(
    *,
    metadata: TaxRegimeMetadata,
    project_id: str,
    taxpayer_entity: str,
    currency: str,
    statutory_cit_rate: Fraction,
    annual_rows: tuple[AnnualTaxLedgerRow, ...],
    lk_native_assessment_rows: tuple[AssessmentResult, ...],
    lk_native_import_rows: tuple[ImportResult, ...],
    credit_monetization_mode: ScheduleCreditMode = "none",
) -> TaxScheduleResult:
    unsigned_placeholder = TaxScheduleResult(
        schema_id=TAX_REGIME_SCHEDULE_SCHEMA_ID,
        metadata=metadata,
        project_id=project_id,
        taxpayer_entity=taxpayer_entity,
        currency=currency,
        statutory_cit_rate=statutory_cit_rate,
        annual_rows=annual_rows,
        lk_native_assessment_rows=lk_native_assessment_rows,
        lk_native_import_rows=lk_native_import_rows,
        total_gross_cit=sum((r.gross_cit for r in annual_rows), _ZERO),
        total_tax_credits_applied=sum(
            (r.tax_credits_applied for r in annual_rows), _ZERO
        ),
        total_cash_tax_payable=sum((r.cash_tax_payable for r in annual_rows), _ZERO),
        total_wht_interest=sum((r.wht_interest for r in annual_rows), _ZERO),
        total_wht_dividends=sum((r.wht_dividends for r in annual_rows), _ZERO),
        total_wht_services=sum((r.wht_services for r in annual_rows), _ZERO),
        total_indirect_tax_non_recoverable=sum(
            (r.indirect_tax_non_recoverable for r in annual_rows), _ZERO
        ),
        total_tax_and_levy_cash_outflow=sum(
            (r.total_tax_and_levy_cash_outflow for r in annual_rows), _ZERO
        ),
        hold_union=HOLD_UNION,
        non_reliance_notice=F5_NON_RELIANCE_NOTICE,
        bankable=False,
        release_authorized=False,
        schedule_sha256="0" * 64,  # arch01: placeholder before digest computation
        credit_monetization_mode=credit_monetization_mode,
    )
    digest = _compute_schedule_sha256(_schedule_unsigned_dict(unsigned_placeholder))
    return TaxScheduleResult(
        schema_id=unsigned_placeholder.schema_id,
        metadata=unsigned_placeholder.metadata,
        project_id=unsigned_placeholder.project_id,
        taxpayer_entity=unsigned_placeholder.taxpayer_entity,
        currency=unsigned_placeholder.currency,
        statutory_cit_rate=unsigned_placeholder.statutory_cit_rate,
        annual_rows=unsigned_placeholder.annual_rows,
        lk_native_assessment_rows=unsigned_placeholder.lk_native_assessment_rows,
        lk_native_import_rows=unsigned_placeholder.lk_native_import_rows,
        total_gross_cit=unsigned_placeholder.total_gross_cit,
        total_tax_credits_applied=unsigned_placeholder.total_tax_credits_applied,
        total_cash_tax_payable=unsigned_placeholder.total_cash_tax_payable,
        total_wht_interest=unsigned_placeholder.total_wht_interest,
        total_wht_dividends=unsigned_placeholder.total_wht_dividends,
        total_wht_services=unsigned_placeholder.total_wht_services,
        total_indirect_tax_non_recoverable=(
            unsigned_placeholder.total_indirect_tax_non_recoverable
        ),
        total_tax_and_levy_cash_outflow=(
            unsigned_placeholder.total_tax_and_levy_cash_outflow
        ),
        hold_union=unsigned_placeholder.hold_union,
        non_reliance_notice=unsigned_placeholder.non_reliance_notice,
        bankable=False,
        release_authorized=False,
        schedule_sha256=digest,
        credit_monetization_mode=credit_monetization_mode,
    )


def _max_loss_offset(pre_loss_profit: Fraction, rules: ParametricTaxRules) -> Fraction:
    if pre_loss_profit <= rules.loss_offset_annual_allowance:
        return pre_loss_profit
    return (
        rules.loss_offset_annual_allowance
        + (pre_loss_profit - rules.loss_offset_annual_allowance)
        * rules.loss_offset_cap_fraction_above_allowance
    )


def _compute_wht(amount: Fraction, rate: Fraction, *, gross_up: bool) -> Fraction:
    if amount == _ZERO or rate == _ZERO:
        return _ZERO
    if gross_up:
        return amount * rate / (_ONE - rate)
    return amount * rate


def verify_tax_schedule_result(
    result_or_dict: TaxScheduleResult | Mapping[str, Any],
) -> TaxScheduleResult:
    """Verify exact-rational identities, governance flags, native parity and SHA-256."""
    if isinstance(result_or_dict, TaxScheduleResult):
        result = result_or_dict
    elif isinstance(result_or_dict, Mapping):
        result = TaxScheduleResult.from_canonical_dict(result_or_dict)
    else:
        raise TaxRegimeError("expected TaxScheduleResult or canonical mapping")

    if result.currency != result.metadata.functional_currency:
        raise TaxRegimeError(
            f"result currency ({result.currency!r}) disagrees with pack "
            f"functional_currency ({result.metadata.functional_currency!r})"
        )
    if result.hold_union != HOLD_UNION:
        raise TaxRegimeError(
            f"hold_union tampered: expected {HOLD_UNION!r}, got {result.hold_union!r}"
        )
    if result.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
        raise TaxRegimeError(
            "non_reliance_notice disagrees with F5_NON_RELIANCE_NOTICE"
        )
    if result.bankable is not False:
        raise TaxRegimeError("bankable must be False")
    if result.release_authorized is not False:
        raise TaxRegimeError("release_authorized must be False")

    for prev, curr in zip(result.annual_rows, result.annual_rows[1:], strict=False):
        if curr.year != prev.year + 1:
            raise TaxRegimeError(
                f"annual_rows must be strictly consecutive ({prev.year} -> {curr.year})"
            )

    engine_kind = result.metadata.engine_kind
    rules = result.metadata.parametric_rules
    if engine_kind == "lk_statutory_adapter":
        if result.credit_monetization_mode != "none":
            raise TaxRegimeError("LK adapter must set credit_monetization_mode='none'")
    elif engine_kind == "parametric_corporate_tax":
        if rules is None:
            raise TaxRegimeError(
                "parametric_corporate_tax result requires metadata.parametric_rules"
            )
        if result.statutory_cit_rate != rules.statutory_cit_rate:
            raise TaxRegimeError(
                "result statutory_cit_rate disagrees with parametric_rules"
            )
        if not rules.credits_enabled and result.credit_monetization_mode != "none":
            raise TaxRegimeError(
                "credit_monetization_mode must be 'none' when credits_enabled=False"
            )

    cit_rate = result.statutory_cit_rate
    holiday_start_year = result.annual_rows[0].year
    accumulated_holiday_relief = _ZERO
    holiday_breached = False
    opening_loss_pool = _ZERO
    opening_int_pool = _ZERO
    for row in result.annual_rows:
        pre = row.ebitda - row.deductible_interest - row.tax_depreciation
        pre_loss_profit = max(_ZERO, pre - row.enhanced_allowance)
        expected_taxable = pre_loss_profit - row.loss_carryforward_used
        if row.taxable_income != expected_taxable:
            raise TaxRegimeError(
                f"year {row.year} taxable_income ({row.taxable_income}) != "
                f"reconciled ({expected_taxable})"
            )
        if engine_kind == "lk_statutory_adapter":
            if row.applied_cit_rate not in (None, cit_rate):
                raise TaxRegimeError(
                    f"year {row.year} applied_cit_rate disagrees with statutory_cit_rate"
                )
            if row.holiday_clawback_tax != _ZERO:
                raise TaxRegimeError(
                    f"year {row.year} LK adapter must not carry holiday_clawback_tax"
                )
            if (
                row.closing_credit_carryforward_pool != _ZERO
                or row.credit_expired != _ZERO
            ):
                raise TaxRegimeError(
                    f"year {row.year} LK adapter must not carry closing_credit_carryforward_pool or credit_expired"
                )
            if row.cash_tax_payable < _ZERO:
                raise TaxRegimeError(
                    f"year {row.year} cash_tax_payable must be non-negative for LK adapter"
                )
            if row.total_tax_and_levy_cash_outflow < _ZERO:
                raise TaxRegimeError(
                    f"year {row.year} total_tax_and_levy_cash_outflow must be non-negative for LK adapter"
                )
            expected_cit = row.taxable_income * cit_rate
        elif engine_kind == "parametric_corporate_tax":
            if rules is None:
                raise TaxRegimeError(
                    "parametric_corporate_tax result requires metadata.parametric_rules"
                )
            if row.enhanced_allowance != _ZERO:
                raise TaxRegimeError(
                    f"year {row.year} parametric regime must not carry enhanced_allowance"
                )
            if rules.ebitda_interest_cap_fraction is None:
                if (
                    row.disallowed_interest != _ZERO
                    or row.deductible_interest != row.interest_expense
                    or row.disallowed_interest_expired != _ZERO
                    or row.closing_disallowed_interest_pool != _ZERO
                ):
                    raise TaxRegimeError(
                        f"year {row.year} uncapped interest regime disagrees with interest_expense"
                    )
            else:
                if (
                    rules.disallowed_interest_carryforward_years is None
                    and row.disallowed_interest_expired != _ZERO
                ):
                    raise TaxRegimeError(
                        f"year {row.year} disallowed_interest_expired must be 0 for indefinite carryforward"
                    )
                if row.disallowed_interest_expired > opening_int_pool:
                    raise TaxRegimeError(
                        f"year {row.year} disallowed_interest_expired exceeds opening disallowed-interest pool"
                    )
                int_limit = max(_ZERO, row.ebitda) * rules.ebitda_interest_cap_fraction
                expected_cur_ded = min(row.interest_expense, int_limit)
                expected_cur_denial = row.interest_expense - expected_cur_ded
                if row.disallowed_interest != expected_cur_denial:
                    raise TaxRegimeError(
                        f"year {row.year} disallowed_interest ({row.disallowed_interest}) "
                        f"!= EBITDA-cap denial ({expected_cur_denial})"
                    )
                avail_prior_int = opening_int_pool - row.disallowed_interest_expired
                expected_prior_ded = min(avail_prior_int, int_limit - expected_cur_ded)
                expected_deductible = expected_cur_ded + expected_prior_ded
                if row.deductible_interest != expected_deductible:
                    raise TaxRegimeError(
                        f"year {row.year} deductible_interest ({row.deductible_interest}) "
                        f"!= EBITDA-capped deductible interest ({expected_deductible})"
                    )
                expected_closing_int = (
                    avail_prior_int - expected_prior_ded + expected_cur_denial
                )
                if row.closing_disallowed_interest_pool != expected_closing_int:
                    raise TaxRegimeError(
                        f"year {row.year} closing_disallowed_interest_pool "
                        f"({row.closing_disallowed_interest_pool}) != conserved ({expected_closing_int})"
                    )
                opening_int_pool = row.closing_disallowed_interest_pool
            if row.applied_cit_rate not in (
                rules.statutory_cit_rate,
                rules.holiday_cit_rate,
            ):
                raise TaxRegimeError(
                    f"year {row.year} applied_cit_rate ({row.applied_cit_rate}) "
                    "not permitted by parametric_rules"
                )
            if rules.holiday_years == 0:
                if row.applied_cit_rate != rules.statutory_cit_rate:
                    raise TaxRegimeError(
                        f"year {row.year} holiday rate not permitted when holiday_years == 0"
                    )
                if row.holiday_clawback_tax != _ZERO:
                    raise TaxRegimeError(
                        f"year {row.year} holiday_clawback_tax not permitted when holiday_years == 0"
                    )
            else:
                in_holiday_window = (
                    row.year < holiday_start_year + rules.holiday_years
                    and not holiday_breached
                )
                is_holiday_row = (
                    row.applied_cit_rate == rules.holiday_cit_rate
                    and rules.holiday_cit_rate < rules.statutory_cit_rate
                )
                if is_holiday_row:
                    if not in_holiday_window:
                        raise TaxRegimeError(
                            f"year {row.year} holiday rate outside permitted holiday window"
                        )
                    if row.holiday_clawback_tax != _ZERO:
                        raise TaxRegimeError(
                            f"year {row.year} holiday_clawback_tax requires statutory_cit_rate"
                        )
                    accumulated_holiday_relief += (
                        rules.statutory_cit_rate - rules.holiday_cit_rate
                    ) * row.taxable_income
                elif row.holiday_clawback_tax > _ZERO:
                    if holiday_breached:
                        raise TaxRegimeError(
                            f"year {row.year} repeated holiday_clawback_tax not permitted"
                        )
                    if row.holiday_clawback_tax > accumulated_holiday_relief:
                        raise TaxRegimeError(
                            f"year {row.year} holiday_clawback_tax exceeds accumulated holiday relief"
                        )
                    holiday_breached = True
                    accumulated_holiday_relief = _ZERO

            if row.loss_carryforward_used > opening_loss_pool:
                raise TaxRegimeError(
                    f"year {row.year} loss_carryforward_used exceeds opening_loss_pool"
                )
            if row.loss_expired > opening_loss_pool - row.loss_carryforward_used:
                raise TaxRegimeError(
                    f"year {row.year} loss_expired exceeds remaining opening_loss_pool"
                )
            if rules.loss_carryforward_years is None and row.loss_expired != _ZERO:
                raise TaxRegimeError(
                    f"year {row.year} loss_expired must be 0 for indefinite loss carryforward"
                )
            if row.loss_carryforward_used > _max_loss_offset(pre_loss_profit, rules):
                raise TaxRegimeError(
                    f"year {row.year} loss_carryforward_used exceeds statutory loss cap"
                )
            new_loss = max(_ZERO, -pre)
            expected_closing_loss = (
                opening_loss_pool
                - row.loss_expired
                - row.loss_carryforward_used
                + new_loss
            )
            if row.closing_loss_pool != expected_closing_loss:
                raise TaxRegimeError(
                    f"year {row.year} closing_loss_pool ({row.closing_loss_pool}) "
                    f"!= conserved ({expected_closing_loss})"
                )
            opening_loss_pool = row.closing_loss_pool

            if not rules.credits_enabled and (
                row.tax_credits_applied != _ZERO
                or row.closing_credit_carryforward_pool != _ZERO
                or row.credit_expired != _ZERO
            ):
                raise TaxRegimeError(
                    f"year {row.year} tax credits not enabled for this regime"
                )
            if rules.credit_carryforward_years is None and row.credit_expired != _ZERO:
                raise TaxRegimeError(
                    f"year {row.year} credit_expired must be 0 for indefinite credit carryforward"
                )
            if result.credit_monetization_mode == "none" and (
                row.tax_credits_applied != _ZERO
                or row.closing_credit_carryforward_pool != _ZERO
            ):
                raise TaxRegimeError(
                    f"year {row.year} tax credits require active credit_monetization_mode"
                )
            expected_cit = (
                row.taxable_income * row.applied_cit_rate + row.holiday_clawback_tax
            )
            if result.credit_monetization_mode in ("none", "offset_only"):
                if row.tax_credits_applied > expected_cit:
                    raise TaxRegimeError(
                        f"year {row.year} tax_credits_applied exceeds gross_cit under {result.credit_monetization_mode}"
                    )
                if row.gross_cit - row.tax_credits_applied < _ZERO:
                    raise TaxRegimeError(
                        f"year {row.year} negative cash_tax_payable not permitted under {result.credit_monetization_mode}"
                    )
            elif row.gross_cit - row.tax_credits_applied < _ZERO and not (
                rules.credits_enabled and row.tax_credits_applied > expected_cit
            ):
                raise TaxRegimeError(
                    f"year {row.year} negative cash_tax_payable requires monetized credits"
                )
        else:
            expected_cit = row.taxable_income * cit_rate

        if row.gross_cit != expected_cit:
            raise TaxRegimeError(
                f"year {row.year} gross_cit ({row.gross_cit}) != {expected_cit}"
            )
        if row.cash_tax_payable != row.gross_cit - row.tax_credits_applied:
            raise TaxRegimeError(
                f"year {row.year} cash_tax_payable disagrees with gross_cit - credits"
            )
        expected_dtl = cit_rate * (row.tax_depreciation - row.book_depreciation)
        if row.deferred_tax_movement != expected_dtl:
            raise TaxRegimeError(
                f"year {row.year} deferred_tax_movement ({row.deferred_tax_movement}) "
                f"!= {expected_dtl}"
            )
        expected_outflow = (
            row.cash_tax_payable
            + row.wht_interest
            + row.wht_dividends
            + row.wht_services
            + row.indirect_tax_non_recoverable
        )
        if row.total_tax_and_levy_cash_outflow != expected_outflow:
            raise TaxRegimeError(
                f"year {row.year} total_tax_and_levy_cash_outflow disagrees with components"
            )

    for total_field, row_field in (
        ("total_gross_cit", "gross_cit"),
        ("total_tax_credits_applied", "tax_credits_applied"),
        ("total_cash_tax_payable", "cash_tax_payable"),
        ("total_wht_interest", "wht_interest"),
        ("total_wht_dividends", "wht_dividends"),
        ("total_wht_services", "wht_services"),
        ("total_indirect_tax_non_recoverable", "indirect_tax_non_recoverable"),
        ("total_tax_and_levy_cash_outflow", "total_tax_and_levy_cash_outflow"),
    ):
        recorded = getattr(result, total_field)
        recomputed = sum((getattr(r, row_field) for r in result.annual_rows), _ZERO)
        if recorded != recomputed:
            raise TaxRegimeError(
                f"{total_field} ({recorded}) disagrees with annual_rows sum ({recomputed})"
            )

    if result.metadata.engine_kind == "lk_statutory_adapter":
        if len(result.lk_native_assessment_rows) != len(result.annual_rows):
            raise TaxRegimeError(
                "lk_native_assessment_rows length disagrees with annual_rows"
            )
        for native, row in zip(
            result.lk_native_assessment_rows, result.annual_rows, strict=True
        ):
            _validate_assessment_result(native)
            closing_pool = sum((v for _, _, v in native.closing_losses), _ZERO)
            native_interest = (
                native.financial_cost.current_deduction
                + native.financial_cost.current_denial
            )
            if (
                native.year != row.year
                or native.financial_cost.year != row.year
                or native.ordinary_allowance != row.tax_depreciation
                or native.enhanced_allowance != row.enhanced_allowance
                or native_interest != row.interest_expense
                or native.financial_cost.total_deduction != row.deductible_interest
                or native.financial_cost.current_denial != row.disallowed_interest
                or native.loss_offset != row.loss_carryforward_used
                or native.loss_expired != row.loss_expired
                or closing_pool != row.closing_loss_pool
                or native.taxable_income != row.taxable_income
                or native.current_tax != row.gross_cit
                or row.tax_credits_applied != _ZERO
                or row.cash_tax_payable != native.current_tax
            ):
                raise TaxRegimeError(
                    f"year {row.year} lk_native_assessment_rows disagrees with annual_rows"
                )

        seen_events: set[str] = set()
        for imp in result.lk_native_import_rows:
            _validate_import_result(imp)
            if imp.event_id in seen_events:
                raise TaxRegimeError(
                    f"duplicate import event_id in lk_native_import_rows: {imp.event_id!r}"
                )
            seen_events.add(imp.event_id)

        if not result.lk_native_import_rows:
            if result.total_indirect_tax_non_recoverable != _ZERO:
                raise TaxRegimeError(
                    "non-zero total_indirect_tax_non_recoverable requires lk_native_import_rows"
                )
        else:
            min_non_rec = sum(
                (imp.vat_lkr - imp.recoverable_vat_lkr) + imp.sscl_lkr
                for imp in result.lk_native_import_rows
            )
            if result.total_indirect_tax_non_recoverable < min_non_rec:
                raise TaxRegimeError(
                    "total_indirect_tax_non_recoverable is below unrecoverable VAT + SSCL "
                    f"from lk_native_import_rows ({min_non_rec})"
                )
    elif result.lk_native_assessment_rows or result.lk_native_import_rows:
        raise TaxRegimeError(
            "non-LK engine_kind must not carry lk_native_assessment_rows or lk_native_import_rows"
        )

    expected_sha = _compute_schedule_sha256(_schedule_unsigned_dict(result))
    if not hmac.compare_digest(result.schedule_sha256, expected_sha):
        raise TaxRegimeError("schedule_sha256 mismatch")
    return result


@runtime_checkable
class TaxRegime(Protocol):
    """Protocol implemented by every pluggable jurisdiction tax-regime adapter."""

    @property
    def metadata(self) -> TaxRegimeMetadata:
        """Return validated pack metadata for this tax regime."""
        ...

    @property
    def statutory_cit_rate(self) -> Fraction:
        """Return the governed standard corporate income tax rate."""
        ...

    def assess_tax_schedule(self, tax_input: TaxRegimeInput) -> TaxScheduleResult:
        """Evaluate ``tax_input`` and return a sealed exact-rational schedule."""
        ...


def _assessment_start_year(day: date, start_month: int) -> int:
    return day.year if day.month >= start_month else day.year - 1


def _resolve_repo_terms_path(rel_path: str) -> Path:
    candidate_rel = Path(rel_path)
    if candidate_rel.is_absolute() or ".." in candidate_rel.parts:
        raise TaxRegimeError(
            f"statutory_terms_path must be a clean repo-relative path: {rel_path!r}"
        )
    repo_root_resolved = _REPO_ROOT.resolve()
    cur = repo_root_resolved
    for part in candidate_rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise TaxRegimeError(
                f"statutory_terms_path must not traverse a symlink: {cur}"
            )
    resolved = cur.resolve()
    if not resolved.is_relative_to(repo_root_resolved):
        raise TaxRegimeError(
            f"statutory_terms_path escapes repository root: {rel_path!r}"
        )
    return resolved


class SriLankaStatutoryTaxRegime:
    """Adapter wrapping :mod:`finance.lk_statutory_ledger` with zero duplicated math."""

    def __init__(self, metadata: TaxRegimeMetadata) -> None:
        if metadata.engine_kind != "lk_statutory_adapter":
            raise TaxRegimeError(
                f"SriLankaStatutoryTaxRegime requires engine_kind='lk_statutory_adapter'; "
                f"got {metadata.engine_kind!r}"
            )
        if metadata.functional_currency != "LKR":
            raise TaxRegimeError(
                "lk_statutory_adapter requires functional_currency='LKR'"
            )
        if (
            metadata.statutory_terms_path is None
            or metadata.statutory_terms_sha256 is None
        ):
            raise TaxRegimeError(
                "lk_statutory_adapter requires statutory_terms_path and statutory_terms_sha256"
            )
        resolved_terms = _resolve_repo_terms_path(metadata.statutory_terms_path)
        raw_terms = read_regular_file_bytes(
            resolved_terms, label="statutory_terms_path"
        )
        raw_sha = _sha256_hex(raw_terms)
        if not hmac.compare_digest(raw_sha, metadata.statutory_terms_sha256):
            raise TaxRegimeError(
                f"statutory_terms_sha256 mismatch for {metadata.statutory_terms_path}: "
                f"expected {metadata.statutory_terms_sha256}, got {raw_sha}"
            )
        try:
            loaded_terms = load_statutory_terms(resolved_terms)
        except ValueError as exc:
            raise TaxRegimeError(f"invalid statutory terms file: {exc}") from exc
        if not hmac.compare_digest(
            loaded_terms.source_sha256, metadata.statutory_terms_sha256
        ):
            raise TaxRegimeError("statutory terms SHA-256 changed while loading")
        self._metadata = metadata
        self._terms: StatutoryTerms = loaded_terms

    @property
    def metadata(self) -> TaxRegimeMetadata:
        """Return validated pack metadata."""
        return self._metadata

    @property
    def statutory_cit_rate(self) -> Fraction:
        """Return standard CIT rate loaded from governed statutory terms."""
        return self._terms.cit_standard_rate

    def assess_tax_schedule(self, tax_input: TaxRegimeInput) -> TaxScheduleResult:
        """Translate ``tax_input`` and delegate statutory math to ``lk_statutory_ledger``."""
        if not isinstance(tax_input, TaxRegimeInput):
            raise TaxRegimeError("tax_input must be a TaxRegimeInput instance")
        if tax_input.currency != self._metadata.functional_currency:
            raise TaxRegimeError(
                f"input currency ({tax_input.currency!r}) must match regime "
                f"functional_currency ({self._metadata.functional_currency!r})"
            )

        if tax_input.lk_scope is None:
            scope = ProjectTaxScope(
                project_id=tax_input.project_id,
                taxpayer_id=tax_input.taxpayer_entity,
                jurisdiction="LK",
                source_pack=f"{self._metadata.regime_id}:{self._metadata.pack_sha256}",
                applicability_reference=f"adapter_default:{tax_input.periods[0].evidence_ref}",
                complete_population_reference=(
                    f"complete_periods:{tax_input.periods[0].year}-{tax_input.periods[-1].year}"
                ),
                ordinary_single_business_no_relief=True,
            )
        else:
            scope = tax_input.lk_scope
            if scope.project_id != tax_input.project_id:
                raise TaxRegimeError(
                    "lk_scope.project_id disagrees with tax_input.project_id"
                )
            if scope.taxpayer_id != tax_input.taxpayer_entity:
                raise TaxRegimeError(
                    "lk_scope.taxpayer_id disagrees with tax_input.taxpayer_entity"
                )

        try:
            tax_years = tuple(
                TaxYear(
                    financial_cost=FinancialCostYear(
                        year=p.year,
                        cost=p.interest_expense,
                        instrument_value=p.debt_instrument_value,
                        issued_capital_and_eligible_reserves=p.issued_capital_and_reserves,
                        evidence=p.evidence_ref,
                    ),
                    taxable_operating_income_before_allowances_and_finance=p.ebitda,
                    income_evidence=p.evidence_ref,
                )
                for p in tax_input.periods
            )
            native_rows = assess(
                scope,
                tax_years,
                tax_input.lk_assets,
                tax_input.lk_enhanced_claims,
                self._terms,
            )
            native_imports = import_ledger(
                scope, tax_input.lk_import_invoices, self._terms
            )
        except ValueError as exc:
            raise TaxRegimeError(f"LK statutory assessment failed: {exc}") from exc

        period_years = {p.year for p in tax_input.periods}
        indirect_by_year: dict[int, Fraction] = {y: _ZERO for y in period_years}
        for inv, inv_res in zip(
            tax_input.lk_import_invoices, native_imports, strict=True
        ):
            ay = _assessment_start_year(
                inv.day, self._metadata.assessment_year_start_month
            )
            if ay not in indirect_by_year:
                raise TaxRegimeError(
                    f"import invoice {inv.event_id!r} dated {inv.day.isoformat()} "
                    f"(assessment year {ay}) falls outside input periods"
                )
            indirect_by_year[ay] += inv_res.net_acquisition_cost_lkr - inv.cif_lkr

        cit_rate = self._terms.cit_standard_rate
        wht = self._metadata.wht_rates
        annual_rows: list[AnnualTaxLedgerRow] = []
        for p, native in zip(tax_input.periods, native_rows, strict=True):
            closing_pool = sum((v for _, _, v in native.closing_losses), _ZERO)
            wht_interest = p.cross_border_interest_paid * wht.interest_wht_rate
            wht_dividends = p.dividends_declared * wht.dividend_wht_rate
            wht_services = p.cross_border_service_fees * wht.service_wht_rate
            indirect = indirect_by_year[p.year]
            cash_tax = native.current_tax
            annual_rows.append(
                AnnualTaxLedgerRow(
                    year=p.year,
                    ebitda=p.ebitda,
                    book_depreciation=p.book_depreciation,
                    tax_depreciation=native.ordinary_allowance,
                    enhanced_allowance=native.enhanced_allowance,
                    interest_expense=p.interest_expense,
                    deductible_interest=native.financial_cost.total_deduction,
                    disallowed_interest=native.financial_cost.current_denial,
                    loss_carryforward_used=native.loss_offset,
                    loss_expired=native.loss_expired,
                    closing_loss_pool=closing_pool,
                    taxable_income=native.taxable_income,
                    gross_cit=native.current_tax,
                    tax_credits_applied=_ZERO,
                    cash_tax_payable=cash_tax,
                    deferred_tax_movement=cit_rate
                    * (native.ordinary_allowance - p.book_depreciation),
                    wht_interest=wht_interest,
                    wht_dividends=wht_dividends,
                    wht_services=wht_services,
                    holiday_clawback_tax=_ZERO,
                    closing_credit_carryforward_pool=_ZERO,
                    applied_cit_rate=cit_rate,
                    indirect_tax_non_recoverable=indirect,
                    total_tax_and_levy_cash_outflow=(
                        cash_tax
                        + wht_interest
                        + wht_dividends
                        + wht_services
                        + indirect
                    ),
                    disallowed_interest_expired=native.financial_cost.expired,
                    closing_disallowed_interest_pool=sum(
                        (v for _, v in native.financial_cost.closing_vintages), _ZERO
                    ),
                    credit_expired=_ZERO,
                )
            )

        sealed = _seal_schedule(
            metadata=self._metadata,
            project_id=tax_input.project_id,
            taxpayer_entity=tax_input.taxpayer_entity,
            currency=tax_input.currency,
            statutory_cit_rate=cit_rate,
            annual_rows=tuple(annual_rows),
            lk_native_assessment_rows=native_rows,
            lk_native_import_rows=native_imports,
        )
        return verify_tax_schedule_result(sealed)


class ParametricCorporateTaxRegime:
    """Config-first exact-rational engine for reference corporate-tax YAML packs."""

    def __init__(self, metadata: TaxRegimeMetadata) -> None:
        if metadata.engine_kind != "parametric_corporate_tax":
            raise TaxRegimeError(
                "ParametricCorporateTaxRegime requires "
                f"engine_kind='parametric_corporate_tax'; got {metadata.engine_kind!r}"
            )
        if metadata.parametric_rules is None:
            raise TaxRegimeError(
                "parametric_corporate_tax requires metadata.parametric_rules"
            )
        self._metadata = metadata
        self._rules: ParametricTaxRules = metadata.parametric_rules

    @property
    def metadata(self) -> TaxRegimeMetadata:
        """Return validated pack metadata."""
        return self._metadata

    @property
    def statutory_cit_rate(self) -> Fraction:
        """Return statutory corporate income tax rate from YAML rules."""
        return self._rules.statutory_cit_rate

    def _validate_request(
        self, tax_input: TaxRegimeInput
    ) -> tuple[int | None, CreditMonetizationMode]:
        if not isinstance(tax_input, TaxRegimeInput):
            raise TaxRegimeError("tax_input must be a TaxRegimeInput instance")
        if tax_input.currency != self._metadata.functional_currency:
            raise TaxRegimeError(
                f"input currency ({tax_input.currency!r}) must match regime "
                f"functional_currency ({self._metadata.functional_currency!r})"
            )
        if (
            tax_input.lk_assets
            or tax_input.lk_enhanced_claims
            or tax_input.lk_import_invoices
            or tax_input.lk_scope is not None
        ):
            raise TaxRegimeError(
                "parametric_corporate_tax does not accept LK-specific inputs"
            )
        rules = self._rules
        if tax_input.credit_election != "none" and not rules.credits_enabled:
            raise TaxRegimeError(
                f"regime {self._metadata.regime_id!r} does not enable tax credits"
            )
        if (
            tax_input.credit_monetization_override is not None
            and not rules.credits_enabled
        ):
            raise TaxRegimeError(
                "credit_monetization_override is invalid when credits_enabled=False"
            )
        if tax_input.holiday_enabled and rules.holiday_years == 0:
            raise TaxRegimeError(
                f"regime {self._metadata.regime_id!r} defines holiday_years=0"
            )
        breach = tax_input.holiday_clawback_breach_year
        if breach is not None:
            if not tax_input.holiday_enabled:
                raise TaxRegimeError(
                    "holiday_clawback_breach_year requires holiday_enabled=True"
                )
            period_years = {p.year for p in tax_input.periods}
            if breach not in period_years:
                raise TaxRegimeError(
                    f"holiday_clawback_breach_year ({breach}) falls outside input periods"
                )
        ptc_years = [p.year for p in tax_input.periods if p.generation_mwh > _ZERO]
        ptc_start = min(ptc_years) if ptc_years else None
        mode = (
            rules.credit_monetization_mode
            if tax_input.credit_monetization_override is None
            else tax_input.credit_monetization_override
        )
        return ptc_start, mode

    def assess_tax_schedule(self, tax_input: TaxRegimeInput) -> TaxScheduleResult:
        """Evaluate ``tax_input`` using exact-rational rules declared in YAML."""
        ptc_start, monetization_mode = self._validate_request(tax_input)
        rules = self._rules
        wht = self._metadata.wht_rates
        cit_rate = rules.statutory_cit_rate
        holiday_start = tax_input.periods[0].year
        breach_year = tax_input.holiday_clawback_breach_year

        # Asset depreciation state
        sl_vintages: list[tuple[int, Fraction, int]] = []
        db_pool = _ZERO
        table_vintages: list[tuple[int, Fraction]] = []
        basis_factor = (
            _ONE - rules.itc_depreciable_basis_reduction_fraction * rules.itc_rate
            if tax_input.credit_election == "itc"
            else _ONE
        )

        # Carryforward pools: FIFO list of (origin_year, remaining_amount)
        int_pool: list[tuple[int, Fraction]] = []
        loss_pool: list[tuple[int, Fraction]] = []
        credit_pool: list[tuple[int, Fraction]] = []
        prior_holiday_relief = _ZERO

        annual_rows: list[AnnualTaxLedgerRow] = []
        for p in tax_input.periods:
            y = p.year
            indirect = (
                p.capex_addition * rules.indirect_non_recoverable_levy_rate_on_capex
            )
            # Capitalize non-recoverable capex levies into the depreciable acquisition
            # cost basis (IAS 16.16(a), consistent with lk_statutory_ledger.py).
            dep_basis = (p.capex_addition + indirect) * basis_factor
            if rules.depreciation_method == "straight_line":
                life = rules.straight_line_life_years
                if life is None:
                    raise TaxRegimeError(
                        "straight_line requires straight_line_life_years"
                    )
                if dep_basis > _ZERO:
                    sl_vintages.append((y, dep_basis / life, life))
                tax_dep = sum(
                    (
                        annual
                        for start, annual, v_life in sl_vintages
                        if start <= y < start + v_life
                    ),
                    _ZERO,
                )
            elif rules.depreciation_method == "declining_balance_pool":
                if rules.writing_down_rate is None:
                    raise TaxRegimeError(
                        "declining_balance_pool requires writing_down_rate"
                    )
                db_pool += dep_basis
                tax_dep = db_pool * rules.writing_down_rate
                db_pool -= tax_dep
            else:
                table = rules.depreciation_table_fractions
                if table is None:
                    raise TaxRegimeError(
                        "table_schedule requires depreciation_table_fractions"
                    )
                if dep_basis > _ZERO:
                    table_vintages.append((y, dep_basis))
                tax_dep = sum(
                    (
                        b * table[y - start]
                        for start, b in table_vintages
                        if 0 <= y - start < len(table)
                    ),
                    _ZERO,
                )

            # Interest barrier (e.g. ATAD Art. 4 / CIR / §163(j))
            int_window = rules.disallowed_interest_carryforward_years
            int_expired = sum(
                (
                    amt
                    for orig, amt in int_pool
                    if int_window is not None and y - orig > int_window
                ),
                _ZERO,
            )
            live_int = [
                (orig, amt)
                for orig, amt in int_pool
                if int_window is None or y - orig <= int_window
            ]
            if rules.ebitda_interest_cap_fraction is None:
                cur_ded = p.interest_expense
                cur_denial = _ZERO
                prior_ded = _ZERO
                int_pool = live_int
            else:
                int_limit = max(_ZERO, p.ebitda) * rules.ebitda_interest_cap_fraction
                cur_ded = min(p.interest_expense, int_limit)
                cur_denial = p.interest_expense - cur_ded
                int_capacity = int_limit - cur_ded
                prior_ded = _ZERO
                next_int: list[tuple[int, Fraction]] = []
                for orig, amt in live_int:
                    take = min(amt, int_capacity)
                    prior_ded += take
                    int_capacity -= take
                    if amt > take:
                        next_int.append((orig, amt - take))
                if cur_denial > _ZERO:
                    next_int.append((y, cur_denial))
                int_pool = next_int
            closing_int_pool = sum((amt for _, amt in int_pool), _ZERO)
            deductible_interest = cur_ded + prior_ded

            # Loss carryforward pool & cap
            loss_window = rules.loss_carryforward_years
            loss_expired = sum(
                (
                    amt
                    for orig, amt in loss_pool
                    if loss_window is not None and y - orig > loss_window
                ),
                _ZERO,
            )
            live_loss = [
                (orig, amt)
                for orig, amt in loss_pool
                if loss_window is None or y - orig <= loss_window
            ]
            pre = p.ebitda - deductible_interest - tax_dep
            loss_created = max(_ZERO, -pre)
            profit_before_loss = max(_ZERO, pre)
            max_offset = _max_loss_offset(profit_before_loss, rules)
            loss_used = _ZERO
            next_loss: list[tuple[int, Fraction]] = []
            for orig, amt in live_loss:
                take = min(amt, max_offset - loss_used)
                loss_used += take
                if amt > take:
                    next_loss.append((orig, amt - take))
            if loss_created > _ZERO:
                next_loss.append((y, loss_created))
            loss_pool = next_loss
            closing_loss_pool = sum((amt for _, amt in loss_pool), _ZERO)
            taxable_income = profit_before_loss - loss_used

            # Holiday & clawback
            in_holiday = (
                tax_input.holiday_enabled
                and holiday_start <= y < holiday_start + rules.holiday_years
                and (breach_year is None or y < breach_year)
            )
            holiday_clawback = _ZERO
            if in_holiday:
                applied_rate = rules.holiday_cit_rate
                prior_holiday_relief += (cit_rate - applied_rate) * taxable_income
            else:
                applied_rate = cit_rate
                if breach_year is not None and y == breach_year:
                    holiday_clawback = prior_holiday_relief
                    prior_holiday_relief = _ZERO
            gross_cit = taxable_income * applied_rate + holiday_clawback

            # Clean-electricity tax credits (mutually exclusive PTC vs ITC)
            earned_credit = _ZERO
            if tax_input.credit_election == "itc":
                earned_credit = p.capex_addition * rules.itc_rate
            elif tax_input.credit_election == "ptc":
                if not rules.ptc_inflation_index_enabled and (
                    tax_input.base_cpi_index is not None or p.cpi_index is not None
                ):
                    raise TaxRegimeError(
                        f"year {y}: CPI indexing inputs are not permitted when "
                        "ptc_inflation_index_enabled=False"
                    )
                if (tax_input.base_cpi_index is None) != (p.cpi_index is None):
                    raise TaxRegimeError(
                        f"year {y}: base_cpi_index and period.cpi_index must both be set or both null"
                    )
                if (
                    ptc_start is not None
                    and ptc_start <= y < ptc_start + rules.ptc_window_years
                    and p.generation_mwh > _ZERO
                ):
                    unit_rate = rules.ptc_base_per_mwh
                    if (
                        rules.ptc_inflation_index_enabled
                        and tax_input.base_cpi_index is not None
                        and p.cpi_index is not None
                    ):
                        unit_rate = unit_rate * (p.cpi_index / tax_input.base_cpi_index)
                    earned_credit = p.generation_mwh * unit_rate

            cred_window = rules.credit_carryforward_years
            cred_expired = sum(
                (
                    amt
                    for orig, amt in credit_pool
                    if cred_window is not None and y - orig > cred_window
                ),
                _ZERO,
            )
            live_cred = [
                (orig, amt)
                for orig, amt in credit_pool
                if cred_window is None or y - orig <= cred_window
            ]
            remaining_tax = gross_cit
            prior_cred_used = _ZERO
            next_cred: list[tuple[int, Fraction]] = []
            for orig, amt in live_cred:
                take = min(amt, remaining_tax)
                prior_cred_used += take
                remaining_tax -= take
                if amt > take:
                    next_cred.append((orig, amt - take))
            current_offset = min(earned_credit, remaining_tax)
            excess_earned = earned_credit - current_offset
            if monetization_mode == "offset_only":
                tax_credits_applied = prior_cred_used + current_offset
                if excess_earned > _ZERO:
                    next_cred.append((y, excess_earned))
            elif monetization_mode == "transferable_cash":
                tax_credits_applied = (
                    prior_cred_used
                    + current_offset
                    + excess_earned * rules.transferability_price_per_credit_unit
                )
            else:
                tax_credits_applied = prior_cred_used + current_offset + excess_earned
            credit_pool = next_cred
            closing_credit_pool = sum((amt for _, amt in credit_pool), _ZERO)

            cash_tax = gross_cit - tax_credits_applied
            wht_interest = _compute_wht(
                p.cross_border_interest_paid,
                wht.interest_wht_rate,
                gross_up=rules.wht_gross_up_enabled,
            )
            wht_dividends = _compute_wht(
                p.dividends_declared,
                wht.dividend_wht_rate,
                gross_up=rules.wht_gross_up_enabled,
            )
            wht_services = _compute_wht(
                p.cross_border_service_fees,
                wht.service_wht_rate,
                gross_up=rules.wht_gross_up_enabled,
            )
            annual_rows.append(
                AnnualTaxLedgerRow(
                    year=y,
                    ebitda=p.ebitda,
                    book_depreciation=p.book_depreciation,
                    tax_depreciation=tax_dep,
                    enhanced_allowance=_ZERO,
                    interest_expense=p.interest_expense,
                    deductible_interest=deductible_interest,
                    disallowed_interest=cur_denial,
                    loss_carryforward_used=loss_used,
                    loss_expired=loss_expired,
                    closing_loss_pool=closing_loss_pool,
                    taxable_income=taxable_income,
                    gross_cit=gross_cit,
                    tax_credits_applied=tax_credits_applied,
                    cash_tax_payable=cash_tax,
                    deferred_tax_movement=cit_rate * (tax_dep - p.book_depreciation),
                    wht_interest=wht_interest,
                    wht_dividends=wht_dividends,
                    wht_services=wht_services,
                    holiday_clawback_tax=holiday_clawback,
                    closing_credit_carryforward_pool=closing_credit_pool,
                    applied_cit_rate=applied_rate,
                    indirect_tax_non_recoverable=indirect,
                    total_tax_and_levy_cash_outflow=(
                        cash_tax
                        + wht_interest
                        + wht_dividends
                        + wht_services
                        + indirect
                    ),
                    disallowed_interest_expired=int_expired,
                    closing_disallowed_interest_pool=closing_int_pool,
                    credit_expired=cred_expired,
                )
            )

        effective_mode: ScheduleCreditMode = (
            "none" if tax_input.credit_election == "none" else monetization_mode
        )
        sealed = _seal_schedule(
            metadata=self._metadata,
            project_id=tax_input.project_id,
            taxpayer_entity=tax_input.taxpayer_entity,
            currency=tax_input.currency,
            statutory_cit_rate=cit_rate,
            annual_rows=tuple(annual_rows),
            lk_native_assessment_rows=(),
            lk_native_import_rows=(),
            credit_monetization_mode=effective_mode,
        )
        return verify_tax_schedule_result(sealed)


def _reject_symlink_under_anchor(path: Path, anchor: Path, label: str) -> None:
    try:
        rel = path.relative_to(anchor)
    except ValueError:
        return
    cur = anchor
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise TaxRegimeError(f"{label} must not traverse a symlink: {cur}")


def _resolve_pack_path(regime_id_or_path: str | Path, *, regimes_dir: Path) -> Path:
    regimes_dir_path = Path(regimes_dir)
    if regimes_dir_path.is_symlink():
        raise TaxRegimeError(f"regimes_dir must not be a symlink: {regimes_dir_path}")
    base_resolved = regimes_dir_path.resolve()
    if isinstance(regime_id_or_path, Path):
        if regime_id_or_path.is_symlink():
            raise TaxRegimeError(
                f"tax-regime pack must not be a symlink: {regime_id_or_path}"
            )
        if regime_id_or_path.parent.is_symlink():
            raise TaxRegimeError(
                f"tax-regime pack parent must not be a symlink: {regime_id_or_path.parent}"
            )
        if not regime_id_or_path.is_absolute():
            cur = Path()
            for part in regime_id_or_path.parts:
                cur = cur / part
                if cur.is_symlink():
                    raise TaxRegimeError(
                        f"tax-regime pack must not traverse a symlink: {cur}"
                    )
        _reject_symlink_under_anchor(
            regime_id_or_path, regimes_dir_path, "tax-regime pack"
        )
        _reject_symlink_under_anchor(
            regime_id_or_path, _REPO_ROOT.resolve(), "tax-regime pack"
        )
        return regime_id_or_path
    if not isinstance(regime_id_or_path, str) or not _REGIME_ID_RE.fullmatch(
        regime_id_or_path
    ):
        raise TaxRegimeError(
            f"invalid regime_id (must match [a-z0-9][a-z0-9_]{{0,63}}): "
            f"{regime_id_or_path!r}"
        )
    candidate = regimes_dir_path / f"{regime_id_or_path}.yaml"
    if candidate.is_symlink():
        raise TaxRegimeError(f"tax-regime pack must not be a symlink: {candidate}")
    resolved = candidate.resolve()
    if resolved.parent != base_resolved:
        raise TaxRegimeError(
            f"tax-regime pack escapes regimes_dir: {regime_id_or_path!r}"
        )
    return resolved


def list_available_tax_regime_ids(
    regimes_dir: Path = DEFAULT_REGIMES_DIR,
) -> tuple[str, ...]:
    """Return sorted valid regime IDs present as regular ``*.yaml`` files."""
    if not regimes_dir.is_dir() or regimes_dir.is_symlink():
        raise TaxRegimeError(f"regimes_dir must be a real directory: {regimes_dir}")
    ids: list[str] = []
    for entry in sorted(regimes_dir.iterdir()):
        if entry.suffix != ".yaml" or entry.is_symlink() or not entry.is_file():
            continue
        if _REGIME_ID_RE.fullmatch(entry.stem):
            ids.append(entry.stem)
    return tuple(ids)


def load_tax_regime_metadata(
    regime_id_or_path: str | Path,
    *,
    regimes_dir: Path = DEFAULT_REGIMES_DIR,
    allow_counsel_verified: bool = False,
    counsel_opinion_sha256: str | None = None,
) -> TaxRegimeMetadata:
    """Load, validate and hash a ``dutchbay.tax_regime_pack.v1`` YAML pack."""
    if type(allow_counsel_verified) is not bool:
        raise TaxRegimeError("allow_counsel_verified must be a strict bool")
    pack_path = _resolve_pack_path(regime_id_or_path, regimes_dir=regimes_dir)
    raw = read_regular_file_bytes(pack_path, label="tax-regime pack")
    pack_sha = _sha256_hex(raw)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TaxRegimeError(
            f"tax-regime pack is not valid UTF-8: {pack_path}"
        ) from exc
    loader = _UniqueSafeLoader(text)
    try:
        doc = loader.get_single_data()
    except yaml.YAMLError as exc:
        raise TaxRegimeError(f"malformed YAML in tax-regime pack: {exc}") from exc
    finally:
        loader.dispose()
    if not isinstance(doc, Mapping):
        raise TaxRegimeError(f"tax-regime pack must be a YAML mapping: {pack_path}")
    _require_exact_keys(
        doc,
        required=_PACK_REQUIRED_KEYS,
        optional=_PACK_OPTIONAL_KEYS,
        label="tax-regime pack",
    )
    if isinstance(regime_id_or_path, str) and doc["regime_id"] != regime_id_or_path:
        raise TaxRegimeError(
            f"pack regime_id ({doc['regime_id']!r}) disagrees with requested "
            f"slug ({regime_id_or_path!r})"
        )
    assurance_status = doc["assurance_status"]
    effective_counsel_sha = doc.get("counsel_opinion_sha256")
    if assurance_status == "counsel_verified":
        if not allow_counsel_verified:
            raise TaxRegimeError(
                "assurance_status='counsel_verified' refused unless allow_counsel_verified=True"
            )
        provided_sha = _validate_hex64(counsel_opinion_sha256, "counsel_opinion_sha256")
        if effective_counsel_sha is not None and not hmac.compare_digest(
            _validate_hex64(effective_counsel_sha, "pack.counsel_opinion_sha256"),
            provided_sha,
        ):
            raise TaxRegimeError(
                "pack counsel_opinion_sha256 disagrees with supplied counsel_opinion_sha256"
            )
        effective_counsel_sha = provided_sha
    elif counsel_opinion_sha256 is not None:
        provided_sha = _validate_hex64(counsel_opinion_sha256, "counsel_opinion_sha256")
        if effective_counsel_sha is not None and not hmac.compare_digest(
            _validate_hex64(effective_counsel_sha, "pack.counsel_opinion_sha256"),
            provided_sha,
        ):
            raise TaxRegimeError(
                "pack counsel_opinion_sha256 disagrees with supplied counsel_opinion_sha256"
            )
        effective_counsel_sha = provided_sha

    raw_wht = doc["wht_rates"]
    if not isinstance(raw_wht, Mapping):
        raise TaxRegimeError("wht_rates must be a mapping")
    raw_refs = doc["primary_source_refs"]
    if not isinstance(raw_refs, list):
        raise TaxRegimeError("primary_source_refs must be a list")
    refs = tuple(
        (
            PrimarySourceRef.from_mapping(entry)
            if isinstance(entry, Mapping)
            else (_ for _ in ()).throw(
                TaxRegimeError("primary_source_ref entry must be a mapping")
            )
        )
        for entry in raw_refs
    )
    raw_param = doc.get("parametric_rules")
    if raw_param is None:
        param_rules: ParametricTaxRules | None = None
    elif isinstance(raw_param, Mapping):
        param_rules = ParametricTaxRules.from_mapping(raw_param)
    else:
        raise TaxRegimeError("parametric_rules must be a mapping or null")
    return TaxRegimeMetadata(
        schema_id=doc["schema_id"],
        regime_id=doc["regime_id"],
        engine_kind=doc["engine_kind"],
        jurisdiction_code=doc["jurisdiction_code"],
        jurisdiction_name=doc["jurisdiction_name"],
        regime_version=doc["regime_version"],
        effective_date=doc["effective_date"],
        functional_currency=doc["functional_currency"],
        assessment_year_start_month=doc["assessment_year_start_month"],
        assurance_status=assurance_status,
        bankable=doc["bankable"],
        pack_sha256=pack_sha,
        wht_rates=WhtRates.from_mapping(raw_wht),
        primary_source_refs=refs,
        statutory_terms_path=doc.get("statutory_terms_path"),
        statutory_terms_sha256=doc.get("statutory_terms_sha256"),
        counsel_opinion_sha256=effective_counsel_sha,
        limitations=doc["limitations"],
        parametric_rules=param_rules,
    )


def get_tax_regime(
    regime_id_or_path: str | Path,
    *,
    regimes_dir: Path = DEFAULT_REGIMES_DIR,
    allow_counsel_verified: bool = False,
    counsel_opinion_sha256: str | None = None,
) -> TaxRegime:
    """Instantiate the registered :class:`TaxRegime` adapter for a pack ID or path."""
    metadata = load_tax_regime_metadata(
        regime_id_or_path,
        regimes_dir=regimes_dir,
        allow_counsel_verified=allow_counsel_verified,
        counsel_opinion_sha256=counsel_opinion_sha256,
    )
    if metadata.engine_kind == "lk_statutory_adapter":
        return SriLankaStatutoryTaxRegime(metadata)
    if metadata.engine_kind == "parametric_corporate_tax":
        return ParametricCorporateTaxRegime(metadata)
    raise TaxRegimeError(
        f"unsupported tax-regime engine_kind: {metadata.engine_kind!r}"
    )


def tax_regime_input_from_dict(data: Mapping[str, Any]) -> TaxRegimeInput:
    """Parse a strict JSON-compatible request mapping into :class:`TaxRegimeInput`."""
    _require_exact_keys(
        data,
        required=frozenset({"project_id", "taxpayer_entity", "currency", "periods"}),
        optional=frozenset(
            {
                "lk_assets",
                "lk_enhanced_claims",
                "lk_import_invoices",
                "lk_scope",
                "credit_election",
                "claim_ptc",
                "claim_itc",
                "credit_monetization_override",
                "base_cpi_index",
                "holiday_enabled",
                "holiday_clawback_breach_year",
            }
        ),
        label="TaxRegimeInput",
    )
    claim_ptc = _require_strict_bool(data.get("claim_ptc", False), "claim_ptc")
    claim_itc = _require_strict_bool(data.get("claim_itc", False), "claim_itc")
    if claim_ptc and claim_itc:
        raise TaxRegimeError("PTC and ITC are mutually exclusive (both claimed)")
    raw_election = data.get("credit_election")
    if raw_election == "both":
        raise TaxRegimeError("PTC and ITC are mutually exclusive (got 'both')")
    if raw_election is None:
        credit_election: CreditElection = (
            "ptc" if claim_ptc else ("itc" if claim_itc else "none")
        )
    else:
        if raw_election not in ("none", "ptc", "itc"):
            raise TaxRegimeError(
                f"invalid credit_election: {raw_election!r} (must be none/ptc/itc)"
            )
        if (claim_ptc and raw_election != "ptc") or (
            claim_itc and raw_election != "itc"
        ):
            raise TaxRegimeError(
                "PTC and ITC are mutually exclusive (conflicting claim flags)"
            )
        credit_election = raw_election
    raw_periods = data["periods"]
    if not isinstance(raw_periods, list):
        raise TaxRegimeError("periods must be a list")
    periods: list[AnnualBookAndTaxPeriodInput] = []
    period_req = frozenset(
        {
            "year",
            "ebitda",
            "interest_expense",
            "debt_instrument_value",
            "issued_capital_and_reserves",
            "evidence_ref",
        }
    )
    period_opt = frozenset(
        {
            "book_depreciation",
            "cross_border_interest_paid",
            "dividends_declared",
            "cross_border_service_fees",
            "capex_addition",
            "generation_mwh",
            "cpi_index",
        }
    )
    for item in raw_periods:
        if not isinstance(item, Mapping):
            raise TaxRegimeError("period entry must be a mapping")
        _require_exact_keys(
            item, required=period_req, optional=period_opt, label="period"
        )
        periods.append(
            AnnualBookAndTaxPeriodInput(
                year=_require_strict_int(item["year"], "period.year"),
                ebitda=parse_exact_rational(item["ebitda"], "period.ebitda"),
                interest_expense=parse_exact_rational(
                    item["interest_expense"], "period.interest_expense"
                ),
                debt_instrument_value=parse_exact_rational(
                    item["debt_instrument_value"], "period.debt_instrument_value"
                ),
                issued_capital_and_reserves=parse_exact_rational(
                    item["issued_capital_and_reserves"],
                    "period.issued_capital_and_reserves",
                ),
                evidence_ref=item["evidence_ref"],
                book_depreciation=parse_exact_rational(
                    item.get("book_depreciation", "0"), "period.book_depreciation"
                ),
                cross_border_interest_paid=parse_exact_rational(
                    item.get("cross_border_interest_paid", "0"),
                    "period.cross_border_interest_paid",
                ),
                dividends_declared=parse_exact_rational(
                    item.get("dividends_declared", "0"), "period.dividends_declared"
                ),
                cross_border_service_fees=parse_exact_rational(
                    item.get("cross_border_service_fees", "0"),
                    "period.cross_border_service_fees",
                ),
                capex_addition=parse_exact_rational(
                    item.get("capex_addition", "0"), "period.capex_addition"
                ),
                generation_mwh=parse_exact_rational(
                    item.get("generation_mwh", "0"), "period.generation_mwh"
                ),
                cpi_index=_parse_optional_fraction(
                    item.get("cpi_index"), "period.cpi_index"
                ),
            )
        )

    lk_assets: list[TaxAsset] = []
    raw_assets = data.get("lk_assets", [])
    if not isinstance(raw_assets, list):
        raise TaxRegimeError("lk_assets must be a list")
    for item in raw_assets:
        if not isinstance(item, Mapping):
            raise TaxRegimeError("lk_assets entry must be a mapping")
        _require_exact_keys(
            item,
            required=frozenset(
                {
                    "asset_id",
                    "statutory_class",
                    "cost_lkr",
                    "first_owned_used_year",
                    "classification_evidence",
                    "ownership_use_evidence",
                }
            ),
            label="lk_asset",
        )
        try:
            lk_assets.append(
                TaxAsset(
                    asset_id=item["asset_id"],
                    statutory_class=item["statutory_class"],
                    cost_lkr=parse_exact_rational(
                        item["cost_lkr"], "lk_asset.cost_lkr"
                    ),
                    first_owned_used_year=item["first_owned_used_year"],
                    classification_evidence=item["classification_evidence"],
                    ownership_use_evidence=item["ownership_use_evidence"],
                )
            )
        except ValueError as exc:
            raise TaxRegimeError(f"invalid lk_asset: {exc}") from exc

    lk_claims: list[EnhancedClaim] = []
    raw_claims = data.get("lk_enhanced_claims", [])
    if not isinstance(raw_claims, list):
        raise TaxRegimeError("lk_enhanced_claims must be a list")
    for item in raw_claims:
        if not isinstance(item, Mapping):
            raise TaxRegimeError("lk_enhanced_claims entry must be a mapping")
        _require_exact_keys(
            item,
            required=frozenset(
                {
                    "year",
                    "eligible_asset_ids",
                    "investment_usd",
                    "eligible_expenditure_lkr",
                    "northern",
                    "eligibility_reference",
                    "investment_completion_reference",
                    "investment_lkr_per_usd",
                    "investment_conversion_reference",
                    "loss_attribution_reference",
                }
            ),
            label="lk_enhanced_claim",
        )
        asset_ids = item["eligible_asset_ids"]
        if not isinstance(asset_ids, list) or not all(
            isinstance(a, str) for a in asset_ids
        ):
            raise TaxRegimeError("eligible_asset_ids must be a list of strings")
        try:
            lk_claims.append(
                EnhancedClaim(
                    year=item["year"],
                    eligible_asset_ids=tuple(asset_ids),
                    investment_usd=parse_exact_rational(
                        item["investment_usd"], "claim.investment_usd"
                    ),
                    eligible_expenditure_lkr=parse_exact_rational(
                        item["eligible_expenditure_lkr"],
                        "claim.eligible_expenditure_lkr",
                    ),
                    northern=item["northern"],
                    eligibility_reference=item["eligibility_reference"],
                    investment_completion_reference=item[
                        "investment_completion_reference"
                    ],
                    investment_lkr_per_usd=parse_exact_rational(
                        item["investment_lkr_per_usd"], "claim.investment_lkr_per_usd"
                    ),
                    investment_conversion_reference=item[
                        "investment_conversion_reference"
                    ],
                    loss_attribution_reference=item["loss_attribution_reference"],
                )
            )
        except ValueError as exc:
            raise TaxRegimeError(f"invalid lk_enhanced_claim: {exc}") from exc

    lk_invoices: list[ImportInvoice] = []
    raw_invoices = data.get("lk_import_invoices", [])
    if not isinstance(raw_invoices, list):
        raise TaxRegimeError("lk_import_invoices must be a list")
    for item in raw_invoices:
        if not isinstance(item, Mapping):
            raise TaxRegimeError("lk_import_invoices entry must be a mapping")
        _require_exact_keys(
            item,
            required=frozenset(
                {
                    "event_id",
                    "project_id",
                    "day",
                    "hs_code",
                    "origin",
                    "cif_lkr",
                    "duty_lkr",
                    "cess_lkr",
                    "pal_lkr",
                    "excise_lkr",
                    "surcharge_lkr",
                    "vat_rate",
                    "sscl_rate",
                    "recoverable_vat_fraction",
                    "customs_evidence",
                    "vat_evidence",
                    "ordinary_valuation_no_suspension",
                }
            ),
            label="lk_import_invoice",
        )
        day_str = _validate_iso_date(item["day"], "invoice.day")
        try:
            lk_invoices.append(
                ImportInvoice(
                    event_id=item["event_id"],
                    project_id=item["project_id"],
                    day=date.fromisoformat(day_str),
                    hs_code=item["hs_code"],
                    origin=item["origin"],
                    cif_lkr=parse_exact_rational(item["cif_lkr"], "invoice.cif_lkr"),
                    duty_lkr=parse_exact_rational(item["duty_lkr"], "invoice.duty_lkr"),
                    cess_lkr=parse_exact_rational(item["cess_lkr"], "invoice.cess_lkr"),
                    pal_lkr=parse_exact_rational(item["pal_lkr"], "invoice.pal_lkr"),
                    excise_lkr=parse_exact_rational(
                        item["excise_lkr"], "invoice.excise_lkr"
                    ),
                    surcharge_lkr=parse_exact_rational(
                        item["surcharge_lkr"], "invoice.surcharge_lkr"
                    ),
                    vat_rate=parse_exact_rational(item["vat_rate"], "invoice.vat_rate"),
                    sscl_rate=parse_exact_rational(
                        item["sscl_rate"], "invoice.sscl_rate"
                    ),
                    recoverable_vat_fraction=parse_exact_rational(
                        item["recoverable_vat_fraction"],
                        "invoice.recoverable_vat_fraction",
                    ),
                    customs_evidence=item["customs_evidence"],
                    vat_evidence=item["vat_evidence"],
                    ordinary_valuation_no_suspension=item[
                        "ordinary_valuation_no_suspension"
                    ],
                )
            )
        except ValueError as exc:
            raise TaxRegimeError(f"invalid lk_import_invoice: {exc}") from exc

    lk_scope: ProjectTaxScope | None = None
    raw_scope = data.get("lk_scope")
    if raw_scope is not None:
        if not isinstance(raw_scope, Mapping):
            raise TaxRegimeError("lk_scope must be a mapping or null")
        _require_exact_keys(
            raw_scope,
            required=frozenset(
                {
                    "project_id",
                    "taxpayer_id",
                    "jurisdiction",
                    "source_pack",
                    "applicability_reference",
                    "complete_population_reference",
                    "ordinary_single_business_no_relief",
                }
            ),
            label="lk_scope",
        )
        try:
            lk_scope = ProjectTaxScope(**dict(raw_scope))
        except ValueError as exc:
            raise TaxRegimeError(f"invalid lk_scope: {exc}") from exc

    return TaxRegimeInput(
        project_id=data["project_id"],
        taxpayer_entity=data["taxpayer_entity"],
        currency=data["currency"],
        periods=tuple(periods),
        lk_assets=tuple(lk_assets),
        lk_enhanced_claims=tuple(lk_claims),
        lk_import_invoices=tuple(lk_invoices),
        lk_scope=lk_scope,
        credit_election=credit_election,
        credit_monetization_override=data.get("credit_monetization_override"),
        base_cpi_index=_parse_optional_fraction(
            data.get("base_cpi_index"), "base_cpi_index"
        ),
        holiday_enabled=data.get("holiday_enabled", False),
        holiday_clawback_breach_year=data.get("holiday_clawback_breach_year"),
    )


__all__ = [
    "DEFAULT_REGIMES_DIR",
    "TAX_REGIME_PACK_SCHEMA_ID",
    "TAX_REGIME_SCHEDULE_SCHEMA_ID",
    "AnnualBookAndTaxPeriodInput",
    "AnnualTaxLedgerRow",
    "AssuranceStatus",
    "CreditElection",
    "CreditMonetizationMode",
    "DepreciationMethod",
    "ParametricCorporateTaxRegime",
    "ParametricTaxRules",
    "PrimarySourceRef",
    "SriLankaStatutoryTaxRegime",
    "TaxRegime",
    "TaxRegimeError",
    "TaxRegimeInput",
    "TaxRegimeMetadata",
    "TaxScheduleResult",
    "WhtRates",
    "format_exact_rational",
    "get_tax_regime",
    "list_available_tax_regime_ids",
    "load_tax_regime_metadata",
    "parse_exact_rational",
    "parse_strict_json_object",
    "read_regular_file_bytes",
    "tax_regime_input_from_dict",
    "verify_tax_schedule_result",
    "write_regular_file_bytes",
]
