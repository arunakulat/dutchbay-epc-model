"""
analytics.sensitivity.engine

Canonical orchestration hub for deterministic sensitivity analysis (v14+).
GWTF/CASPER compliant:
- No CLI code here
- No direct pipeline imports outside evaluation gateway
- All scenario evaluation flows through analytics.evaluation_v14.evaluate_with_overrides()

Responsibilities:
- Load/accept base scenario config (dict-like)
- Build parameter sweep plan (one-way + optional multi-metric)
- Evaluate each override scenario
- Assemble SensitivitySuite / MultiMetricSensitivitySuite-compatible payloads
- Optionally enrich with tail risk snapshots (via analytics.sensitivity.tail_risk)

Public API (keep stable):
- run_sensitivity_analysis(...)
- build_one_way_sensitivity_suite(...)
"""

from __future__ import annotations

import copy
import logging
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Sequence, TypeGuard

# Contracts: use your canonical contracts_v14 surfaces.
from analytics.contracts_v14 import (
    ParameterRangeConfig,
    SensitivitySuite,
    TornadoResult,
)
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.mc.covenant import resolve_mc_section

# Adapter layer for contract compatibility
from analytics.sensitivity.adapters import (
    engine_to_sensitivity_suite,
    engine_to_tornado_result,
    iter_param_cases_from_contract,
)
from analytics.sensitivity.tail_risk import (
    TailRiskConfig,
    enrich_suite_with_tail_risk,
)

logger = logging.getLogger(__name__)


def _resolves_in_config(cfg: Mapping[str, Any], dotted_key: str) -> bool:
    """True if a dotted override key resolves to an existing value in ``cfg``."""
    node: Any = cfg
    for part in dotted_key.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return False
        node = node[part]
    return True


#: The project capacity factor, which a per-technology scenario must keep in step with its
#: technologies' own capacity factors.
_PROJECT_CAPACITY_FACTOR = "project.capacity_factor"
_CAPEX_USD_TOTAL = "capex.usd_total"


def _number(value: Any) -> TypeGuard[float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def coupled_technology_capacity_factors(
    base_cfg: Mapping[str, Any],
) -> Dict[str, float]:
    """The per-technology capacity factors the year-1 capacity reconciliation counts.

    One helper for every caller that shocks ``project.capacity_factor`` (#1817): the
    tornado and global SA (:func:`coherent_overrides`) and the Monte Carlo engine. It
    counts exactly what ``finance.cashflow_v14_production.resolve_tech_generation_specs``
    counts: a block that is not a storage type and declares both ``capacity_mw`` and
    ``capacity_factor``, its capacity factor read with ``float`` (so a numeric string
    counts, as it does there). A value ``float`` cannot read is left out here; the
    pipeline refuses that scenario on its own.
    """
    generation = base_cfg.get("generation")
    techs = generation.get("technologies") if isinstance(generation, Mapping) else None
    if not isinstance(techs, Mapping):
        return {}
    # The reconciliation's own storage test, imported here rather than at module scope:
    # the evaluation gateway is this module's only module-level route into the engine
    # (tests/lint/test_no_direct_finance_pipeline_imports.py).
    from finance.tech_types import is_storage_type

    counted: Dict[str, float] = {}
    for name, block in techs.items():
        if not isinstance(block, Mapping) or is_storage_type(block.get("type")):
            continue
        cap, cf = block.get("capacity_mw"), block.get("capacity_factor")
        if cap is None or cf is None:
            continue
        try:
            float(cap)
            counted[str(name)] = float(cf)
        except (TypeError, ValueError):
            continue
    return counted


def declared_breakdown_reconciliation(cfg: Mapping[str, Any]) -> Dict[str, str]:
    """Read and validate each ``monte_carlo.parameters`` entry's ``reconcile_breakdown``.

    On a ``capex.derive_from_breakdown`` scenario the trial path cross-checks
    ``capex.usd_total`` against the sum of ``capex.breakdown`` and refuses a >0.5%
    mismatch, so a plain ``capex.usd_total`` shock fails. Declaring
    ``reconcile_breakdown: pro_rata`` on that parameter scales every numeric breakdown line
    by the same factor as the shocked total: a uniform overrun or underrun across the line
    items (#1762). The Monte Carlo engine, the tornado and the global SA all read the one
    declaration (#1817). It is explicit (CCCDIR): nothing is reconciled unless the scenario
    asks, and the key is refused anywhere it would not mean exactly that.

    Returns:
        ``{parameter name: mode}`` for each declaring parameter (only
        ``{"capex.usd_total": "pro_rata"}`` is valid).

    Raises:
        ValueError: An unknown mode, a parameter other than ``capex.usd_total``, a scenario
            without ``capex.derive_from_breakdown`` and a ``capex.breakdown`` mapping, a QRA
            contingency, or a breakdown that does not sum to a positive total.
    """
    mc = resolve_mc_section(cfg)
    params = (mc.get("parameters", []) or mc.get("params", [])) if mc else []
    out: Dict[str, str] = {}
    for idx, p in enumerate(params if isinstance(params, list) else []):
        if not isinstance(p, Mapping) or "reconcile_breakdown" not in p:
            continue
        name = str(p.get("name"))
        mode = str(p["reconcile_breakdown"]).strip().lower()
        where = f"monte_carlo.parameters[{idx}].name {name!r}"
        if mode != "pro_rata":
            raise ValueError(
                f"{where}: reconcile_breakdown must be 'pro_rata', got "
                f"{p['reconcile_breakdown']!r}."
            )
        if name != "capex.usd_total":
            raise ValueError(
                f"{where}: reconcile_breakdown applies to capex.usd_total only."
            )
        capex = cfg.get("capex")
        breakdown = capex.get("breakdown") if isinstance(capex, Mapping) else None
        if not (
            isinstance(capex, Mapping)
            and capex.get("derive_from_breakdown")
            and isinstance(breakdown, Mapping)
        ):
            raise ValueError(
                f"{where}: reconcile_breakdown needs capex.derive_from_breakdown and "
                "a capex.breakdown mapping in the scenario."
            )
        from analytics.cost.contingency import contingency_is_qra

        if contingency_is_qra(capex):
            raise ValueError(
                f"{where}: reconcile_breakdown is not defined for a QRA contingency "
                "(the QRA recomputes the total and ignores capex.usd_total)."
            )
        if not sum(_breakdown_lines(breakdown).values()) > 0.0:
            raise ValueError(
                f"{where}: capex.breakdown must sum to a positive total to be "
                "scaled pro rata."
            )
        out[name] = mode
    return out


def _breakdown_lines(breakdown: Mapping[str, Any]) -> Dict[str, float]:
    return {str(k): float(v) for k, v in breakdown.items() if _number(v)}


def pro_rata_breakdown(base_cfg: Mapping[str, Any], total: float) -> Dict[str, float]:
    """Every numeric ``capex.breakdown`` line scaled so the lines sum to ``total``.

    The scaling of a declared ``reconcile_breakdown: pro_rata`` (#1762), shared by the
    Monte Carlo engine, the tornado and the global SA (#1817). The caller has validated
    the declaration with :func:`declared_breakdown_reconciliation`.
    """
    lines = _breakdown_lines(base_cfg["capex"]["breakdown"])
    factor = float(total) / sum(lines.values())
    return {name: value * factor for name, value in lines.items()}


def coherent_overrides(
    base_cfg: Mapping[str, Any], overrides: Mapping[str, Any]
) -> Dict[str, Any]:
    """Return ``overrides`` plus the shocks that keep the scenario coherent.

    Two couplings, each following the scenario's own inputs:

    - **Per-technology capacity factors (#1787).** A scenario that declares
      ``generation.technologies`` models its output per technology, and the pipeline
      requires the technologies' capacity-weighted capacity factor to reconcile with
      ``project.capacity_mw * project.capacity_factor`` within 1%
      (``finance/cashflow_v14_production.py``). A shock on ``project.capacity_factor``
      also scales the capacity factor of every technology the reconciliation counts
      (:func:`coupled_technology_capacity_factors`) by the same ratio, so the check holds
      at every shocked point.
    - **A declared CAPEX breakdown reconciliation (#1817).** When the scenario's
      ``monte_carlo.parameters`` declare ``reconcile_breakdown: pro_rata`` on
      ``capex.usd_total``, a shock on ``capex.usd_total`` also scales every numeric
      ``capex.breakdown`` line pro rata (:func:`pro_rata_breakdown`), as the Monte Carlo
      engine does. Without the declaration the shock passes unchanged, and the trial
      path refuses it as before.

    Any other override, and a scenario with neither coupling, pass unchanged.

    Raises:
        ValueError: The base project capacity factor is missing or not positive while a
            technology must be scaled; a technology or breakdown line name holds a ".";
            the overrides already set a value the coupling would set; or the
            ``reconcile_breakdown`` declaration is invalid.
    """
    out = dict(overrides)
    if _PROJECT_CAPACITY_FACTOR in overrides:
        counted = coupled_technology_capacity_factors(base_cfg)
        if counted:
            project = base_cfg.get("project")
            raw_base = (
                project.get("capacity_factor") if isinstance(project, Mapping) else None
            )
            try:
                base = float(raw_base) if raw_base is not None else 0.0
            except (TypeError, ValueError):
                base = 0.0
            if not base > 0.0:
                raise ValueError(
                    "a project.capacity_factor shock on a scenario with "
                    "generation.technologies needs a positive base "
                    f"project.capacity_factor, not {raw_base!r}"
                )
            ratio = float(overrides[_PROJECT_CAPACITY_FACTOR]) / base
            for name, tech_cf in counted.items():
                _set_coupled(
                    out,
                    overrides,
                    name,
                    f"generation.technologies.{name}.capacity_factor",
                    tech_cf * ratio,
                    what="a technology",
                )
    if _CAPEX_USD_TOTAL in overrides and _CAPEX_USD_TOTAL in (
        declared_breakdown_reconciliation(base_cfg)
    ):
        lines = pro_rata_breakdown(base_cfg, float(overrides[_CAPEX_USD_TOTAL]))
        for name, value in lines.items():
            _set_coupled(
                out,
                overrides,
                name,
                f"capex.breakdown.{name}",
                value,
                what="a capex.breakdown line",
            )
    return out


def _set_coupled(
    out: Dict[str, Any],
    overrides: Mapping[str, Any],
    name: str,
    key: str,
    value: float,
    *,
    what: str,
) -> None:
    if "." in name:
        raise ValueError(
            f"{key}: {what} name with a '.' cannot be shocked by a dotted override"
        )
    if key in overrides:
        raise ValueError(
            f"{key} is overridden directly and through a coupled shock; shock one of them"
        )
    out[key] = value


def no_effect_reason(
    variable_name: str,
    values: Sequence[Any],
    base_kpis: Mapping[str, Any],
    case_kpis: Sequence[Mapping[str, Any]],
) -> str | None:
    """Say why a sweep of ``variable_name`` tested nothing, or ``None`` when it did.

    A sweep tests nothing when every swept value is the same (a percentage range around
    zero), or when no figure at all moves at any swept value: the scenario does not use the
    field, or a limit elsewhere decides the result. Shown as a zero effect, either would
    read as a finding (#2690). A field that moves some figure but not the chosen metric has
    been tested, and its zero is a real result.
    """
    if len(set(values)) <= 1:
        return (
            f"every swept value of {variable_name} is the same ({values[0]!r}), so the "
            "sweep tests nothing; a percentage range around zero needs absolute low and "
            "high values instead"
        )

    def _same(a: Any, b: Any) -> bool:
        return bool(a == b) or (a != a and b != b)

    for kpis in case_kpis:
        if set(kpis) != set(base_kpis) or not all(
            _same(kpis[key], base_kpis[key]) for key in base_kpis
        ):
            return None
    return (
        f"changing {variable_name} moves no figure in this scenario: the scenario does not "
        "use the field, or a limit elsewhere decides the result"
    )


@dataclass(frozen=True)
class SensitivityRunConfig:
    """
    Execution knobs for the engine.
    Keep these small and deterministic.
    """

    explain: bool = False
    strict: bool = True
    attach_trial_metadata: bool = True
    enrich_tail_risk: bool = False
    tail_risk: TailRiskConfig = TailRiskConfig()


# Module-level singleton: the default run config is built once at import time and
# shared read-only (SensitivityRunConfig is frozen), which is behaviour-identical
# to the old `run_cfg=SensitivityRunConfig()` argument default but B008-compliant
# (#753). Reused by every function in this module that defaults run_cfg.
_DEFAULT_SENSITIVITY_RUN_CONFIG = SensitivityRunConfig()


def _deepcopy_cfg(cfg: Mapping[str, Any]) -> Dict[str, Any]:
    # Keep config immutable for callers
    return copy.deepcopy(dict(cfg))


def _extract_scalar_metric(kpis: Mapping[str, Any], metric_key: str) -> float:
    v = kpis.get(metric_key, None)
    if v is None:
        raise KeyError(f"Missing KPI '{metric_key}' in evaluation output.")
    try:
        return float(v)
    except Exception as e:
        raise TypeError(f"KPI '{metric_key}' is not numeric: {v!r}") from e


def _read_sweep_metric(kpis: Mapping[str, Any], metric_key: str, *, case: str) -> float:
    """Read the swept metric off one evaluation, returning ``nan`` when it is undefined.

    ``evaluate_with_overrides`` returns the KPI surface through
    :func:`analytics.evaluation_v14.normalize_kpi_dict`, which drops any entry
    ``float()`` refuses. The pipeline sets ``equity_irr`` to ``None`` on purpose when no
    rate solves the equity cashflows (#1436), so such a point arrives with no key at all,
    and :func:`_extract_scalar_metric` raised ``KeyError``: one undefined point killed the
    whole tornado, and with it the web ``/analysis`` job (#1457). A sweep records that
    point as ``nan`` instead, the treatment ``optimization_v14._read_kpi`` gives the
    optimiser (#782). It never substitutes 0.0, which would read as break-even.

    It sees only the absent-key path (a ``None`` that ``normalize_kpi_dict`` dropped),
    plus a non-finite value. Since #1494 an unsolvable ``project_irr`` takes that path
    too. It cannot see a 0.0 the KPI surface still substitutes upstream: the
    ``project_npv`` stable-surface default in ``analytics/core/metrics.py`` and the
    ``equity_irr`` sentinel for a run with no equity-distribution result. Such a point
    arrives as 0.0 and is recorded as defined.

    A missing key is also what a mistyped ``metric_key`` looks like, hence the warning
    naming the metric and the case. ``_extract_scalar_metric`` keeps raising for the
    interaction grid, whose base and marginal cells must fail loud.
    """
    raw = kpis.get(metric_key)
    try:
        value = math.nan if raw is None else float(raw)
    except (TypeError, ValueError):
        value = math.nan
    if not math.isfinite(value):
        logger.warning(
            "sensitivity metric %r is undefined at %s (got %r); recording it as NaN.",
            metric_key,
            case,
            raw,
        )
        return math.nan
    return value


def _describe_case(label: str, overrides: Mapping[str, Any]) -> str:
    """``'CAPEX=low (capex.usd_total=135000000.0)'``: the driver, and the value it took."""
    settings = ", ".join(f"{key}={value!r}" for key, value in overrides.items())
    return f"{label} ({settings})" if settings else label


def _flag_undefined_metric(
    suite: SensitivitySuite,
    metric_key: str,
    *,
    undefined_base: bool,
    undefined_cases: Sequence[Sequence[str]],
    n_evaluations: int,
    strict: bool,
) -> SensitivitySuite:
    """Disclose where the metric arrived undefined; refuse when it never was defined.

    ``undefined_cases`` holds, per tornado in ``suite.tornado_results`` order, the case
    labels whose evaluation returned no value. Each such tornado carries them as
    ``metadata['undefined_cases']``; the suite carries ``undefined_base``,
    ``undefined_points`` (evaluations, the base included) and ``undefined_drivers``
    (bars whose swing is undefined because a low or high case was). An undefined base
    leaves ``base_metric`` as ``nan`` rather than a flat or zero bar.

    The counts cover only the absent-key path :func:`_read_sweep_metric` sees, which
    includes an unsolvable ``project_irr`` since #1494. A 0.0 the KPI surface still
    substitutes (the ``project_npv`` default and the no-waterfall ``equity_irr``
    sentinel in ``analytics/core/metrics.py``) counts as defined, so
    ``undefined_points == 0`` does not show that every point solved.

    When no evaluation at all defined the metric there is no tornado to draw, and the
    likeliest cause is a mistyped key, so strict mode raises ``ValueError``.
    """
    n_undefined = int(undefined_base) + sum(len(labels) for labels in undefined_cases)
    if strict and suite.tornado_results and n_undefined == n_evaluations:
        raise ValueError(
            f"sensitivity metric '{metric_key}' is undefined at every one of "
            f"{n_evaluations} evaluations; the key may be mistyped, or the metric has no "
            "value anywhere in this scenario's sweep"
        )
    for tornado, labels in zip(suite.tornado_results, undefined_cases, strict=True):
        if labels:
            tornado.metadata["undefined_cases"] = list(labels)
    # A bar that was not computed (#1817) is disclosed as such, not as undefined.
    undefined_drivers = [
        t.metric_name
        for t in suite.tornado_results
        if not math.isfinite(t.impact_abs) and "not_computed" not in t.metadata
    ]
    suite.metadata["undefined_base"] = undefined_base
    suite.metadata["undefined_points"] = n_undefined
    suite.metadata["undefined_drivers"] = undefined_drivers
    if n_undefined:
        logger.warning(
            "sensitivity metric '%s' is undefined at %d of %d evaluations (base %s); "
            "%d driver bar(s) have an undefined swing: %s",
            metric_key,
            n_undefined,
            n_evaluations,
            "undefined" if undefined_base else "defined",
            len(undefined_drivers),
            undefined_drivers,
        )
    return suite


def _coerce_kpis(out: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the KPI mapping from an evaluation result.

    ``evaluate_with_overrides`` returns either a flat KPI dict or a wrapper dict
    carrying a nested ``"kpis"`` mapping. Normalise to a single ``Mapping`` so
    downstream metric extraction is statically typed (not ``float | Any``).
    """
    inner = out.get("kpis")
    if isinstance(inner, Mapping):
        return inner
    return out


# DSCR/LLCR/PLCR are covenant-pinned under dual_dscr (target-DSCR) debt sizing: the
# debt quantum is sized to hold the min ratio AT the covenant target, so a CAPEX/OPEX/
# CF/tariff/tenor shock that would move the ratio is absorbed into the debt amount and
# every tornado bar comes back ~0. A lender reading an all-zero DSCR tornado must be
# told it is *structurally* flat (sweep gearing/balloon instead), not that the project
# is risk-free. The _resolves_in_config guard only catches non-resolving KEYS; this
# catches a resolving metric that simply cannot move.
_COVENANT_METRIC_TOKENS = ("dscr", "llcr", "plcr")
_FLAT_IMPACT_TOL = 1e-9


def _flag_degenerate_metric(
    suite: SensitivitySuite, metric_key: str
) -> SensitivitySuite:
    """Stamp ``metadata['flat_metric']`` and warn when a metric's whole tornado is flat.

    Sets ``flat_metric`` True only when there is at least one defined bar and every
    defined bar's ``|impact_abs|`` is within ``_FLAT_IMPACT_TOL`` of zero; otherwise
    False. Bars whose swing is undefined (``nan``) are left out of the judgement. When flat,
    adds a ``flat_metric_reason`` (covenant-pinned wording for DSCR-family metrics) and
    logs a loud warning. ``SensitivitySuite.metadata`` is a mutable dict on a frozen
    dataclass, so it is updated in place and the same suite returned.
    """
    # An undefined bar (#1457) is neither flat nor moving; judge only the defined ones.
    impacts = [abs(t.impact_abs) for t in suite.tornado_results]
    defined = [impact for impact in impacts if math.isfinite(impact)]
    max_impact = max(defined, default=0.0)
    is_flat = bool(defined) and max_impact <= _FLAT_IMPACT_TOL
    suite.metadata["flat_metric"] = is_flat
    if is_flat:
        covenant = any(tok in metric_key.lower() for tok in _COVENANT_METRIC_TOKENS)
        reason = (
            "covenant-pinned: debt is sized to the DSCR target under dual_dscr, so this "
            "ratio is structurally invariant to the swept drivers — sweep a "
            "covenant-relevant lever (gearing, balloon) instead"
            if covenant
            else "every driver bar is ~0 impact; the metric does not move under these sweeps"
        )
        suite.metadata["flat_metric_reason"] = reason
        logger.warning(
            "sensitivity metric '%s' is structurally FLAT (max |impact|=%.2e across "
            "%d driver(s)): %s",
            metric_key,
            max_impact,
            len(defined),
            reason,
        )
    return suite


def _uncomputed(cases: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The same cases with no value: a bar shown as not computed, never as zero."""
    return [
        {"label": c["label"], "overrides": dict(c["overrides"]), "value": math.nan}
        for c in cases
    ]


def build_one_way_sensitivity_suite(
    *,
    base_config: Mapping[str, Any],
    base_config_path: str = "<in-memory>",
    parameter: ParameterRangeConfig,
    metric_key: str,
    run_cfg: SensitivityRunConfig = _DEFAULT_SENSITIVITY_RUN_CONFIG,
) -> SensitivitySuite:
    """
    Build a one-way SensitivitySuite for a single parameter and a single metric.

    Now uses adapter layer to ensure compatibility with contracts_v14.py.
    """
    base_cfg = _deepcopy_cfg(base_config)

    # Validate the parameter resolves to an EXISTING config path. Otherwise the override
    # creates a new, unused key and the sweep silently produces a FLAT/zero tornado bar —
    # which misleads a lender's sensitivity read (audit R1: 'opex_annual', bare
    # 'capacity_factor' etc. produced 0.0 impact silently). Fail loud in strict mode.
    if not _resolves_in_config(base_cfg, parameter.variable_name):
        message = (
            f"sensitivity parameter '{parameter.variable_name}' does not resolve to an "
            "existing config path; its sweep would be a silent flat bar. Use a valid "
            "dotted path (e.g. project.capacity_factor, capex.usd_total, tariff.lkr_per_kwh)."
        )
        if run_cfg.strict:
            raise ValueError(message)
        logger.warning(message)

    # Base case evaluation
    base_out = evaluate_with_overrides(
        config_path=None,
        raw_config=base_cfg,
        overrides={},
    )
    base_kpis = _coerce_kpis(base_out)
    base_value = _read_sweep_metric(base_kpis, metric_key, case="the base case")

    # Sweep cases using adapter
    cases: List[Dict[str, Any]] = []
    swept: List[Any] = []
    swept_kpis: List[Mapping[str, Any]] = []
    undefined_labels: List[str] = []
    for label, contract_overrides in iter_param_cases_from_contract(parameter):
        override_dict = coherent_overrides(base_cfg, contract_overrides)
        out = evaluate_with_overrides(
            config_path=None,
            raw_config=base_cfg,
            overrides=override_dict,
        )
        kpis = _coerce_kpis(out)
        swept.append(contract_overrides[parameter.variable_name])
        swept_kpis.append(kpis)
        val = _read_sweep_metric(
            kpis, metric_key, case=_describe_case(label, override_dict)
        )
        if math.isnan(val):
            undefined_labels.append(label)

        record: Dict[str, Any] = {
            "label": label,
            "overrides": dict(override_dict),
            "value": val,
        }
        if run_cfg.attach_trial_metadata:
            record["metadata"] = {
                "kpis": dict(kpis),
            }
        cases.append(record)

    # An undefined point has its own disclosure below, which this must not replace.
    no_effect = (
        None
        if undefined_labels
        else no_effect_reason(
            parameter.variable_name, swept, swept_kpis[0], swept_kpis[1:]
        )
    )
    if no_effect is not None:
        cases = _uncomputed(cases)

    # Convert to TornadoResult using adapter
    tornado = engine_to_tornado_result(
        parameter=parameter,
        metric_key=metric_key,
        base_value=base_value,
        cases=cases,
    )
    if no_effect is not None:
        tornado.metadata["not_computed"] = no_effect

    # Convert to SensitivitySuite using adapter
    suite = engine_to_sensitivity_suite(
        base_config_path=base_config_path,
        metric_key=metric_key,
        tornado_results=[tornado],
        base_kpis=dict(base_kpis),
    )

    if run_cfg.enrich_tail_risk:
        # SensitivitySuite already carries .metadata, so the enricher applies
        # directly (the prior "may need adjustment" TODO was stale — the contract
        # matches). Opting in now actually enriches instead of silently no-op'ing.
        suite = enrich_suite_with_tail_risk(
            suite=suite, base_config=base_cfg, run_cfg=run_cfg.tail_risk
        )

    suite = _flag_undefined_metric(
        suite,
        metric_key,
        undefined_base=math.isnan(base_value),
        undefined_cases=[undefined_labels],
        n_evaluations=1 + len(cases),
        strict=run_cfg.strict,
    )
    return _flag_degenerate_metric(suite, metric_key)


def run_sensitivity_analysis(
    *,
    base_config: Mapping[str, Any],
    base_config_path: str = "<in-memory>",
    parameters: Sequence[ParameterRangeConfig],
    metric_keys: Sequence[str],
    run_cfg: SensitivityRunConfig = _DEFAULT_SENSITIVITY_RUN_CONFIG,
) -> SensitivitySuite:
    """
    Multi-parameter, multi-metric orchestration.

    NOTE: Currently returns SensitivitySuite (not MultiMetricSensitivitySuite)
    because contracts_v14.py doesn't define MultiMetricSensitivitySuite.

    For multi-metric analysis, we'll build multiple TornadoResults and
    return them in a single SensitivitySuite.
    """
    if isinstance(metric_keys, str) or len(metric_keys) != 1:
        raise ValueError(
            "run_sensitivity_analysis returns a single-metric SensitivitySuite and "
            f"requires metric_keys to contain exactly 1 metric name; got {metric_keys!r}."
        )
    primary_metric = str(metric_keys[0]).strip()
    if not primary_metric:
        raise ValueError("metric_keys[0] must be a non-empty metric name.")

    base_cfg = _deepcopy_cfg(base_config)

    # base eval once
    base_out = evaluate_with_overrides(
        config_path=None,
        raw_config=base_cfg,
        overrides={},
    )
    base_kpis = _coerce_kpis(base_out)

    tornado_results: List[TornadoResult] = []

    # For each parameter, build a tornado result for the single requested metric
    base_value = _read_sweep_metric(base_kpis, primary_metric, case="the base case")
    undefined_cases: List[List[str]] = []
    not_computed_drivers: Dict[str, str] = {}
    n_evaluations = 1
    # The refusals a single driver may raise (#1817), imported here because the
    # evaluation gateway is this module's only module-level route into the pipeline.
    from analytics.pipeline_v14_enhanced import (
        PipelineConfigError,
        PipelineValidationError,
    )

    refusals = (PipelineValidationError, PipelineConfigError, ValueError)

    for p in parameters:
        # Reject parameters that don't resolve to a real config path (else a silent flat
        # tornado bar; audit R1). Same contract as build_one_way_sensitivity_suite.
        if not _resolves_in_config(base_cfg, p.variable_name):
            message = (
                f"sensitivity parameter '{p.variable_name}' does not resolve to an "
                "existing config path; its sweep would be a silent flat bar."
            )
            if run_cfg.strict:
                raise ValueError(message)
            logger.warning(message)
        cases: List[Dict[str, Any]] = []
        undefined_labels: List[str] = []
        not_computed: str | None = None
        swept_kpis: List[Mapping[str, Any]] = []
        planned = list(iter_param_cases_from_contract(p))
        try:
            for label, contract_overrides in planned:
                overrides = coherent_overrides(base_cfg, contract_overrides)
                out = evaluate_with_overrides(
                    config_path=None,
                    raw_config=base_cfg,
                    overrides=overrides,
                )
                kpis = _coerce_kpis(out)
                swept_kpis.append(kpis)
                val = _read_sweep_metric(
                    kpis, primary_metric, case=_describe_case(label, overrides)
                )
                n_evaluations += 1
                if math.isnan(val):
                    undefined_labels.append(label)

                record: Dict[str, Any] = {
                    "label": label,
                    "overrides": dict(overrides),
                    "value": val,
                }
                if run_cfg.attach_trial_metadata:
                    record["metadata"] = {"kpis": dict(kpis)}
                cases.append(record)
            if not undefined_labels:  # an undefined point has its own disclosure
                not_computed = no_effect_reason(
                    p.variable_name,
                    [ov[p.variable_name] for _, ov in planned],
                    swept_kpis[0],
                    swept_kpis[1:],
                )
            if not_computed is not None:
                cases = _uncomputed(cases)
        except refusals as exc:
            # #1817: a driver the trial path refuses (e.g. a CAPEX shock on a breakdown
            # scenario with no reconcile_breakdown declaration) is reported "not
            # computed" with its reason, and the other bars still render. Every point
            # of the bar is left undefined, never a partial or zero swing. Only a
            # refusal is caught: a config or pipeline validation error, or a
            # ValueError from the coupling. Any other exception is a fault and raises.
            not_computed = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "sensitivity driver %r not computed: %s", p.variable_name, not_computed
            )
            cases = _uncomputed(
                [{"label": label, "overrides": ov} for label, ov in planned]
            )
            undefined_labels = []

        tornado = engine_to_tornado_result(
            parameter=p,
            metric_key=primary_metric,
            base_value=base_value,
            cases=cases,
        )
        if not_computed is not None:
            tornado.metadata["not_computed"] = not_computed
            not_computed_drivers[p.variable_name] = not_computed
        tornado_results.append(tornado)
        undefined_cases.append(undefined_labels)

    suite = engine_to_sensitivity_suite(
        base_config_path=base_config_path,
        metric_key=primary_metric,
        tornado_results=tornado_results,
        base_kpis=dict(base_kpis),
    )

    if run_cfg.enrich_tail_risk:
        # SensitivitySuite carries .metadata; the enricher applies directly.
        suite = enrich_suite_with_tail_risk(
            suite=suite, base_config=base_cfg, run_cfg=run_cfg.tail_risk
        )

    suite = _flag_undefined_metric(
        suite,
        primary_metric,
        undefined_base=math.isnan(base_value),
        undefined_cases=undefined_cases,
        n_evaluations=n_evaluations,
        strict=run_cfg.strict,
    )
    suite.metadata["not_computed_drivers"] = dict(not_computed_drivers)
    return _flag_degenerate_metric(suite, primary_metric)
