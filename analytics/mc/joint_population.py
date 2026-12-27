"""Opt-in paired realized-driver population contract; not calibrated valuation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Sequence

import numpy as np
from numpy.typing import NDArray

from analytics.mc.correlation import CorrelationSpec, apply_correlation_structure

Entity = Literal["A", "B"]
Owner = Literal["A", "B", "shared"]


def _identity(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def _label(value: str) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


@dataclass(frozen=True)
class Driver:
    """Realized stochastic driver column specification and provenance."""

    name: str
    owner: Owner
    unit: str
    transformation: str
    source: str


@dataclass(frozen=True)
class Binding:
    """Mapping from realized driver columns to a specific SPV scenario digest."""

    entity: Entity
    scenario_digest: str
    fields: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Trial:
    """Single entity trial override tuple bound to its population identity."""

    index: int
    identity: str
    overrides: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class Population:
    """Bound paired realized-driver population across both SPV entities."""

    identity: str
    columns: tuple[Driver, ...]
    rows: tuple[tuple[float, ...], ...]
    bindings: tuple[Binding, ...]
    source: str

    def trials(self, entity: Entity) -> tuple[Trial, ...]:
        """Extract ordered ``Trial`` overrides for ``entity``.

        Args:
            entity: Target SPV identifier (``"A"`` or ``"B"``).

        Returns:
            Tuple of bound ``Trial`` records ordered by row index.

        Raises:
            ValueError: If ``entity`` has zero or multiple bindings.
        """
        matches = [b for b in self.bindings if b.entity == entity]
        if len(matches) != 1:
            raise ValueError("unknown or ambiguous entity")
        binding = matches[0]
        indices = {c.name: i for i, c in enumerate(self.columns)}
        return tuple(
            Trial(
                i,
                _identity([self.identity, entity, binding.scenario_digest, i]),
                tuple((field, row[indices[name]]) for field, name in binding.fields),
            )
            for i, row in enumerate(self.rows)
        )


def bind_population(
    samples: NDArray[np.float64],
    columns: Sequence[Driver],
    bindings: Sequence[Binding],
    *,
    source: str,
) -> Population:
    """Bind one realized matrix; source is provenance, not authentication."""
    matrix = np.asarray(samples)
    cols = tuple(columns)
    names = [c.name for c in cols]
    if (
        not _label(source)
        or matrix.ndim != 2
        or not matrix.shape[0]
        or not cols
        or matrix.shape[1] != len(cols)
        or matrix.dtype.kind != "f"
        or matrix.dtype.itemsize > 8
        or not np.isfinite(matrix).all()
    ):
        raise ValueError("invalid realized driver matrix or source")
    if len(set(names)) != len(names) or any(
        c.owner not in ("A", "B", "shared")
        or not all(_label(s) for s in (c.name, c.unit, c.transformation, c.source))
        for c in cols
    ):
        raise ValueError("invalid driver ownership or metadata")
    if len(bindings) != 2 or {b.entity for b in bindings} != {"A", "B"}:
        raise ValueError("exactly two distinct entity bindings required")
    ownership = {c.name: c.owner for c in cols}
    used: dict[str, set[str]] = {name: set() for name in names}
    normalized: list[Binding] = []
    for b in bindings:
        if (
            len(b.scenario_digest) != 64
            or any(c not in "0123456789abcdef" for c in b.scenario_digest)
            or not b.fields
            or len({f for f, _ in b.fields}) != len(b.fields)
            or len({n for _, n in b.fields}) != len(b.fields)
        ):
            raise ValueError("invalid scenario digest or ambiguous field mapping")
        for field, name in b.fields:
            if not _label(field) or ownership.get(name) not in ("shared", b.entity):
                raise ValueError("unknown or cross-owner driver mapping")
            used[name].add(b.entity)
        normalized.append(Binding(b.entity, b.scenario_digest, tuple(sorted(b.fields))))
    for c in cols:
        expected = {"A", "B"} if c.owner == "shared" else {c.owner}
        if used[c.name] != expected:
            raise ValueError("unbound or partially shared driver")
    rows = tuple(tuple(float(v) for v in row) for row in matrix)
    ordered = tuple(sorted(normalized, key=lambda b: b.entity))
    digest = _identity(
        [
            "joint-realized-v1",
            source,
            [(c.name, c.owner, c.unit, c.transformation, c.source) for c in cols],
            rows,
            [(b.entity, b.scenario_digest, b.fields) for b in ordered],
        ]
    )
    return Population(digest, cols, rows, ordered, source)


def validate_population(population: Population) -> None:
    """Re-admit the exact canonical snapshot before any numeric conversion.

    bind_population normalizes admitted floating matrices to Python float tuples.
    Numeric equality cannot certify that snapshot: bool, int and numpy scalars
    can compare equal to canonical floats while changing the actual overrides.
    """
    import math

    if not isinstance(population.rows, tuple) or any(
        not isinstance(row, tuple)
        or any(type(value) is not float or not math.isfinite(value) for value in row)
        for row in population.rows
    ):
        raise ValueError("population requires canonical float rows")
    rebound = bind_population(
        np.asarray(population.rows, dtype=np.float64),
        population.columns,
        population.bindings,
        source=population.source,
    )
    if rebound != population:
        raise ValueError("population identity or contents changed")


def correlate(
    samples: NDArray[np.float64],
    target: NDArray[np.float64],
    *,
    seed: int,
    method: str,
) -> NDArray[np.float64]:
    """Reuse canonical rank reordering; no repair or singular shared factors."""
    x, t = np.asarray(samples), np.asarray(target)
    if (
        type(seed) is not int
        or seed < 0
        or x.ndim != 2
        or not x.shape[0]
        or not x.shape[1]
        or x.dtype.kind != "f"
        or not np.isfinite(x).all()
        or t.shape != (x.shape[1], x.shape[1])
        or t.dtype.kind not in "fiu"
        or not np.isfinite(t).all()
        or np.any(np.abs(t) > 1)
        or not np.allclose(t, t.T, atol=1e-12, rtol=0)
        or not np.allclose(np.diag(t), 1, atol=1e-12, rtol=0)
        or np.min(np.linalg.eigvalsh(t)) <= 1e-10
    ):
        raise ValueError(
            "invalid dependence inputs; use one column for exact shared factors"
        )
    return np.asarray(
        apply_correlation_structure(
            lhs_samples=x,
            correlation=CorrelationSpec(
                enabled=True, method=method, matrix=t, repair=False
            ),
            seed=seed,
        ),
        dtype=np.float64,
    )


@dataclass(frozen=True)
class Breach:
    """Single-trial boolean covenant-breach outcome."""

    trial_identity: str
    breached: bool


@dataclass(frozen=True)
class Outcomes:
    """Ordered entity breach outcomes bound to a population identity."""

    population_identity: str
    entity: Entity
    rows: tuple[Breach, ...]


@dataclass(frozen=True)
class PairedCounts:
    """Marginal, union, and intersection breach counts over ``n`` paired trials."""

    n: int
    a: int
    b: int
    union: int
    intersection: int


def paired_counts(population: Population, a: Outcomes, b: Outcomes) -> PairedCounts:
    """Reject wrong entities and incomplete, reordered or foreign populations."""
    validate_population(population)
    pairs: tuple[tuple[Entity, Outcomes], ...] = (("A", a), ("B", b))
    for entity, outcomes in pairs:
        expected = population.trials(entity)
        if (
            outcomes.entity != entity
            or outcomes.population_identity != population.identity
            or tuple(row.trial_identity for row in outcomes.rows)
            != tuple(row.identity for row in expected)
            or any(type(row.breached) is not bool for row in outcomes.rows)
        ):
            raise ValueError("incomplete or unbound entity outcome")
    x = tuple(r.breached for r in a.rows)
    y = tuple(r.breached for r in b.rows)
    return PairedCounts(
        len(x),
        sum(x),
        sum(y),
        sum(u or v for u, v in zip(x, y, strict=True)),
        sum(u and v for u, v in zip(x, y, strict=True)),
    )


@dataclass(frozen=True)
class Field:
    """Admitted scenario input with explicit native unit and bounds."""

    entity: Entity
    path: str
    unit: str
    lower: float
    upper: float


@dataclass(frozen=True)
class EvaluatedTrial:
    """Evaluated minimum DSCR for a single bound trial."""

    trial_identity: str
    min_dscr: float


@dataclass(frozen=True)
class PairedEvaluation:
    """Complete paired-SPV evaluation result and joint breach counts."""

    population_identity: str
    basis: Literal["trial_resized", "committed_model_usd_equivalent"]
    floors: tuple[float, float]
    a: tuple[EvaluatedTrial, ...]
    b: tuple[EvaluatedTrial, ...]
    counts: PairedCounts
    schedule_digests: tuple[str, str] | None = None
    operating_adjustments_digests: tuple[str | None, str | None] | None = None


def evaluate_paired_resized(
    population: Population,
    config_a: dict[str, object],
    config_b: dict[str, object],
    fields: Sequence[Field],
    *,
    floor_a: float,
    floor_b: float,
    committed: bool = False,
    operating_adjustments: Mapping[Entity, Sequence[Any]] | None = None,
) -> PairedEvaluation:
    """Evaluate complete pairs through the canonical strict gateway.

    Default preserves resized sensitivity. Explicit committed mode freezes
    model USD-equivalent obligations, not authenticated native contracts.
    No caller-supplied evaluation fallback.
    """
    import copy
    import math
    from dataclasses import asdict

    from analytics.core.covenant_breach import prob_breach
    from analytics.evaluation_v14 import evaluate_with_overrides, resolved_trial_config
    from analytics.feasibility_report_contract.assessment_scope import (
        resolved_config_sha256,
    )
    from analytics.mc.fixed_debt_coverage import (
        committed_interest_fixed_debt_min_dscr,
        freeze_committed_model_schedule,
    )

    def finite(x: object) -> float:
        if isinstance(x, bool) or not isinstance(x, (float, int)):
            raise ValueError("finite numeric scalar required")
        try:
            result = float(x)
        except OverflowError as exc:
            raise ValueError("finite numeric scalar required") from exc
        if not math.isfinite(result):
            raise ValueError("finite numeric scalar required")
        return result

    if type(committed) is not bool:
        raise ValueError("committed must be boolean")
    if operating_adjustments is not None and (
        not committed or set(operating_adjustments) != {"A", "B"}
    ):
        raise ValueError(
            "shared operating adjustments require a complete committed pair"
        )
    from analytics.mc.risk_constrained_debt import adjustment_digest

    adjustment_ids = (
        (
            adjustment_digest(operating_adjustments["A"]),
            adjustment_digest(operating_adjustments["B"]),
        )
        if operating_adjustments is not None
        else None
    )
    floors = (finite(floor_a), finite(floor_b))
    if min(floors) <= 0:
        raise ValueError("positive floor required")
    validate_population(population)
    configs: dict[Entity, dict[str, object]] = {"A": config_a, "B": config_b}
    rules = {(f.entity, f.path): f for f in fields}
    expected = {(b.entity, path) for b in population.bindings for path, _ in b.fields}
    if len(rules) != len(fields) or set(rules) != expected:
        raise ValueError("field admission must exactly cover bindings")
    columns = {c.name: c for c in population.columns}
    # Complete preflight before any evaluator invocation.
    for binding in population.bindings:
        cfg = configs[binding.entity]
        if resolved_config_sha256(cfg) != binding.scenario_digest:
            raise ValueError("resolved scenario identity mismatch")
        for path, driver in binding.fields:
            rule = rules[binding.entity, path]
            if committed:
                admitted = {
                    "project.capacity_factor": ("fraction", 0.0, 1.0),
                    "fx.annual_depr": ("fraction", -1.0, None),
                    "fx.start_lkr_per_usd": ("LKR/USD", 0.0, None),
                    "tariff.lkr_per_kwh": ("LKR/kWh", 0.0, None),
                    "opex.usd_per_year": ("USD/year", 0.0, None),
                }
                spec = admitted.get(path)
                if (
                    spec is None
                    or rule.unit != spec[0]
                    or columns[driver].transformation != "realized"
                    or rule.lower <= spec[1]
                    or (spec[2] is not None and rule.upper > spec[2])
                ):
                    raise ValueError("unsupported committed driver, unit or bounds")
            if rule.unit != columns[driver].unit or finite(rule.lower) > finite(
                rule.upper
            ):
                raise ValueError("field unit or bounds mismatch")
            parts = path.split(".")
            if len(parts) < 2 or any(not p or p.strip() != p for p in parts):
                raise ValueError("invalid dotted field")
            value: object = cfg
            for part in parts:
                if not isinstance(value, dict) or part not in value:
                    raise ValueError("field does not exist in scenario")
                value = value[part]
            finite(value)
        paths = [p for p, _ in binding.fields]
        if any(q.startswith(p + ".") for p in paths for q in paths if p != q):
            raise ValueError("overlapping override paths")
        for trial in population.trials(binding.entity):
            for path, value in trial.overrides:
                rule = rules[binding.entity, path]
                if not rule.lower <= value <= rule.upper:
                    raise ValueError("realization outside admitted bounds")

    # Freeze each schedule exactly once per invocation, after all preflight checks.
    evidence_overrides = (
        {
            "monte_carlo.fixed_debt_stress": True,
            "monte_carlo.fixed_debt_tax_basis": "committed_model_interest",
        }
        if committed
        else {}
    )
    frozen = {}
    base_debts = {}
    schedule_ids = {}
    if committed:
        for binding in population.bindings:
            entity = binding.entity
            base = evaluate_with_overrides(
                raw_config=copy.deepcopy(configs[entity]),
                overrides=evidence_overrides,
                return_full_result=True,
            )
            base_debt = base.get("debt_result")
            if not isinstance(base_debt, dict):
                raise ValueError("missing financial-close debt")
            schedule = freeze_committed_model_schedule(base)
            base_config = resolved_trial_config(
                configs[entity], evidence_overrides, base
            )
            replay = committed_interest_fixed_debt_min_dscr(
                schedule, base_debt, base, base_config
            )
            from analytics.mc.fixed_debt_coverage import committed_base_dscr_tolerance

            dscr_tol = committed_base_dscr_tolerance(base_debt, base_config)
            if not math.isclose(
                replay,
                finite(base_debt.get("min_dscr")),
                rel_tol=1e-12,
                abs_tol=dscr_tol,
            ):
                raise ValueError("financial-close held covenant does not reconcile")
            frozen[entity] = schedule
            base_debts[entity] = base_debt
            schedule_ids[entity] = _identity(asdict(schedule))

    results: dict[Entity, tuple[EvaluatedTrial, ...]] = {}
    outcomes: dict[Entity, Outcomes] = {}
    for entity_name, floor in zip(("A", "B"), floors, strict=True):
        # Explicit type for the closed two-entity contract.
        entity_id: Entity = "A" if entity_name == "A" else "B"
        values: list[EvaluatedTrial] = []
        breaches: list[Breach] = []
        for trial in population.trials(entity_id):
            trial_overrides = {**dict(trial.overrides), **evidence_overrides}
            raw = evaluate_with_overrides(
                raw_config=copy.deepcopy(configs[entity_id]),
                overrides=trial_overrides,
                return_full_result=True,
            )
            if committed:
                minimum = finite(
                    committed_interest_fixed_debt_min_dscr(
                        frozen[entity_id],
                        base_debts[entity_id],
                        raw,
                        resolved_trial_config(configs[entity_id], trial_overrides, raw),
                        operating_adjustments=(
                            ()
                            if operating_adjustments is None
                            else operating_adjustments[entity_id]
                        ),
                    )
                )
            else:
                debt = raw.get("debt_result")
                if not isinstance(debt, dict):
                    raise ValueError("missing canonical debt result")
                dscr = debt.get("dscr_by_year")
                if not isinstance(dscr, dict) or not dscr:
                    raise ValueError("missing canonical covenant periods")
                observed = [finite(v) for v in dscr.values() if v is not None]
                if not observed:
                    raise ValueError("undefined covenant observation")
                minimum = min(observed)
                published = finite(debt.get("min_dscr"))
                if not math.isclose(minimum, published, rel_tol=1e-9, abs_tol=1e-12):
                    raise ValueError("canonical covenant minimum disagreement")
            values.append(EvaluatedTrial(trial.identity, minimum))
            breaches.append(
                Breach(trial.identity, bool(prob_breach(np.array([minimum]), floor)))
            )
        results[entity_id] = tuple(values)
        outcomes[entity_id] = Outcomes(population.identity, entity_id, tuple(breaches))
    return PairedEvaluation(
        population.identity,
        "committed_model_usd_equivalent" if committed else "trial_resized",
        floors,
        results["A"],
        results["B"],
        paired_counts(population, outcomes["A"], outcomes["B"]),
        (schedule_ids["A"], schedule_ids["B"]) if committed else None,
        adjustment_ids,
    )


def evaluate_paired_committed(
    population: Population,
    config_a: dict[str, object],
    config_b: dict[str, object],
    fields: Sequence[Field],
    *,
    floor_a: float,
    floor_b: float,
    operating_adjustments: Mapping[Entity, Sequence[Any]] | None = None,
) -> PairedEvaluation:
    """Canonical committed model pair; no portfolio cashflow consolidation."""
    return evaluate_paired_resized(
        population,
        config_a,
        config_b,
        fields,
        floor_a=floor_a,
        floor_b=floor_b,
        committed=True,
        operating_adjustments=operating_adjustments,
    )


def paired_receipt(
    population: Population, evaluation: PairedEvaluation
) -> dict[str, object]:
    """Reconcile complete entity rows and portfolio weakest-covenant downside.

    Quantiles describe the minimum normalized DSCR across SPVs, not a pooled
    DSCR, consolidated NPV, or a contractual cross-guarantee.
    """
    validate_population(population)

    import math
    from dataclasses import asdict

    from analytics.core.covenant_breach import prob_breach

    if (
        evaluation.population_identity != population.identity
        or evaluation.basis != "committed_model_usd_equivalent"
        or evaluation.schedule_digests is None
    ):
        raise ValueError("committed paired receipt required")
    if any(
        len(h) != 64 or any(c not in "0123456789abcdef" for c in h)
        for h in evaluation.schedule_digests
    ):
        raise ValueError("invalid schedule identities")
    if any(not math.isfinite(f) or f <= 0 for f in evaluation.floors):
        raise ValueError("invalid covenant floors")
    outcomes = []
    for entity_name, rows, floor in zip(
        ("A", "B"), (evaluation.a, evaluation.b), evaluation.floors, strict=True
    ):
        entity_id: Entity = "A" if entity_name == "A" else "B"
        outcomes.append(
            Outcomes(
                population.identity,
                entity_id,
                tuple(
                    Breach(
                        r.trial_identity,
                        bool(prob_breach(np.array([r.min_dscr]), floor)),
                    )
                    for r in rows
                ),
            )
        )
    counts = paired_counts(population, outcomes[0], outcomes[1])
    if counts != evaluation.counts:
        raise ValueError("paired counts disagree with complete observations")
    a = np.asarray([r.min_dscr for r in evaluation.a])
    b = np.asarray([r.min_dscr for r in evaluation.b])
    weakest = np.minimum(a / evaluation.floors[0], b / evaluation.floors[1])
    if not np.isfinite(weakest).all():
        raise ValueError("nonfinite normalized headroom")
    from analytics.run_identity import F5_NON_RELIANCE_NOTICE

    payload = {
        "schema": "joint-spv-committed-v1",
        "basis": evaluation.basis,
        "population_identity": population.identity,
        "source": population.source,
        "scenario_digests": [x.scenario_digest for x in population.bindings],
        "schedule_digests": evaluation.schedule_digests,
        **(
            {"operating_adjustments_digests": evaluation.operating_adjustments_digests}
            if evaluation.operating_adjustments_digests is not None
            else {}
        ),
        "floors": evaluation.floors,
        "counts": asdict(counts),
        "empirical_probabilities": {
            k: getattr(counts, k) / counts.n
            for k in ("a", "b", "union", "intersection")
        },
        "weakest_normalized_dscr_quantiles": {
            str(q): float(np.quantile(weakest, q)) for q in (0.05, 0.1, 0.5)
        },
        "downside_basis": "minimum_entity_dscr_over_own_floor_not_pooled_cashflow",
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "rows": [
            {
                "index": i,
                "a_trial_identity": x.trial_identity,
                "b_trial_identity": y.trial_identity,
                "a_min_dscr": x.min_dscr,
                "b_min_dscr": y.min_dscr,
                "weakest_normalized_dscr": float(weakest[i]),
            }
            for i, (x, y) in enumerate(zip(evaluation.a, evaluation.b, strict=True))
        ],
    }
    return {**payload, "receipt_sha256": _identity(payload)}
