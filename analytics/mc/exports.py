"""
analytics.mc.exports

Lender-style exports for Monte Carlo results.

Outputs:
- risk table suitable for IC memo / lender pack
  * P50 plus the P90/P95 DOWNSIDE (exceedance) tail for key higher-is-better
    metrics (DSCR, IRR, NPV, LLCR, PLCR): P90 = 10th pct, P95 = 5th pct, i.e. the
    value exceeded 90%/95% of the time (consistent with the AEP P90 convention).
  * Prob(DSCR < covenant_floor)
  * Worst-year DSCR P95 (conservative downside statistic)
- optional CASPER-ready payload blocks (dict-of-tables)

Notes:
- This module is intentionally "thin" and pure: it does not run simulations.
- It assumes MonteCarloResult carries either:
    (A) raw trial arrays in result.trials[metric] (preferred), OR
    (B) summary percentiles + metadata that includes enough to compute breach prob.
  If only summary is present, breach probabilities cannot be computed correctly; we fail fast.

GWTF/CASPER:
- Keep this import-safe; pandas is optional (guarded import).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

import numpy as np

try:
    import pandas as pd
except Exception:  # pragma: no cover
    pd = None  # type: ignore[assignment]

from analytics.contracts_v14 import MonteCarloResult
from analytics.core.covenant_breach import is_floor_pinned, prob_breach
from analytics.core.strict_validation import (
    is_boolean_scalar,
    require_positive_finite_real,
)
from analytics.mc.aggregate import (
    IRR_METRICS,
    irr_exclusion_note,
    irr_ranked_note,
    ranked_worst_percentiles,
)


@dataclass(frozen=True)
class CovenantSpec:
    """The covenant that the scenario states. Pass no spec when it states none (#2697)."""

    dscr_floor: float

    def __post_init__(self) -> None:
        val = require_positive_finite_real(
            self.dscr_floor, name="CovenantSpec.dscr_floor"
        )
        object.__setattr__(self, "dscr_floor", val)


def population_disclosure(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Copy explicit engine population contracts without inferring missing counts.

    Retain the raw-tail values beside their own confidence/denominator metadata;
    do not mix them with the independently computed exceedance export. Legacy
    results lack these keys, so missing evidence remains missing. Non-finite
    placeholders are represented by JSON null, never a fabricated zero.
    """

    def safe(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {str(k): safe(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [safe(v) for v in value]
        if isinstance(value, (float, np.floating)):
            f = float(value)
            return f if math.isfinite(f) else None
        if is_boolean_scalar(value):
            return bool(value)
        if value is None or isinstance(value, (str, int)):
            return value
        if isinstance(value, np.integer):
            return int(value)
        raise ValueError("MC population metadata contains an unsupported value")

    keys = (
        "trial_population",
        "statistic_population_schema",
        "statistic_population",
        "var_confidence",
        "var_cvar",
        "var_cvar_coverage",
        "cvar_confidence",
        "cvar_at_cvar_confidence",
        "cvar_at_cvar_confidence_coverage",
        "fixed_debt_stress",
    )
    out = {key: safe(metadata[key]) for key in keys if key in metadata}
    fixed = out.get("fixed_debt_stress")
    if isinstance(fixed, dict) and fixed.get("status") == "unavailable":
        # Explicit unavailability supersedes any stale numeric claim.
        for key in (
            "breach_probability",
            "min_dscr_p10",
            "min_dscr_p50",
            "min_dscr_p90",
            "min_dscr_min",
            "min_dscr_max",
            "breach_denominator_count",
        ):
            if key in fixed:
                fixed[key] = None
    return out


def _export_population(
    result: MonteCarloResult, key: str, coverage: Mapping[str, int], *, ranked: bool
) -> dict[str, Any]:
    """Population of these exported statistics (P90/P95 are exceedance)."""
    defined = coverage["defined_trials"]
    total = coverage["total_trials"]
    basis = "defined_trials" if defined else "unavailable"
    if ranked:
        basis = "excluded_trials_ranked_worst"
    toy_count = None
    stats = result.metadata.get("statistic_population")
    if result.metadata.get(
        "statistic_population_schema"
    ) == "dutchbay.mc.statistic_population.v1" and isinstance(stats, Mapping):
        facts = stats.get(key)
        if isinstance(facts, Mapping):
            raw_mean = facts.get("mean_count")
            raw_pct = facts.get("percentile_population_count")
            if (
                type(raw_mean) is not int
                or raw_mean != defined
                or type(raw_pct) is not int
                or raw_pct != (total if ranked else defined)
            ):
                raise ValueError(
                    f"MC population disagrees with exported trials for {key}"
                )
            raw_toy = facts.get("defined_toy_count")
            if type(raw_toy) is not int or not 0 <= raw_toy <= defined:
                raise ValueError(f"invalid defined toy count for {key}")
            toy_count = raw_toy
    return {
        "mean_basis": "defined_trials" if defined else "unavailable",
        "mean_count": defined,
        "percentile_basis": basis,
        "percentile_population_count": total if ranked else defined,
        "percentile_direction": "exceedance",
        "defined_toy_count": toy_count,
    }


def _aligned_raw_trial_array(
    result: MonteCarloResult, key: str, values: Any
) -> np.ndarray:
    """Keep v1 raw trial vectors aligned to their declared effective population."""
    raw_obj = np.asarray(values, dtype=object)
    if any(is_boolean_scalar(v) for v in raw_obj.flat):
        raise TypeError(f"MC trial array for {key!r} must not contain boolean values")
    arr = np.asarray(
        [float("nan") if v is None else float(v) for v in raw_obj.flat], dtype=float
    ).reshape(raw_obj.shape)
    population = result.metadata.get("trial_population")
    # A malformed declaration must not silently degrade to the unbound legacy path.
    if population is not None and not isinstance(population, Mapping):
        raise ValueError("invalid MC population declaration")
    if isinstance(population, Mapping):
        if "schema" in population and (
            population["schema"] != "dutchbay.mc.trial_population.v1"
        ):
            raise ValueError("invalid MC population schema")
    if isinstance(population, Mapping) and (
        "schema" in population or "effective_count" in population
    ):
        effective = population.get("effective_count")
        if type(effective) is not int or effective < 0:
            raise ValueError(
                "MC trial population effective_count must be a nonnegative integer"
            )
        if arr.ndim != 1 or arr.size != effective:
            raise ValueError(
                f"MC trial population disagrees with raw vector for {key}: "
                f"expected one-dimensional length {effective}, got shape {arr.shape}"
            )
    # Legacy results have no authoritative v1 effective population to bind against.
    return arr if arr.ndim == 1 else arr.reshape(-1)


def _raw_trial_array(result: MonteCarloResult, key: str) -> np.ndarray:
    """
    Pull a raw per-trial array for metric key.
    This function defines the contract: to compute breach probabilities and robust stats,
    we need raw trial values.

    Supported locations (pick one and standardize across the codebase):
      - result.trials: Dict[str, Sequence[float]]
      - result.metadata["trials"][key]
    """
    # Option A: attribute access
    trials = getattr(result, "trials", None)
    if isinstance(trials, Mapping) and key in trials:
        return _aligned_raw_trial_array(result, key, trials[key])

    # Option B: metadata fallback
    md = getattr(result, "metadata", {})
    if isinstance(md, Mapping):
        t = md.get("trials", None)
        if isinstance(t, Mapping) and key in t:
            return _aligned_raw_trial_array(result, key, t[key])

    raise KeyError(
        f"MonteCarloResult does not expose raw trial array for '{key}'. "
        "To compute lender-grade breach probabilities, store per-trial metric arrays "
        "in result.trials (preferred) or metadata['trials']."
    )


def _get_trial_array(result: MonteCarloResult, key: str) -> np.ndarray:
    """Return this metric's defined sample without filtering any other metric."""
    raw = _raw_trial_array(result, key)
    return np.asarray(raw[np.isfinite(raw)], dtype=float)


def _trial_coverage(result: MonteCarloResult, key: str) -> Dict[str, int]:
    """Expose the denominator behind a conditional metric statistic."""
    raw = _raw_trial_array(result, key)
    defined = int(np.isfinite(raw).sum())
    return {
        "defined_trials": defined,
        "total_trials": int(raw.size),
        "unavailable_trials": int(raw.size) - defined,
    }


def _p(arr: np.ndarray, pctl: int) -> Optional[float]:
    return float(np.percentile(arr, int(pctl))) if arr.size else None


def dscr_breach_probability(dscr: np.ndarray, *, floor: float) -> float:
    """Noise-tolerant DSCR covenant-breach fraction.

    Delegates to :func:`analytics.core.covenant_breach.prob_breach` so a dual-DSCR
    sculpt that pins per-trial min-DSCR at exactly ``floor`` is not fabricated as an
    85-93% breach (#725); the true probability there is 0.0.
    """
    return prob_breach(dscr, floor)


def worst_year_dscr_p95(dscr_min_by_trial: np.ndarray) -> float:
    """
    Conservative downside statistic:
    "Worst-year DSCR P95" interpreted as the 5th percentile of dscr_min distribution.
    (Because P95 downside = only 5% of outcomes are worse.)
    """
    if dscr_min_by_trial.size == 0:
        return float("nan")
    return float(np.percentile(dscr_min_by_trial, 5))


def build_lender_risk_table(
    result: MonteCarloResult,
    *,
    covenant: Optional[CovenantSpec] = None,
    metric_map: Optional[Mapping[str, str]] = None,
) -> "pd.DataFrame":
    """
    Build a lender-style risk table.

    Required raw arrays:
      - dscr_min (per-trial minimum DSCR over life or sculpt horizon)
    Recommended raw arrays:
      - project_irr
      - project_npv
      - llcr
      - plcr

    metric_map lets you adapt to your canonical KPI naming:
      e.g. {"dscr_min": "dscr_min", "project_irr": "equity_irr"} etc.

    Returns pandas DataFrame (preferred for exports).
    """
    if pd is None:
        raise RuntimeError("pandas is required for build_lender_risk_table()")

    mm = dict(metric_map or {})
    # canonical internal keys
    k_dscr = mm.get("dscr_min", "dscr_min")
    k_irr = mm.get("project_irr", "project_irr")
    k_npv = mm.get("project_npv", "project_npv")
    k_llcr = mm.get("llcr", "llcr")
    k_plcr = mm.get("plcr", "plcr")

    # Raw arrays
    dscr = _get_trial_array(result, k_dscr)

    rows: list[dict[str, Any]] = []

    def add_metric(label: str, key: str, *, higher_is_better: bool = True) -> None:
        try:
            arr = _get_trial_array(result, key)
        except KeyError:
            return
        # Lender/exceedance convention: the "P90"/"P95" columns report the DOWNSIDE
        # (bankable) tail -- the value exceeded 90%/95% of the time -- consistent with
        # the "Worst-year DSCR (P95 downside)" row below (5th pct) and the AEP P90 =
        # 10th-pct convention in analytics.capital_risk_layer_v14. For higher-is-better
        # metrics (DSCR, IRR, NPV, LLCR, PLCR) that adverse tail is the LOW end, so
        # P90 = 10th pct and P95 = 5th pct. Reporting the raw 90th/95th pct here would
        # emit the favourable upside and understate tail risk to a lender.
        coverage = _trial_coverage(result, key)
        ranked = bool(
            key in IRR_METRICS and coverage["unavailable_trials"] and arr.size
        )
        if ranked:
            # #1746 step 2: a trial with no defined IRR ranks below every defined one.
            pct = ranked_worst_percentiles(
                arr, coverage["unavailable_trials"], (5, 10, 50)
            )
            p50, p90, p95 = pct[50], pct[10], pct[5]
        elif higher_is_better:
            p50, p90, p95 = _p(arr, 50), _p(arr, 10), _p(arr, 5)
        else:
            p50, p90, p95 = _p(arr, 50), _p(arr, 90), _p(arr, 95)
        std = float(arr.std(ddof=1)) if arr.size > 1 else 0.0
        row: dict[str, Any] = {
            "metric": label,
            "P50": p50,
            "P90": p90,
            "P95": p95,
            "mean": float(arr.mean()) if arr.size else None,
            "std": std if arr.size else None,
            **coverage,
            **_export_population(result, key, coverage, ranked=ranked),
        }
        if key in IRR_METRICS and coverage["unavailable_trials"]:
            # #1746 step 1: an IRR row that leaves trials out says so beside its figures.
            row["coverage_note"] = (irr_ranked_note if ranked else irr_exclusion_note)(
                key, coverage["unavailable_trials"], coverage["total_trials"]
            )
        rows.append(row)

    # Core metrics table. Every metric here is higher-is-better, so P90/P95 are the
    # downside (exceedance) tail -- see add_metric().
    add_metric("DSCR (min)", k_dscr)
    add_metric("Project IRR", k_irr)
    add_metric("Project NPV", k_npv)
    add_metric("LLCR", k_llcr)
    add_metric("PLCR", k_plcr)

    # Covenant rows
    dscr_p95_downside: Optional[float] = (
        worst_year_dscr_p95(dscr) if dscr.size else None
    )

    breach_metric = None
    if covenant is not None:
        breach_metric = f"Prob(DSCR < {covenant.dscr_floor:.2f})"
        rows.append(
            {
                "metric": breach_metric,
                "P50": None,
                "P90": None,
                "P95": None,
                "mean": (
                    dscr_breach_probability(dscr, floor=covenant.dscr_floor)
                    if dscr.size
                    else None
                ),
                "std": None,
                **_trial_coverage(result, k_dscr),
                "mean_basis": (
                    "breach_probability_defined_trials" if dscr.size else "unavailable"
                ),
                "mean_count": int(dscr.size),
                "percentile_basis": None,
                "percentile_population_count": None,
                "percentile_direction": None,
                "defined_toy_count": _export_population(
                    result, k_dscr, _trial_coverage(result, k_dscr), ranked=False
                )["defined_toy_count"],
            }
        )
    rows.append(
        {
            "metric": "Worst-year DSCR (P95 downside)",
            "P50": None,
            "P90": None,
            "P95": None,
            "mean": dscr_p95_downside,
            "std": None,
            **_trial_coverage(result, k_dscr),
            "mean_basis": (
                "p95_exceedance_defined_trials" if dscr.size else "unavailable"
            ),
            "mean_count": int(dscr.size),
            "percentile_basis": "defined_trials" if dscr.size else "unavailable",
            "percentile_population_count": int(dscr.size),
            "percentile_direction": "exceedance",
            "defined_toy_count": _export_population(
                result, k_dscr, _trial_coverage(result, k_dscr), ranked=False
            )["defined_toy_count"],
        }
    )

    df = pd.DataFrame(rows)
    # nicer ordering for lender packs
    preferred_order = [
        "DSCR (min)",
        breach_metric,
        "Worst-year DSCR (P95 downside)",
        "LLCR",
        "PLCR",
        "Project IRR",
        "Project NPV",
    ]
    df["__order"] = df["metric"].apply(
        lambda x: preferred_order.index(x) if x in preferred_order else 999
    )
    df = df.sort_values("__order").drop(columns="__order").reset_index(drop=True)
    return df


def build_casper_risk_blocks(
    result: MonteCarloResult,
    *,
    covenant: Optional[CovenantSpec] = None,
    metric_map: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """
    Return a CASPER-friendly dict-of-tables.

    Structure:
      {
        "lender_risk_table": <pd.DataFrame or list[dict]>,
        "covenant": {"dscr_floor": ..., "prob_breach": ..., "worst_year_dscr_p95_downside": ...},
      }

    CASPER payload builder can accept the DataFrame directly (preferred),
    or you can convert to records for JSON payloads.
    """
    df = build_lender_risk_table(result, covenant=covenant, metric_map=metric_map)

    # Compute covenant stats from raw DSCR
    mm = dict(metric_map or {})
    k_dscr = mm.get("dscr_min", "dscr_min")
    dscr = _get_trial_array(result, k_dscr)

    floor = None if covenant is None else float(covenant.dscr_floor)
    has_defined_dscr = bool(dscr.size > 0)
    covenant_block = {
        # None when the scenario states no covenant: nothing can be breached then.
        # Also None (JSON-safe null, never NaN) when 0 defined DSCR trials exist.
        "dscr_floor": floor,
        "prob_breach": (
            None
            if (floor is None or not has_defined_dscr)
            else dscr_breach_probability(dscr, floor=floor)
        ),
        # Disclose-don't-mislead: when a dual-DSCR sculpt pins per-trial min-DSCR at
        # the floor, prob_breach is a structural 0.0 with no distributional signal --
        # read the lender tail from LLCR/PLCR and the balloon, not min-DSCR (#725).
        "floor_pinned": (
            None
            if (floor is None or not has_defined_dscr)
            else bool(is_floor_pinned(dscr, floor))
        ),
        "worst_year_dscr_p95_downside": (
            worst_year_dscr_p95(dscr) if has_defined_dscr else None
        ),
        "n_trials": int(len(dscr)),
        "n_total_trials": int(_raw_trial_array(result, k_dscr).size),
        "unavailable_trials": int(_raw_trial_array(result, k_dscr).size - len(dscr)),
    }

    return {
        "lender_risk_table": df,
        "covenant": covenant_block,
        "metric_coverage": dict(result.metadata.get("metric_coverage", {})),
        "population_disclosure": population_disclosure(result.metadata),
    }
