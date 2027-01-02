"""
analytics.mc.engine

Canonical Monte Carlo engine for v14 analytics.
GWTF/CASPER-friendly: no CLI code, no side-effectful imports at module import time.

Design goals
- Single public entrypoint: run_monte_carlo_analysis(...)
- Single engine class: MonteCarloEngine
- All production scenario evaluation goes through analytics.evaluation_v14.evaluate_with_overrides
- Correlation + degradation are optional steps (plug-ins), not separate engines.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import warnings
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from statistics import NormalDist
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import yaml

from analytics.contracts_v14 import MonteCarloResult
from analytics.core.covenant_breach import prob_breach
from analytics.core.strict_validation import (
    is_boolean_scalar,
    require_finite_real,
    require_strict_bool,
    require_strict_int,
)
from analytics.evaluation_v14 import evaluate_with_overrides, resolved_trial_config
from analytics.mc.aggregate import aggregate_trials
from analytics.mc.convergence import convergence_diagnostic, percentile_ci_diagnostic
from analytics.mc.correlation import (
    CorrelationSpec,
    align_correlation_to_params,
    apply_correlation_structure,
    inspect_or_repair_correlation_psd,
    load_correlation_from_config,
)

# MOVE -> SHIM (#639): the covenant-floor resolvers now live in the dependency-light
# analytics.mc.covenant module (shared with the CASPER mc_risk block, which must not
# import this heavy engine module). Re-exported here under their original private
# names so the engine path and any existing importer are behaviorally unchanged.
from analytics.mc.covenant import (
    CovenantDeclarationError,
    declared_confidence_level,
)
from analytics.mc.covenant import resolve_config_value as _resolve_config_value
from analytics.mc.covenant import resolve_mc_section as _shared_resolve_mc_section
from analytics.mc.covenant import stated_min_dscr_covenant as _stated_min_dscr_covenant
from analytics.mc.degradation import apply_degradation_if_enabled
from analytics.mc.draw_record import DrawRecorder
from analytics.mc.fixed_debt_coverage import (
    committed_base_dscr_tolerance,
    committed_interest_fixed_debt_min_dscr,
    fixed_debt_coverage_by_row,
    freeze_committed_model_schedule,
)
from analytics.mc.samplers import generate_lhs_samples, generate_sobol_samples
from analytics.random_seeds import scenario_seed
from analytics.run_modes import POLICIES, resolve_run_mode

if TYPE_CHECKING:
    from analytics.contracts.ann_c_joint_mc import SyntheticJointMcPlan
    from analytics.contracts.ann_c_multi_mc import SyntheticMultiMcPlan
    from analytics.contracts.ann_c_tower_mc import SyntheticTowerMcPlan

logger = logging.getLogger(__name__)


class MonteCarloConfigError(ValueError):
    """Raised when a ``monte_carlo`` config block does not match the engine contract.

    CESSPIT (schema strict) / CASPER (predictable error responses): a malformed
    ``monte_carlo.parameters`` block must fail with a clear, actionable message
    rather than a cryptic ``TypeError`` from deep inside the sampler. Subclasses
    :class:`ValueError` so existing ``except ValueError`` callers keep working.
    """


def _is_a_setting_written_twice(exc: BaseException | None) -> bool:
    """Whether a refusal, or what caused it, is two values for one setting (#3061)."""
    from finance.cashflow_v14_utils import OneSettingWrittenTwiceError

    while exc is not None:
        if isinstance(exc, OneSettingWrittenTwiceError):
            return True
        exc = exc.__cause__
    return False


def _resolve_mc_section(cfg: Mapping[str, Any]) -> Mapping[str, Any]:
    """Resolve the ``monte_carlo`` section case-insensitively and fail closed."""
    return _shared_resolve_mc_section(cfg, error_cls=MonteCarloConfigError)


@dataclass(frozen=True)
class MonteCarloRunMeta:
    n_trials: int
    seed: int
    sampler: str
    common_random_numbers: bool
    param_names: Tuple[str, ...]
    config_hash: str


def _stable_config_hash(cfg: Mapping[str, Any]) -> str:
    payload = json.dumps(
        cfg, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def _num_override(overrides: Mapping[str, Any], *keys: str, default: float) -> float:
    """Resolve the first numeric override across the given keys, else ``default``.

    Robust to BOTH the generic smoke-test names ("capex") and the real dotted MC
    parameter names ("capex.usd_total"), and to NESTED override dicts: a value that is
    a mapping (e.g. ``{"capex": {"usd_total": ...}}`` from dotted-key expansion) is
    skipped rather than crashing ``float(dict)`` — which previously defeated this
    deliberately fail-soft fallback (audit R1).
    """
    for key in keys:
        value = overrides.get(key)
        if isinstance(value, bool):  # bool is an int subclass — not a numeric override
            continue
        if isinstance(value, (int, float)):
            return float(value)
    return float(default)


TOY_FALLBACK_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "mc" / "toy_fallback.yaml"
)
TOY_FALLBACK_SCHEMA = "dutchbay.mc.toy_fallback.v1"
_TOY_SECTIONS: Dict[str, Tuple[str, ...]] = {
    "reference": (
        "capex_small_units",
        "capex_usd",
        "tariff_lkr_per_kwh",
        "capacity_factor",
        "opex_small_units",
        "opex_usd_per_year",
        "small_unit_threshold",
    ),
    "kpis_at_reference": (
        "project_irr",
        "dscr_min",
        "npv_scale_usd",
        "npv_opex_weight",
    ),
    "levered_factors": ("equity_irr", "equity_npv", "llcr", "plcr"),
    "floors": ("scale_divisor", "coverage_ratio"),
}


def load_toy_fallback_terms(
    path: Path = TOY_FALLBACK_PATH,
) -> Dict[str, Dict[str, float]]:
    """Load the governed toy-fallback coefficients (GWTF ARCH-01), fail-closed.

    Every section and key in ``_TOY_SECTIONS`` must be present as a finite positive
    number, and the file must declare itself synthetic-only.
    """
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping) or raw.get("schema") != TOY_FALLBACK_SCHEMA:
        raise MonteCarloConfigError(f"{path}: schema must be {TOY_FALLBACK_SCHEMA}")
    if raw.get("synthetic_only") is not True:
        raise MonteCarloConfigError(f"{path}: synthetic_only must be true")
    terms: Dict[str, Dict[str, float]] = {}
    for section, keys in _TOY_SECTIONS.items():
        block = raw.get(section)
        if not isinstance(block, Mapping) or set(block) != set(keys):
            raise MonteCarloConfigError(
                f"{path}: {section} must hold exactly {sorted(keys)}"
            )
        values: Dict[str, float] = {}
        for key in keys:
            value = block[key]
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or float(value) <= 0
            ):
                raise MonteCarloConfigError(
                    f"{path}: {section}.{key} must be a finite positive number"
                )
            values[key] = float(value)
        terms[section] = values
    return terms


@lru_cache(maxsize=1)
def toy_fallback_terms() -> Dict[str, Dict[str, float]]:
    """Cached :func:`load_toy_fallback_terms` for the committed file."""
    return load_toy_fallback_terms()


def _toy_metric_fallback(overrides: Mapping[str, Any]) -> dict[str, float]:
    """Return deterministic toy KPIs for MC engine smoke tests.

    This path is used only when the base configuration is intentionally minimal
    and cannot satisfy the full v14 finance schema. It keeps the MC sampler,
    aggregator, and export flow testable without weakening production schema
    validation in evaluation_v14 or pipeline_v14_enhanced. Its coefficients are
    the synthetic values in ``config/mc/toy_fallback.yaml`` (GWTF ARCH-01).
    """
    terms = toy_fallback_terms()
    ref = terms["reference"]
    kpi = terms["kpis_at_reference"]
    lev = terms["levered_factors"]
    floor = terms["floors"]
    capex = _num_override(
        overrides, "capex", "capex.usd_total", default=ref["capex_small_units"]
    )
    tariff = _num_override(
        overrides, "tariff", "tariff.lkr_per_kwh", default=ref["tariff_lkr_per_kwh"]
    )
    capacity_factor = _num_override(
        overrides,
        "capacity_factor",
        "project.capacity_factor",
        default=ref["capacity_factor"],
    )
    opex = _num_override(
        overrides, "opex_annual", "opex.usd_per_year", default=ref["opex_small_units"]
    )

    small = ref["small_unit_threshold"]
    capex_scale = capex / (
        ref["capex_small_units"] if capex < small else ref["capex_usd"]
    )
    tariff_scale = tariff / ref["tariff_lkr_per_kwh"] if tariff else 1.0
    cf_scale = capacity_factor / ref["capacity_factor"] if capacity_factor else 1.0
    opex_scale = opex / (
        ref["opex_small_units"] if opex < small else ref["opex_usd_per_year"]
    )

    revenue_scale = tariff_scale * cf_scale
    capex_divisor = max(capex_scale, floor["scale_divisor"])
    # Same operation order as the pre-ARCH-01 literals, so results are bit-identical.
    project_irr = max(0.0, kpi["project_irr"] * tariff_scale * cf_scale / capex_divisor)
    dscr_min = max(
        floor["coverage_ratio"],
        kpi["dscr_min"] * tariff_scale * cf_scale / capex_divisor,
    )
    project_npv = (
        revenue_scale - capex_scale - kpi["npv_opex_weight"] * opex_scale
    ) * kpi["npv_scale_usd"]

    return {
        "project_irr": float(project_irr),
        "project_npv": float(project_npv),
        # Emit the SAME 7 canonical metric keys a real trial returns (incl. equity_irr /
        # equity_npv) so a run that MIXES real and toy-fallback trials yields uniform-length
        # metric arrays. Previously the toy path omitted the equity keys, so any run with
        # >=1 real trial built ragged arrays and tripped the equal-length guard, crashing
        # the whole MC. These remain toy smoke values (levered slightly off the project KPIs).
        "equity_irr": float(max(0.0, project_irr * lev["equity_irr"])),
        "equity_npv": float(project_npv * lev["equity_npv"]),
        "dscr_min": float(dscr_min),
        "llcr": float(max(dscr_min * lev["llcr"], floor["coverage_ratio"])),
        "plcr": float(max(dscr_min * lev["plcr"], floor["coverage_ratio"])),
        # Tag so aggregate_trials can count toy-fallback usage and consumers can
        # detect a degenerate run where real evaluation failed on every trial.
        "_toy_fallback": True,
    }


def _resolve_percentiles(raw: Any) -> Optional[Tuple[int, ...]]:
    """Resolve a scenario's monte_carlo.percentiles into a sorted int tuple, else None.

    Returns ``None`` only when ``raw is None`` (absent). Raises
    :class:`MonteCarloConfigError` when ``raw`` is declared with an empty sequence,
    non-sequence, boolean, float, or integer outside ``[0, 100]``.
    """
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)) or not raw:
        raise MonteCarloConfigError(
            f"monte_carlo.percentiles must be a non-empty list of integers in [0, 100], got {raw!r}."
        )
    out: List[int] = []
    for p in raw:
        if is_boolean_scalar(p) or not isinstance(p, (int, np.integer)):
            raise MonteCarloConfigError(
                f"monte_carlo.percentiles entries must be exact integers in [0, 100], got {p!r}."
            )
        p_int = int(p)
        if not (0 <= p_int <= 100):
            raise MonteCarloConfigError(
                f"monte_carlo.percentiles entry {p_int} is outside [0, 100]."
            )
        out.append(p_int)
    return tuple(sorted(out))


def _tail_risk(
    trial_metrics: Sequence[Mapping[str, Any]],
    confidence: float,
    *,
    coverage: Optional[Dict[str, Any]] = None,
) -> Dict[str, Dict[str, float]]:
    """Downside VaR/CVaR per metric at ``confidence`` from the raw trial arrays.

    CVaR here is the Expected Shortfall (ES) — the same statistic under its other
    standard name. For return-style metrics (higher is better) the downside lives in
    the lower tail, so VaR is the (1 - confidence) quantile and CVaR/ES is the mean of
    the trials at or below it. Consumes the scenario's var_confidence /
    cvar_confidence (previously ignored).

    Small-sample caveat: the tail mean rests on only ``(1 - confidence) * n`` trials —
    at n=1000 a 99% ES averages ~10 raw trials (too noisy for a covenant/pricing input
    on its own), and ES converges slower than the mean, so a tight mean CI from the
    post-hoc convergence diagnostic (``analytics.mc.convergence``, #643) does not
    certify the tail.
    """
    if coverage is not None:
        coverage.update(
            {
                "schema": "dutchbay.mc.tail_population.v1",
                "confidence": confidence,
                "total_count": len(trial_metrics),
                "basis": "finite_numeric_trials_including_toy",
                "numeric_policy": "int_or_float_excluding_bool",
                "tail_rule": "at_or_below_raw_quantile",
                "metrics": {},
            }
        )
    if not (0.0 < confidence < 1.0) or not trial_metrics:
        if coverage is not None:
            coverage["status"] = "unavailable"
            coverage["reason"] = "invalid_confidence_or_empty_population"
        return {}
    q = 1.0 - confidence
    if coverage is not None:
        coverage["raw_quantile_probability"] = q
    keys = {
        k
        for tm in trial_metrics
        for k, v in tm.items()
        if not k.startswith("_")
        and isinstance(v, (int, float))
        and not isinstance(v, bool)
    }
    # Include observed but wholly undefined/non-numeric keys in disclosure only.
    # The legacy numerical output remains restricted to finite numeric observations.
    if coverage is not None:
        keys.update(k for tm in trial_metrics for k in tm if not k.startswith("_"))
    out: Dict[str, Dict[str, float]] = {}
    for k in sorted(keys):
        observations = [
            (float(tm[k]), bool(tm.get("_toy_fallback")))
            for tm in trial_metrics
            if isinstance(tm.get(k), (int, float))
            and not isinstance(tm.get(k), bool)
            and math.isfinite(float(tm[k]))
        ]
        vals = np.array([value for value, _ in observations], dtype=float)
        facts = {
            "finite_count": len(observations),
            "excluded_count": len(trial_metrics) - len(observations),
            "finite_toy_count": sum(toy for _, toy in observations),
            "tail_count": 0,
            "tail_toy_count": 0,
            "status": "unavailable",
        }
        if coverage is not None:
            coverage["metrics"][k] = facts
        if vals.size == 0:
            continue
        var = float(np.quantile(vals, q))
        tail = vals[vals <= var]
        cvar = float(tail.mean()) if tail.size else var
        out[k] = {"var": var, "cvar": cvar}
        facts.update(
            tail_count=int(tail.size),
            tail_toy_count=sum(toy for value, toy in observations if value <= var),
            status="computed",
        )
    if coverage is not None:
        coverage["status"] = "computed" if out else "unavailable"
        if not out:
            coverage["reason"] = "no_finite_numeric_observations"
    return out


def _finite(value: Any) -> Optional[float]:
    """``value`` as a finite float, else ``None`` (bools are not numbers here)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    out = float(value)
    return out if math.isfinite(out) else None


def _trial_fixed_debt_min_dscr(
    base_debt_result: Mapping[str, Any], trial_debt_result: Mapping[str, Any]
) -> Optional[float]:
    """Min covenant DSCR of a trial's CFADS against the FIXED (financial-close) debt.

    A committed loan cannot retroactively shrink when a production year disappoints, yet the
    per-trial pipeline RE-SIZES debt (DSCR sculpting), pinning every trial's min_dscr at the
    covenant target and reporting ZERO breach probability. This tests each trial's CFADS
    against the BASE case's committed debt instead, on the basis the covenant is tested on
    (#1728). The per-row coverage, its basis and its stated limits are
    :func:`analytics.mc.fixed_debt_coverage.fixed_debt_coverage_by_row` (moved there
    unchanged for #1836). Returns ``None`` unless complete covenant-year coverage is available.
    """
    vals = [
        dscr
        for _, _, dscr in fixed_debt_coverage_by_row(
            base_debt_result, trial_debt_result
        )
    ]
    return min(vals) if vals else None


#: Distribution shapes the sampler can honor (besides the calibrated FX driver). A declared
#: shape outside this set is a config error (previously silently sampled uniform — decorative).
_SUPPORTED_DISTRIBUTIONS = frozenset({"uniform", "triangular", "normal", "lognormal"})
#: Parameters whose band must name where it comes from (#1898). An FX depreciation band
#: sets the main risk driver of an LKR-revenue project, so an unsourced one is refused
#: rather than sampled. ``source`` is a free-text citation on the parameter mapping.
_SOURCED_BAND_PARAMS = frozenset(
    {"fx.annual_depr", "opex.currency_split.usd_lkr_depreciation_pct"}
)
_Z975 = (
    1.959963984540054  # Phi^-1(0.975): low/high read as a 95% CI for normal/lognormal
)


#: Known decimal [0, 1] `*_pct` config paths vs 0-100 percentage-point `*_pct` paths (#2965).
_DECIMAL_PCT_PATHS = frozenset(
    {
        "project.curtailment_pct",
        "fx.uncertainty_pct",
        "capex.contingency_pct",
        "Financing_Terms.max_balloon_pct",
        "equity_distribution.distribution_sweep_pct",
        "equity_distribution.holdback_pct",
    }
)
_PCT_POINTS_PATHS = frozenset(
    {
        "generation.capacity_factor_pct",
        "project.capacity_factor_pct",
        "capacity_factor_pct",
        "resource.weibull_uncertainty_pct",
        "aep_reconciliation.tolerance_pct",
    }
)
#: New-style ``opex.currency_split.*_pct`` keys parsed by ``_rate_pct`` (always
#: percentage points / 100, never routed through ``pct_to_decimal`` so there is
#: no 1.0 cliff).
_UNAMBIGUOUS_PCT_POINTS_PATHS = frozenset(
    {
        "opex.currency_split.usd_lkr_depreciation_pct",
        "opex.currency_split.usd_escalation_pct",
        "opex.currency_split.lkr_escalation_pct",
    }
)


def _inv_cdf_shaped(u: float, kind: str, low: float, high: float, mode: float) -> float:
    """Inverse-CDF of a non-uniform shape from a unit draw u in (0,1).

    ``low``/``high`` are the support for ``triangular`` (peak at ``mode``) and the ~95%
    confidence interval for ``normal``/``lognormal``. Keeping the draw a unit uniform lets
    the engine source it from the existing stratified-LHS / CRN / correlation machinery.
    """
    u = min(1.0 - 1e-12, max(1e-12, float(u)))
    if kind == "lognormal" and (low <= 0.0 or high <= 0.0):
        raise MonteCarloConfigError(
            f"lognormal distribution requires strictly positive bounds (0 < low <= high), got [{low}, {high}]."
        )
    if high <= low:
        return low
    if kind == "triangular":
        fc = (mode - low) / (high - low)
        if u < fc:
            return low + math.sqrt(u * (high - low) * (mode - low))
        return high - math.sqrt((1.0 - u) * (high - low) * (high - mode))
    if kind == "normal":
        mean = 0.5 * (low + high)
        sd = (high - low) / (2.0 * _Z975)
        return mean + sd * NormalDist(0.0, 1.0).inv_cdf(u) if sd > 0 else mean
    if kind == "lognormal":
        mu = 0.5 * (math.log(low) + math.log(high))
        sigma = (math.log(high) - math.log(low)) / (2.0 * _Z975)
        return (
            math.exp(mu + sigma * NormalDist(0.0, 1.0).inv_cdf(u))
            if sigma > 0
            else math.exp(mu)
        )
    return low + u * (high - low)  # uniform fallback (not normally reached)


def _declared_bound(
    entry: Mapping[str, Any], keys: Tuple[str, str], idx: int, name: str
) -> float:
    """One end of a parameter's band, as the scenario declares it.

    Raises:
        MonteCarloConfigError: The end is not declared, or is not a finite number.
    """
    raw = next((entry[key] for key in keys if entry.get(key) is not None), None)
    where = f"monte_carlo.parameters[{idx}].name {name!r}"
    if raw is None:
        raise MonteCarloConfigError(
            f"{where}: declare '{keys[0]}' (or '{keys[1]}') in the scenario; the "
            "simulation does not assume a band."
        )
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = math.nan
    if isinstance(raw, bool) or not math.isfinite(value):
        raise MonteCarloConfigError(
            f"{where}: '{keys[0]}' must be a finite number, got {raw!r}."
        )
    return value


class MonteCarloEngine:
    """Canonical Monte Carlo engine.

    Common random numbers (MC-9, #473): ``common_random_numbers`` (default true) applies
    CRN *within a single run* — every sampled driver dimension is drawn from one
    ``seed``-seeded stream, so re-running with the same seed reproduces the trial set exactly
    (MRM-01) and the stratified-LHS structure is shared across dimensions. CRN *across separate
    runs/variants* (e.g. pairing a base vs a stressed run on identical draws to reduce the
    variance of their difference) is a deliberately external concern: pass the SAME ``seed``
    (and the same param set/order) to both ``MonteCarloEngine`` instances and the draws line
    up. This is by design, not a defect — the engine does not implicitly couple two runs.

    Toy fallback (MC-9, #473): off by default (#962). A trial whose full v14 evaluation raises
    stops the run with the trial's error rather than reporting fabricated KPIs. A smoke config
    may opt in with ``monte_carlo.allow_toy_fallback: true``; the engine then appends a
    deterministic toy-metric stand-in so the run still yields an array, tags the trial
    ``_toy_fallback`` and counts it in ``toy_fallback_count``. Declared lender and IC modes
    forbid the fallback even if the config explicitly enables it.
    """

    def __init__(
        self,
        base_config: Mapping[str, Any],
        *,
        seed: Optional[int] = None,
        common_random_numbers: bool = True,
        correlation: Optional[CorrelationSpec] = None,
        ann_tower_plan: SyntheticTowerMcPlan | None = None,
        ann_multi_plan: SyntheticMultiMcPlan | None = None,
        ann_joint_plan: SyntheticJointMcPlan | None = None,
    ) -> None:
        # Deep-convert OmegaConf DictConfig to a plain dict so that
        # _deep_merge_config (in evaluation_v14) receives a fully plain
        # mapping.  A shallow dict(OmegaConf_object) leaves nested values
        # as DictConfig, which causes _deep_merge_config to overwrite them
        # with plain dicts on merge, silently dropping sibling keys that
        # were not in the override.  When base_config is already a plain
        # Mapping (the normal case from tests and CLI), this is a no-op.
        try:
            from omegaconf import DictConfig, OmegaConf

            if isinstance(base_config, DictConfig):
                self._base_config: Dict[str, Any] = OmegaConf.to_container(  # type: ignore[assignment]
                    base_config, resolve=True, throw_on_missing=False
                )
            else:
                self._base_config = dict(base_config)
        except ImportError:
            self._base_config = dict(base_config)

        self._ann_tower_plan = ann_tower_plan
        self._ann_multi_plan = ann_multi_plan
        self._ann_joint_plan = ann_joint_plan
        if (
            sum(x is not None for x in (ann_tower_plan, ann_multi_plan, ann_joint_plan))
            > 1
        ):
            raise MonteCarloConfigError("Choose one synthetic ANN MC plan")
        if any(x is not None for x in (ann_tower_plan, ann_multi_plan, ann_joint_plan)):
            early_mc = _resolve_mc_section(self._base_config)
            if early_mc.get("fixed_debt_stress") is True:
                raise MonteCarloConfigError(
                    "monte_carlo.fixed_debt_stress is incompatible with synthetic ANN MC plans; "
                    "run fixed-debt stress on the canonical scenario configuration."
                )
        if "ann_c_joint_mc_fixture" in self._base_config:
            raise MonteCarloConfigError(
                "Pre-existing synthetic joint ANN MC marker is not an input"
            )
        if "ann_c_multi_mc_fixture" in self._base_config:
            raise MonteCarloConfigError(
                "Pre-existing synthetic multi ANN MC marker is not an input"
            )
        if "ann_c_mc_fixture" in self._base_config:
            raise MonteCarloConfigError(
                "Pre-existing synthetic ANN MC marker is not an input"
            )
        if ann_tower_plan is not None:
            from analytics.contracts.ann_c_tower_mc import prepare_tower_mc_base

            if correlation is not None or common_random_numbers is not True:
                raise MonteCarloConfigError(
                    "Synthetic tower MC requires paired LHS without external correlation"
                )
            self._base_config = prepare_tower_mc_base(self._base_config, ann_tower_plan)
        if ann_multi_plan is not None:
            from analytics.contracts.ann_c_multi_mc import prepare_multi_mc_base

            if correlation is not None or common_random_numbers is not True:
                raise MonteCarloConfigError(
                    "Synthetic multi MC requires paired LHS without external correlation"
                )
            self._base_config = prepare_multi_mc_base(self._base_config, ann_multi_plan)
        if ann_joint_plan is not None:
            from analytics.contracts.ann_c_joint_mc import prepare_joint_mc_base

            if correlation is not None or common_random_numbers is not True:
                raise MonteCarloConfigError(
                    "Synthetic joint MC requires paired LHS without external correlation"
                )
            self._base_config = prepare_joint_mc_base(self._base_config, ann_joint_plan)
        try:
            self._crn = require_strict_bool(
                common_random_numbers, name="common_random_numbers"
            )
        except (TypeError, ValueError) as exc:
            raise MonteCarloConfigError(str(exc)) from exc
        # Validate and resolve the monte_carlo section up-front so malformed or
        # conflicting keys fail closed with MonteCarloConfigError before any helper
        # (correlation, parameters, breakdown reconciliation, covenant) reads it.
        _mc_cfg = _resolve_mc_section(self._base_config)
        # Validate percentiles up-front so malformed declarations fail before sampling.
        _resolve_percentiles(_mc_cfg.get("percentiles"))
        # ARCH-01: the scenario's own seed, or the governed one when it declares none.
        if seed is None:
            self._seed = scenario_seed(self._base_config, "monte_carlo")
        else:
            try:
                self._seed = require_strict_int(seed, name="seed", minimum=0)
            except (TypeError, ValueError) as exc:
                raise MonteCarloConfigError(str(exc)) from exc
        # Honor an authored monte_carlo.correlation matrix by default: the complete, tested
        # correlation facility was wired into NO live path, so an enabled:true matrix in a
        # scenario was silently ignored and every driver sampled independently. An explicitly
        # passed CorrelationSpec still takes precedence; absent both, it stays None (independent
        # sampling, byte-identical for scenarios with no correlation block).
        try:
            self._correlation = (
                correlation
                if correlation is not None
                else load_correlation_from_config(self._base_config)
            )
        except (TypeError, ValueError) as exc:
            raise MonteCarloConfigError(str(exc)) from exc
        self._correlation_psd_repaired: bool = False
        self._correlation_psd_max_abs_delta: float = 0.0

        (
            self._param_names,
            self._param_bounds,
            self._param_kinds,
            self._dead_param_names,
            self._base_outside_bounds,
        ) = self._extract_param_definitions(self._base_config)
        if self._param_kinds.count("fx_calibrated") > 1:
            raise MonteCarloConfigError(
                "monte_carlo.parameters declares multiple 'fx_calibrated' entries; "
                "at most one calibrated FX spot driver is supported."
            )
        self._refuse_native_capex_conflicts(
            self._base_config, self._param_names, self._param_kinds
        )
        raw_params = _mc_cfg.get("parameters")
        raw_names = (
            [
                str(p["name"])
                for p in raw_params
                if isinstance(p, Mapping) and isinstance(p.get("name"), str)
            ]
            if isinstance(raw_params, Sequence)
            and not isinstance(raw_params, (str, bytes))
            else []
        )
        self._refuse_bare_capex_on_full_scenario(
            self._base_config, raw_names or self._param_names
        )
        # Opt-in per parameter (#1762): a swept capex.usd_total on a derive_from_breakdown
        # scenario scales the breakdown line items pro rata so the two stay reconciled.
        self._breakdown_reconciliation: Dict[str, str] = (
            self._extract_breakdown_reconciliation(self._base_config)
        )
        # #1629: dry-run the trial path's CAPEX resolution at each parameter's bounds and
        # refuse, before sampling, a sweep the trials would refuse. Runs while the bounds
        # are still the authored ones (_init_distribution_shapes rewrites shaped bounds).
        self._dry_run_capex_resolution()

        # MC-7 (#487): re-index the correlation matrix onto the ACTIVE parameter set. A
        # scenario authors its matrix against the parameters it declares; a consumer that
        # OVERRIDES monte_carlo.parameters (e.g. fx-calibration's single fx_calibrated driver)
        # while inheriting the correlation block would otherwise hit a shape mismatch in
        # apply_correlation_structure. align_correlation_to_params subsets/reorders via the
        # spec's param_names (no-op when they already match -> byte-identical lender case).
        self._correlation = align_correlation_to_params(
            self._correlation, self._param_names
        )

        # Sampler selection (opt-in via monte_carlo.sampler: "sobol"). Default "lhs" keeps the
        # canonical Latin-Hypercube path — byte-identical to every existing run. Sobol is a
        # low-discrepancy QMC alternative offered for the model's SMOOTHER KPIs only (see
        # generate_sobol_samples / #589); it rounds the trial count up to a power of two.
        self._sampler: str = self._resolve_sampler(_mc_cfg)

        # Fixed-debt covenant-stress (opt-in via monte_carlo.fixed_debt_stress: true).
        raw_fixed_debt_stress = _mc_cfg.get("fixed_debt_stress", False)
        if not isinstance(raw_fixed_debt_stress, bool):
            raise MonteCarloConfigError(
                "monte_carlo.fixed_debt_stress must be a boolean"
            )
        self._fixed_debt_stress: bool = raw_fixed_debt_stress
        if self._fixed_debt_stress and (
            self._ann_tower_plan is not None
            or self._ann_multi_plan is not None
            or self._ann_joint_plan is not None
        ):
            raise MonteCarloConfigError(
                "monte_carlo.fixed_debt_stress is incompatible with synthetic ANN MC plans; "
                "run fixed-debt stress on the canonical scenario configuration."
            )
        raw_tax_basis = _mc_cfg.get("fixed_debt_tax_basis", "trial_own_interest")
        if raw_tax_basis not in ("trial_own_interest", "committed_model_interest"):
            raise MonteCarloConfigError("unsupported monte_carlo.fixed_debt_tax_basis")
        self._committed_interest_stress = raw_tax_basis == "committed_model_interest"
        if self._committed_interest_stress and not self._fixed_debt_stress:
            raise MonteCarloConfigError(
                "committed_model_interest requires fixed_debt_stress"
            )
        # Resolve outside the trial's fail-soft exception handler: a malformed mode must
        # never itself trigger fabricated KPIs. The existing policy is a permission ceiling;
        # permissive/undeclared modes retain the engine setting, including explicit false.
        self._run_mode = resolve_run_mode(self._base_config)
        # Off unless the config opts in (#962, owner decision 2026-11-21): a failed trial
        # stops the run rather than being replaced by a fabricated toy metric. Smoke configs
        # that exercise the toy path declare ``allow_toy_fallback: true``.
        if isinstance(_mc_cfg, Mapping):
            raw_atf = _mc_cfg.get("allow_toy_fallback", False)
            if type(raw_atf) is not bool:
                raise MonteCarloConfigError(
                    f"monte_carlo.allow_toy_fallback must be a boolean, got {raw_atf!r}"
                )
            self._allow_toy_fallback = raw_atf
        else:
            self._allow_toy_fallback = False
        if self._run_mode is not None:
            self._allow_toy_fallback = (
                self._allow_toy_fallback and POLICIES[self._run_mode].allow_toy_fallback
            )
        # None when the scenario states no covenant: then no breach is counted.
        self._fixed_debt_covenant: Optional[float] = _stated_min_dscr_covenant(
            self._base_config
        )

        # Market-calibrated FX driver (opt-in via a distribution: fx_calibrated param).
        self._fx_sampler: Any = None
        self._fx_param_index: Optional[int] = None
        self._fx_param_name: Optional[str] = None
        self._fx_drive_drift: bool = True
        self._fx_calibration: Any = None
        if "fx_calibrated" in self._param_kinds:
            self._init_fx_calibration()
        # #1898: a calibrated FX driver that also drives the drift writes fx.annual_depr on
        # every trial, so a separately sampled fx.annual_depr would be silently overwritten.
        if self._fx_calibration is not None and self._fx_drive_drift:
            if "fx.annual_depr" in self._param_names:
                raise MonteCarloConfigError(
                    "monte_carlo.parameters samples fx.annual_depr while the fx_calibrated "
                    "driver also sets it (monte_carlo.fx_calibration.drive_drift is true), "
                    "so the sampled draw would be overwritten. Remove one, or set "
                    "drive_drift: false."
                )

        # Hybrid CF coupling: when project.capacity_factor is swept on a multi-tech scenario,
        # the per-tech capacity factors must move WITH it or the in-cashflow ±1% reconciliation
        # raises (per-tech Σ cap·cf vs project cap·cf) — so the headline driver was inert
        # (every shocked trial fell to toy fallback). Captured here, applied per trial.
        self._cf_coupling: Optional[Tuple[float, Dict[str, float]]] = None
        self._init_cf_coupling()

        # Non-uniform sampler shapes (triangular/normal/lognormal) — opt-in per param. Before
        # this, a declared `distribution` was decorative (the sampler was uniform-only).
        self._shaped_params: Dict[int, Tuple[str, float, float, float]] = {}
        self._init_distribution_shapes()

        # Provenance stamp. Built here with the config-time fields (seed, sampler, CRN,
        # param_names, config_hash) that are known before a run; n_trials is filled with the
        # EFFECTIVE trial count in run() (which may exceed the request under Sobol rounding)
        # via _build_run_meta, so the frozen record is truthful rather than a n_trials=0
        # placeholder (#649). config_hash is consumed by the run() metadata dict.
        self._meta = self._build_run_meta(n_trials=0)

    def _build_run_meta(self, *, n_trials: int) -> MonteCarloRunMeta:
        """Assemble the immutable :class:`MonteCarloRunMeta` provenance stamp.

        Called once in ``__init__`` (with ``n_trials=0`` before any run) and re-called in
        ``run()`` with the effective trial count so the stamp records the number of trials
        actually evaluated (#649). All other fields are config-time invariants of the engine
        instance. Pure metadata — no KPI or behavioural effect.
        """
        return MonteCarloRunMeta(
            n_trials=int(n_trials),
            seed=self._seed,
            sampler=self._sampler,
            common_random_numbers=self._crn,
            param_names=tuple(self._param_names),
            config_hash=_stable_config_hash(self._base_config),
        )

    def _init_fx_calibration(self) -> None:
        """Resolve + calibrate the market FX driver once (opt-in fx_calibrated param).

        The pinned anchor spot is the scenario's own ``fx.start_lkr_per_usd``; the
        calibration (drift + regime-mixture vol) is built from the provenance-pinned
        historical vintage via :func:`analytics.fx.fx_calibration.calibrate_from_config`.
        """
        from analytics.fx.fx_calibration import calibrate_from_config

        idx = self._param_kinds.index("fx_calibrated")
        self._fx_param_index = idx
        self._fx_param_name = self._param_names[idx]

        fx_cfg = self._base_config.get("fx", {})
        fx_cfg = fx_cfg if isinstance(fx_cfg, Mapping) else {}
        rates = fx_cfg.get("rates", {})
        pinned = fx_cfg.get("start_lkr_per_usd") or (
            rates.get("lkr_per_usd") if isinstance(rates, Mapping) else None
        )
        if pinned is None:
            raise MonteCarloConfigError(
                "A distribution: fx_calibrated parameter requires fx.start_lkr_per_usd "
                "(the pinned anchor spot the calibrated shocks scale around)."
            )
        calibration = calibrate_from_config(
            self._base_config, pinned_spot=float(pinned)
        )
        mc = _resolve_mc_section(self._base_config)
        fxc = mc.get("fx_calibration", {}) if isinstance(mc, Mapping) else {}
        if fxc is not None and not isinstance(fxc, Mapping):
            raise MonteCarloConfigError("monte_carlo.fx_calibration must be a mapping")
        raw_dd = fxc.get("drive_drift", True) if isinstance(fxc, Mapping) else True
        if type(raw_dd) is not bool:
            raise MonteCarloConfigError(
                f"monte_carlo.fx_calibration.drive_drift must be a boolean, got {raw_dd!r}"
            )
        self._fx_drive_drift = raw_dd
        self._fx_calibration = calibration
        self._fx_sampler = calibration.sampler()
        logger.info(
            "MC FX calibrated from %s vintage (%s..%s): annual_depr=%.4f, crisis_prob=%.3f, "
            "sigma_normal_1y=%.3f, sigma_crisis_1y=%.3f",
            calibration.provider,
            calibration.date_range[0],
            calibration.date_range[1],
            calibration.annual_depr,
            calibration.crisis_prob,
            calibration.sigma_normal_1y,
            calibration.sigma_crisis_1y,
        )

    @staticmethod
    def _set_dotted(overrides: Dict[str, Any], dotted: str, value: Any) -> None:
        """Set a (possibly dotted) key in the nested override dict."""
        keys = dotted.split(".")
        d = overrides
        for k in keys[:-1]:
            nxt = d.get(k)
            if not isinstance(nxt, dict):
                nxt = {}
                d[k] = nxt
            d = nxt
        d[keys[-1]] = value

    def _apply_fx_calibration(
        self, overrides: Dict[str, Any], sample_row: np.ndarray
    ) -> Dict[str, Any]:
        """Map the unit LHS draw for the fx_calibrated dim to a calibrated spot.

        Reads the unit draw u∈[0,1] for the FX dimension, maps it through the
        regime-mixture inverse-CDF to a spot, overwrites the fx override (the static
        builder placed the raw u there), injects the data-derived fx.annual_depr when
        drive_drift, and records the realised spot back into ``sample_row`` so the
        aggregated/reported MC input is the spot (not the unit draw).
        """
        if (
            self._fx_sampler is None
            or self._fx_param_index is None
            or self._fx_param_name is None
        ):
            return overrides
        u = float(sample_row[self._fx_param_index])
        spot = self._fx_sampler.spot_from_unit(u)
        self._set_dotted(overrides, self._fx_param_name, spot)
        if self._fx_drive_drift:
            self._set_dotted(overrides, "fx.annual_depr", self._fx_sampler.drift)
        sample_row[self._fx_param_index] = (
            spot  # record the spot for aggregation/reporting
        )
        return overrides

    def _init_cf_coupling(self) -> None:
        """Capture base CFs for hybrid project.capacity_factor coupling (if applicable).

        Active only when project.capacity_factor is a swept param AND the scenario carries
        per-tech generation capacity factors the year-1 reconciliation counts. The counted
        set is the one shared helper the tornado and global SA also use
        (``analytics.sensitivity.engine.coupled_technology_capacity_factors``, #1817), so a
        storage block or a numeric-string capacity factor is treated the same on every
        path. Wind-only scenarios with no generation.technologies block need no coupling
        (self._cf_coupling stays None).
        """
        if "project.capacity_factor" not in self._param_names:
            return
        from analytics.sensitivity.engine import coupled_technology_capacity_factors

        base_tech_cfs = coupled_technology_capacity_factors(self._base_config)
        proj = self._base_config.get("project")
        base_proj_cf = (
            proj.get("capacity_factor") if isinstance(proj, Mapping) else None
        )
        if not base_tech_cfs or not base_proj_cf:
            return
        self._cf_coupling = (float(base_proj_cf), base_tech_cfs)

    def _init_distribution_shapes(self) -> None:
        """Set up non-uniform shaped params: store (kind, low, high, mode) and rewrite the
        LHS bound to (0,1) so the sampler yields a stratified unit draw to inverse-CDF.

        Triangular mode defaults to the scenario's base value (peak at the deterministic case)
        when it lies in [low, high], else the band midpoint.
        """
        for idx, kind in enumerate(self._param_kinds):
            if kind not in ("triangular", "normal", "lognormal"):
                continue
            low, high = self._param_bounds[idx]
            base = _resolve_config_value(self._base_config, self._param_names[idx])
            mode = (
                base
                if (base is not None and low <= base <= high)
                else 0.5 * (low + high)
            )
            self._shaped_params[idx] = (kind, float(low), float(high), float(mode))
            self._param_bounds[idx] = (0.0, 1.0)

    def _apply_distribution_shapes(
        self, overrides: Dict[str, Any], sample_row: np.ndarray
    ) -> Dict[str, Any]:
        """Map each shaped param's unit LHS draw through its inverse-CDF, overwriting the raw
        unit value the static builder placed and recording the shaped value for aggregation.
        """
        if not self._shaped_params:
            return overrides
        for idx, (kind, low, high, mode) in self._shaped_params.items():
            val = _inv_cdf_shaped(float(sample_row[idx]), kind, low, high, mode)
            self._set_dotted(overrides, self._param_names[idx], val)
            sample_row[idx] = val
        return overrides

    def _apply_cf_coupling(self, overrides: Dict[str, Any]) -> Dict[str, Any]:
        """Scale per-tech capacity factors with a swept project.capacity_factor (hybrid).

        Keeps the in-cashflow ±1% reconciliation valid (per-tech Σ cap·cf == project cap·cf)
        by scaling every per-tech CF by the same shock ratio, so the headline CF driver
        actually moves combined-plant production instead of raising. Mirrors the coupled
        override in analytics.portfolio.multi_tech_tornado.
        """
        if self._cf_coupling is None:
            return overrides
        base_proj_cf, base_tech_cfs = self._cf_coupling
        proj = overrides.get("project")
        cf = proj.get("capacity_factor") if isinstance(proj, Mapping) else None
        if cf is None or base_proj_cf == 0:
            return overrides
        ratio = float(cf) / base_proj_cf
        for tech, base_cf in base_tech_cfs.items():
            self._set_dotted(
                overrides,
                f"generation.technologies.{tech}.capacity_factor",
                base_cf * ratio,
            )
        return overrides

    @staticmethod
    def _refuse_native_capex_conflicts(
        cfg: Mapping[str, Any], names: List[str], kinds: List[str]
    ) -> None:
        """Refuse sweeps that every trial of a native-CAPEX scenario would reject.

        A scenario authored with ``capex.input`` (or already resolved to
        ``capex.native_input_applied``) owns its USD CAPEX. On an authored config,
        ``fx.start_lkr_per_usd`` and ``fx_calibrated`` sweeps are supported because
        ``normalize_native_capex`` derives the LKR conversion rate from
        ``fx.start_lkr_per_usd`` (DOM-1645-03). On an already-resolved config
        (``capex.native_input_applied``), FX sweeps would fail every trial with
        stale provenance, so they remain refused before sampling. The ``capex``
        alias, ``capex.usd_total``, ``capex.contingency_pct``, and
        ``capex.input.conversion.rate_lkr_per_usd`` are always refused (#1629,
        DOM-1645-R5-01).
        """
        capex = cfg.get("capex") if isinstance(cfg, Mapping) else None
        if not isinstance(capex, Mapping) or not (
            "input" in capex or "native_input_applied" in capex
        ):
            return
        is_resolved = "native_input_applied" in capex
        blocked = {
            "capex",
            "capex.usd_total",
            "capex.contingency_pct",
            "capex.input.conversion.rate_lkr_per_usd",
        }
        for name, kind in zip(names, kinds, strict=True):
            lowered = name.strip().lower()
            if lowered in blocked:
                raise MonteCarloConfigError(
                    f"monte_carlo parameter {name!r} cannot be swept on a native-CAPEX "
                    "scenario (capex.input): every trial would refuse it. Sweep "
                    "capex.input.amount for CAPEX or fx.start_lkr_per_usd for FX (#1629)."
                )
            if is_resolved and (
                kind == "fx_calibrated" or lowered == "fx.start_lkr_per_usd"
            ):
                raise MonteCarloConfigError(
                    f"monte_carlo parameter {name!r} cannot be swept on an already-resolved "
                    "native-CAPEX scenario (capex.native_input_applied): every trial would "
                    "refuse stale provenance. Start from the authored config (#1629)."
                )

    @staticmethod
    def _refuse_bare_capex_on_full_scenario(
        cfg: Mapping[str, Any], names: Sequence[str]
    ) -> None:
        """Refuse a bare ``capex`` parameter on a scenario that carries a capex section (#1793).

        A parameter named ``capex`` (any case or padding) overrides the whole capex section
        with one number. On a full scenario every trial then refuses it (a cost section that
        is not a mapping, #1767), so the run could only report toy KPIs or fail late. The
        native-CAPEX guard already refuses the name on ``capex.input`` scenarios; this covers
        the USD ones. A config with no capex mapping in any spelling is the minimal smoke
        config, whose toy metric reads ``capex`` directly, so the name stays accepted there.
        """
        if not isinstance(cfg, Mapping):
            return
        if not any(
            isinstance(key, str)
            and key.strip().lower() == "capex"
            and isinstance(value, Mapping)
            for key, value in cfg.items()
        ):
            return
        for name in names:
            if name.strip().lower() == "capex":
                raise MonteCarloConfigError(
                    f"monte_carlo parameter {name!r} is refused before sampling (#1793): it "
                    "overrides the whole capex section with one number, which every trial "
                    "of a full scenario refuses (the #1629 trial-path check). Sweep "
                    "capex.usd_total on a USD scenario, or capex.input.amount on a "
                    "native-CAPEX scenario."
                )

    @staticmethod
    def _extract_breakdown_reconciliation(cfg: Mapping[str, Any]) -> Dict[str, str]:
        """Read and validate each parameter's opt-in ``reconcile_breakdown`` (#1762).

        The declaration is read by the one shared helper the tornado and global SA also
        use (``analytics.sensitivity.engine.declared_breakdown_reconciliation``, #1817);
        an invalid declaration is a :class:`MonteCarloConfigError` here.
        """
        from analytics.sensitivity.engine import declared_breakdown_reconciliation

        try:
            return declared_breakdown_reconciliation(cfg)
        except ValueError as exc:
            raise MonteCarloConfigError(str(exc)) from exc

    def _apply_breakdown_reconciliation(
        self, overrides: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Scale ``capex.breakdown`` pro rata to a sampled ``capex.usd_total`` (#1762).

        Only for a parameter that declared ``reconcile_breakdown: pro_rata``. Each numeric
        breakdown line is multiplied by ``sampled total / base breakdown sum``, so the
        lines sum to the sampled total and the trial path's cross-check holds.
        """
        if "capex.usd_total" not in self._breakdown_reconciliation:
            return overrides
        capex_ov = overrides.get("capex")
        sampled = (
            _finite(capex_ov.get("usd_total"))
            if isinstance(capex_ov, Mapping)
            else None
        )
        if sampled is None:
            return overrides
        from analytics.sensitivity.engine import pro_rata_breakdown

        for key, value in pro_rata_breakdown(self._base_config, sampled).items():
            self._set_dotted(overrides, f"capex.breakdown.{key}", value)
        return overrides

    def _dry_run_capex_resolution(self) -> None:
        """Refuse, before sampling, a sweep whose trials the CAPEX resolution would refuse.

        #1629: a hand-kept list of refused names drifts out of step with the code that
        refuses. Instead, merge the base config with each parameter's low and then its
        high bound, exactly as a trial builds its overrides, and run the trial path's own
        config checks: the strict pre-flight ``run_v14_pipeline`` runs on every trial
        (native CAPEX normalisation, then ``validate_config_for_v14`` for the cashflow and
        debt modules) and the CAPEX resolution (``finance.debt.capex._extract_capex_usd``:
        cost-currency checks, the breakdown reconciliation and the import levies). A bound
        that fails there fails the trials near it, so the run is refused with the
        parameter, the bound and the reason named. It runs no cashflow, so it costs a
        small fraction of one trial.

        When the base config itself does not resolve (a minimal smoke config), there is
        nothing to attribute to a parameter and the dry run stands aside; the trials then
        behave exactly as before. The FX-calibrated driver samples a unit draw, not a
        config value, so it is not dry-run.
        """
        from analytics.evaluation_v14 import deep_merge_config
        from analytics.schema_guard import validate_config_for_v14
        from finance.capex_price_basis import apply_capex_price_basis
        from finance.cashflow_v14_params import (
            refuse_any_setting_written_twice,
            with_overridden_names_replaced,
        )
        from finance.debt_v14 import _extract_capex_usd
        from finance.native_cost_inputs import (
            normalize_native_capex,
            with_native_capex_fx_override_provenance,
        )

        def _check(overrides: Mapping[str, Any]) -> None:
            # As each trial's pipeline run does: a declared capex.price_basis is
            # applied before capex is read (#1899).
            if self._ann_tower_plan is not None:
                from analytics.contracts.ann_c_tower_mc import project_tower_mc_trial

                projected, _ = project_tower_mc_trial(
                    self._base_config, overrides, self._ann_tower_plan
                )
            elif self._ann_joint_plan is not None:
                from analytics.contracts.ann_c_joint_mc import evaluate_joint_mc_trial

                evaluate_joint_mc_trial(
                    self._base_config, overrides, self._ann_joint_plan, -1
                )
                return
            elif self._ann_multi_plan is not None:
                from analytics.contracts.ann_c_multi_mc import project_multi_mc_trial

                _, projected, _ = project_multi_mc_trial(
                    self._base_config, overrides, self._ann_multi_plan
                )
            else:
                projected = with_native_capex_fx_override_provenance(
                    self._base_config,
                    with_overridden_names_replaced(
                        deep_merge_config(self._base_config, overrides), overrides
                    ),
                    overrides,
                )
            cfg = apply_capex_price_basis(normalize_native_capex(projected))
            validate_config_for_v14(
                raw_config=cfg,
                config_path="<monte_carlo dry run>",
                modules=["cashflow", "debt"],
            )
            _extract_capex_usd(cfg)
            refuse_any_setting_written_twice(cfg)

        try:
            _check({})
        except Exception as exc:  # noqa: BLE001 - reported elsewhere, or raised here
            if _is_a_setting_written_twice(exc):
                raise MonteCarloConfigError(
                    f"the scenario is refused before sampling: {exc}"
                ) from exc
            if (
                self._ann_tower_plan is not None
                or self._ann_multi_plan is not None
                or self._ann_joint_plan is not None
            ):
                raise
            return

        for idx, (name, kind) in enumerate(
            zip(self._param_names, self._param_kinds, strict=True)
        ):
            if kind == "fx_calibrated":
                continue
            low, high = self._param_bounds[idx]
            probes: List[Tuple[str, float]] = [("low", low), ("high", high)]
            if kind in ("normal", "lognormal") and high > low:
                base_val = _resolve_config_value(self._base_config, name)
                mode_val = (
                    base_val
                    if (base_val is not None and low <= base_val <= high)
                    else 0.5 * (low + high)
                )
                probes.extend(
                    [
                        ("tail_low", _inv_cdf_shaped(1e-12, kind, low, high, mode_val)),
                        (
                            "tail_high",
                            _inv_cdf_shaped(1.0 - 1e-12, kind, low, high, mode_val),
                        ),
                    ]
                )
            failures: List[str] = []
            for label, value in probes:
                overrides = self._build_overrides_from_sample(
                    np.array([value], dtype=float), [name]
                )
                overrides = self._apply_breakdown_reconciliation(overrides)
                try:
                    _check(overrides)
                except Exception as exc:  # noqa: BLE001 - every refusal is reported
                    failures.append(f"{label} {value:.6g}: {exc}")
            if not failures:
                continue
            hint = ""
            capex = self._base_config.get("capex")
            if isinstance(capex, Mapping):
                if "native_input_applied" in capex and name.startswith("capex.input"):
                    hint = (
                        " This config is already resolved (capex.native_input_applied); "
                        "start the Monte Carlo from the authored config (capex.input)."
                    )
                elif capex.get("derive_from_breakdown") and name == "capex.usd_total":
                    hint = (
                        " The scenario derives CAPEX from capex.breakdown; declare "
                        "reconcile_breakdown: pro_rata on this parameter to scale the "
                        "breakdown with the sampled total."
                    )
            raise MonteCarloConfigError(
                f"monte_carlo.parameters[{idx}].name {name!r}: the trial path refuses "
                f"this sweep, so it is refused before sampling (#1629). "
                + "; ".join(failures)
                + "."
                + hint
            )

    @staticmethod
    def _extract_param_definitions(
        cfg: Mapping[str, Any],
    ) -> Tuple[List[str], List[Tuple[float, float]], List[str], List[str], List[str]]:
        mc = _resolve_mc_section(cfg)
        params = mc.get("parameters", []) or mc.get("params", [])

        # CESSPIT (schema strict): the engine contract is an explicit *list* of
        # ``{name, low, high[, distribution]}`` mappings. A bare mapping (e.g.
        # ``{capacity_factor_std: 0.05, ...}``) is a different, incompatible
        # schema; iterating it would yield string keys and ``p["name"]`` would
        # raise an opaque ``TypeError``. Reject it up-front with a clear message
        # naming the exact field and the expected shape.
        if isinstance(params, Mapping):
            raise MonteCarloConfigError(
                "monte_carlo.parameters must be a LIST of "
                "{name, low, high[, distribution]} mappings, but a mapping "
                f"(dict) was provided with keys {sorted(params)!r}. A dict of "
                "per-parameter scalars is not the engine contract — convert it "
                "to an explicit list of parameter definitions with dotted "
                "config paths as `name` (e.g. "
                "[{name: project.capacity_factor, low: 0.276, high: 0.338}])."
            )

        param_names: List[str] = []
        seen_names: set[str] = set()
        seen_segments: List[Tuple[str, Tuple[str, ...]]] = []
        bounds: List[Tuple[float, float]] = []
        kinds: List[str] = []
        dead_names: List[str] = []
        base_outside: List[str] = []

        for idx, p in enumerate(params):
            if not isinstance(p, Mapping) or "name" not in p:
                raise MonteCarloConfigError(
                    f"monte_carlo.parameters[{idx}] must be a mapping with a "
                    f"'name' key (a dotted config path), got {type(p).__name__}: "
                    f"{p!r}."
                )
            raw_name = p["name"]
            if not isinstance(raw_name, str) or not raw_name.strip():
                raise MonteCarloConfigError(
                    f"monte_carlo.parameters[{idx}].name must be a non-empty string, got {raw_name!r}."
                )
            name = raw_name.strip()
            if name in seen_names:
                raise MonteCarloConfigError(
                    f"monte_carlo.parameters[{idx}].name {name!r} duplicates an earlier parameter."
                )
            segs = tuple(name.split("."))
            if any(not s for s in segs):
                raise MonteCarloConfigError(
                    f"monte_carlo.parameters[{idx}].name {name!r} contains an empty dotted segment."
                )
            for prev_name, prev_segs in seen_segments:
                min_len = min(len(segs), len(prev_segs))
                if segs[:min_len] == prev_segs[:min_len]:
                    raise MonteCarloConfigError(
                        f"monte_carlo.parameters[{idx}].name {name!r} collides on dotted path prefix "
                        f"with earlier parameter {prev_name!r}."
                    )
            seen_names.add(name)
            seen_segments.append((name, segs))
            kind = str(p.get("distribution", p.get("kind", "uniform"))).strip()

            # Market-calibrated FX spot driver: the LHS samples a UNIT uniform [0,1]
            # for this dimension; _apply_fx_calibration maps it through the regime-mixture
            # inverse-CDF (analytics.fx.fx_calibration) to a spot and also injects the
            # data-derived fx.annual_depr. low/high are engine-set (not authored) and the
            # name resolves (fx.start_lkr_per_usd), so the dead-key check does not apply.
            if kind == "fx_calibrated":
                param_names.append(name)
                bounds.append((0.0, 1.0))
                kinds.append(kind)
                continue

            # A declared distribution shape the sampler can't produce must FAIL LOUD, not be
            # silently sampled uniform (the shape was decorative before this guard).
            if kind not in _SUPPORTED_DISTRIBUTIONS:
                raise MonteCarloConfigError(
                    f"monte_carlo.parameters[{idx}].name {name!r}: unsupported distribution "
                    f"{kind!r}. Use one of {sorted(_SUPPORTED_DISTRIBUTIONS)} (or fx_calibrated)."
                )

            # A band is a model input: a missing end is refused, never filled in (ARCH-01).
            low = _declared_bound(p, ("low", "min"), idx, name)
            high = _declared_bound(p, ("high", "max"), idx, name)

            # Bounds must be well-ordered — a transposed/typo'd band is a hard config error.
            if low > high:
                raise MonteCarloConfigError(
                    f"monte_carlo.parameters[{idx}].name {name!r}: low ({low}) > high ({high}) "
                    "— MC bounds must be well-ordered (low <= high)."
                )

            if kind == "lognormal" and (low <= 0.0 or high <= 0.0):
                raise MonteCarloConfigError(
                    f"monte_carlo.parameters[{idx}].name {name!r}: distribution='lognormal' "
                    f"requires strictly positive bounds (0 < low <= high), got [{low}, {high}]."
                )

            if name.endswith("_pct"):
                declared_scale = p.get("scale")
                if declared_scale is not None and declared_scale not in (
                    "decimal",
                    "pct_points",
                ):
                    raise MonteCarloConfigError(
                        f"monte_carlo.parameters[{idx}].name {name!r}: scale must be "
                        f"'decimal' or 'pct_points', got {declared_scale!r}."
                    )
                if name in _UNAMBIGUOUS_PCT_POINTS_PATHS:
                    if declared_scale == "decimal":
                        raise MonteCarloConfigError(
                            f"monte_carlo.parameters[{idx}].name {name!r} uses percentage-points "
                            "(percent per year via _rate_pct), so scale='decimal' is invalid."
                        )
                else:
                    if low <= 1.0 < high:
                        raise MonteCarloConfigError(
                            f"monte_carlo.parameters[{idx}].name {name!r}: *_pct band [{low}, {high}] "
                            "crosses the 1.0 decimal-vs-percentage-points boundary (pct_to_decimal "
                            "treats <=1.0 as decimal 0-100% and >1.0 as percentage points /100, "
                            "creating a non-monotone cliff)."
                        )
                    if (declared_scale == "decimal" or name in _DECIMAL_PCT_PATHS) and (
                        declared_scale != "pct_points" and high > 1.0
                    ):
                        raise MonteCarloConfigError(
                            f"monte_carlo.parameters[{idx}].name {name!r} uses decimal [0, 1] "
                            f"scale, but high={high} > 1.0."
                        )
                    if (
                        declared_scale != "pct_points"
                        and name in _PCT_POINTS_PATHS
                        and 0.0 < high <= 1.0
                    ):
                        raise MonteCarloConfigError(
                            f"monte_carlo.parameters[{idx}].name {name!r} uses percentage-points "
                            f"(0-100) scale, but [{low}, {high}] lies in (0, 1.0] (ambiguous decimal "
                            "fraction; declare scale: 'pct_points' if sub-1% percentage points are intended)."
                        )

            # #1898: an FX depreciation band must cite its source.
            if name in _SOURCED_BAND_PARAMS:
                source = p.get("source")
                if not isinstance(source, str) or not source.strip():
                    raise MonteCarloConfigError(
                        f"monte_carlo.parameters[{idx}].name {name!r}: an FX depreciation "
                        "band must declare a non-empty 'source' naming where its low and "
                        "high come from (#1898). Refusing to sample an unsourced band."
                    )

            # A param name that does not resolve to an EXISTING dotted path in the base
            # config is a likely DEAD lever. Contrary to the toy-fallback story, the
            # sampled override is NOT rejected: _build_overrides_from_sample expands it and
            # _deep_merge_config silently ADDS it as a brand-new config key the v14 pipeline
            # never reads, so full evaluation SUCCEEDS on every trial with REAL KPIs — but
            # the swept value moves NOTHING. The result is a fake-stable, zero-variance risk
            # distribution with toy_fallback_count == 0, which the prior warning mis-described
            # (it claimed trials fall to the toy metric — they do not). We WARN rather than
            # raise because non-dotted ALIASES are an accepted legacy input and DO move
            # outputs; the genuinely dead names are caught downstream by the post-run
            # zero-dispersion check (metadata['degenerate_sweep']) and recorded in
            # metadata['dead_param_names'].
            from analytics.sensitivity.engine import _resolves_in_config

            if not _resolves_in_config(cfg, name):
                dead_names.append(name)
                logger.warning(
                    "monte_carlo.parameters[%d].name %r does not resolve to an existing "
                    "config path; its sampled override may be merged as an UNREAD key, so "
                    "trials succeed with real KPIs but the lever moves nothing -> a possibly "
                    "DEGENERATE (zero-variance) risk distribution. Prefer a valid dotted "
                    "path (e.g. capex.usd_total, project.capacity_factor). The post-run "
                    "degenerate_sweep flag confirms whether dispersion actually collapsed.",
                    idx,
                    name,
                )
            else:
                # Distribution-integrity check: the sampled band SHOULD contain the
                # scenario's own deterministic base, so MC P50 reconciles to the base case.
                # A band that excludes its base (a stale/copy-pasted spread) yields real-
                # looking percentiles that are silently mis-centered. Warn loudly + record
                # in metadata (mirrors dead_param_names); not a hard raise, since an
                # intentionally one-sided downside band (e.g. curtailment_pct base 0.0 in
                # [0.0, 0.13]) legitimately sits at an edge.
                base_val = _resolve_config_value(cfg, name)
                if base_val is not None and not (low <= base_val <= high):
                    base_outside.append(name)
                    logger.warning(
                        "monte_carlo.parameters[%d].name %r deterministic base %.6g is OUTSIDE "
                        "its MC band [%.6g, %.6g]; the sampled distribution does not contain the "
                        "base case, so MC P50 will not reconcile to the deterministic run.",
                        idx,
                        name,
                        base_val,
                        low,
                        high,
                    )

            param_names.append(name)
            bounds.append((low, high))
            kinds.append(kind)

        if not param_names:
            raise MonteCarloConfigError(
                "Monte Carlo config has no parameters "
                "(monte_carlo.parameters is empty)."
            )

        return param_names, bounds, kinds, dead_names, base_outside

    @staticmethod
    def _resolve_sampler(mc_cfg: Any) -> str:
        """Resolve the validated sampler identity ("lhs"|"sobol") from the config block.

        The live selector is ``monte_carlo.sampler``. ``monte_carlo.sampling_method`` is a
        DEPRECATED ALIAS retained for back-compat (#648): historically it was a decorative,
        never-read key, so a scenario setting ``sampling_method: sobol`` silently ran LHS. It
        is now honored — mapped onto ``sampler`` with a ``DeprecationWarning`` — rather than
        removed, per CESSPIT (accept the config surface, fail loud only on genuine conflict)
        and the ask-before-delete directive. Precedence when BOTH are present:

        - identical values -> use it, warn to migrate to ``sampler``;
        - different values -> ``sampler`` wins (the live key is authoritative), warn that the
          alias is being ignored — never silently pick the deprecated one.

        Committed scenarios select the sampler via ``sampler: lhs`` (or rely on the ``lhs``
        default; ``sampling_method`` remains supported as a deprecated alias), so this
        resolution is byte-identical for all of them (guarded by the KPI oracle).
        """
        if not isinstance(mc_cfg, Mapping):
            return "lhs"

        def _norm(raw: Any) -> str:
            value = str(raw).strip().lower()
            if value not in ("lhs", "sobol"):
                raise MonteCarloConfigError(
                    f"monte_carlo.sampler must be 'lhs' or 'sobol', got {value!r}."
                )
            return value

        has_sampler = "sampler" in mc_cfg
        has_alias = "sampling_method" in mc_cfg
        sampler = _norm(mc_cfg.get("sampler", "lhs"))

        if has_alias:
            alias = _norm(mc_cfg.get("sampling_method"))
            if has_sampler and alias != sampler:
                msg = (
                    "monte_carlo.sampling_method is a deprecated alias for "
                    f"monte_carlo.sampler and conflicts with it (alias={alias!r}, "
                    f"sampler={sampler!r}); the live 'sampler' key wins. Remove "
                    "'sampling_method' and set 'sampler' only."
                )
            else:
                # Alias-only (or agreeing) -> honor it so `sampling_method: sobol` no longer
                # silently runs LHS. When sampler is absent the alias becomes the selection.
                msg = (
                    "monte_carlo.sampling_method is a deprecated alias for "
                    "monte_carlo.sampler; rename the key to 'sampler'."
                )
                if not has_sampler:
                    sampler = alias
            # Dual channel: warnings.warn for tooling/pytest, AND logger.warning so a real
            # CLI/pipeline user actually SEES it — Python's default filters suppress
            # library-code DeprecationWarnings outside __main__, so the warnings.warn alone
            # is invisible to the very user setting the dead key (the conflict case worst of
            # all, where their key is being ignored). Mirrors the engine's sobol+CRN caveat.
            warnings.warn(msg, DeprecationWarning, stacklevel=2)
            logger.warning(msg)

        return sampler

    def _draw_samples(self, n_requested: int, record: DrawRecorder) -> np.ndarray:
        """Generate the draws of all trials and apply the declared correlation."""
        if self._sampler == "sobol":
            # Sobol rounds n up to the next power of two (balance is only kept at 2**m); ALL
            # 2**m points are used, so the effective trial count may exceed the request. n is
            # re-derived from the returned sample count below so the loop, aggregator and
            # metadata all agree on the number of trials actually evaluated.
            samples = generate_sobol_samples(
                n_trials=n_requested,
                bounds=self._param_bounds,
                seed=self._seed,
            )
        else:
            samples = generate_lhs_samples(
                n_trials=n_requested,
                bounds=self._param_bounds,
                seed=self._seed,
                # Sampler-level name (#586): the engine-level CRN flag maps onto the
                # sampler's permutation-stream selector (see samplers.py docstring).
                shared_permutation_stream=self._crn,
            )
        record.matrix("generated", self._param_names, samples)

        samples = self._correlate(samples)
        record.matrix("correlated", self._param_names, samples)
        return samples

    def _correlate(self, samples: np.ndarray) -> np.ndarray:
        """Apply the declared correlation; the draws pass unchanged without one."""
        self._correlation_psd_repaired = False
        self._correlation_psd_max_abs_delta = 0.0
        if self._correlation is not None and self._correlation.enabled:
            if self._correlation.matrix is not None:
                mat = np.array(self._correlation.matrix, dtype=float, copy=True)
                _, was_repaired, max_delta, _ = inspect_or_repair_correlation_psd(
                    mat,
                    tol=self._correlation.tol,
                    repair=self._correlation.repair,
                )
                self._correlation_psd_repaired = was_repaired
                self._correlation_psd_max_abs_delta = max_delta
            if self._sampler == "sobol":
                # Correlation-induced rank-reordering (Iman-Conover and the opt-in Gaussian
                # copula alike, #601) preserves each driver's marginal but destroys the JOINT
                # low-discrepancy structure Sobol was chosen for — the balance benefit then
                # only accrues to the marginals. Warn once so an opted-in user is not misled.
                logger.warning(
                    "monte_carlo.sampler='sobol' with an enabled correlation block: "
                    "the '%s' rank-reordering preserves marginals but destroys the joint "
                    "Sobol low-discrepancy structure (the QMC benefit is limited to the "
                    "marginals). Disable correlation to retain the full QMC balance.",
                    self._correlation.method,
                )
            samples = apply_correlation_structure(
                lhs_samples=samples,
                correlation=self._correlation,
                seed=self._seed,
            )
        return samples

    def _trial_inputs(
        self, sample_row: np.ndarray, record: DrawRecorder
    ) -> Dict[str, Any]:
        """Turn one row of draws into the figures the trial runs with.

        ``sample_row`` is updated in place, so the reported inputs are the transformed ones.
        """
        overrides = self._build_overrides_from_sample(sample_row, self._param_names)
        overrides = self._apply_distribution_shapes(overrides, sample_row)
        record.trial("shaped", overrides)
        overrides = self._apply_breakdown_reconciliation(overrides)
        overrides = self._apply_cf_coupling(overrides)
        record.trial("linked", overrides)
        overrides = self._apply_fx_calibration(overrides, sample_row)
        record.trial("exchange_rate", overrides)
        overrides = apply_degradation_if_enabled(
            base_cfg=self._base_config, overrides=overrides
        )
        record.trial("trial_inputs", overrides)
        return overrides

    def repeat_draws(self, *, n_trials: int) -> Dict[str, str]:
        """The digests of the draws that :meth:`run` would record; evaluates no trial."""
        n_req = require_strict_int(n_trials, name="n_trials", minimum=1)
        record = DrawRecorder()
        for row in self._draw_samples(n_req, record):
            self._trial_inputs(row, record)
        return record.as_dict()

    def describe_run(self, *, n_trials: int) -> Dict[str, Any]:
        """The ``run_meta`` block of a run: trials, seed, sampler, parameters and scenario."""
        n_req = require_strict_int(n_trials, name="n_trials", minimum=0)
        described = asdict(self._build_run_meta(n_trials=n_req))
        described["param_names"] = list(described["param_names"])
        return described

    def run(self, *, n_trials: int) -> MonteCarloResult:
        n_requested = require_strict_int(n_trials, name="n_trials", minimum=1)

        record = DrawRecorder()
        samples = self._draw_samples(n_requested, record)

        n = int(samples.shape[0])  # effective trial count (Sobol may round up to 2**m)
        # Refresh the provenance stamp with the EFFECTIVE trial count now that sampling has
        # fixed it (Sobol may round the request up to a power of two) — replacing the
        # config-time n_trials=0 placeholder with a truthful record (#649).
        self._meta = self._build_run_meta(n_trials=n)

        trial_metrics: List[Mapping[str, Any]] = []
        ann_trial_receipts: List[Dict[str, Any]] = []
        evaluation_exception_count = 0
        non_mapping_result_count = 0

        # Fixed-debt covenant-stress: size debt ONCE on the base (financial-close) schedule,
        # then test each trial's CFADS against that committed service (a committed loan cannot
        # shrink when production disappoints), on the covenant's dscr_by_year basis (#1728).
        # Off by default -> no base eval, full results not requested, byte-identical.
        base_debt_result: Mapping[str, Any] = {}
        fixed_dscr_vals: List[float] = []
        stress_unavailable: Optional[str] = None
        first_trial_stress_failure: Optional[str] = None
        committed_schedule = None
        if self._fixed_debt_stress:
            try:
                base_full = evaluate_with_overrides(
                    config_path=None,
                    raw_config=self._base_config,
                    overrides={},
                    return_full_result=True,
                )
            except Exception as exc:
                # Preserve the legacy path. A committed-interest permissive run may
                # still report real trial KPIs, but never stress without a base.
                if not self._committed_interest_stress:
                    raise
                stress_unavailable = f"committed-interest base evaluation failed: {exc}"
                self._fixed_debt_stress_unavailable(stress_unavailable)
                base_full = {}
            if isinstance(base_full, Mapping):
                _bdr: Any = base_full.get("debt_result", {})
                if isinstance(_bdr, Mapping):
                    base_debt_result = _bdr
            if (
                stress_unavailable is None
                and _trial_fixed_debt_min_dscr(base_debt_result, base_debt_result)
                is None
            ):
                stress_unavailable = (
                    "the base case has no complete covenant-year CFADS coverage against "
                    "its committed debt schedule"
                )
                self._fixed_debt_stress_unavailable(stress_unavailable)
            if self._committed_interest_stress and stress_unavailable is None:
                try:
                    if not isinstance(base_full, Mapping):
                        raise ValueError("missing base model evidence")
                    committed_schedule = freeze_committed_model_schedule(base_full)
                    base_cfg = resolved_trial_config(self._base_config, {}, base_full)
                    held = committed_interest_fixed_debt_min_dscr(
                        committed_schedule, base_debt_result, base_full, base_cfg
                    )
                    own = _trial_fixed_debt_min_dscr(base_debt_result, base_debt_result)
                    dscr_tol = committed_base_dscr_tolerance(base_debt_result, base_cfg)
                    if own is None or not math.isclose(
                        held, own, rel_tol=1e-12, abs_tol=dscr_tol
                    ):
                        raise ValueError("committed-interest base identity failed")
                except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
                    stress_unavailable = (
                        f"committed-interest base validation failed: {exc}"
                    )
                    self._fixed_debt_stress_unavailable(stress_unavailable)

        for i in range(n):
            overrides = self._trial_inputs(samples[i], record)

            try:
                if self._ann_tower_plan is not None:
                    from analytics.contracts.ann_c_tower_mc import (
                        bind_tower_mc_trial,
                        project_tower_mc_trial,
                    )
                    from analytics.evaluation_v14 import normalize_kpi_dict

                    projected, binding = project_tower_mc_trial(
                        self._base_config, overrides, self._ann_tower_plan
                    )
                    full = evaluate_with_overrides(
                        raw_config=projected, overrides={}, return_full_result=True
                    )
                    ann_trial_receipts.append(
                        bind_tower_mc_trial(projected, binding, full, i)
                    )
                    raw_kpis = full.get("kpis")
                    if not isinstance(raw_kpis, Mapping):
                        raise ValueError("Missing canonical synthetic MC trial KPIs")
                    out = normalize_kpi_dict(raw_kpis)
                elif self._ann_joint_plan is not None:
                    from analytics.contracts.ann_c_joint_mc import (
                        evaluate_joint_mc_trial,
                    )
                    from analytics.evaluation_v14 import normalize_kpi_dict

                    joint_full, joint_receipt = evaluate_joint_mc_trial(
                        self._base_config, overrides, self._ann_joint_plan, i
                    )
                    ann_trial_receipts.append(joint_receipt)
                    out = normalize_kpi_dict(joint_full["plant_kpis"])
                elif self._ann_multi_plan is not None:
                    from analytics.contracts.ann_c_multi_mc import (
                        evaluate_multi_mc_trial,
                    )
                    from analytics.evaluation_v14 import normalize_kpi_dict

                    multi_full, trial_receipt = evaluate_multi_mc_trial(
                        self._base_config, overrides, self._ann_multi_plan, i
                    )
                    ann_trial_receipts.append(trial_receipt)
                    out = normalize_kpi_dict(multi_full["kpis"])
                else:
                    out = evaluate_with_overrides(
                        config_path=None,
                        raw_config=self._base_config,
                        overrides=overrides,
                        return_full_result=self._fixed_debt_stress,
                    )
                if isinstance(out, Mapping):
                    kpis = out.get("kpis", out)
                    trial_metrics.append(kpis if isinstance(kpis, Mapping) else out)
                else:
                    non_mapping_result_count += 1
                    trial_metrics.append({})
            except Exception as exc:
                evaluation_exception_count += 1
                # MC-9 (#473): fail loud when the scenario has opted out of the fallback —
                # a production run must not silently report fabricated toy KPIs.
                if _is_a_setting_written_twice(exc):
                    raise RuntimeError(f"MC trial {i} is refused: {exc}") from exc
                if not self._allow_toy_fallback:
                    raise RuntimeError(
                        f"MC trial {i} failed full v14 evaluation and "
                        "effective monte_carlo.allow_toy_fallback is false, so the toy-metric fallback "
                        "is disabled (a production run must not report fabricated KPIs). Fix "
                        "the underlying scenario/config error. Toy fallback is permitted only "
                        "outside lender/IC modes with allow_toy_fallback enabled, for smoke "
                        f"runs. Underlying error: {exc}"
                    ) from exc
                # WARNING, not DEBUG: on a production scenario a toy fallback
                # means real evaluation FAILED for this trial; silently swallowing
                # it at DEBUG let an all-failing run report success_rate=100% with
                # fabricated KPIs. aggregate_trials surfaces toy_fallback_count.
                logger.warning(
                    "MC trial %d used toy fallback because full v14 evaluation failed: %s",
                    i,
                    exc,
                )
                trial_metrics.append(_toy_metric_fallback(overrides))
                continue

            # Outside the trial's fail-soft handler, so a missing stress result can never be
            # mistaken for a failed evaluation and turned into a toy trial.
            if self._fixed_debt_stress and stress_unavailable is None:
                _tdr: Any = (
                    out.get("debt_result", {}) if isinstance(out, Mapping) else {}
                )
                if self._committed_interest_stress:
                    try:
                        if committed_schedule is None or not isinstance(out, Mapping):
                            raise ValueError(
                                "missing committed schedule or trial evidence"
                            )
                        evaluated = resolved_trial_config(
                            self._base_config, overrides, out
                        )
                        mfd = committed_interest_fixed_debt_min_dscr(
                            committed_schedule, base_debt_result, out, evaluated
                        )
                    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
                        mfd = None
                        reason = (
                            f"MC trial {i} committed-interest validation failed: {exc}"
                        )
                        if first_trial_stress_failure is None:
                            first_trial_stress_failure = reason
                        if not self._allow_toy_fallback:
                            self._fixed_debt_stress_unavailable(reason)
                        logger.warning(
                            "MC trial %d committed-interest validation failed: %s",
                            i,
                            exc,
                        )
                else:
                    mfd = _trial_fixed_debt_min_dscr(
                        base_debt_result, _tdr if isinstance(_tdr, Mapping) else {}
                    )
                if mfd is not None:
                    fixed_dscr_vals.append(mfd)
                elif not self._allow_toy_fallback:
                    self._fixed_debt_stress_unavailable(
                        f"MC trial {i} does not provide complete covenant-year CFADS "
                        "coverage for the base case's committed debt schedule"
                    )

        # Honor the scenario's monte_carlo reporting config (previously ignored): the
        # requested percentiles drive the aggregator, and var_confidence / cvar_confidence
        # compute downside VaR/CVaR per metric from the raw trial arrays.
        mc_cfg = _resolve_mc_section(self._base_config)
        percentiles = _resolve_percentiles(mc_cfg.get("percentiles"))

        meta: Dict[str, Any] = {
            "seed": self._seed,
            "sampler": self._sampler,
            # CRN is a property of the pseudo-random LHS draw; it is inapplicable to a
            # deterministic Sobol' net, so record null rather than a misleading flag there.
            "common_random_numbers": (self._crn if self._sampler != "sobol" else None),
            "n_trials": n,
            "n_trials_requested": n_requested,
            "n_trials_effective": n,
            "evaluation_exception_count": evaluation_exception_count,
            "non_mapping_result_count": non_mapping_result_count,
            "config_hash": self._meta.config_hash,
            "param_names": list(self._param_names),
            "dead_param_names": list(self._dead_param_names),
            "base_outside_bounds": list(self._base_outside_bounds),
            "correlation_enabled": bool(
                self._correlation and self._correlation.enabled
            ),
            "allow_toy_fallback": self._allow_toy_fallback,
        }
        if self._correlation is not None and self._correlation.enabled:
            meta["correlation_psd_repaired"] = self._correlation_psd_repaired
            meta["correlation_psd_max_abs_delta"] = self._correlation_psd_max_abs_delta
        if self._sampler == "sobol" and n != n_requested:
            # Surface that Sobol rounded the request up to a power of two so a downstream
            # consumer never silently mistakes the effective trial count for the requested one.
            meta["sobol_n_requested"] = n_requested
            meta["sobol_n_used"] = n
        if self._fixed_debt_stress and len(fixed_dscr_vals) != n:
            # Permissive runs only (a lender-posture run raised above): record why there is
            # no stress result instead of leaving the key silently absent (#1728).
            reason = (
                stress_unavailable
                or first_trial_stress_failure
                or "not every trial produced complete covenant-year coverage"
            )
            logger.warning("monte_carlo.fixed_debt_stress is on but %s.", reason)
            meta["fixed_debt_stress"] = {
                "status": "unavailable",
                "reason": reason,
                "n": len(fixed_dscr_vals),
                "n_requested": n,  # legacy effective-count alias
                "requested_trial_count": n_requested,
                "effective_trial_count": n,
                "complete_coverage_count": len(fixed_dscr_vals),
                "breach_denominator_count": None,
            }
        if self._fixed_debt_stress and len(fixed_dscr_vals) == n and n > 0:
            arr = sorted(fixed_dscr_vals)
            cov = self._fixed_debt_covenant

            def _q(p: float) -> float:
                k = (len(arr) - 1) * p
                lo = math.floor(k)
                hi = math.ceil(k)
                return arr[lo] if lo == hi else arr[lo] * (hi - k) + arr[hi] * (k - lo)

            meta["fixed_debt_stress"] = {
                "status": "ok",
                # dscr_by_year: the per-year covenant table, bridge service folded into
                # operating year 1, against the committed debt service and senior fee.
                "basis": "dscr_by_year",
                "covenant": cov,
                # Delegate probability classification to the noise-tolerant covenant SSOT.
                "breach_probability": (
                    None if cov is None else prob_breach(np.asarray(arr, float), cov)
                ),
                "n": len(arr),
                "requested_trial_count": n_requested,
                "effective_trial_count": n,
                "complete_coverage_count": len(arr),
                "breach_denominator_count": None if cov is None else len(arr),
                "percentile_direction": "raw",
                "min_dscr_p10": _q(0.10),  # arch01: P10 label quantile
                "min_dscr_p50": _q(0.50),
                "min_dscr_p90": _q(0.90),  # arch01: P90 label quantile
                "min_dscr_min": arr[0],
                "min_dscr_max": arr[-1],
            }
        if self._committed_interest_stress and "fixed_debt_stress" in meta:
            meta["fixed_debt_stress"].update(
                {
                    "tax_basis": "committed_model_interest",
                    "financing_basis": "model_usd_equivalent_not_authenticated_native",
                    "interest_fx_basis": "trial_operating_year_fx",
                    "equity_return_basis": "trial_resized_not_fixed_financing",
                    "post_maturity_service": "excluded_from_scheduled_covenant_service",
                }
            )
        try:
            decl_var_conf = declared_confidence_level(self._base_config)
        except CovenantDeclarationError as exc:
            raise MonteCarloConfigError(str(exc)) from exc
        var_conf = float(decl_var_conf) if decl_var_conf is not None else 0.0
        raw_cvar_conf = mc_cfg.get("cvar_confidence")
        if raw_cvar_conf is None:
            cvar_conf = 0.0
        else:
            try:
                cvar_conf = require_finite_real(
                    raw_cvar_conf, name="monte_carlo.cvar_confidence"
                )
            except (TypeError, ValueError) as exc:
                raise MonteCarloConfigError(str(exc)) from exc
            if not (0.0 < cvar_conf < 1.0):
                raise MonteCarloConfigError(
                    f"monte_carlo.cvar_confidence must be in (0, 1), got {raw_cvar_conf!r}"
                )
        if var_conf > 0.0:
            meta["var_confidence"] = var_conf
            var_coverage: Dict[str, Any] = {}
            meta["var_cvar"] = _tail_risk(
                trial_metrics, var_conf, coverage=var_coverage
            )
            meta["var_cvar_coverage"] = var_coverage
        if cvar_conf > 0.0 and cvar_conf != var_conf:
            meta["cvar_confidence"] = cvar_conf
            cvar_coverage: Dict[str, Any] = {}
            meta["cvar_at_cvar_confidence"] = _tail_risk(
                trial_metrics, cvar_conf, coverage=cvar_coverage
            )
            meta["cvar_at_cvar_confidence_coverage"] = cvar_coverage
        elif cvar_conf > 0.0:
            meta["cvar_confidence"] = cvar_conf

        kwargs: Dict[str, Any] = dict(
            trial_metrics=trial_metrics,
            base_config=self._base_config,
            param_names=self._param_names,
            samples=samples,
            meta=meta,
        )
        if percentiles is not None:
            kwargs["percentiles"] = percentiles
        result = aggregate_trials(**kwargs)
        self._flag_degenerate_sweep(result)
        # Read-only convergence diagnostic (running mean + CI half-width vs n) so a reader
        # can see whether n_trials sufficed for THIS scenario. Additive metadata only — it
        # never changes n_trials or the reported bands (#590).
        result.metadata["convergence"] = convergence_diagnostic(result.trials or {})
        # Raw P5/P10 correspond to exceedance P95/P90 for higher-is-better metrics;
        # raw P90/P95 are upper tails. Exact binomial rank inversion is an IID reference,
        # not calibrated for this sampler. Wilson breach CI is conditional on defined
        # DSCR; full-population empirical bounds are separate. Additive diagnostic only.
        result.metadata["percentile_ci"] = percentile_ci_diagnostic(
            result.trials or {},
            breach_thresholds=(
                None
                if self._fixed_debt_covenant is None
                else {"dscr_min": self._fixed_debt_covenant}
            ),
        )
        dscr_ci = result.metadata["percentile_ci"].get("dscr_min")
        if isinstance(dscr_ci, dict):
            dscr_ci["dscr_basis"] = "trial_resized_sculpted"
            if "breach_probability_ci" in dscr_ci:
                dscr_ci["breach_basis_note"] = (
                    "Computed on trial-resized (sculpted) dscr_min; for financial-close "
                    "fixed-debt covenant breach probability read "
                    "metadata['fixed_debt_stress']['breach_probability']."
                )
        # Wire the now-truthful provenance stamp onto the result surface (#649): a JSON-safe
        # dict of (n_trials, seed, sampler, common_random_numbers, param_names, config_hash),
        # so a run manifest carries a first-class record of HOW the bands were generated
        # instead of that record living only as a semi-vestigial n_trials=0 placeholder object.
        # param_names is emitted as a list for JSON round-tripping. Additive/read-only —
        # same KPI-neutral contract as the convergence/percentile_ci diagnostics above.
        result.metadata["run_meta"] = self.describe_run(n_trials=n)
        # One digest per step from the raw draws to the trial inputs (#1991 R10), so that
        # analytics.mc.draw_record.check_draws can repeat them. Read-only.
        result.metadata["draws"] = record.as_dict()
        if (
            self._ann_tower_plan is not None
            or self._ann_multi_plan is not None
            or self._ann_joint_plan is not None
        ):
            if len(ann_trial_receipts) != n:
                raise RuntimeError("Incomplete synthetic ANN MC receipt population")
            result.metadata["ann_c_synthetic_trials"] = ann_trial_receipts
            result.metadata["ann_c_synthetic_only"] = True
        return result

    def _fixed_debt_stress_unavailable(self, reason: str) -> None:
        """Fail loud when a lender-posture run cannot produce its fixed-debt stress (#1728).

        The stress is ruled on for lender runs (#962 item 4). A lender-posture run is one
        whose effective ``allow_toy_fallback`` is false: the lender scenarios declare it,
        lender and IC run modes force it, and the capital-risk report forces it. Such a run
        raises rather than report a Monte Carlo with the stress silently missing
        (FRAMEWORK-02). A permissive run records the reason in the metadata instead.
        """
        if not self._allow_toy_fallback:
            raise RuntimeError(
                "monte_carlo.fixed_debt_stress is on for a run with the toy fallback off, "
                f"but the stress cannot be computed: {reason}. Fix the scenario, or turn "
                "the stress off explicitly."
            )

    @staticmethod
    def _flag_degenerate_sweep(result: MonteCarloResult) -> None:
        """Detect (and record) a no-op sweep: a sampled run whose outputs never moved.

        A swept Monte Carlo over more than one real trial that produces ZERO dispersion
        in every canonical metric is degenerate — the sampled lever(s) touched nothing.
        That is the silent symptom of a DEAD param name (a non-resolving dotted path
        merged as an unread config key): real evaluation succeeds on every trial with
        identical KPIs, so toy_fallback_count stays 0 and the percentiles look rock-stable
        while being meaningless. A transient WARNING is not enough — it never reaches the
        result object or any report — so we record ``degenerate_sweep`` (bool) and the
        flat ``zero_variance_metrics`` list in ``result.metadata`` and re-warn loudly.
        """
        real_trials = int(result.iterations) - int(result.failed_iterations)
        flat_metrics: List[str] = []
        any_measured = False
        for metric, values in (result.trials or {}).items():
            vals = [float(v) for v in values if v is not None]
            if len(vals) <= 1:
                continue
            any_measured = True
            arr = np.asarray(vals, dtype=float)
            mean = float(arr.mean())
            std = float(arr.std(ddof=1))
            if std <= 1e-9 * (abs(mean) + 1e-9):
                flat_metrics.append(metric)
        degenerate = bool(
            real_trials > 1
            and any_measured
            and len(flat_metrics)
            == sum(
                1
                for v in (result.trials or {}).values()
                if len([x for x in v if x is not None]) > 1
            )
        )
        result.metadata["degenerate_sweep"] = degenerate
        result.metadata["zero_variance_metrics"] = flat_metrics if degenerate else []
        if degenerate:
            logger.warning(
                "Monte Carlo sweep is DEGENERATE: %d real trials produced ZERO dispersion "
                "in every metric %r — the sampled parameter(s) moved no output (dead key(s): "
                "%r). The percentiles are NOT a real risk distribution.",
                real_trials,
                flat_metrics,
                list(result.metadata.get("dead_param_names", [])),
            )

    @staticmethod
    def _build_overrides_from_sample(
        sample_row: np.ndarray, param_names: Sequence[str]
    ) -> Dict[str, Any]:
        """Build a nested override dict from a flat LHS sample row.

        Dot-notation parameter names (e.g. ``"project.capacity_factor"``) are
        expanded into nested dicts so that ``_deep_merge_config`` in
        ``evaluation_v14`` can correctly merge them into the base scenario
        config.  Flat (non-dotted) names are placed at the top level as
        before.

        Example
        -------
        param_names = ["project.capacity_factor", "Financing_Terms.rates.lkr_nominal"]
        sample_row  = [0.42, 0.075]

        Returns
        -------
        {
            "project": {"capacity_factor": 0.42},
            "Financing_Terms": {"rates": {"lkr_nominal": 0.075}},
        }

        Dolphin Strategy note: this is a self-contained static method fix.
        No shim is required because ``_build_overrides_from_sample`` is a
        private helper with no external callers; the public API
        (``MonteCarloEngine.run`` and ``run_monte_carlo_analysis``) is
        unchanged.  Bug: MC trials all fell back to toy-metric fallback
        because flat keys were never found in the nested config and the
        schema guard raised ValidationError on every trial.
        """
        overrides: Dict[str, Any] = {}
        seen: set[str] = set()
        for raw_name, val in zip(param_names, sample_row.tolist(), strict=True):
            name = str(raw_name).strip()
            if not name or name in seen:
                raise ValueError(
                    f"Duplicate or empty Monte Carlo parameter name in sample override: {raw_name!r}"
                )
            seen.add(name)
            keys = name.split(".")
            if any(not seg for seg in keys):
                raise ValueError(
                    f"Malformed dotted Monte Carlo parameter name: {raw_name!r}"
                )
            if len(keys) == 1:
                if name in overrides:
                    raise ValueError(
                        f"Monte Carlo parameter {name!r} collides with dotted prefix in overrides"
                    )
                overrides[name] = val
            else:
                d = overrides
                for k in keys[:-1]:
                    existing = d.get(k)
                    if existing is None:
                        nxt: Dict[str, Any] = {}
                        d[k] = nxt
                        d = nxt
                    elif isinstance(existing, dict):
                        d = existing
                    else:
                        raise ValueError(
                            f"Monte Carlo parameter {name!r} collides with scalar prefix {k!r}"
                        )
                if keys[-1] in d:
                    raise ValueError(
                        f"Monte Carlo parameter {name!r} collides with existing override key {keys[-1]!r}"
                    )
                d[keys[-1]] = val
        return overrides


def run_monte_carlo_analysis(
    *,
    base_config: Mapping[str, Any],
    n_trials: int,
    seed: Optional[int] = None,
    common_random_numbers: bool = True,
    correlation: Optional[CorrelationSpec] = None,
    ann_tower_plan: SyntheticTowerMcPlan | None = None,
    ann_multi_plan: SyntheticMultiMcPlan | None = None,
    ann_joint_plan: SyntheticJointMcPlan | None = None,
) -> MonteCarloResult:
    """Stable functional entrypoint for the canonical MC engine."""
    n_req = require_strict_int(n_trials, name="n_trials", minimum=1)
    engine = MonteCarloEngine(
        base_config=base_config,
        seed=seed,
        common_random_numbers=common_random_numbers,
        correlation=correlation,
        ann_tower_plan=ann_tower_plan,
        ann_multi_plan=ann_multi_plan,
        ann_joint_plan=ann_joint_plan,
    )
    return engine.run(n_trials=n_req)
