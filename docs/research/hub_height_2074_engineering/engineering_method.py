"""Research-only hub-height engineering screen and cost reconciliation.

No structural certification, regulatory decision or financial-model admission.
Geometric screening uses a common stated datum; external professional
dispositions and evidence are explicit, not inferred from static geometry.
"""

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from math import isfinite


class Status(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class Geometry:
    """Geometry and limits for one turbine, all heights in metres."""

    turbine_id: str
    datum_id: str
    hub_m: float
    rotor_diameter_m: float
    ground_m: float
    downward_allowance_m: float
    upward_allowance_m: float
    min_clearance_m: float
    max_tip_m: float
    evidence_id: str


@dataclass(frozen=True)
class Check:
    """External or computed constraint record."""

    key: str
    status: Status
    reason: str
    evidence_id: str


@dataclass(frozen=True)
class EngineeringScreen:
    """Conditional screen, not a certified design."""

    checks: tuple[Check, ...]
    status: Status


def _identity(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing identity or evidence")


def _number(value: float) -> bool:
    return not isinstance(value, bool) and isfinite(value)


def evaluate_engineering(
    *,
    geometry: tuple[Geometry, ...],
    expected_turbines: tuple[str, ...],
    datum_id: str,
    required_external: tuple[str, ...],
    external: tuple[Check, ...],
) -> EngineeringScreen:
    """Screen explicit geometry and reconcile external constraint coverage."""
    _identity(datum_id)
    for value in (*expected_turbines, *required_external):
        _identity(value)
    if (
        not expected_turbines
        or len(set(expected_turbines)) != len(expected_turbines)
        or len(geometry) != len(expected_turbines)
        or {g.turbine_id for g in geometry} != set(expected_turbines)
    ):
        raise ValueError("missing or duplicate turbine geometry")
    if (
        not required_external
        or len(set(required_external)) != len(required_external)
        or len(external) != len(required_external)
        or {c.key for c in external} != set(required_external)
    ):
        raise ValueError("external constraint coverage incomplete or duplicated")
    checks: list[Check] = []
    for g in sorted(geometry, key=lambda x: x.turbine_id):
        _identity(g.evidence_id)
        if g.datum_id != datum_id:
            raise ValueError("incompatible vertical datum")
        if not all(
            _number(v)
            for v in (
                g.hub_m,
                g.rotor_diameter_m,
                g.ground_m,
                g.downward_allowance_m,
                g.upward_allowance_m,
                g.min_clearance_m,
                g.max_tip_m,
            )
        ) or (
            g.rotor_diameter_m <= 0
            or g.hub_m <= g.ground_m
            or min(g.downward_allowance_m, g.upward_allowance_m, g.min_clearance_m) < 0
            or g.max_tip_m <= g.ground_m
        ):
            raise ValueError("invalid geometry or limit")
        clearance = (
            g.hub_m - g.ground_m - g.rotor_diameter_m / 2 - g.downward_allowance_m
        )
        tip = g.hub_m + g.rotor_diameter_m / 2 + g.upward_allowance_m
        for key, passed, reason in (
            (
                f"{g.turbine_id}:clearance",
                clearance >= g.min_clearance_m,
                f"clearance {clearance:.6g} m; required {g.min_clearance_m:.6g} m",
            ),
            (
                f"{g.turbine_id}:tip",
                tip <= g.max_tip_m,
                f"tip {tip:.6g} m; limit {g.max_tip_m:.6g} m",
            ),
        ):
            checks.append(
                Check(
                    key, Status.PASS if passed else Status.FAIL, reason, g.evidence_id
                )
            )
    for c in sorted(external, key=lambda x: x.key):
        _identity(c.evidence_id)
        _identity(c.reason)
        if not isinstance(c.status, Status):
            raise ValueError("invalid external constraint disposition")
        if any(x.key == c.key for x in checks):
            raise ValueError("duplicate computed/external constraint")
        checks.append(c)
    statuses = {c.status for c in checks}
    status = (
        Status.FAIL
        if Status.FAIL in statuses
        else Status.BLOCKED if Status.BLOCKED in statuses else Status.PASS
    )
    return EngineeringScreen(tuple(checks), status)


@dataclass(frozen=True)
class CostLine:
    """One uniquely scoped CAPEX line in native currency.

    A shared asset must appear once under a common asset ID. Owner-level
    allocation is separate and must not replicate the physical asset cost.
    """

    asset_id: str
    component_id: str
    currency: str
    price_basis_id: str
    amount: Decimal
    evidence_id: str


@dataclass(frozen=True)
class CostDelta:
    """Native-currency comparison; no implicit FX or escalation."""

    currency: str
    baseline: Decimal
    candidate: Decimal
    delta: Decimal


def compare_capex(
    *,
    baseline: tuple[CostLine, ...],
    candidate: tuple[CostLine, ...],
    expected_scope: tuple[tuple[str, str], ...],
    price_basis_id: str,
) -> tuple[CostDelta, ...]:
    """Require complete matched WBS scope, then reconcile by native currency."""
    _identity(price_basis_id)
    expected = set(expected_scope)
    if not expected or len(expected) != len(expected_scope):
        raise ValueError("empty or duplicate declared cost scope")
    for asset, component in expected:
        _identity(asset)
        _identity(component)

    def validate(lines: tuple[CostLine, ...]) -> dict[tuple[str, str], CostLine]:
        mapped: dict[tuple[str, str], CostLine] = {}
        for line in lines:
            key = (line.asset_id, line.component_id)
            _identity(line.evidence_id)
            _identity(line.currency)
            if key in mapped:
                raise ValueError("duplicate physical asset/component cost")
            if line.price_basis_id != price_basis_id:
                raise ValueError("price basis mismatch")
            if (
                not isinstance(line.amount, Decimal)
                or not line.amount.is_finite()
                or line.amount < 0
            ):
                raise ValueError("missing or invalid cost")
            mapped[key] = line
        if set(mapped) != expected:
            raise ValueError("cost scope incomplete or inconsistent")
        return mapped

    old, new = validate(baseline), validate(candidate)
    totals: dict[str, tuple[Decimal, Decimal]] = {}
    for key in sorted(expected):
        a, b = old[key], new[key]
        if a.currency != b.currency:
            raise ValueError("currency changed without explicit conversion")
        x, y = totals.get(a.currency, (Decimal(0), Decimal(0)))
        totals[a.currency] = (x + a.amount, y + b.amount)
    return tuple(
        CostDelta(currency, a, b, b - a) for currency, (a, b) in sorted(totals.items())
    )
