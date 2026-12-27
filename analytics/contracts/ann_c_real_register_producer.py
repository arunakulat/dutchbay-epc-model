"""Stage 3 real cost-register producer ingestion and reconciliation (#2614).

Reads SHA-256-verified external cost-register YAML/JSON files named in run-intake
records, enforces strict exact-Decimal parsing and duplicate-key rejection, binds
every ``CostStatus.ADMITTED_REGISTER`` line to its verified source file digest, and
reuses the canonical ``ann_c_cost`` / ``reconcile_native_wbs`` conservation checks.

No line produced here is relabeled as ``CostStatus.SYNTHETIC``, and no receipt sets
``finance_eligible`` to ``True``. Admission remains fail-closed behind
``config/ann_c/real_register_lane.yaml``.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from analytics.contracts.ann_c_cost import (
    SCHEMA_VERSION,
    AnnCCostLine,
    AnnCCostRegister,
    CostStatus,
    CoverageKey,
    EvidenceKind,
    EvidenceRef,
    Incoterm,
    Ledger,
    QuantityUnit,
    _allocations,
    _date,
    _decimal,
    _digest,
    _sha,
    _text,
    _unique_labels,
    _validate_evidence,
    _validate_native,
    _year,
)
from analytics.contracts.ann_c_intake_register_bytes import (
    RegisterByteAdmission,
    _read_regular_file_bytes,
    read_named_register_bytes,
    verify_register_bytes_for_record,
)
from analytics.contracts.ann_c_real_register_lane import (
    assert_real_register_admission_permitted,
)
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.run_intake import IntakeCatalog
from wind_resource.hub_height_engineering import (
    AssetScope,
    CostCategory,
    NativeWbsLine,
)

ADMITTED_REGISTER_SCHEMA = "dutchbay.ann_c.admitted_cost_register.v1"
_TOP_KEYS = frozenset({"schema", "expected_coverage", "lines"})
_COV_KEYS = frozenset({"physical_asset_id", "event_year", "coverage_id"})
_ALLOC_KEYS = frozenset({"owner", "share"})
_LINE_KEYS_REQUIRED = frozenset(
    {
        "line_id",
        "package",
        "status",
        "ledger",
        "physical_asset_id",
        "asset_scope",
        "component_id",
        "event_id",
        "event_year",
        "event_date",
        "coverage_ids",
        "quantity",
        "quantity_unit",
        "native_rate",
        "rate_unit",
        "currency",
        "amount_native",
        "price_vintage_date",
        "price_basis_id",
        "evidence_locator",
        "evidence_source_date",
        "incoterm",
        "incoterm_named_place",
        "incoterm_edition",
        "exclusions",
        "adjustment_basis_id",
        "uncertainty_basis_id",
        "owner_allocations",
    }
)
_LINE_KEYS_OPTIONAL = frozenset({"shared_asset_ref"})
_LINE_KEYS_ALLOWED = _LINE_KEYS_REQUIRED | _LINE_KEYS_OPTIONAL
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_MIN_PACKAGE = 1
_MAX_PACKAGE = 15
_NATIVE_LEDGER_CATEGORIES: Mapping[Ledger, CostCategory] = {
    Ledger.PHYSICAL_CAPEX: CostCategory.CAPEX,
    Ledger.PHYSICAL_OPEX: CostCategory.OPEX_ANNUAL,
}
_JSON_SUFFIXES = frozenset({".json"})
_YAML_SUFFIXES = frozenset({".yaml", ".yml"})


class RealRegisterProducerError(ValueError):
    """Raised when an external cost register fails schema, byte, or conservation checks."""


@dataclass(frozen=True, slots=True)
class AdmittedRegisterReceipt:
    """Immutable reconciliation receipt for one validated external cost register."""

    field_id: str
    register_manifest_sha256: str
    verified_source_sha256: str
    native_cost_by_ledger_currency: tuple[tuple[Ledger, str, Fraction], ...]
    admitted_line_ids: tuple[str, ...]
    held_line_ids: tuple[str, ...]
    finance_eligible: bool = field(default=False, init=False)

    def to_summary_dict(self) -> dict[str, Any]:
        """Serialize receipt totals and identifiers without binary float rounding."""
        return {
            "schema": ADMITTED_REGISTER_SCHEMA,
            "field_id": self.field_id,
            "register_manifest_sha256": self.register_manifest_sha256,
            "verified_source_sha256": self.verified_source_sha256,
            "native_cost_by_ledger_currency": [
                {
                    "ledger": ledger.value,
                    "currency": currency,
                    "amount_exact": str(amount),
                }
                for ledger, currency, amount in self.native_cost_by_ledger_currency
            ],
            "admitted_line_ids": list(self.admitted_line_ids),
            "held_line_ids": list(self.held_line_ids),
            "finance_eligible": self.finance_eligible,
        }

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True, slots=True)
class AdmittedRegisterPackage:
    """Validated non-synthetic register package bound to its intake field and receipt."""

    field_id: str
    register: AnnCCostRegister
    verified_source_sha256: str
    receipt: AdmittedRegisterReceipt
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


class _StrictSafeLoader(yaml.SafeLoader):
    """YAML loader rejecting duplicate mapping keys."""


def _construct_unique_mapping(
    loader: yaml.SafeLoader, node: yaml.nodes.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            seen = key in mapping
        except TypeError as exc:
            raise RealRegisterProducerError(f"unhashable YAML key: {key!r}") from exc
        if seen:
            raise RealRegisterProducerError(f"duplicate YAML key: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


def _reject_json_constant(token: str) -> Any:
    raise RealRegisterProducerError(f"non-standard JSON constant refused: {token!r}")


_StrictSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def _json_unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise RealRegisterProducerError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def _parse_register_payload(raw_bytes: bytes, path: Path) -> Mapping[str, Any]:
    suffix = path.suffix.lower()
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RealRegisterProducerError(f"{path}: invalid UTF-8 encoding") from exc
    if suffix in _JSON_SUFFIXES:
        try:
            parsed = json.loads(
                text,
                object_pairs_hook=_json_unique_pairs,
                parse_constant=_reject_json_constant,
            )
        except json.JSONDecodeError as exc:
            raise RealRegisterProducerError(f"{path}: invalid JSON: {exc}") from exc
    elif suffix in _YAML_SUFFIXES:
        try:
            parsed = yaml.load(
                text, Loader=_StrictSafeLoader
            )  # noqa: S506  # nosec B506
        except (yaml.YAMLError, TypeError) as exc:
            raise RealRegisterProducerError(f"{path}: invalid YAML: {exc}") from exc
    else:
        raise RealRegisterProducerError(
            f"{path}: unsupported register format {suffix!r}; expected .json, .yaml, or .yml"
        )
    if not isinstance(parsed, Mapping):
        raise RealRegisterProducerError(f"{path}: register root must be a mapping")
    return parsed


def _check_exact_keys(
    mapping: Mapping[str, Any],
    allowed: frozenset[str],
    required: frozenset[str],
    where: str,
) -> None:
    keys = set(mapping)
    unknown = sorted(k for k in keys - allowed if isinstance(k, str))
    non_str = [k for k in keys if type(k) is not str]
    if non_str:
        raise RealRegisterProducerError(f"{where}: keys must be strings")
    if unknown:
        raise RealRegisterProducerError(f"{where}: unknown keys {unknown}")
    missing = sorted(required - keys)
    if missing:
        raise RealRegisterProducerError(f"{where}: missing required keys {missing}")


def _parse_date(raw: Any, name: str, *, allow_none: bool) -> date | None:
    if raw is None:
        if allow_none:
            return None
        raise RealRegisterProducerError(f"{name}: date is required")
    if type(raw) is date:
        return raw
    if type(raw) is datetime:
        raise RealRegisterProducerError(f"{name}: datetime not allowed; use YYYY-MM-DD")
    if type(raw) is not str or not _ISO_DATE_RE.fullmatch(raw):
        raise RealRegisterProducerError(f"{name}: expected ISO YYYY-MM-DD date")
    try:
        parsed = date.fromisoformat(raw)
    except ValueError as exc:
        raise RealRegisterProducerError(
            f"{name}: invalid calendar date {raw!r}"
        ) from exc
    if parsed.isoformat() != raw:
        raise RealRegisterProducerError(f"{name}: non-canonical date {raw!r}")
    return parsed


def _parse_decimal(raw: Any, name: str, *, allow_none: bool) -> Decimal | None:
    if raw is None:
        if allow_none:
            return None
        raise RealRegisterProducerError(f"{name}: exact Decimal string or int required")
    if type(raw) is bool or type(raw) is float or type(raw) not in (int, str):
        raise RealRegisterProducerError(
            f"{name}: binary float/bool refused; supply exact Decimal string or int"
        )
    if type(raw) is str and (not raw or raw.strip() != raw):
        raise RealRegisterProducerError(
            f"{name}: canonical nonblank Decimal string required"
        )
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise RealRegisterProducerError(f"{name}: invalid Decimal {raw!r}") from exc
    if not value.is_finite():
        raise RealRegisterProducerError(f"{name}: non-finite Decimal refused")
    return value


def _parse_enum(
    raw: Any, enum_cls: type[Any], name: str, *, allow_none: bool = False
) -> Any:
    if raw is None:
        if allow_none:
            return None
        raise RealRegisterProducerError(f"{name}: required enum value missing")
    if type(raw) is not str:
        raise RealRegisterProducerError(f"{name}: expected string enum value")
    try:
        return enum_cls(raw)
    except ValueError as exc:
        raise RealRegisterProducerError(f"{name}: invalid value {raw!r}") from exc


def _parse_str_tuple(raw: Any, name: str) -> tuple[str, ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise RealRegisterProducerError(f"{name}: expected a list of strings")
    items: list[str] = []
    for idx, entry in enumerate(raw):
        if type(entry) is not str:
            raise RealRegisterProducerError(f"{name}[{idx}]: expected string")
        items.append(entry)
    return tuple(items)


def _parse_allocations(raw: Any, where: str) -> tuple[tuple[str, Decimal], ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise RealRegisterProducerError(f"{where}: owner_allocations must be a list")
    pairs: list[tuple[str, Decimal]] = []
    for idx, entry in enumerate(raw):
        item_where = f"{where}.owner_allocations[{idx}]"
        if not isinstance(entry, Mapping):
            raise RealRegisterProducerError(f"{item_where}: must be a mapping")
        _check_exact_keys(entry, _ALLOC_KEYS, _ALLOC_KEYS, item_where)
        owner = entry["owner"]
        share = _parse_decimal(entry["share"], f"{item_where}.share", allow_none=False)
        if share is None:
            raise RealRegisterProducerError(f"{item_where}.share: required")
        if type(owner) is not str:
            raise RealRegisterProducerError(f"{item_where}.owner: expected string")
        pairs.append((owner, share))
    return tuple(pairs)


def _build_cost_line(
    raw: Mapping[str, Any], idx: int, source_sha256: str
) -> AnnCCostLine:
    where = f"lines[{idx}]"
    _check_exact_keys(raw, _LINE_KEYS_ALLOWED, _LINE_KEYS_REQUIRED, where)
    status: CostStatus = _parse_enum(raw["status"], CostStatus, f"{where}.status")
    if status not in (CostStatus.ADMITTED_REGISTER, CostStatus.HELD):
        raise RealRegisterProducerError(
            f"{where}.status: synthetic relabeling refused; got {status.value!r}"
        )
    ledger: Ledger = _parse_enum(raw["ledger"], Ledger, f"{where}.ledger")
    asset_scope: AssetScope = _parse_enum(
        raw["asset_scope"], AssetScope, f"{where}.asset_scope"
    )
    incoterm: Incoterm = _parse_enum(raw["incoterm"], Incoterm, f"{where}.incoterm")
    qty_unit: QuantityUnit | None = _parse_enum(
        raw["quantity_unit"], QuantityUnit, f"{where}.quantity_unit", allow_none=True
    )
    rate_unit: QuantityUnit | None = _parse_enum(
        raw["rate_unit"], QuantityUnit, f"{where}.rate_unit", allow_none=True
    )
    event_date = _parse_date(raw["event_date"], f"{where}.event_date", allow_none=True)
    price_vintage_date = _parse_date(
        raw["price_vintage_date"], f"{where}.price_vintage_date", allow_none=True
    )
    ev_date = _parse_date(
        raw["evidence_source_date"], f"{where}.evidence_source_date", allow_none=True
    )
    ev_locator = raw["evidence_locator"]
    quantity = _parse_decimal(raw["quantity"], f"{where}.quantity", allow_none=True)
    native_rate = _parse_decimal(
        raw["native_rate"], f"{where}.native_rate", allow_none=True
    )
    amount_native = _parse_decimal(
        raw["amount_native"], f"{where}.amount_native", allow_none=True
    )
    allocations = _parse_allocations(raw["owner_allocations"], where)
    coverage_ids = _parse_str_tuple(raw["coverage_ids"], f"{where}.coverage_ids")
    exclusions = _parse_str_tuple(raw["exclusions"], f"{where}.exclusions")
    shared_asset_ref = raw.get("shared_asset_ref")

    if status is CostStatus.HELD:
        evidence = (
            EvidenceRef(EvidenceKind.MISSING, None, None, None)
            if ev_locator is None and ev_date is None
            else EvidenceRef(EvidenceKind.UNADMITTED, None, ev_date, ev_locator)
        )
        native_wbs: NativeWbsLine | None = None
    else:
        if ev_date is None or ev_locator is None:
            raise RealRegisterProducerError(
                f"{where}: admitted_register line requires evidence_source_date and evidence_locator"
            )
        evidence = EvidenceRef(
            EvidenceKind.ADMITTED_REGISTER, source_sha256, ev_date, ev_locator
        )
        category = _NATIVE_LEDGER_CATEGORIES.get(ledger)
        if category is not None:
            if (
                amount_native is None
                or raw["currency"] is None
                or price_vintage_date is None
                or raw["price_basis_id"] is None
            ):
                raise RealRegisterProducerError(
                    f"{where}: physical admitted_register line missing native WBS metadata"
                )
            native_wbs = NativeWbsLine(
                asset_id=raw["physical_asset_id"],
                asset_scope=asset_scope,
                component_id=raw["component_id"],
                cost_category=category,
                currency=raw["currency"],
                price_vintage_date=price_vintage_date.isoformat(),
                price_basis_id=raw["price_basis_id"],
                amount=amount_native,
                evidence_id=source_sha256,
                owner_allocations=allocations,
                shared_asset_ref=shared_asset_ref,
            )
        else:
            native_wbs = None

    return AnnCCostLine(
        line_id=raw["line_id"],
        package=raw["package"],
        status=status,
        ledger=ledger,
        physical_asset_id=raw["physical_asset_id"],
        asset_scope=asset_scope,
        component_id=raw["component_id"],
        event_id=raw["event_id"],
        event_year=raw["event_year"],
        event_date=event_date,
        coverage_ids=coverage_ids,
        quantity=quantity,
        quantity_unit=qty_unit,
        native_rate=native_rate,
        rate_unit=rate_unit,
        currency=raw["currency"],
        amount_native=amount_native,
        price_vintage_date=price_vintage_date,
        price_basis_id=raw["price_basis_id"],
        evidence=evidence,
        incoterm=incoterm,
        incoterm_named_place=raw["incoterm_named_place"],
        incoterm_edition=raw["incoterm_edition"],
        exclusions=exclusions,
        adjustment_basis_id=raw["adjustment_basis_id"],
        uncertainty_basis_id=raw["uncertainty_basis_id"],
        owner_allocations=allocations,
        native_wbs=native_wbs,
    )


def _validate_admitted_line(line: AnnCCostLine, source_sha256: str) -> None:
    if type(line) is not AnnCCostLine:
        raise RealRegisterProducerError("exact AnnCCostLine required")
    if (
        type(line.package) is not int
        or not _MIN_PACKAGE <= line.package <= _MAX_PACKAGE
    ):
        raise RealRegisterProducerError("ANN-C package must be 01-15")
    if (
        not isinstance(line.status, CostStatus)
        or not isinstance(line.ledger, Ledger)
        or not isinstance(line.asset_scope, AssetScope)
        or not isinstance(line.incoterm, Incoterm)
    ):
        raise RealRegisterProducerError(
            "invalid cost status, ledger, scope, or Incoterm"
        )
    if line.status not in (CostStatus.ADMITTED_REGISTER, CostStatus.HELD):
        raise RealRegisterProducerError(
            "synthetic line cannot enter real cost-register admission"
        )
    for name in ("line_id", "physical_asset_id", "component_id", "event_id"):
        _text(getattr(line, name), name)
    _year(line.event_year)
    if line.event_date is not None:
        _date(line.event_date, "event_date")
        if line.event_date.year != line.event_year:
            raise RealRegisterProducerError("event date/year mismatch")
    _unique_labels(line.coverage_ids, "coverage", required=True)
    _unique_labels(line.exclusions, "exclusions", required=False)
    _validate_evidence(line.evidence)
    for value, name in (
        (line.quantity_unit, "quantity unit"),
        (line.rate_unit, "rate denominator"),
    ):
        if value is not None and not isinstance(value, QuantityUnit):
            raise RealRegisterProducerError(f"invalid {name}")
    if line.quantity is not None:
        _decimal(line.quantity, "quantity", positive=True)
        if line.quantity_unit is None:
            raise RealRegisterProducerError("quantity unit missing")
    if line.native_rate is not None:
        _decimal(line.native_rate, "native rate")
        if line.rate_unit is None or line.currency is None:
            raise RealRegisterProducerError(
                "native rate denominator or currency missing"
            )
    if line.rate_unit is not None and line.rate_unit is not line.quantity_unit:
        raise RealRegisterProducerError("quantity and rate units differ")
    if line.currency is not None and (
        type(line.currency) is not str or _CURRENCY_RE.fullmatch(line.currency) is None
    ):
        raise RealRegisterProducerError(
            "native currency requires three uppercase letters"
        )
    if line.price_vintage_date is not None:
        _date(line.price_vintage_date, "price_vintage_date")
    for basis, name in (
        (line.price_basis_id, "price basis"),
        (line.adjustment_basis_id, "adjustment basis"),
        (line.uncertainty_basis_id, "uncertainty basis"),
    ):
        if basis is not None:
            _text(basis, name)
    if line.incoterm in (Incoterm.UNDECLARED, Incoterm.NOT_APPLICABLE):
        if line.incoterm_named_place is not None or line.incoterm_edition is not None:
            raise RealRegisterProducerError("unexpected Incoterm named place/edition")
    else:
        _text(line.incoterm_named_place, "Incoterm named place")
        _text(line.incoterm_edition, "Incoterm edition")
    _allocations(
        line.owner_allocations, required=line.status is CostStatus.ADMITTED_REGISTER
    )
    if line.status is CostStatus.HELD:
        if line.amount_native is not None or line.native_wbs is not None:
            raise RealRegisterProducerError(
                "held line must remain unpriced and unprojected"
            )
        if line.evidence.kind not in (EvidenceKind.MISSING, EvidenceKind.UNADMITTED):
            raise RealRegisterProducerError(
                "held line cannot carry admitted_register or synthetic evidence"
            )
        return
    if (
        line.evidence.kind is not EvidenceKind.ADMITTED_REGISTER
        or line.evidence.source_sha256 != source_sha256
    ):
        raise RealRegisterProducerError(
            "admitted_register line evidence must match verified source_sha256"
        )
    if (
        line.quantity is None
        or line.native_rate is None
        or line.amount_native is None
        or line.event_date is None
        or line.price_vintage_date is None
        or line.price_basis_id is None
        or line.adjustment_basis_id is None
        or line.uncertainty_basis_id is None
        or line.currency is None
        or line.incoterm is Incoterm.UNDECLARED
    ):
        raise RealRegisterProducerError(
            "admitted_register line missing declared basis, evidence, or amount"
        )
    _decimal(line.amount_native, "native amount")
    if Fraction(line.quantity) * Fraction(line.native_rate) != Fraction(
        line.amount_native
    ):
        raise RealRegisterProducerError(
            "declared native amount differs from exact quantity * rate"
        )
    try:
        _validate_native(line)
    except ValueError as exc:
        if isinstance(exc, RealRegisterProducerError):
            raise
        raise RealRegisterProducerError(str(exc)) from exc


def validate_admitted_real_register(
    register: AnnCCostRegister,
    *,
    source_sha256: str,
    field_id: str = "admitted_register",
) -> AdmittedRegisterReceipt:
    """Re-verify coverage, source digest binding, and exact native conservation."""
    try:
        _text(field_id, "field_id")
        _sha(source_sha256, "source_sha256")
    except ValueError as exc:
        raise RealRegisterProducerError(str(exc)) from exc
    if (
        type(register) is not AnnCCostRegister
        or type(register.schema_version) is not str
        or register.schema_version != SCHEMA_VERSION
    ):
        raise RealRegisterProducerError("unsupported ANN-C register schema")
    if type(register.expected_coverage) is not tuple or not register.expected_coverage:
        raise RealRegisterProducerError("independent expected coverage required")
    expected: set[CoverageKey] = set()
    for key in register.expected_coverage:
        if type(key) is not CoverageKey:
            raise RealRegisterProducerError("invalid expected coverage key")
        _text(key.physical_asset_id, "coverage physical asset")
        _year(key.event_year)
        _text(key.coverage_id, "coverage identifier")
        if key in expected:
            raise RealRegisterProducerError("duplicate expected coverage")
        expected.add(key)
    if type(register.lines) is not tuple or not register.lines:
        raise RealRegisterProducerError("nonempty exact cost-line tuple required")

    seen: set[CoverageKey] = set()
    line_ids: set[str] = set()
    events: set[tuple[str, str, str, int]] = set()
    admitted_ids: list[str] = []
    held_ids: list[str] = []
    totals: dict[tuple[Ledger, str], Fraction] = {}

    for line in register.lines:
        try:
            _validate_admitted_line(line, source_sha256)
        except ValueError as exc:
            if isinstance(exc, RealRegisterProducerError):
                raise
            raise RealRegisterProducerError(str(exc)) from exc
        event = (
            line.physical_asset_id,
            line.component_id,
            line.event_id,
            line.event_year,
        )
        if line.line_id in line_ids or event in events:
            raise RealRegisterProducerError(
                "duplicate line or physical component event/year"
            )
        line_ids.add(line.line_id)
        events.add(event)
        for coverage_id in line.coverage_ids:
            key = CoverageKey(line.physical_asset_id, line.event_year, coverage_id)
            if key in seen:
                raise RealRegisterProducerError(
                    "overlapping package/component coverage"
                )
            seen.add(key)
        if line.status is CostStatus.HELD:
            held_ids.append(line.line_id)
        else:
            if line.currency is None or line.amount_native is None:
                raise RealRegisterProducerError(
                    "admitted line missing currency or amount"
                )
            admitted_ids.append(line.line_id)
            bucket = (line.ledger, line.currency)
            totals[bucket] = totals.get(bucket, Fraction()) + Fraction(
                line.amount_native
            )

    if seen != expected:
        raise RealRegisterProducerError("declared coverage incomplete or unexpected")

    manifest_sha256 = _digest(
        {
            "schema": ADMITTED_REGISTER_SCHEMA,
            "source_sha256": source_sha256,
            "register": asdict(register),
        }
    )
    sorted_totals = tuple(
        (ledger, currency, amount)
        for (ledger, currency), amount in sorted(
            totals.items(), key=lambda item: (item[0][0].value, item[0][1])
        )
    )
    return AdmittedRegisterReceipt(
        field_id=field_id,
        register_manifest_sha256=manifest_sha256,
        verified_source_sha256=source_sha256,
        native_cost_by_ledger_currency=sorted_totals,
        admitted_line_ids=tuple(sorted(admitted_ids)),
        held_line_ids=tuple(sorted(held_ids)),
    )


def _build_register_from_payload(
    payload: Mapping[str, Any], *, field_id: str, verified_source_sha256: str
) -> AdmittedRegisterPackage:
    _check_exact_keys(payload, _TOP_KEYS, _TOP_KEYS, field_id)
    if payload["schema"] != ADMITTED_REGISTER_SCHEMA:
        raise RealRegisterProducerError(
            f"{field_id}: schema must be {ADMITTED_REGISTER_SCHEMA!r}"
        )
    raw_cov = payload["expected_coverage"]
    if (
        not isinstance(raw_cov, Sequence)
        or isinstance(raw_cov, (str, bytes))
        or not raw_cov
    ):
        raise RealRegisterProducerError(
            f"{field_id}: expected_coverage must be a non-empty list"
        )
    expected: list[CoverageKey] = []
    for idx, entry in enumerate(raw_cov):
        where = f"{field_id}.expected_coverage[{idx}]"
        if not isinstance(entry, Mapping):
            raise RealRegisterProducerError(f"{where}: must be a mapping")
        _check_exact_keys(entry, _COV_KEYS, _COV_KEYS, where)
        expected.append(
            CoverageKey(
                physical_asset_id=entry["physical_asset_id"],
                event_year=entry["event_year"],
                coverage_id=entry["coverage_id"],
            )
        )
    raw_lines = payload["lines"]
    if (
        not isinstance(raw_lines, Sequence)
        or isinstance(raw_lines, (str, bytes))
        or not raw_lines
    ):
        raise RealRegisterProducerError(f"{field_id}: lines must be a non-empty list")
    lines: list[AnnCCostLine] = []
    for idx, entry in enumerate(raw_lines):
        if not isinstance(entry, Mapping):
            raise RealRegisterProducerError(
                f"{field_id}.lines[{idx}]: must be a mapping"
            )
        lines.append(_build_cost_line(entry, idx, verified_source_sha256))
    register = AnnCCostRegister(
        schema_version=SCHEMA_VERSION,
        expected_coverage=tuple(expected),
        lines=tuple(lines),
    )
    receipt = validate_admitted_real_register(
        register, source_sha256=verified_source_sha256, field_id=field_id
    )
    return AdmittedRegisterPackage(
        field_id=field_id,
        register=register,
        verified_source_sha256=verified_source_sha256,
        receipt=receipt,
    )


def build_admitted_register(
    payload: Mapping[str, Any], *, field_id: str, verified_source_sha256: str
) -> AdmittedRegisterPackage:
    """Build and check one register from its parsed file."""
    return _build_register_from_payload(
        payload, field_id=field_id, verified_source_sha256=verified_source_sha256
    )


@dataclass(frozen=True, slots=True)
class RegisterPayload:
    """One parsed register file, bound to its question and the bytes that were read."""

    field_id: str
    payload: Mapping[str, Any]
    verified_sha256: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _parse_admissions(
    admissions: Sequence[RegisterByteAdmission],
) -> tuple[RegisterPayload, ...]:
    out: list[RegisterPayload] = []
    for admission in admissions:
        path = Path(admission.path)
        raw_bytes = _read_regular_file_bytes(path, admission.field_id)
        observed = hashlib.sha256(raw_bytes).hexdigest()
        if observed != admission.verified_sha256:
            raise RealRegisterProducerError(
                f"{admission.field_id}: register bytes changed between byte verification "
                "and producer parse"
            )
        payload = _parse_register_payload(raw_bytes, path)
        out.append(RegisterPayload(admission.field_id, payload, observed))
    return tuple(out)


def read_register_payloads(record: Mapping[str, Any]) -> tuple[RegisterPayload, ...]:
    """Verify and parse every register a record names, for a run that opted in.

    Only :mod:`analytics.cost_package_registers` calls it, after the run has set
    ``cost_packages.use_registers``. The joint lane keeps its own switch.
    """
    return _parse_admissions(read_named_register_bytes(record))


def ingest_admitted_cost_registers_from_record(
    record: Mapping[str, Any],
    catalog: IntakeCatalog | None = None,
    *,
    allow_admission_enabled: bool = False,
    allow_bytes_admission_enabled: bool = False,
) -> tuple[AdmittedRegisterPackage, ...]:
    """Verify bytes and build reconciled non-synthetic packages for an intake record."""
    assert_real_register_admission_permitted(
        context="ingest_admitted_cost_registers_from_record",
        allow_admission_enabled=allow_admission_enabled,
        allow_bytes_admission_enabled=allow_bytes_admission_enabled,
    )
    admissions = verify_register_bytes_for_record(
        record,
        catalog,
        allow_bytes_admission_enabled=allow_bytes_admission_enabled,
        allow_admission_enabled=allow_admission_enabled,
    )
    return tuple(
        build_admitted_register(
            item.payload,
            field_id=item.field_id,
            verified_source_sha256=item.verified_sha256,
        )
        for item in _parse_admissions(admissions)
    )


__all__ = [
    "ADMITTED_REGISTER_SCHEMA",
    "AdmittedRegisterPackage",
    "AdmittedRegisterReceipt",
    "RealRegisterProducerError",
    "RegisterPayload",
    "build_admitted_register",
    "ingest_admitted_cost_registers_from_record",
    "read_register_payloads",
    "validate_admitted_real_register",
]
