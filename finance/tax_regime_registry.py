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
        ):
            _require_fraction(getattr(self, name), name, non_negative=True)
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


@dataclass(frozen=True)
class AnnualTaxLedgerRow:
    """Exact-rational annual book-to-tax bridge row.

    Sign conventions:
    - ``deferred_tax_movement`` = ``cit_rate * (tax_depreciation - book_depreciation)``;
      positive denotes deferred-tax liability (DTL) creation when accelerated tax
      depreciation exceeds book depreciation, and negative denotes DTL reversal.
    - ``cash_tax_payable`` equals ``gross_cit - tax_credits_applied`` (non-negative
      in non-refundable regimes; refundable direct-pay credits are deferred to
      jurisdiction-specific extensions).
    - ``cross_border_service_fees`` from :class:`AnnualBookAndTaxPeriodInput` is
      retained on the input contract for future treaty-WHT extensions and is not
      included in ``total_tax_and_levy_cash_outflow``.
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

    def __post_init__(self) -> None:
        _require_strict_int(self.year, "year")
        for signed in ("ebitda", "deferred_tax_movement"):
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
            "cash_tax_payable",
            "wht_interest",
            "wht_dividends",
            "indirect_tax_non_recoverable",
            "total_tax_and_levy_cash_outflow",
        ):
            _require_fraction(getattr(self, non_neg), non_neg, non_negative=True)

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
            "indirect_tax_non_recoverable": format_exact_rational(
                self.indirect_tax_non_recoverable
            ),
            "total_tax_and_levy_cash_outflow": format_exact_rational(
                self.total_tax_and_levy_cash_outflow
            ),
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
                "indirect_tax_non_recoverable",
                "total_tax_and_levy_cash_outflow",
            }
        )
        _require_exact_keys(data, required=expected, label="AnnualTaxLedgerRow")
        return cls(
            year=_require_strict_int(data["year"], "annual_row.year"),
            **{
                k: _require_canonical_fraction_str(data[k], f"annual_row.{k}")
                for k in expected - {"year"}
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
            "total_cash_tax_payable",
            "total_wht_interest",
            "total_wht_dividends",
            "total_indirect_tax_non_recoverable",
            "total_tax_and_levy_cash_outflow",
        ):
            _require_fraction(getattr(self, name), name, non_negative=True)
        if not isinstance(self.hold_union, tuple) or not all(
            isinstance(item, str) for item in self.hold_union
        ):
            raise TaxRegimeError("hold_union must be a tuple of strings")
        if not isinstance(self.non_reliance_notice, str):
            raise TaxRegimeError("non_reliance_notice must be a string")
        _require_strict_bool(self.bankable, "bankable")
        _require_strict_bool(self.release_authorized, "release_authorized")
        _validate_hex64(self.schedule_sha256, "schedule_sha256")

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
                "total_indirect_tax_non_recoverable",
                "total_tax_and_levy_cash_outflow",
                "hold_union",
                "non_reliance_notice",
                "bankable",
                "release_authorized",
                "schedule_sha256",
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
    )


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

    cit_rate = result.statutory_cit_rate
    for row in result.annual_rows:
        pre = row.ebitda - row.deductible_interest - row.tax_depreciation
        expected_taxable = max(_ZERO, pre - row.enhanced_allowance) - (
            row.loss_carryforward_used
        )
        if row.taxable_income != expected_taxable:
            raise TaxRegimeError(
                f"year {row.year} taxable_income ({row.taxable_income}) != "
                f"reconciled ({expected_taxable})"
            )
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
            if wht.service_wht_rate * p.cross_border_service_fees != _ZERO:
                raise TaxRegimeError(
                    "non-zero cross-border service WHT requires an explicit wht_services ledger line"
                )
            closing_pool = sum((v for _, _, v in native.closing_losses), _ZERO)
            wht_interest = p.cross_border_interest_paid * wht.interest_wht_rate
            wht_dividends = p.dividends_declared * wht.dividend_wht_rate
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
                    indirect_tax_non_recoverable=indirect,
                    total_tax_and_levy_cash_outflow=(
                        cash_tax + wht_interest + wht_dividends + indirect
                    ),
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
    raise TaxRegimeError(
        f"unsupported tax-regime engine_kind: {metadata.engine_kind!r}"
    )


def tax_regime_input_from_dict(data: Mapping[str, Any]) -> TaxRegimeInput:
    """Parse a strict JSON-compatible request mapping into :class:`TaxRegimeInput`."""
    _require_exact_keys(
        data,
        required=frozenset({"project_id", "taxpayer_entity", "currency", "periods"}),
        optional=frozenset(
            {"lk_assets", "lk_enhanced_claims", "lk_import_invoices", "lk_scope"}
        ),
        label="TaxRegimeInput",
    )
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
    )


__all__ = [
    "DEFAULT_REGIMES_DIR",
    "TAX_REGIME_PACK_SCHEMA_ID",
    "TAX_REGIME_SCHEDULE_SCHEMA_ID",
    "AnnualBookAndTaxPeriodInput",
    "AnnualTaxLedgerRow",
    "AssuranceStatus",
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
