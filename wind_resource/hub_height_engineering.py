"""Canonical hub-height engineering constraints and native-currency WBS screening.

This production module promotes the CAMP-03C screening contracts (from research
references #2079 and #2076) into a typed, config-first, fail-loud interface for:

1. Complete turbine and candidate coverage on a single declared vertical datum,
   including rotor swept-tip elevation and ground-clearance checks.
2. Explicit engineering, environmental, grid, and permitting constraint
   dispositions (``PASS``, ``FAIL``, ``BLOCKED``) with provenance identifiers.
   Known ``FAIL`` excludes a candidate; any unresolved potentially feasible
   ``BLOCKED`` candidate prevents designation of an optimum.
3. Component-level native-currency CAPEX and annual OPEX WBS reconciliation
   with strict ISO price-vintage date binding, price-basis matching, and
   shared-infrastructure non-duplication controls.

All outputs are explicitly marked ``SCREENING_ONLY`` and finance-ineligible.
This module never fabricates OEM structural evidence or claims structural,
geotechnical, or regulatory certification.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum
from math import isfinite
from typing import Any

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


class EngineeringDisposition(str, Enum):
    """Explicit engineering screening disposition."""

    PASS = "pass"
    FAIL = "fail"
    BLOCKED = "blocked"


class ConstraintCategory(str, Enum):
    """Canonical engineering, environmental, grid, and permitting domains."""

    GEOMETRY_CLEARANCE = "geometry_clearance"
    GEOMETRY_TIP = "geometry_tip"
    STRUCTURAL_LOAD = "structural_load"
    FATIGUE = "fatigue"
    FOUNDATION_GEOTECH = "foundation_geotech"
    TRANSPORT_ERECTION_CRANE = "transport_erection_crane"
    NOISE = "noise"
    SHADOW_FLICKER = "shadow_flicker"
    AVIFAUNA = "avifauna"
    GRID_INTERCONNECTION = "grid_interconnection"
    PERMITTING = "permitting"
    OTHER_EXTERNAL = "other_external"


class CostCategory(str, Enum):
    """Native-currency WBS cost stream."""

    CAPEX = "capex"
    OPEX_ANNUAL = "opex_annual"


class AssetScope(str, Enum):
    """Physical ownership/sharing scope of a WBS line."""

    TURBINE = "turbine"
    TURBINE_GROUP = "turbine_group"
    SHARED_INFRASTRUCTURE = "shared_infrastructure"


#: Canonical non-geometry external constraint categories required for complete
#: hub-height engineering screening under CAMP-03C.
CANONICAL_REQUIRED_EXTERNAL_CATEGORIES: tuple[ConstraintCategory, ...] = (
    ConstraintCategory.STRUCTURAL_LOAD,
    ConstraintCategory.FATIGUE,
    ConstraintCategory.FOUNDATION_GEOTECH,
    ConstraintCategory.TRANSPORT_ERECTION_CRANE,
    ConstraintCategory.NOISE,
    ConstraintCategory.SHADOW_FLICKER,
    ConstraintCategory.AVIFAUNA,
    ConstraintCategory.GRID_INTERCONNECTION,
    ConstraintCategory.PERMITTING,
)


@dataclass(frozen=True)
class TurbineGeometry:
    """Geometry and vertical clearance limits for one turbine (all metres).

    Attributes:
        turbine_id: Unique turbine identifier.
        group_id: Turbine group or owner cluster identifier.
        datum_id: Common vertical elevation datum identifier (e.g. ``MSL_EGM2008``).
        hub_height_m: Hub elevation in the declared vertical datum (m).
        rotor_diameter_m: Rotor diameter (m); must be strictly positive.
        ground_elevation_m: Ground elevation at turbine base in the declared datum (m).
        downward_allowance_m: Conservative downward allowance (deflection/terrain/etc.) (m).
        upward_allowance_m: Conservative upward allowance (lightning/aviation margin) (m).
        min_ground_clearance_m: Minimum required blade-tip ground clearance (m).
        max_tip_elevation_m: Maximum permitted swept-tip elevation in the datum (m).
        tower_config_id: Explicit discrete tower configuration identifier.
        evidence_id: Source provenance or fixture identifier.
    """

    turbine_id: str
    group_id: str
    datum_id: str
    hub_height_m: float
    rotor_diameter_m: float
    ground_elevation_m: float
    downward_allowance_m: float
    upward_allowance_m: float
    min_ground_clearance_m: float
    max_tip_elevation_m: float
    tower_config_id: str
    evidence_id: str


@dataclass(frozen=True)
class ConstraintCheckRecord:
    """Computed or externally supplied engineering constraint disposition.

    Attributes:
        key: Unique check identifier within a candidate screen.
        category: Canonical constraint domain.
        disposition: Explicit ``PASS``, ``FAIL``, or ``BLOCKED`` status.
        reason: Concise factual explanation of the disposition.
        evidence_id: External report, OEM letter, or geometry provenance ID.
    """

    key: str
    category: ConstraintCategory
    disposition: EngineeringDisposition
    reason: str
    evidence_id: str

    def to_dict(self) -> dict[str, str]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "key": self.key,
            "category": self.category.value,
            "disposition": self.disposition.value,
            "reason": self.reason,
            "evidence_id": self.evidence_id,
        }


@dataclass(frozen=True)
class EngineeringScreenResult:
    """Conditional engineering screen result for one candidate.

    Never constitutes structural, geotechnical, or regulatory certification.
    """

    candidate_id: str
    datum_id: str
    checks: tuple[ConstraintCheckRecord, ...]
    disposition: EngineeringDisposition
    certification_claim: bool = False
    finance_eligible: bool = False
    evidence_grade: str = "SCREENING_ONLY"

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "candidate_id": self.candidate_id,
            "datum_id": self.datum_id,
            "disposition": self.disposition.value,
            "certification_claim": self.certification_claim,
            "finance_eligible": self.finance_eligible,
            "evidence_grade": self.evidence_grade,
            "checks": [check.to_dict() for check in self.checks],
        }


@dataclass(frozen=True)
class NativeWbsLine:
    """One uniquely scoped CAPEX or annual OPEX WBS line in native currency.

    A shared physical asset (``AssetScope.SHARED_INFRASTRUCTURE``) must appear
    once under a common ``asset_id`` (and unique ``shared_asset_ref`` if set).
    Owner-level allocation shares are recorded separately in ``owner_allocations``
    and must sum to exactly ``Decimal("1")`` without replicating the physical cost.
    """

    asset_id: str
    asset_scope: AssetScope
    component_id: str
    cost_category: CostCategory
    currency: str
    price_vintage_date: str
    price_basis_id: str
    amount: Decimal
    evidence_id: str
    owner_allocations: tuple[tuple[str, Decimal], ...] = ()
    shared_asset_ref: str | None = None


@dataclass(frozen=True)
class NativeWbsDelta:
    """Native-currency WBS total and delta; no implicit FX or escalation."""

    cost_category: CostCategory
    currency: str
    baseline_amount: Decimal
    candidate_amount: Decimal
    delta_amount: Decimal

    def to_dict(self) -> dict[str, str]:
        """Serialize using exact decimal strings to avoid float rounding."""
        return {
            "cost_category": self.cost_category.value,
            "currency": self.currency,
            "baseline_amount": str(self.baseline_amount),
            "candidate_amount": str(self.candidate_amount),
            "delta_amount": str(self.delta_amount),
        }


@dataclass(frozen=True)
class NativeWbsReconciliation:
    """Exact native-currency CAPEX and annual OPEX reconciliation."""

    price_basis_id: str
    price_vintage_date: str
    deltas: tuple[NativeWbsDelta, ...]
    shared_asset_ids: tuple[str, ...]
    line_count: int
    conservation_verified: bool = True

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "price_basis_id": self.price_basis_id,
            "price_vintage_date": self.price_vintage_date,
            "shared_asset_ids": list(self.shared_asset_ids),
            "line_count": self.line_count,
            "conservation_verified": self.conservation_verified,
            "deltas": [delta.to_dict() for delta in self.deltas],
        }


@dataclass(frozen=True)
class HubHeightCandidateSpec:
    """Complete engineering and native-WBS specification for one candidate."""

    candidate_id: str
    geometries: tuple[TurbineGeometry, ...]
    external_checks: tuple[ConstraintCheckRecord, ...]
    wbs_lines: tuple[NativeWbsLine, ...]


@dataclass(frozen=True)
class CandidateEngineeringEvaluation:
    """Combined engineering screen and native-WBS delta for one candidate."""

    candidate_id: str
    is_baseline: bool
    engineering: EngineeringScreenResult
    wbs_reconciliation: NativeWbsReconciliation
    disposition: EngineeringDisposition
    excluded: bool

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "candidate_id": self.candidate_id,
            "is_baseline": self.is_baseline,
            "disposition": self.disposition.value,
            "excluded": self.excluded,
            "engineering": self.engineering.to_dict(),
            "wbs_reconciliation": self.wbs_reconciliation.to_dict(),
        }


@dataclass(frozen=True)
class HubHeightEngineeringScreeningReport:
    """Candidate-set engineering feasibility and native-WBS screening report.

    ``optimum_selection_allowed`` is ``False`` whenever any non-failed candidate
    remains ``BLOCKED`` or no feasible candidate exists.
    """

    datum_id: str
    price_basis_id: str
    price_vintage_date: str
    baseline_candidate_id: str
    evaluations: tuple[CandidateEngineeringEvaluation, ...]
    feasible_candidate_ids: tuple[str, ...]
    failed_candidate_ids: tuple[str, ...]
    blocked_candidate_ids: tuple[str, ...]
    optimum_selection_allowed: bool
    complete: bool
    certification_claim: bool = False
    finance_eligible: bool = False
    evidence_grade: str = "SCREENING_ONLY"

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "datum_id": self.datum_id,
            "price_basis_id": self.price_basis_id,
            "price_vintage_date": self.price_vintage_date,
            "baseline_candidate_id": self.baseline_candidate_id,
            "feasible_candidate_ids": list(self.feasible_candidate_ids),
            "failed_candidate_ids": list(self.failed_candidate_ids),
            "blocked_candidate_ids": list(self.blocked_candidate_ids),
            "optimum_selection_allowed": self.optimum_selection_allowed,
            "complete": self.complete,
            "certification_claim": self.certification_claim,
            "finance_eligible": self.finance_eligible,
            "evidence_grade": self.evidence_grade,
            "evaluations": [ev.to_dict() for ev in self.evaluations],
        }


def _require_nonempty(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _require_finite_float(value: float, label: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
    ):
        raise ValueError(f"{label} must be a finite real number")
    return float(value)


def _require_iso_date(value: str, label: str) -> str:
    _require_nonempty(value, label)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be an ISO calendar date YYYY-MM-DD") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{label} must be an ISO calendar date YYYY-MM-DD")
    return value


def _require_currency(value: str, label: str) -> str:
    if not isinstance(value, str) or not _CURRENCY_RE.match(value):
        raise ValueError(f"{label} must be a 3-letter uppercase ISO currency code")
    return value


def _require_unique_strings(values: tuple[str, ...], label: str) -> set[str]:
    if not values:
        raise ValueError(f"{label} must be non-empty")
    seen: set[str] = set()
    for item in values:
        _require_nonempty(item, label)
        if item in seen:
            raise ValueError(f"duplicate entry in {label}: {item!r}")
        seen.add(item)
    return seen


def evaluate_candidate_engineering(
    *,
    candidate_id: str,
    geometries: tuple[TurbineGeometry, ...],
    expected_turbines: tuple[str, ...],
    expected_groups: tuple[str, ...],
    datum_id: str,
    required_external_keys: tuple[str, ...],
    external_checks: tuple[ConstraintCheckRecord, ...],
    required_external_categories: tuple[
        ConstraintCategory, ...
    ] = CANONICAL_REQUIRED_EXTERNAL_CATEGORIES,
) -> EngineeringScreenResult:
    """Evaluate turbine geometry on a common datum and reconcile external checks.

    Args:
        candidate_id: Candidate configuration identifier.
        geometries: Per-turbine geometry records covering every expected turbine.
        expected_turbines: Complete set of expected turbine identifiers.
        expected_groups: Complete set of expected turbine group identifiers.
        datum_id: Common vertical datum identifier enforced across all turbines.
        required_external_keys: Exact external check keys that must be dispositioned.
        external_checks: Externally supplied engineering/permitting check records.
        required_external_categories: Canonical non-geometry domains that must be
            covered by at least one external check.

    Returns:
        An :class:`EngineeringScreenResult` marked ``SCREENING_ONLY`` and
        ``certification_claim=False``.

    Raises:
        ValueError: On missing/duplicate turbines, groups, external checks,
            missing required constraint categories, datum mismatch, or invalid
            geometry bounds.
    """
    _require_nonempty(candidate_id, "candidate_id")
    _require_nonempty(datum_id, "datum_id")
    expected_turbine_set = _require_unique_strings(
        expected_turbines, "expected_turbines"
    )
    expected_group_set = _require_unique_strings(expected_groups, "expected_groups")
    required_key_set = _require_unique_strings(
        required_external_keys, "required_external_keys"
    )
    if not required_external_categories:
        raise ValueError("required_external_categories must be non-empty")
    required_cat_set = set(required_external_categories)
    if len(required_cat_set) != len(required_external_categories):
        raise ValueError("duplicate category in required_external_categories")
    for cat in required_cat_set:
        if not isinstance(cat, ConstraintCategory):
            raise ValueError("invalid category in required_external_categories")
        if cat in (
            ConstraintCategory.GEOMETRY_CLEARANCE,
            ConstraintCategory.GEOMETRY_TIP,
        ):
            raise ValueError(
                "geometry categories are computed internally, not external"
            )

    if (
        len(geometries) != len(expected_turbine_set)
        or {g.turbine_id for g in geometries} != expected_turbine_set
    ):
        raise ValueError("missing or duplicate turbine geometry")

    observed_groups: set[str] = set()
    checks: list[ConstraintCheckRecord] = []
    computed_keys: set[str] = set()

    for geom in sorted(geometries, key=lambda item: item.turbine_id):
        _require_nonempty(geom.turbine_id, "turbine_id")
        _require_nonempty(geom.group_id, "group_id")
        _require_nonempty(geom.tower_config_id, "tower_config_id")
        _require_nonempty(geom.evidence_id, "geometry.evidence_id")
        if geom.datum_id != datum_id:
            raise ValueError(
                f"incompatible vertical datum for {geom.turbine_id}: "
                f"got {geom.datum_id!r}, expected {datum_id!r}"
            )
        if geom.group_id not in expected_group_set:
            raise ValueError(f"undeclared turbine group_id: {geom.group_id!r}")
        observed_groups.add(geom.group_id)

        hub_m = _require_finite_float(geom.hub_height_m, "hub_height_m")
        diameter_m = _require_finite_float(geom.rotor_diameter_m, "rotor_diameter_m")
        ground_m = _require_finite_float(geom.ground_elevation_m, "ground_elevation_m")
        down_m = _require_finite_float(
            geom.downward_allowance_m, "downward_allowance_m"
        )
        up_m = _require_finite_float(geom.upward_allowance_m, "upward_allowance_m")
        min_clear_m = _require_finite_float(
            geom.min_ground_clearance_m, "min_ground_clearance_m"
        )
        max_tip_m = _require_finite_float(
            geom.max_tip_elevation_m, "max_tip_elevation_m"
        )

        if (
            diameter_m <= 0.0
            or hub_m <= ground_m
            or min(down_m, up_m, min_clear_m) < 0.0
            or max_tip_m <= ground_m
        ):
            raise ValueError(
                f"invalid geometry or limit for turbine {geom.turbine_id!r}"
            )

        radius_m = diameter_m / 2.0
        clearance_m = hub_m - ground_m - radius_m - down_m
        tip_m = hub_m + radius_m + up_m

        clearance_key = f"{geom.turbine_id}:clearance"
        tip_key = f"{geom.turbine_id}:tip"
        computed_keys.update((clearance_key, tip_key))

        checks.append(
            ConstraintCheckRecord(
                key=clearance_key,
                category=ConstraintCategory.GEOMETRY_CLEARANCE,
                disposition=(
                    EngineeringDisposition.PASS
                    if clearance_m >= min_clear_m
                    else EngineeringDisposition.FAIL
                ),
                reason=(
                    f"clearance {clearance_m:.6g} m; required >= {min_clear_m:.6g} m "
                    f"(datum {datum_id}, tower {geom.tower_config_id})"
                ),
                evidence_id=geom.evidence_id,
            )
        )
        checks.append(
            ConstraintCheckRecord(
                key=tip_key,
                category=ConstraintCategory.GEOMETRY_TIP,
                disposition=(
                    EngineeringDisposition.PASS
                    if tip_m <= max_tip_m
                    else EngineeringDisposition.FAIL
                ),
                reason=(
                    f"swept tip {tip_m:.6g} m; limit <= {max_tip_m:.6g} m "
                    f"(datum {datum_id}, tower {geom.tower_config_id})"
                ),
                evidence_id=geom.evidence_id,
            )
        )

    if observed_groups != expected_group_set:
        raise ValueError(
            "candidate geometries do not cover every expected turbine group"
        )

    if (
        len(external_checks) != len(required_key_set)
        or {item.key for item in external_checks} != required_key_set
    ):
        raise ValueError("external constraint coverage incomplete or duplicated")

    covered_categories: set[ConstraintCategory] = set()
    for ext in sorted(external_checks, key=lambda item: item.key):
        _require_nonempty(ext.key, "external_check.key")
        _require_nonempty(ext.reason, "external_check.reason")
        _require_nonempty(ext.evidence_id, "external_check.evidence_id")
        if not isinstance(ext.category, ConstraintCategory):
            raise ValueError(f"invalid constraint category for {ext.key!r}")
        if ext.category in (
            ConstraintCategory.GEOMETRY_CLEARANCE,
            ConstraintCategory.GEOMETRY_TIP,
        ):
            raise ValueError(
                f"external check {ext.key!r} cannot use computed geometry category"
            )
        if not isinstance(ext.disposition, EngineeringDisposition):
            raise ValueError(f"invalid constraint disposition for {ext.key!r}")
        if ext.key in computed_keys:
            raise ValueError(f"duplicate computed/external constraint key: {ext.key!r}")
        covered_categories.add(ext.category)
        checks.append(ext)

    missing_categories = required_cat_set - covered_categories
    if missing_categories:
        names = ", ".join(sorted(cat.value for cat in missing_categories))
        raise ValueError(f"missing required external constraint categories: {names}")

    dispositions = {check.disposition for check in checks}
    if EngineeringDisposition.FAIL in dispositions:
        overall = EngineeringDisposition.FAIL
    elif EngineeringDisposition.BLOCKED in dispositions:
        overall = EngineeringDisposition.BLOCKED
    else:
        overall = EngineeringDisposition.PASS

    return EngineeringScreenResult(
        candidate_id=candidate_id,
        datum_id=datum_id,
        checks=tuple(checks),
        disposition=overall,
        certification_claim=False,
        finance_eligible=False,
        evidence_grade="SCREENING_ONLY",
    )


def _validate_owner_allocations(
    allocations: tuple[tuple[str, Decimal], ...], line_label: str
) -> None:
    if not allocations:
        return
    seen_owners: set[str] = set()
    total = Decimal(0)
    for owner_id, share in allocations:
        _require_nonempty(owner_id, f"{line_label}.owner_id")
        if owner_id in seen_owners:
            raise ValueError(f"duplicate owner allocation {owner_id!r} in {line_label}")
        if (
            isinstance(share, bool)
            or not isinstance(share, Decimal)
            or not share.is_finite()
            or share <= Decimal(0)
            or share > Decimal(1)
        ):
            raise ValueError(
                f"invalid owner allocation share for {owner_id!r} in {line_label}"
            )
        seen_owners.add(owner_id)
        total += share
    if total != Decimal(1):
        raise ValueError(
            f"owner allocation shares must sum to 1 for {line_label}; got {total}"
        )


def reconcile_native_wbs(
    *,
    baseline: tuple[NativeWbsLine, ...],
    candidate: tuple[NativeWbsLine, ...],
    expected_scope: tuple[tuple[str, str, CostCategory], ...],
    price_basis_id: str,
    price_vintage_date: str,
) -> NativeWbsReconciliation:
    """Reconcile component-level native-currency CAPEX and annual OPEX WBS lines.

    Enforces complete matched scope, exact price-basis and ISO price-vintage
    consistency, no implicit FX conversion, and shared-infrastructure uniqueness.

    Args:
        baseline: Baseline configuration WBS lines.
        candidate: Candidate configuration WBS lines.
        expected_scope: Complete set of ``(asset_id, component_id, cost_category)``
            keys required in both baseline and candidate.
        price_basis_id: Common price-basis identifier.
        price_vintage_date: Common ISO ``YYYY-MM-DD`` price-vintage date.

    Returns:
        A :class:`NativeWbsReconciliation` containing exact ``Decimal`` totals
        and deltas per ``(cost_category, currency)``.

    Raises:
        ValueError: On missing/duplicate WBS scope, duplicate shared physical
            infrastructure, mismatched currency/vintage/price-basis, invalid
            amounts, or non-unit owner allocation shares.
    """
    _require_nonempty(price_basis_id, "price_basis_id")
    _require_iso_date(price_vintage_date, "price_vintage_date")

    if not expected_scope:
        raise ValueError("expected_scope must be non-empty")
    expected_set: set[tuple[str, str, CostCategory]] = set()
    for asset_id, component_id, cost_category in expected_scope:
        _require_nonempty(asset_id, "expected_scope.asset_id")
        _require_nonempty(component_id, "expected_scope.component_id")
        if not isinstance(cost_category, CostCategory):
            raise ValueError("invalid cost_category in expected_scope")
        key = (asset_id, component_id, cost_category)
        if key in expected_set:
            raise ValueError(f"duplicate declared WBS scope key: {key!r}")
        expected_set.add(key)

    def _validate_lines(
        lines: tuple[NativeWbsLine, ...], side: str
    ) -> tuple[dict[tuple[str, str, CostCategory], NativeWbsLine], set[str]]:
        mapped: dict[tuple[str, str, CostCategory], NativeWbsLine] = {}
        shared_refs: set[tuple[str, str, CostCategory]] = set()
        shared_assets: set[str] = set()
        for line in lines:
            _require_nonempty(line.asset_id, f"{side}.asset_id")
            _require_nonempty(line.component_id, f"{side}.component_id")
            _require_nonempty(line.evidence_id, f"{side}.evidence_id")
            _require_currency(line.currency, f"{side}.currency")
            if not isinstance(line.asset_scope, AssetScope):
                raise ValueError(f"invalid asset_scope in {side}")
            if not isinstance(line.cost_category, CostCategory):
                raise ValueError(f"invalid cost_category in {side}")
            if line.price_basis_id != price_basis_id:
                raise ValueError(
                    f"price_basis_id mismatch in {side} for {line.asset_id!r}: "
                    f"got {line.price_basis_id!r}, expected {price_basis_id!r}"
                )
            _require_iso_date(line.price_vintage_date, f"{side}.price_vintage_date")
            if line.price_vintage_date != price_vintage_date:
                raise ValueError(
                    f"price_vintage_date mismatch in {side} for {line.asset_id!r}: "
                    f"got {line.price_vintage_date!r}, expected {price_vintage_date!r}"
                )
            if (
                isinstance(line.amount, bool)
                or not isinstance(line.amount, Decimal)
                or not line.amount.is_finite()
                or line.amount < Decimal(0)
            ):
                raise ValueError(f"missing or invalid Decimal cost in {side}")
            key = (line.asset_id, line.component_id, line.cost_category)
            if key in mapped:
                raise ValueError(
                    f"duplicate physical asset/component cost in {side}: {key!r}"
                )
            _validate_owner_allocations(
                line.owner_allocations, f"{side}:{line.asset_id}:{line.component_id}"
            )
            if line.asset_scope is AssetScope.SHARED_INFRASTRUCTURE:
                shared_assets.add(line.asset_id)
                ref = line.shared_asset_ref or line.asset_id
                _require_nonempty(ref, f"{side}.shared_asset_ref")
                ref_key = (ref, line.component_id, line.cost_category)
                if ref_key in shared_refs:
                    raise ValueError(
                        f"duplicated shared infrastructure cost in {side}: {ref_key!r}"
                    )
                shared_refs.add(ref_key)
            elif line.shared_asset_ref is not None:
                raise ValueError(
                    f"non-shared line {key!r} in {side} must not set shared_asset_ref"
                )
            mapped[key] = line
        if set(mapped) != expected_set:
            raise ValueError(f"WBS scope incomplete or inconsistent in {side}")
        return mapped, shared_assets

    base_map, base_shared = _validate_lines(baseline, "baseline")
    cand_map, cand_shared = _validate_lines(candidate, "candidate")
    if base_shared != cand_shared:
        raise ValueError(
            "shared infrastructure asset set changed between baseline and candidate"
        )

    totals: dict[tuple[CostCategory, str], tuple[Decimal, Decimal]] = {}
    for key in sorted(expected_set, key=lambda item: (item[2].value, item[0], item[1])):
        base_line = base_map[key]
        cand_line = cand_map[key]
        if base_line.currency != cand_line.currency:
            raise ValueError(
                f"currency changed without explicit conversion for {key!r}: "
                f"{base_line.currency} -> {cand_line.currency}"
            )
        if base_line.asset_scope != cand_line.asset_scope:
            raise ValueError(f"asset_scope changed for {key!r}")
        bucket = (base_line.cost_category, base_line.currency)
        old_sum, new_sum = totals.get(bucket, (Decimal(0), Decimal(0)))
        totals[bucket] = (old_sum + base_line.amount, new_sum + cand_line.amount)

    deltas = tuple(
        NativeWbsDelta(
            cost_category=cost_cat,
            currency=currency,
            baseline_amount=base_total,
            candidate_amount=cand_total,
            delta_amount=cand_total - base_total,
        )
        for (cost_cat, currency), (base_total, cand_total) in sorted(
            totals.items(), key=lambda item: (item[0][0].value, item[0][1])
        )
    )

    return NativeWbsReconciliation(
        price_basis_id=price_basis_id,
        price_vintage_date=price_vintage_date,
        deltas=deltas,
        shared_asset_ids=tuple(sorted(base_shared)),
        line_count=len(expected_set),
        conservation_verified=True,
    )


def screen_hub_height_candidates(
    *,
    candidates: tuple[HubHeightCandidateSpec, ...],
    baseline_candidate_id: str,
    expected_turbines: tuple[str, ...],
    expected_groups: tuple[str, ...],
    datum_id: str,
    required_external_keys: tuple[str, ...],
    expected_wbs_scope: tuple[tuple[str, str, CostCategory], ...],
    price_basis_id: str,
    price_vintage_date: str,
    required_external_categories: tuple[
        ConstraintCategory, ...
    ] = CANONICAL_REQUIRED_EXTERNAL_CATEGORIES,
) -> HubHeightEngineeringScreeningReport:
    """Screen a finite set of hub-height candidates for engineering feasibility & WBS.

    Enforces complete turbine, group, external-constraint, and WBS coverage across
    every candidate, rejects duplicate candidate geometries, excludes known ``FAIL``
    candidates, and blocks optimum designation whenever any non-failed candidate
    remains ``BLOCKED``.

    Returns:
        A :class:`HubHeightEngineeringScreeningReport` marked ``SCREENING_ONLY``
        and ``finance_eligible=False``.
    """
    _require_nonempty(baseline_candidate_id, "baseline_candidate_id")
    candidate_ids = _require_unique_strings(
        tuple(c.candidate_id for c in candidates), "candidate_ids"
    )
    if baseline_candidate_id not in candidate_ids:
        raise ValueError(f"baseline_candidate_id {baseline_candidate_id!r} missing")

    by_id = {c.candidate_id: c for c in candidates}
    baseline_spec = by_id[baseline_candidate_id]

    seen_geometries: set[tuple[tuple[str, str, float, str], ...]] = set()
    evaluations: list[CandidateEngineeringEvaluation] = []
    feasible_ids: list[str] = []
    failed_ids: list[str] = []
    blocked_ids: list[str] = []

    for cid in sorted(by_id):
        spec = by_id[cid]
        eng_result = evaluate_candidate_engineering(
            candidate_id=spec.candidate_id,
            geometries=spec.geometries,
            expected_turbines=expected_turbines,
            expected_groups=expected_groups,
            datum_id=datum_id,
            required_external_keys=required_external_keys,
            external_checks=spec.external_checks,
            required_external_categories=required_external_categories,
        )
        geometry_signature = tuple(
            sorted(
                (g.turbine_id, g.group_id, float(g.hub_height_m), g.tower_config_id)
                for g in spec.geometries
            )
        )
        if geometry_signature in seen_geometries:
            raise ValueError(
                f"duplicate candidate height/tower configuration: {spec.candidate_id!r}"
            )
        seen_geometries.add(geometry_signature)

        wbs_result = reconcile_native_wbs(
            baseline=baseline_spec.wbs_lines,
            candidate=spec.wbs_lines,
            expected_scope=expected_wbs_scope,
            price_basis_id=price_basis_id,
            price_vintage_date=price_vintage_date,
        )

        disposition = eng_result.disposition
        excluded = disposition is not EngineeringDisposition.PASS
        if disposition is EngineeringDisposition.PASS:
            feasible_ids.append(cid)
        elif disposition is EngineeringDisposition.FAIL:
            failed_ids.append(cid)
        else:
            blocked_ids.append(cid)

        evaluations.append(
            CandidateEngineeringEvaluation(
                candidate_id=cid,
                is_baseline=(cid == baseline_candidate_id),
                engineering=eng_result,
                wbs_reconciliation=wbs_result,
                disposition=disposition,
                excluded=excluded,
            )
        )

    complete = len(blocked_ids) == 0
    optimum_selection_allowed = complete and len(feasible_ids) > 0

    return HubHeightEngineeringScreeningReport(
        datum_id=datum_id,
        price_basis_id=price_basis_id,
        price_vintage_date=price_vintage_date,
        baseline_candidate_id=baseline_candidate_id,
        evaluations=tuple(evaluations),
        feasible_candidate_ids=tuple(feasible_ids),
        failed_candidate_ids=tuple(failed_ids),
        blocked_candidate_ids=tuple(blocked_ids),
        optimum_selection_allowed=optimum_selection_allowed,
        complete=complete,
        certification_claim=False,
        finance_eligible=False,
        evidence_grade="SCREENING_ONLY",
    )


__all__ = [
    "AssetScope",
    "CANONICAL_REQUIRED_EXTERNAL_CATEGORIES",
    "CandidateEngineeringEvaluation",
    "ConstraintCategory",
    "ConstraintCheckRecord",
    "CostCategory",
    "EngineeringDisposition",
    "EngineeringScreenResult",
    "HubHeightCandidateSpec",
    "HubHeightEngineeringScreeningReport",
    "NativeWbsDelta",
    "NativeWbsLine",
    "NativeWbsReconciliation",
    "TurbineGeometry",
    "evaluate_candidate_engineering",
    "reconcile_native_wbs",
    "screen_hub_height_candidates",
]
