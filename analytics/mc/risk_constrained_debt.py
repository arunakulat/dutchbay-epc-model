"""Empirical finite-lattice debt selection over admitted fixed-financing observations.

The finite-lattice kernel and canonical replay adapters use explicit model schedules
or declared native dated obligations. The caller must independently admit documentary
authority and sampling lineage. An empirical optimum is not lender approval.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from typing import Any, Mapping, Sequence

import numpy as np
from scipy.stats import beta

from analytics.contracts_v14 import CovenantConstraint
from analytics.core.covenant_breach import prob_breach


def _label(x: str) -> bool:
    return isinstance(x, str) and bool(x.strip()) and x == x.strip()


def _digest(x: str) -> bool:
    return (
        isinstance(x, str) and len(x) == 64 and all(c in "0123456789abcdef" for c in x)
    )


def _finite(x: object) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise ValueError("numeric observation required")
    try:
        result = float(x)
    except OverflowError as exc:
        raise ValueError("finite observation required") from exc
    if not math.isfinite(result):
        raise ValueError("finite observation required")
    return result


@dataclass(frozen=True)
class Driver:
    """Declared stochastic driver column specification with unit and transformation."""

    name: str
    unit: str
    transformation: str


@dataclass(frozen=True)
class Realization:
    """Single identified stochastic realization row aligned to cohort driver columns."""

    identity: str
    drivers: tuple[float, ...]


@dataclass(frozen=True)
class Cohort:
    """Realized values, ordered row identities and declared stream provenance."""

    columns: tuple[Driver, ...]
    rows: tuple[Realization, ...]
    distribution_digest: str
    stream_identity: str
    sampling_design: str

    def identity(self) -> str:
        """Validate cohort metadata/realizations and return its canonical SHA-256 digest."""
        if (
            not isinstance(self.columns, tuple)
            or not self.columns
            or len({c.name for c in self.columns}) != len(self.columns)
            or any(
                not all(_label(v) for v in (c.name, c.unit, c.transformation))
                for c in self.columns
            )
            or not _digest(self.distribution_digest)
            or not _label(self.stream_identity)
            or self.sampling_design
            not in ("iid", "lhs", "sobol", "declared_realizations")
            or not isinstance(self.rows, tuple)
            or not self.rows
            or len({r.identity for r in self.rows}) != len(self.rows)
            or any(
                not _label(r.identity)
                or not isinstance(r.drivers, tuple)
                or len(r.drivers) != len(self.columns)
                for r in self.rows
            )
        ):
            raise ValueError("invalid cohort metadata or realization identities")
        payload = [
            "risk-debt-cohort-v1",
            [(c.name, c.unit, c.transformation) for c in self.columns],
            self.distribution_digest,
            self.stream_identity,
            self.sampling_design,
            [(r.identity, [_finite(v) for v in r.drivers]) for r in self.rows],
        ]
        return hashlib.sha256(
            json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
        ).hexdigest()


@dataclass(frozen=True)
class DeterministicCheck:
    """Deterministic KPI covenant constraint paired with its evaluated candidate value."""

    constraint: CovenantConstraint
    value: float


def _check_deterministic(checks: tuple[DeterministicCheck, ...]) -> bool:
    from analytics.capital_structure_optimizer_v14 import (
        _apply_constraints,
        _normalize_constraints,
    )

    if not isinstance(checks, tuple) or any(
        not isinstance(c, DeterministicCheck) for c in checks
    ):
        raise ValueError("invalid deterministic checks")
    if len({c.constraint.key for c in checks}) != len(checks):
        raise ValueError("duplicate deterministic constraints")
    constraints = _normalize_constraints([c.constraint for c in checks])
    values = {c.constraint.key: _finite(c.value) for c in checks}
    for constraint in constraints:
        if not _label(constraint.key):
            raise ValueError("invalid deterministic constraint key")
        for bound in (constraint.minimum, constraint.maximum):
            if bound is not None:
                _finite(bound)
    return _apply_constraints(values, constraints)[1]


@dataclass(frozen=True)
class Candidate:
    """Evaluated debt alternative with frozen schedule digest and trial DSCR observations."""

    key: str
    debt_usd_cents: int
    schedule_digest: str
    cohort_digest: str
    # Each value must be minimum DSCR over all positive-service periods from
    # an independently admitted committed-interest CFADS evaluation.
    observations: tuple[tuple[str, float], ...]
    toy_count: int
    deterministic_checks: tuple[DeterministicCheck, ...] = ()


@dataclass(frozen=True)
class Constraint:
    """Risk-constrained DSCR floor and exact rational maximum breach fraction."""

    dscr_floor: float
    maximum_breach_fraction: Fraction

    def validate(self) -> None:
        """Validate positive DSCR floor and exact rational breach cap in ``[0, 1]``."""
        if (
            _finite(self.dscr_floor) <= 0
            or not isinstance(self.maximum_breach_fraction, Fraction)
            or not 0 <= self.maximum_breach_fraction <= 1
        ):
            raise ValueError("positive floor and exact risk fraction in [0,1] required")


@dataclass(frozen=True)
class Score:
    """Covenant breach count, trial count, and feasibility flags for one candidate."""

    candidate: Candidate
    breaches: int
    n: int
    feasible: bool
    deterministic_feasible: bool = True

    @property
    def empirical_risk(self) -> Fraction:
        """Exact empirical breach fraction ``breaches / n``."""
        return Fraction(self.breaches, self.n)


@dataclass(frozen=True)
class Selection:
    """Risk-constrained selection outcome across all evaluated candidates on a cohort."""

    cohort_digest: str
    constraint: Constraint
    selected: Score | None
    scores: tuple[Score, ...]


def assess(cohort: Cohort, candidate: Candidate, constraint: Constraint) -> Score:
    """Refuse incomplete, foreign, nonfinite or toy populations."""
    constraint.validate()
    if (
        not _label(candidate.key)
        or type(candidate.debt_usd_cents) is not int
        or candidate.debt_usd_cents <= 0
        or not _digest(candidate.schedule_digest)
        or candidate.cohort_digest != cohort.identity()
        or type(candidate.toy_count) is not int
        or candidate.toy_count != 0
        or not isinstance(candidate.observations, tuple)
        or any(not isinstance(r, tuple) or len(r) != 2 for r in candidate.observations)
        or tuple(i for i, _ in candidate.observations)
        != tuple(r.identity for r in cohort.rows)
    ):
        raise ValueError("invalid candidate schedule, debt or complete cohort binding")
    values = np.asarray([_finite(v) for _, v in candidate.observations])
    n = len(values)
    # Canonical noise policy; reconstruct integral count from mean of booleans.
    count = round(prob_breach(values, constraint.dscr_floor) * n)
    deterministic_feasible = _check_deterministic(candidate.deterministic_checks)
    return Score(
        candidate,
        count,
        n,
        deterministic_feasible
        and Fraction(count, n) <= constraint.maximum_breach_fraction,
        deterministic_feasible,
    )


def select(
    cohort: Cohort, candidates: Sequence[Candidate], constraint: Constraint
) -> Selection:
    """Exhaustive declared finite lattice; reject duplicate candidate identities."""
    if (
        not candidates
        or len({c.key for c in candidates}) != len(candidates)
        or len({c.schedule_digest for c in candidates}) != len(candidates)
    ):
        raise ValueError("empty or duplicate candidate lattice")
    scores = tuple(assess(cohort, c, constraint) for c in candidates)
    first_bounds = tuple(c.constraint for c in scores[0].candidate.deterministic_checks)
    if any(
        tuple(c.constraint for c in score.candidate.deterministic_checks)
        != first_bounds
        for score in scores
    ):
        raise ValueError(
            "candidate lattice must use identical deterministic constraints"
        )
    feasible = [s for s in scores if s.feasible]
    chosen = (
        min(feasible, key=lambda s: (-s.candidate.debt_usd_cents, s.candidate.key))
        if feasible
        else None
    )
    return Selection(cohort.identity(), constraint, chosen, scores)


def iid_upper_bound(breaches: int, n: int, confidence: float) -> float:
    """One-sided Clopper-Pearson upper limit, conditional on genuine IID trials."""
    if (
        type(breaches) is not int
        or type(n) is not int
        or n <= 0
        or not 0 <= breaches <= n
        or not 0 < _finite(confidence) < 1
    ):
        raise ValueError("invalid binomial arguments")
    if breaches == n:
        return 1.0
    bound = float(beta.ppf(confidence, breaches + 1, n - breaches))
    if not math.isfinite(bound):
        raise ValueError("undefined binomial bound")
    return bound


@dataclass(frozen=True)
class Holdout:
    """IID holdout verification score and Clopper-Pearson upper confidence bound."""

    score: Score
    confidence: float
    upper_bound: float
    passes_bound: bool


def validate_frozen(
    selection_cohort: Cohort,
    selection: Selection,
    holdout_cohort: Cohort,
    observation: Candidate,
    *,
    confidence: float,
) -> Holdout:
    """Check frozen selection on declared IID holdout; no independence attestation."""
    # Recompute selection; do not trust a caller-constructed selected score.
    if (
        selection
        != select(
            selection_cohort,
            [s.candidate for s in selection.scores],
            selection.constraint,
        )
        or selection.selected is None
    ):
        raise ValueError("invalid or infeasible frozen selection")
    selected = selection.selected.candidate
    if (
        holdout_cohort.sampling_design != "iid"
        or selection_cohort.columns != holdout_cohort.columns
        or selection_cohort.distribution_digest != holdout_cohort.distribution_digest
        or selection_cohort.stream_identity == holdout_cohort.stream_identity
        or {r.identity for r in selection_cohort.rows}
        & {r.identity for r in holdout_cohort.rows}
        or bool(
            {r.drivers for r in selection_cohort.rows}
            & {r.drivers for r in holdout_cohort.rows}
        )
        or (observation.key, observation.debt_usd_cents, observation.schedule_digest)
        != (selected.key, selected.debt_usd_cents, selected.schedule_digest)
        or observation.deterministic_checks != selected.deterministic_checks
    ):
        raise ValueError("holdout design, lineage or frozen schedule mismatch")
    score = assess(holdout_cohort, observation, selection.constraint)
    bound = iid_upper_bound(score.breaches, score.n, confidence)
    return Holdout(
        score,
        confidence,
        bound,
        score.deterministic_feasible
        and Fraction.from_float(bound) <= selection.constraint.maximum_breach_fraction,
    )


@dataclass(frozen=True)
class GearingAlternative:
    """Model-basis debt alternative parameterized by maximum gearing ratio."""

    key: str
    maximum_gearing: float


@dataclass(frozen=True)
class ModelDebtSearch:
    """Opt-in model or declared native results with explicit financing and sample basis."""

    base_config_digest: str
    financing_basis: str
    selection: Selection
    operating_adjustments_digest: str | None = None


def adjustment_digest(adjustments: Sequence[Any]) -> str | None:
    """Return canonical SHA-256 digest of operating cashflow adjustments, if any."""
    from dataclasses import asdict

    if not adjustments:
        return None
    return hashlib.sha256(
        json.dumps(
            [asdict(a) for a in sorted(adjustments, key=lambda x: x.operating_year)],
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()


def search_model_debt(
    raw_config: dict[str, object],
    cohort: Cohort,
    alternatives: Sequence[GearingAlternative],
    constraint: Constraint,
    *,
    deterministic_constraints: Sequence[CovenantConstraint] = (),
    operating_adjustments: Sequence[Any] = (),
) -> ModelDebtSearch:
    """Freeze each actual financial-close model schedule, replay one common cohort.

    No solver is duplicated and no live pipeline default changes. This adapter
    evaluates USD-equivalent model obligations, not authenticated native loans.
    Admit only explicit, existing resource and FX fields in their native
    fractional or LKR/USD units; reject unsupported mappings before evaluation.
    """
    import copy
    from dataclasses import asdict
    from decimal import ROUND_HALF_EVEN, Decimal

    from analytics.capital_structure_optimizer_v14 import _normalize_constraints
    from analytics.evaluation_v14 import evaluate_with_overrides, resolved_trial_config
    from analytics.feasibility_report_contract.assessment_scope import (
        resolved_config_sha256,
    )
    from analytics.mc.fixed_debt_coverage import (
        committed_interest_fixed_debt_min_dscr,
        freeze_committed_model_schedule,
    )

    config_digest = resolved_config_sha256(raw_config)
    adjustment_id = adjustment_digest(operating_adjustments)
    if operating_adjustments and deterministic_constraints:
        raise ValueError(
            "unadjusted deterministic KPIs cannot certify external operating settlement"
        )
    cohort_digest = cohort.identity()
    constraint.validate()
    normalized = _normalize_constraints(deterministic_constraints)
    _check_deterministic(tuple(DeterministicCheck(c, 0.0) for c in normalized))
    if not alternatives or len({a.key for a in alternatives}) != len(alternatives):
        raise ValueError("empty or duplicate gearing lattice")
    if any(
        not _label(a.key) or not 0 < _finite(a.maximum_gearing) <= 1
        for a in alternatives
    ):
        raise ValueError("invalid positive gearing cap")
    if len({a.maximum_gearing for a in alternatives}) != len(alternatives):
        raise ValueError("duplicate gearing cap")
    terms = raw_config.get("Financing_Terms")
    fx = raw_config.get("fx")
    if (
        not isinstance(terms, dict)
        or "debt_ratio" not in terms
        or not isinstance(fx, dict)
        or "annual_depr" not in fx
    ):
        raise ValueError("explicit model financing and FX inputs required")
    _finite(terms["debt_ratio"])
    _finite(fx["annual_depr"])
    admitted = {
        "fx.annual_depr": ("fraction", -1.0, None),
        "fx.start_lkr_per_usd": ("LKR/USD", 0.0, None),
        "project.capacity_factor": ("fraction", 0.0, 1.0),
        "tariff.lkr_per_kwh": ("LKR/kWh", 0.0, None),
        "opex.usd_per_year": ("USD/year", 0.0, None),
    }
    for i, driver in enumerate(cohort.columns):
        spec = admitted.get(driver.name)
        if (
            spec is None
            or driver.unit != spec[0]
            or driver.transformation != "realized"
        ):
            raise ValueError("unsupported realized driver or unit")
        section, field_name = driver.name.split(".")
        section_data = raw_config.get(section)
        if not isinstance(section_data, dict) or field_name not in section_data:
            raise ValueError("admitted driver absent from scenario")
        _finite(section_data[field_name])
        for row in cohort.rows:
            value = _finite(row.drivers[i])
            if value <= spec[1] or (spec[2] is not None and value > spec[2]):
                raise ValueError("realization outside admitted driver domain")
    candidates: list[Candidate] = []
    schedule_keys: dict[str, str] = {}
    for alternative in alternatives:
        base_override: dict[str, object] = {
            "Financing_Terms.debt_ratio": alternative.maximum_gearing
        }
        if operating_adjustments:
            base_override.update(
                {
                    "monte_carlo.fixed_debt_stress": True,
                    "monte_carlo.fixed_debt_tax_basis": "committed_model_interest",
                }
            )
        full = evaluate_with_overrides(
            raw_config=copy.deepcopy(raw_config),
            overrides=base_override,
            return_full_result=True,
        )
        debt = full.get("debt_result")
        kpis = full.get("kpis")
        if not isinstance(debt, dict) or not isinstance(kpis, dict):
            raise ValueError("missing actual model debt evidence")
        checks = tuple(
            DeterministicCheck(c, _finite(kpis.get(c.key))) for c in normalized
        )
        amount = _finite(kpis.get("max_debt_usd"))
        if amount <= 0:
            raise ValueError("positive actual model debt required")
        cents = int(
            (Decimal(str(amount)) * 100).quantize(
                Decimal("1"), rounding=ROUND_HALF_EVEN
            )
        )
        schedule = freeze_committed_model_schedule(full)
        base_cfg = resolved_trial_config(raw_config, base_override, full)
        own = committed_interest_fixed_debt_min_dscr(schedule, debt, full, base_cfg)
        if not math.isclose(
            own, _finite(debt.get("min_dscr")), rel_tol=1e-9, abs_tol=1e-12
        ):
            raise ValueError("base schedule replay does not match covenant minimum")
        digest = hashlib.sha256(
            json.dumps(
                {"schedule": asdict(schedule), "amount_cents": cents},
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
        ).hexdigest()
        if digest in schedule_keys:
            raise ValueError(
                f"equivalent actual financing schedules: {schedule_keys[digest]} and {alternative.key}; refine candidate lattice"
            )
        schedule_keys[digest] = alternative.key
        observations: list[tuple[str, float]] = []
        for row in cohort.rows:
            overrides = {
                **base_override,
                **{c.name: v for c, v in zip(cohort.columns, row.drivers, strict=True)},
            }
            trial = evaluate_with_overrides(
                raw_config=copy.deepcopy(raw_config),
                overrides=overrides,
                return_full_result=True,
            )
            evaluated = resolved_trial_config(raw_config, overrides, trial)
            minimum = committed_interest_fixed_debt_min_dscr(
                schedule,
                debt,
                trial,
                evaluated,
                operating_adjustments=operating_adjustments,
            )
            observations.append((row.identity, _finite(minimum)))
        candidates.append(
            Candidate(
                alternative.key,
                cents,
                digest,
                cohort_digest,
                tuple(observations),
                0,
                checks,
            )
        )
    return ModelDebtSearch(
        config_digest,
        "committed_model_usd_equivalent_not_authenticated_native",
        select(cohort, candidates, constraint),
        adjustment_id,
    )


def replay_selected_holdout(
    raw_config: dict[str, object],
    selection_cohort: Cohort,
    search: ModelDebtSearch,
    alternatives: Sequence[GearingAlternative],
    holdout: Cohort,
    *,
    confidence: float,
    operating_adjustments: Sequence[Any] = (),
) -> Holdout:
    """Re-evaluate only the frozen winner; holdout outcomes never select debt."""
    from analytics.feasibility_report_contract.assessment_scope import (
        resolved_config_sha256,
    )

    if resolved_config_sha256(raw_config) != search.base_config_digest:
        raise ValueError("holdout base configuration mismatch")
    if search.operating_adjustments_digest != adjustment_digest(operating_adjustments):
        raise ValueError("holdout operating adjustment identity mismatch")
    selected = search.selection.selected
    if selected is None:
        raise ValueError("no empirically feasible candidate to validate")
    if search.selection != select(
        selection_cohort,
        [s.candidate for s in search.selection.scores],
        search.selection.constraint,
    ):
        raise ValueError("invalid frozen selection")
    matches = [a for a in alternatives if a.key == selected.candidate.key]
    if len(matches) != 1:
        raise ValueError("missing or ambiguous selected gearing alternative")
    # Reject incompatible provenance before evaluating any holdout rows.
    if (
        holdout.sampling_design != "iid"
        or holdout.columns != selection_cohort.columns
        or holdout.distribution_digest != selection_cohort.distribution_digest
        or holdout.stream_identity == selection_cohort.stream_identity
        or {r.identity for r in holdout.rows}
        & {r.identity for r in selection_cohort.rows}
        or Counter(r.drivers for r in holdout.rows)
        == Counter(r.drivers for r in selection_cohort.rows)
    ):
        raise ValueError("incompatible declared IID holdout")
    iid_upper_bound(0, len(holdout.rows), confidence)
    replay = search_model_debt(
        raw_config,
        holdout,
        matches,
        search.selection.constraint,
        operating_adjustments=operating_adjustments,
        deterministic_constraints=tuple(
            c.constraint for c in selected.candidate.deterministic_checks
        ),
    )
    return validate_frozen(
        selection_cohort,
        search.selection,
        holdout,
        replay.selection.scores[0].candidate,
        confidence=confidence,
    )


def _validate_holdout_receipt(search: ModelDebtSearch, holdout: Holdout) -> None:
    """Check internal receipt consistency, not authenticity of declared IID lineage."""
    selected = search.selection.selected
    if selected is None or (
        holdout.score.candidate.key,
        holdout.score.candidate.schedule_digest,
        holdout.score.candidate.debt_usd_cents,
        holdout.score.candidate.deterministic_checks,
    ) != (
        selected.candidate.key,
        selected.candidate.schedule_digest,
        selected.candidate.debt_usd_cents,
        selected.candidate.deterministic_checks,
    ):
        raise ValueError("holdout is not bound to selected schedule")
    if holdout.score.candidate.cohort_digest == search.selection.cohort_digest:
        raise ValueError("holdout cohort must differ from selection cohort")

    candidate = holdout.score.candidate
    score = holdout.score
    constraint = search.selection.constraint
    constraint.validate()
    rows = candidate.observations
    if (
        not _digest(candidate.cohort_digest)
        or type(candidate.toy_count) is not int
        or candidate.toy_count != 0
        or not isinstance(rows, tuple)
        or not rows
        or any(not isinstance(row, tuple) or len(row) != 2 for row in rows)
    ):
        raise ValueError("invalid holdout observations")
    identities = tuple(identity for identity, _ in rows)
    if (
        any(not _label(identity) for identity in identities)
        or len(set(identities)) != len(rows)
        or set(identities).intersection(
            identity
            for selection_score in search.selection.scores
            for identity, _ in selection_score.candidate.observations
        )
    ):
        raise ValueError("holdout trial identities must be unique and disjoint")
    values = np.asarray([_finite(value) for _, value in rows])
    count = round(prob_breach(values, constraint.dscr_floor) * len(rows))
    deterministic = _check_deterministic(candidate.deterministic_checks)
    feasible = (
        deterministic
        and Fraction(count, len(rows)) <= constraint.maximum_breach_fraction
    )
    bound = iid_upper_bound(count, len(rows), holdout.confidence)
    passes = (
        deterministic
        and Fraction.from_float(bound) <= constraint.maximum_breach_fraction
    )
    if (
        type(score.n) is not int
        or type(score.breaches) is not int
        or score.n != len(rows)
        or score.breaches != count
        or score.deterministic_feasible is not deterministic
        or score.feasible is not feasible
        or _finite(holdout.upper_bound) != bound
        or holdout.passes_bound is not passes
    ):
        raise ValueError("holdout receipt score or confidence bound disagrees")


def model_search_payload(
    search: ModelDebtSearch, holdout: Holdout | None = None
) -> dict[str, object]:
    """Lossless JSON-compatible risk receipt, without a fabricated risk estimate."""
    if holdout is not None:
        _validate_holdout_receipt(search, holdout)

    def score_payload(score: Score) -> dict[str, object]:
        return {
            "key": score.candidate.key,
            "debt_usd_cents": score.candidate.debt_usd_cents,
            "schedule_digest": score.candidate.schedule_digest,
            "cohort_digest": score.candidate.cohort_digest,
            "breaches": score.breaches,
            "denominator": score.n,
            "empirically_feasible": score.empirical_risk
            <= search.selection.constraint.maximum_breach_fraction,
            "deterministic_feasible": score.deterministic_feasible,
            "feasible": score.feasible,
            "deterministic_checks": [
                {
                    "key": check.constraint.key,
                    "minimum": check.constraint.minimum,
                    "maximum": check.constraint.maximum,
                    "value": check.value,
                }
                for check in score.candidate.deterministic_checks
            ],
            "observations": [
                {"trial_identity": identity, "minimum_dscr": value}
                for identity, value in score.candidate.observations
            ],
        }

    selection = search.selection
    cap = selection.constraint.maximum_breach_fraction
    return {
        "schema": "model-risk-debt-v1",
        "financing_basis": search.financing_basis,
        **(
            {"operating_adjustments_digest": search.operating_adjustments_digest}
            if search.operating_adjustments_digest is not None
            else {}
        ),
        "base_config_digest": search.base_config_digest,
        "cohort_digest": selection.cohort_digest,
        "objective": (
            "maximum_declared_native_debt_close_usd_cents"
            if search.financing_basis == "declared_native_event_date_not_authenticated"
            else "maximum_model_debt_usd_cents"
        ),
        "dscr_floor": selection.constraint.dscr_floor,
        "risk_cap": {"numerator": cap.numerator, "denominator": cap.denominator},
        "selected": score_payload(selection.selected) if selection.selected else None,
        "candidates": [score_payload(s) for s in selection.scores],
        "holdout": (
            None
            if holdout is None
            else {
                "score": score_payload(holdout.score),
                "confidence": holdout.confidence,
                "upper_bound": holdout.upper_bound,
                "passes_bound": holdout.passes_bound,
                "assumption": "declared_iid_not_authenticated",
            }
        ),
    }


def model_search_summary(
    search: ModelDebtSearch, holdout: Holdout | None = None
) -> dict[str, object]:
    """Small internal projection of one actual optimizer result, without trial arrays."""
    from analytics.run_identity import F5_NON_RELIANCE_NOTICE

    full = model_search_payload(search, holdout)

    def compact(score: Score) -> dict[str, object]:
        c = score.candidate
        return {
            "key": c.key,
            "debt_usd_cents": c.debt_usd_cents,
            "schedule_digest": c.schedule_digest,
            "cohort_digest": c.cohort_digest,
            "breaches": score.breaches,
            "denominator": score.n,
            "deterministic_feasible": score.deterministic_feasible,
            "empirically_feasible": score.empirical_risk
            <= search.selection.constraint.maximum_breach_fraction,
            "feasible": score.feasible,
        }

    summary = {
        k: v for k, v in full.items() if k not in ("selected", "candidates", "holdout")
    }
    summary.update(
        {
            "receipt_sha256": hashlib.sha256(
                json.dumps(
                    full, sort_keys=True, separators=(",", ":"), allow_nan=False
                ).encode()
            ).hexdigest(),
            "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
            "distribution_authority": "declared_realizations_not_authenticated",
            "selected_key": (
                search.selection.selected.candidate.key
                if search.selection.selected
                else None
            ),
            "candidates": [compact(s) for s in search.selection.scores],
            "holdout": (
                None
                if holdout is None
                else {
                    **compact(holdout.score),
                    "confidence": holdout.confidence,
                    "upper_bound": holdout.upper_bound,
                    "passes_bound": holdout.passes_bound,
                    "assumption": "declared_iid_not_authenticated",
                }
            ),
        }
    )
    return summary


@dataclass(frozen=True)
class NativeReplayPeriod:
    """Single operating-year native LKR covenant replay record."""

    operating_year: int
    fx_lkr_per_usd: float
    deductible_interest_lkr: float
    paid_interest_lkr: float
    pre_fee_cfads_lkr: float
    service_lkr: float
    fee_lkr: float
    dscr: float | None


@dataclass(frozen=True)
class NativeReplay:
    """Full native schedule covenant replay result with provenance digests and min DSCR."""

    schedule_digest: str
    trial_config_digest: str
    fx_digest: str
    authority: str
    periods: tuple[NativeReplayPeriod, ...]
    minimum_dscr: float


def replay_native_schedule(
    raw_config: Mapping[str, object],
    schedule: Any,
    *,
    overrides: Mapping[str, float],
    fx_by_date: Mapping[date, float],
    operating_adjustments: Sequence[Any] = (),
) -> NativeReplay:
    """Annual operating covenant screening on explicitly declared dated obligations.

    Native service and fees stay in LKR after event-date valuation. Annual model
    CFADS is reconstructed with held native interest and converted at the
    canonical operating-year FX. Non-operating payments and balloon resolution
    require a separate admitted covenant allocation; refuse them rather than
    invent a bridge fold or claim complete contractual coverage.
    """
    from dataclasses import asdict
    from typing import Literal, cast

    from analytics.evaluation_v14 import evaluate_with_overrides, resolved_trial_config
    from analytics.feasibility_report_contract.assessment_scope import (
        resolved_config_sha256,
    )
    from finance.cashflow_v14 import CovenantInterestInput, reconstruct_covenant_cfads
    from finance.debt_v14 import NativeFinancingSchedule
    from finance.quarterly_sculpting_v14 import is_quarterly_sculpting_enabled

    if not isinstance(schedule, NativeFinancingSchedule):
        raise ValueError(
            "explicit native schedule required; no model-label substitution"
        )
    allowed = {"fx.annual_depr", "fx.start_lkr_per_usd", "project.capacity_factor"}
    if set(overrides) - allowed:
        raise ValueError("unsupported native replay override")
    for key, value in overrides.items():
        override_value = _finite(value)
        section, field = key.split(".")
        block = raw_config.get(section)
        if not isinstance(block, Mapping) or field not in block:
            raise ValueError("native replay override absent from scenario")
        _finite(block[field])
        if (
            (key == "fx.annual_depr" and override_value <= -1)
            or (key == "fx.start_lkr_per_usd" and override_value <= 0)
            or (key == "project.capacity_factor" and not 0 < override_value <= 1)
        ):
            raise ValueError("native replay override outside domain")
    currencies = {t.tranche_id: t.currency for t in schedule.tranches}
    required_fx = {
        p.key.event_date
        for p in schedule.payments
        if currencies[p.key.tranche_id] == "USD"
    }
    if (
        any(type(d) is not date or _finite(v) <= 0 for d, v in fx_by_date.items())
        or set(fx_by_date) != required_fx
    ):
        raise ValueError("event-date FX must exactly cover foreign obligation dates")
    actual_overrides: dict[str, object] = dict(overrides)
    if operating_adjustments:
        actual_overrides.update(
            {
                "monte_carlo.fixed_debt_stress": True,
                "monte_carlo.fixed_debt_tax_basis": "committed_model_interest",
            }
        )
    full = evaluate_with_overrides(
        raw_config=dict(raw_config), overrides=actual_overrides, return_full_result=True
    )
    evaluated = resolved_trial_config(dict(raw_config), actual_overrides, full)
    if operating_adjustments:
        project = evaluated.get("project")
        if (
            not isinstance(project, Mapping)
            or type(project.get("cod_year")) is not int
            or project.get("cod_month", 1) != 1  # arch01: only a 1 January start
            or project.get("cod_day", 1) != 1  # arch01: only a 1 January start
        ):
            raise ValueError(
                "native operating settlement requires calendar-aligned COD"
            )
        for period in schedule.periods:
            if period.operating_year is not None:
                year = project["cod_year"] + period.operating_year - 1
                if period.start_date != date(year, 1, 1) or period.end_date != date(
                    year, 12, 31
                ):
                    raise ValueError(
                        "native operating schedule calendar differs from settlement"
                    )
    fx = evaluated.get("fx")
    if not isinstance(fx, Mapping) or fx.get("hedge_ratio", 0) not in (
        None,
        0,
        0.0,
    ):
        raise ValueError(
            "native LKR covenant reconstruction with FX hedge not admitted"
        )
    if is_quarterly_sculpting_enabled(evaluated):
        raise ValueError("native quarterly covenant allocation is not admitted")
    tax = evaluated.get("tax") or {}
    if not isinstance(tax, Mapping):
        raise ValueError("invalid tax configuration")
    basis = tax.get("balloon_interest_tax_basis")
    basis = "paid" if basis is None else str(basis).strip().lower()
    if basis not in ("paid", "accrued", "none"):
        raise ValueError("unsupported native interest basis")
    values = schedule.value_lkr(
        fx_by_date=fx_by_date,
        balloon_basis=cast(Literal["paid", "accrued", "none"], basis),
    )
    operating = []
    for v in values:
        if v.balloon_payment_lkr > 0:
            raise ValueError(
                "native balloon resolution requires an admitted covenant allocation"
            )
        if v.operating_year is None:
            if any(
                x > 0
                for x in (
                    v.deductible_interest_lkr,
                    v.paid_interest_lkr,
                    v.scheduled_service_lkr,
                    v.senior_fee_paid_lkr,
                )
            ):
                raise ValueError(
                    "non-operating native payment requires an admitted bridge allocation"
                )
        else:
            operating.append(v)
    rows, debt = full.get("annual_rows"), full.get("debt_result")
    if (
        not isinstance(rows, (tuple, list))
        or not isinstance(debt, Mapping)
        or len(operating) != len(rows)
    ):
        raise ValueError(
            "native calendar does not cover the evaluated operating horizon"
        )
    inputs = [
        CovenantInterestInput(i, v.deductible_interest_lkr, v.paid_interest_lkr)
        for i, v in enumerate(operating, 1)
    ]
    rebuilt = reconstruct_covenant_cfads(
        evaluated, rows, debt, inputs, operating_adjustments=operating_adjustments
    )
    replay = []
    for v, r in zip(operating, rebuilt, strict=True):
        if v.operating_year != r.operating_year:
            raise ValueError("native operating-year alignment mismatch")
        cfads = _finite(r.covenant_cfads_usd * r.fx_rate)
        net = cfads - v.senior_fee_paid_lkr
        if v.scheduled_service_lkr == 0 and v.senior_fee_paid_lkr > 0:
            raise ValueError("fee-only period requires an admitted covenant allocation")
        dscr = (
            None
            if v.scheduled_service_lkr == 0
            else _finite(net / v.scheduled_service_lkr)
        )
        replay.append(
            NativeReplayPeriod(
                r.operating_year,
                r.fx_rate,
                v.deductible_interest_lkr,
                v.paid_interest_lkr,
                cfads,
                v.scheduled_service_lkr,
                v.senior_fee_paid_lkr,
                dscr,
            )
        )
    minima = [r.dscr for r in replay if r.dscr is not None]
    if not minima:
        raise ValueError("no positive native covenant service")
    digest = hashlib.sha256(
        json.dumps(
            asdict(schedule),
            default=lambda d: d.isoformat(),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()
    fx_digest = hashlib.sha256(
        json.dumps(
            sorted((d.isoformat(), float(v)) for d, v in fx_by_date.items()),
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()
    return NativeReplay(
        digest,
        resolved_config_sha256(evaluated),
        fx_digest,
        schedule.authority,
        tuple(replay),
        min(minima),
    )


@dataclass(frozen=True)
class NativeAlternative:
    """Declared native financing-schedule alternative for finite-lattice search."""

    key: str
    schedule: Any
    financial_close: date
    close_fx_lkr_per_usd: float
    principal_by_tranche: tuple[tuple[str, float], ...]

    def financing_identity(self) -> tuple[int, str]:
        """Declared fully amortizing principal at one common close FX; no inferred denomination."""
        from dataclasses import asdict
        from decimal import ROUND_HALF_EVEN, Decimal

        from finance.debt_v14 import NativeFinancingSchedule

        if not _label(self.key) or type(self.financial_close) is not date:
            raise ValueError("invalid native candidate identity")
        if not isinstance(self.schedule, NativeFinancingSchedule):
            raise ValueError("explicit native financing schedule required")
        fx = _finite(self.close_fx_lkr_per_usd)
        if fx <= 0:
            raise ValueError("financial-close FX must be positive")
        tranches = {t.tranche_id: t.currency for t in self.schedule.tranches}
        if len(dict(self.principal_by_tranche)) != len(
            self.principal_by_tranche
        ) or set(dict(self.principal_by_tranche)) != set(tranches):
            raise ValueError("declared principal must exactly cover native tranches")
        if any(p.key.event_date < self.financial_close for p in self.schedule.payments):
            raise ValueError("native event predates financial close")
        total = Decimal(0)
        for key, value in self.principal_by_tranche:
            principal = _finite(value)
            paid = math.fsum(
                p.principal_paid
                for p in self.schedule.payments
                if p.key.tranche_id == key
            )
            if principal <= 0 or not math.isclose(
                principal, paid, rel_tol=1e-10, abs_tol=1e-7
            ):
                raise ValueError(
                    "declared native principal does not reconcile to amortization"
                )
            total += Decimal(str(principal)) / (
                Decimal(str(fx)) if tranches[key] == "LKR" else Decimal(1)
            )
        cents = int((total * 100).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN))
        if cents <= 0:
            raise ValueError(
                "positive financial-close USD-equivalent principal required"
            )
        data = asdict(self)
        del data["key"]
        data["principal_by_tranche"] = sorted(
            (k, float(v)) for k, v in self.principal_by_tranche
        )
        data["close_fx_lkr_per_usd"] = fx
        digest = hashlib.sha256(
            json.dumps(
                data,
                default=lambda d: d.isoformat(),
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
        ).hexdigest()
        return cents, digest


def _native_candidate(
    raw_config: Mapping[str, object],
    cohort: Cohort,
    alternative: NativeAlternative,
    allowed_dates: set[date],
) -> Candidate:
    identity = cohort.identity()
    cents, digest = alternative.financing_identity()
    currencies = {t.tranche_id: t.currency for t in alternative.schedule.tranches}
    own_dates = {
        p.key.event_date
        for p in alternative.schedule.payments
        if currencies[p.key.tranche_id] == "USD"
    }
    date_columns: dict[int, date] = {}
    model_columns: dict[int, str] = {}
    admitted = {
        "fx.annual_depr": "fraction",
        "fx.start_lkr_per_usd": "LKR/USD",
        "project.capacity_factor": "fraction",
    }
    for i, col in enumerate(cohort.columns):
        if col.transformation != "realized":
            raise ValueError("native replay requires realized drivers")
        if col.name.startswith("native.fx."):
            d = date.fromisoformat(col.name.removeprefix("native.fx."))
            if (
                col.name != f"native.fx.{d.isoformat()}"
                or col.unit != "LKR/USD"
                or d in date_columns.values()
            ):
                raise ValueError("invalid native event FX driver")
            date_columns[i] = d
        elif admitted.get(col.name) == col.unit:
            model_columns[i] = col.name
        else:
            raise ValueError("unsupported native cohort driver")
    if set(date_columns.values()) != allowed_dates:
        raise ValueError(
            "common native cohort must cover all alternative foreign event dates"
        )
    if any(_finite(row.drivers[i]) <= 0 for row in cohort.rows for i in date_columns):
        raise ValueError("native cohort FX must be positive")
    observations = []
    for row in cohort.rows:
        replay = replay_native_schedule(
            raw_config,
            alternative.schedule,
            overrides={name: row.drivers[i] for i, name in model_columns.items()},
            fx_by_date={
                d: row.drivers[i] for i, d in date_columns.items() if d in own_dates
            },
        )
        observations.append((row.identity, replay.minimum_dscr))
    return Candidate(alternative.key, cents, digest, identity, tuple(observations), 0)


def _native_lattice_dates(alternatives: Sequence[NativeAlternative]) -> set[date]:
    if not alternatives or len({a.key for a in alternatives}) != len(alternatives):
        raise ValueError("empty or duplicate native alternative lattice")
    if len({(a.financial_close, a.close_fx_lkr_per_usd) for a in alternatives}) != 1:
        raise ValueError(
            "native debt objective requires common financial-close date and FX"
        )
    if len({a.schedule.periods for a in alternatives}) != 1:
        raise ValueError(
            "native alternatives require an identical declared covenant calendar"
        )
    return {
        p.key.event_date
        for a in alternatives
        for p in a.schedule.payments
        if p.key.tranche_id
        in {t.tranche_id for t in a.schedule.tranches if t.currency == "USD"}
    }


def search_native_debt(
    raw_config: Mapping[str, object],
    cohort: Cohort,
    alternatives: Sequence[NativeAlternative],
    constraint: Constraint,
) -> ModelDebtSearch:
    """Exhaustive native schedule screen on explicitly supplied dates and native principals."""
    from analytics.feasibility_report_contract.assessment_scope import (
        resolved_config_sha256,
    )

    constraint.validate()
    dates = _native_lattice_dates(alternatives)
    identities = [a.financing_identity()[1] for a in alternatives]
    if len(set(identities)) != len(identities):
        raise ValueError("duplicate native financing schedules")
    candidates = [_native_candidate(raw_config, cohort, a, dates) for a in alternatives]
    return ModelDebtSearch(
        resolved_config_sha256(dict(raw_config)),
        "declared_native_event_date_not_authenticated",
        select(cohort, candidates, constraint),
    )


def replay_native_holdout(
    raw_config: Mapping[str, object],
    selection_cohort: Cohort,
    search: ModelDebtSearch,
    alternatives: Sequence[NativeAlternative],
    holdout: Cohort,
    *,
    confidence: float,
) -> Holdout:
    """Replay only the selected native schedule using a separately declared IID cohort."""
    from analytics.feasibility_report_contract.assessment_scope import (
        resolved_config_sha256,
    )

    selected = search.selection.selected
    if (
        selected is None
        or search.financing_basis != "declared_native_event_date_not_authenticated"
        or search.base_config_digest != resolved_config_sha256(dict(raw_config))
    ):
        raise ValueError("invalid frozen native selection or config")
    matches = [a for a in alternatives if a.key == selected.candidate.key]
    dates = _native_lattice_dates(alternatives)
    if len(matches) != 1 or matches[0].financing_identity() != (
        selected.candidate.debt_usd_cents,
        selected.candidate.schedule_digest,
    ):
        raise ValueError("native selected schedule differs")
    if (
        holdout.sampling_design != "iid"
        or holdout.columns != selection_cohort.columns
        or holdout.distribution_digest != selection_cohort.distribution_digest
        or holdout.stream_identity == selection_cohort.stream_identity
    ):
        raise ValueError("incompatible native holdout")
    observation = _native_candidate(raw_config, holdout, matches[0], dates)
    return validate_frozen(
        selection_cohort, search.selection, holdout, observation, confidence=confidence
    )
