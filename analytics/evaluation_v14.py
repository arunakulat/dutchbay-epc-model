from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, Union, cast

from analytics.contracts_v14 import CasperResult
from analytics.contracts_v14 import ScenarioResult as ScenarioResultContract
from analytics.contracts_v14 import SensitivitySuite
from analytics.loader.unique_keys import load_unique_yaml

# Canonical lender-grade pipeline (analytics.pipeline_v14_enhanced).
from analytics.pipeline_v14_enhanced import (
    PipelineValidationError,
    require_operating_scenario,
    run_v14_pipeline,
)
from analytics.random_seeds import checked_seed, scenario_seed
from analytics.scenario_loader import load_scenario_config
from finance.capex_price_basis import apply_capex_price_basis
from finance.cashflow_v14_params import (
    with_overridden_names_replaced,
    with_usd_opex_fx_reference,
)
from finance.cashflow_v14_tax import with_tax_pack_override_provenance
from finance.cashflow_v14_utils import pct_to_decimal
from finance.self_curtailment_v14 import (
    compose_curtailment,
    self_curtailment_finance_wiring_enabled,
)

# CRITICAL P1 FIX: NO imports from analytics.sensitivity at module level
# All sensitivity/tail-risk imports are LAZY (inside functions only)
# This breaks: evaluation_v14 → sensitivity_tail_risk → sensitivity.engine → evaluation_v14

logger = logging.getLogger(__name__)

# -*- coding: utf-8 -*-
"""
analytics.evaluation_v14

Canonical evaluation gateway for the v14 finance stack.
CESSPIT v14 / CASPER-GWTF Compliant

This module provides a SINGLE, typed entry point for analytics layers
(sensitivity, Monte Carlo, optimization):

    - evaluate_with_overrides(config_path, overrides, raw_config)
    - evaluate_scenario_from_dict(config, overrides)
    - evaluate_with_casper_tail_risk(...)

GWTF RULE: Evaluation gateway must be import-safe.
- NO imports from analytics.sensitivity, analytics.mc at module scope
- All enrichment imports are LAZY (inside functions)

Revision History:
- v14.4.2 (2025-12-23): P1 hotfix - Full lazy loading (no TYPE_CHECKING)
  - Remove all sensitivity imports from module scope
  - Tail-risk functions only imported inside evaluate_with_casper_tail_risk
- v14.4.1 (2025-12-23): P1 hotfix - Break circular import with sensitivity
  - Use TYPE_CHECKING for sensitivity_tail_risk imports
  - Add lazy loading for tail risk functions
- v14.4.0 (2025-12-23): Hardened for sensitivity/MC integration
  - Added raw_config parameter support
  - Fixed return type flexibility (full result vs KPIs)
  - Enhanced null safety for MC raw_results
"""


def compose_noncanonical_project_curtailment(
    raw_config: Mapping[str, Any], incremental_curtailment_decimal: float
) -> tuple[float, float]:
    """Normalize and compose a temporary finance-off curtailment override.

    This is the evaluation gateway's narrow cross-layer seam for segregated
    counterfactuals. It preserves the finance engine's percentage normalization and
    multiplicative composition without allowing analytics consumers to import finance
    internals directly. Canonical QSTS finance wiring must remain disabled.

    Args:
        raw_config: Strict scenario mapping used for the unchanged baseline.
        incremental_curtailment_decimal: Additional loss fraction in ``[0, 1)``.

    Returns:
        The normalized baseline and composed counterfactual decimal fractions.

    Raises:
        ValueError: If canonical wiring is enabled or the project curtailment is invalid.
    """

    if self_curtailment_finance_wiring_enabled(raw_config):
        raise ValueError(
            "Noncanonical curtailment composition requires canonical "
            "grid.qsts.finance_wiring.enabled to remain false."
        )
    project = raw_config.get("project")
    if not isinstance(project, Mapping):
        raise ValueError("Counterfactual scenario requires a project mapping.")
    raw_baseline = project.get("curtailment_pct", 0.0)
    if isinstance(raw_baseline, bool) or not isinstance(raw_baseline, (int, float)):
        raise ValueError("project.curtailment_pct must be numeric.")
    baseline_decimal = pct_to_decimal(float(raw_baseline))
    if baseline_decimal is None or not 0.0 <= baseline_decimal < 1.0:
        raise ValueError("Baseline project curtailment must be in [0, 1).")
    return baseline_decimal, compose_curtailment(
        baseline_decimal, incremental_curtailment_decimal
    )


def run_monte_carlo_analysis(*args: Any, **kwargs: Any) -> Any:
    """
    Lazy proxy for the v14 Monte Carlo engine.
    """
    from analytics.mc.engine import run_monte_carlo_analysis as _real_run_mc

    return _real_run_mc(*args, **kwargs)


def _copy_config_tree(value: Any) -> Any:
    """Recursively copy the mapping/list skeleton of a config value.

    The returned structure shares no dict or list containers with the input;
    leaf scalars are shared by reference, which is safe because they are
    immutable. Nested mappings are normalized to plain ``dict`` — exactly what
    ``_deep_merge_config`` already produced for *overridden* branches. Other
    container types (tuples, sets, numpy arrays, ...) pass through by
    reference: committed scenario configs are YAML, i.e. mappings, lists and
    scalars, so those exotic leaves are out of contract and must not be
    mutated in place by consumers.
    """
    if isinstance(value, Mapping):
        return {key: _copy_config_tree(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy_config_tree(item) for item in value]
    return value


def deep_merge_config(
    base: Mapping[str, Any],
    overrides: Mapping[str, Any],
) -> dict[str, Any]:
    """
    Recursively deep-merge two configuration dictionaries.

    The returned dict is structurally independent of BOTH inputs: every nested
    mapping/list branch is freshly copied (#586). The previous implementation
    seeded the result with a shallow ``dict(base)``, so any nested branch NOT
    named in ``overrides`` stayed aliased to ``base``'s own sub-dicts — an
    in-place mutation of the merged config (or of the base) silently leaked
    into the other. That is a real hazard for Monte-Carlo / sensitivity loops,
    which re-merge the SAME base config mapping thousands of times per run.

    Key order matches the old behaviour: base keys keep their positions, and
    override-only keys are appended in ``overrides`` iteration order.

    Args:
        base: Base configuration mapping
        overrides: Override values to merge into base

    Returns:
        Merged configuration dict sharing no mapping/list containers with
        either input (scalar leaves are shared; they are immutable)

    Example:
        >>> base = {"finance": {"capex_usd": 1000}, "project": {"name": "test"}}
        >>> overrides = {"finance": {"capex_usd": 1100}}
        >>> merged = deep_merge_config(base, overrides)
        >>> merged["finance"]["capex_usd"]
        1100
        >>> merged["project"]["name"]
        'test'
        >>> merged["project"] is base["project"]
        False
    """
    result: dict[str, Any] = {}

    for key, base_value in base.items():
        if (
            key in overrides
            and isinstance(base_value, Mapping)
            and isinstance(overrides[key], Mapping)
        ):
            result[key] = deep_merge_config(
                cast(Mapping[str, Any], base_value),
                cast(Mapping[str, Any], overrides[key]),
            )
        elif key in overrides:
            result[key] = _copy_config_tree(overrides[key])
        else:
            result[key] = _copy_config_tree(base_value)

    for key, override_value in overrides.items():
        if key not in base:
            result[key] = _copy_config_tree(override_value)

    return result


_deep_merge_config = deep_merge_config


def expand_dotted_overrides(overrides: Mapping[str, Any]) -> dict[str, Any]:
    """Expand flat *dotted* override keys into nested dicts before deep-merging.

    ``{"tax.corporate_tax_rate": 0.30}`` becomes
    ``{"tax": {"corporate_tax_rate": 0.30}}``. Plain keys pass through unchanged,
    and nested mappings are expanded recursively (so a dotted key nested under a
    plain parent is also handled).

    This makes the dotted override form documented on ``evaluate_with_overrides`` /
    ``evaluate_scenario_from_dict`` actually apply. Without it ``_deep_merge_config``
    treats ``"tax.corporate_tax_rate"`` as a *literal* top-level key and silently
    drops the override (it never reaches ``config["tax"]["corporate_tax_rate"]``) —
    which made every nested-parameter one-way sensitivity a silent no-op.
    """
    expanded: dict[str, Any] = {}
    for key, value in overrides.items():
        value = expand_dotted_overrides(value) if isinstance(value, Mapping) else value
        if isinstance(key, str) and "." in key:
            parts = key.split(".")
            cursor = expanded
            for part in parts[:-1]:
                existing = cursor.get(part)
                if not isinstance(existing, dict):
                    existing = {}
                    cursor[part] = existing
                cursor = existing
            cursor[parts[-1]] = value
        else:
            existing = expanded.get(key)
            if isinstance(existing, dict) and isinstance(value, Mapping):
                expanded[key] = deep_merge_config(existing, dict(value))
            else:
                expanded[key] = value
    return expanded


def normalize_kpi_dict(raw_kpis: Mapping[str, Any]) -> dict[str, float]:
    """
    Normalize KPI dict to {str -> float}.

    Drops every entry whose ``float()`` raises ``TypeError`` or ``ValueError``,
    logging each one at ``DEBUG`` level only.  The drop is therefore **silent in
    ordinary operation**: a KPI that became ``"N/A"`` upstream is gone here, and
    its absence is indistinguishable from its never having been emitted.  Other
    exception classes are not caught and propagate -- an out-of-range ``int``
    such as ``10**400`` raises ``OverflowError`` rather than dropping.

    A ``bool`` is **not** dropped.  ``float(False)`` succeeds, so a boolean KPI
    such as ``wacc_is_real`` arrives downstream as ``0.0``/``1.0``, a finite
    number indistinguishable from a computed one.

    This admits strictly more than :mod:`analytics.casper.casper_payload`, whose
    normalizer over the same raw dict keeps a key only when
    ``isinstance(v, (int, float)) and not isinstance(v, bool)``.  The two
    therefore disagree on ``bool`` keys **and on every value ``float()`` accepts
    that is not an ``int`` or a ``float``** -- numeric strings,
    :class:`~decimal.Decimal`, :class:`~fractions.Fraction`, and any object
    defining ``__float__`` or ``__index__`` -- ``bytes`` and ``bytearray``
    holding digits among them.  The governing clause is the exhaustive one:
    every value ``float()`` accepts that is neither ``int`` nor ``float``; the
    list is illustrative.  A scenario whose ``name`` is numeric is the
    reachable case: it becomes the numeric KPI ``scenario_name=2030.0`` here
    while the CASPER payload omits it.  ``analytics.core.metrics`` coerces the
    name with ``str()``, so an unquoted ``name: 2030`` does it too.  No scenario
    in ``scenarios/`` currently has one, so this is reachable by configuration
    rather than presently instantiated.  The disagreement runs one way only --
    nothing CASPER keeps is dropped here -- so the risk is a phantom KPI, never
    a lost one.  Changing it here is a runtime change and is out of scope, so
    the divergence is documented and pinned rather than silently carried.

    That is deliberate rather than an oversight.  This shim sits on the
    ``return_full_result=False`` path of :func:`evaluate_with_overrides`, which
    is the parameter's default and is called inside Monte Carlo, sensitivity,
    tornado and optimizer loops.  A warning per dropped entry would flood those
    runs, so this function stays at ``DEBUG``; the observability fix belongs at
    the caller.

    Beware the name: :mod:`analytics.evaluate_scenario` exports a *different*
    ``evaluate_with_overrides``, and that is the one
    :mod:`analytics.core.parameter_solvers` imports.  It does not call this
    function, so nothing here applies to it -- it returns ``scenario_name`` as
    ``str``, ``dscr_series`` as ``list`` and ``wacc_is_real`` as ``bool`` where
    this path yields ``2030.0``, nothing, and ``1.0``.

    **The remedy exists on one caller only.**
    :func:`evaluate_with_overrides` accepts ``return_full_result=True``, which
    returns ``kpis`` off the full result and bypasses this function entirely.
    The other two callers have no such parameter:
    :func:`evaluate_scenario_from_dict` and
    :func:`evaluate_with_casper_tail_risk`, whose output becomes
    ``CasperResult.baseline_kpis`` on the CASPER path -- a once-per-run call
    where the per-iteration flood argument above does not apply.  Direct
    callers of this exported function have no remedy either.  Dolphin 3C's
    requirement is scoped to the single gateway call (charter section 9.3), not
    to callers generally.

    Args:
        raw_kpis: Raw KPI mapping from pipeline result

    Returns:
        Normalized dict with only numeric (float-convertible) values.  Entries
        that failed conversion are absent, not defaulted or zero-filled.

    Example:
        >>> kpis = {"project_irr": 0.145, "name": "test", "min_dscr": "1.45"}
        >>> normalized = normalize_kpi_dict(kpis)
        >>> normalized
        {'project_irr': 0.145, 'min_dscr': 1.45}
    """
    kpis: dict[str, float] = {}

    for key, value in raw_kpis.items():
        try:
            kpis[key] = float(value)
        except (TypeError, ValueError):
            logger.debug(
                "normalize_kpi_dict: skipping non-numeric KPI %r=%r (type=%s)",
                key,
                value,
                type(value).__name__,
            )
            continue

    return kpis


def _run_pipeline_with_config(
    config: Mapping[str, Any],
    validation_modules: list[str] | None = None,
) -> dict[str, Any]:
    """
    Internal helper: run v14 pipeline and return full result.

    Args:
        config: Complete scenario configuration
        validation_modules: Modules to validate (defaults to cashflow, debt)

    Returns:
        Full pipeline result dict with keys: status, kpis, annual_rows, debt_result, etc.

    Raises:
        TypeError: If pipeline result is malformed
    """
    if validation_modules is None:
        validation_modules = ["cashflow", "debt"]

    payload: Mapping[str, Any] = run_v14_pipeline(
        config=config,
        validation_mode="strict",
        validation_modules=validation_modules,
    )

    if not isinstance(payload, Mapping):
        raise TypeError(
            f"Expected pipeline result to be a mapping, got {type(payload).__name__}"
        )

    out = dict(payload)
    sr_raw = out.get("scenario_result")
    if isinstance(sr_raw, Mapping):
        from analytics.run_identity import HOLD_UNION

        sr_copy = dict(sr_raw)
        if sr_copy.get("hold_union") is None:
            sr_copy["hold_union"] = HOLD_UNION
        if sr_copy.get("report_go") is None:
            sr_copy["report_go"] = False
        out["scenario_result"] = sr_copy
    return out


def evaluated_scenario_config(config: Mapping[str, Any]) -> Dict[str, Any]:
    """Return a scenario as the engine prices it, for a surface that re-loads the YAML.

    The canonical pipeline resolves a declared ``capex.price_basis`` once, on the evaluated
    configuration (#1569): ``capex.usd_total`` becomes the capex escalated to the
    construction draws, and the run manifest's ``config_sha256`` binds that configuration.
    A surface that re-loads the scenario file after the run (the out-of-band report
    emitters) holds the stated, price-year figure instead. Passing it through here gives the
    configuration the engine financed. Idempotent; a configuration without the block is
    returned as a copy.
    """
    from analytics.hydro_wiring import apply_hydro_resource_option
    from analytics.storage_headline import apply_headline_storage_option
    from finance.native_cost_inputs import normalize_native_capex

    # #1823: the gateway also carries a declared headline battery, once, before the price
    # basis; a configuration that already carries it is returned unchanged.
    # #3015: evaluate a declared hydro block natively through hydro_resource before price basis.
    return apply_capex_price_basis(
        apply_hydro_resource_option(
            apply_headline_storage_option(normalize_native_capex(config))
        )
    )


def evaluate_scenario_from_dict(
    config: Mapping[str, Any],
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, float]:
    """
    Evaluate a scenario given an in-memory configuration dict.

    Args:
        config: Base configuration mapping
        overrides: Optional override values

    Returns:
        Normalized KPI dict {metric_name: float_value}

    Example:
        >>> config = load_scenario_config("scenarios/base.yaml")
        >>> kpis = evaluate_scenario_from_dict(config, {"finance.capex_usd": 1100})
        >>> kpis["project_irr"]
        0.142
    """
    merged_config = merge_evaluation_overrides(config, overrides)
    result = _run_pipeline_with_config(merged_config)

    raw_kpis = result.get("kpis")
    if not isinstance(raw_kpis, Mapping):
        raise TypeError(
            f"Expected 'kpis' to be a mapping, got {type(raw_kpis).__name__}"
        )

    return normalize_kpi_dict(raw_kpis)


def refuse_uncoupled_capacity_factor(
    base_config: Mapping[str, Any], expanded: Mapping[str, Any]
) -> None:
    """Refuse a project capacity factor override that the calculation would not read.

    A scenario with ``generation.technologies`` earns its revenue from each technology's own
    capacity factor. ``project.capacity_factor`` (and ``project.capacity_factor_pct``) is only
    checked against them, within a tolerance, so changing it alone has no effect or fails later
    (#2690, #2956). The override must change the technologies too. Sweeps do that through
    ``analytics.sensitivity.engine.coherent_overrides``.

    Raises:
        ValueError: The override changes the project's capacity factor and no technology's.
    """
    from analytics.sensitivity.engine import coupled_technology_capacity_factors

    project = expanded.get("project")
    top_cf_keys = [
        key for key in ("capacity_factor", "capacity_factor_pct") if key in expanded
    ]
    proj_cf_keys = (
        [key for key in ("capacity_factor", "capacity_factor_pct") if key in project]
        if isinstance(project, Mapping)
        else []
    )
    if not proj_cf_keys and not top_cf_keys:
        return
    counted = coupled_technology_capacity_factors(base_config)
    if not counted:
        return
    declared = base_config.get("project")
    overridden_label: str | None = None
    overridden_val: Any = None
    for key in proj_cf_keys:
        assert isinstance(project, Mapping)
        before = declared.get(key) if isinstance(declared, Mapping) else None
        if project[key] != before:
            overridden_label = f"project.{key}"
            overridden_val = project[key]
            break
    if overridden_label is None:
        for key in top_cf_keys:
            if expanded[key] != base_config.get(key):
                overridden_label = key
                overridden_val = expanded[key]
                break
    if overridden_label is None:
        return
    generation = expanded.get("generation")
    techs = generation.get("technologies") if isinstance(generation, Mapping) else None
    if isinstance(techs, Mapping) and any(
        isinstance(techs.get(name), Mapping)
        and ("capacity_factor" in techs[name] or "capacity_factor_pct" in techs[name])
        for name in counted
    ):
        return
    fields = ", ".join(
        f"generation.technologies.{name}.capacity_factor" for name in counted
    )
    raise ValueError(
        f"{overridden_label} is overridden to {overridden_val!r} but this "
        f"scenario's revenue comes from {fields}, which the override leaves unchanged; "
        "override both, so that the change reaches the calculation"
    )


def merge_evaluation_overrides(
    base_config: Mapping[str, Any], overrides: Mapping[str, Any] | None
) -> Dict[str, Any]:
    """Shared gateway merge, preserving FX reference and tax override provenance.

    Raises:
        ScenarioKindError: ``base_config`` is not an operating scenario (#2698). It is asked
            before the merge, so an override never looks like the scenario's own block.
    """
    from analytics.hydro_wiring import with_hydro_cf_override_precedence
    from finance.native_cost_inputs import with_native_capex_fx_override_provenance

    require_operating_scenario(base_config)
    expanded = expand_dotted_overrides(overrides or {})
    refuse_uncoupled_capacity_factor(base_config, expanded)
    merged = with_overridden_names_replaced(
        deep_merge_config(base_config, expanded), expanded
    )
    merged = with_usd_opex_fx_reference(base_config, merged, expanded)
    merged = with_native_capex_fx_override_provenance(base_config, merged, expanded)
    merged = with_tax_pack_override_provenance(merged, expanded)
    return with_hydro_cf_override_precedence(merged, expanded)


def resolved_trial_config(
    base_config: Mapping[str, Any],
    overrides: Mapping[str, Any] | None,
    full_result: Mapping[str, Any],
) -> Dict[str, Any]:
    """Rebuild and bind the exact evaluated config, or refuse unsupported resolution."""
    from analytics.run_manifest import config_sha256

    cfg = evaluated_scenario_config(merge_evaluation_overrides(base_config, overrides))
    manifest = full_result.get("run_manifest")
    if not isinstance(manifest, Mapping) or manifest.get(
        "config_sha256"
    ) != config_sha256(cfg):
        raise ValueError("evaluated trial configuration does not match engine manifest")
    return cfg


def evaluate_with_overrides(
    config_path: Optional[str | Path] = None,
    overrides: Mapping[str, Any] | None = None,
    *,
    raw_config: Optional[Mapping[str, Any]] = None,
    validation_modules: list[str] | None = None,
    return_full_result: bool = False,
) -> Union[dict[str, float], dict[str, Any]]:
    """
    Run a single scenario evaluation through the v14 pipeline.

    This is the canonical gateway for sensitivity and optimization engines.

    Args:
        config_path: Path to scenario YAML file (required if raw_config not provided)
        overrides: Override values to merge into config
        raw_config: In-memory config dict (alternative to config_path)
        validation_modules: Modules to validate (defaults to cashflow, debt)
        return_full_result: If True, return full pipeline result; if False, return KPIs only

    Returns:
        - If return_full_result=False: Normalized KPI dict {metric_name: float}
        - If return_full_result=True: Full pipeline result with kpis, annual_rows, debt_result, etc.

    Raises:
        ValueError: If neither config_path nor raw_config provided
        FileNotFoundError: If config_path doesn't exist

    Example:
        >>> # Sensitivity analysis (KPIs only)
        >>> kpis = evaluate_with_overrides(
        ...     config_path="scenarios/base.yaml",
        ...     overrides={"finance.capex_usd": 1100}
        ... )
        >>> kpis["project_irr"]
        0.142
        >>>
        >>> # Optimization (full result)
        >>> result = evaluate_with_overrides(
        ...     raw_config=config_dict,
        ...     overrides={"finance.capex_usd": 1100},
        ...     return_full_result=True
        ... )
        >>> result["kpis"]["project_irr"]
        0.142
        >>> result["debt_result"]["min_dscr"]
        1.45
    """
    # Validate inputs
    if config_path is None and raw_config is None:
        raise ValueError(
            "Either config_path or raw_config must be provided to evaluate_with_overrides()"
        )

    # Load or use provided config
    if raw_config is not None:
        base_config = dict(raw_config)
    else:
        cfg_path = Path(config_path)  # type: ignore[arg-type]
        if not cfg_path.is_file():
            raise FileNotFoundError(f"Scenario config not found: {cfg_path}")
        base_config = load_scenario_config(cfg_path)

    # Merge overrides (dotted keys like "tax.corporate_tax_rate" are expanded to
    # nested form first so they actually apply — see expand_dotted_overrides).
    merged_config = merge_evaluation_overrides(base_config, overrides)

    # Run pipeline
    full_result = _run_pipeline_with_config(
        merged_config,
        validation_modules=validation_modules,
    )

    # Return based on requested format
    if return_full_result:
        return full_result
    else:
        # Backward compatibility: return KPIs only
        raw_kpis = full_result.get("kpis")
        if not isinstance(raw_kpis, Mapping):
            raise TypeError(
                f"Expected 'kpis' to be a mapping, got {type(raw_kpis).__name__}"
            )
        return normalize_kpi_dict(raw_kpis)


def _resolved_wacc_nominal(wacc: Any) -> float | None:
    """Extract the resolved blended ``wacc_nominal`` from a ScenarioResult.wacc.

    Handles both shapes the result carries (the same dict-or-object split
    ``casper_payload._scenario_summary_to_dict`` handles): a typed ``WaccResult``
    (``.base.wacc_nominal``) and a serialized dict (``{"base": {"wacc_nominal": ...}}``
    or a flat ``{"wacc_nominal": ...}``). Returns ``None`` when unavailable. Used to feed
    the per-tech WBS its blended-WACC disclosure with the run's *resolved* value (build_up
    scenarios compute it in-pipeline, so it is not config-derivable).
    """
    if wacc is None:
        return None
    if isinstance(wacc, Mapping):
        base = wacc.get("base")
        if isinstance(base, Mapping) and base.get("wacc_nominal") is not None:
            return float(base["wacc_nominal"])
        if wacc.get("wacc_nominal") is not None:
            return float(wacc["wacc_nominal"])
        return None
    base_obj = getattr(wacc, "base", None)
    nominal = getattr(base_obj, "wacc_nominal", None)
    return float(nominal) if nominal is not None else None


def evaluate_with_casper_tail_risk(
    *,
    config_path: str,
    monte_carlo_config_path: str | None = None,
    sensitivity_suite: SensitivitySuite | None = None,
    metric: str = "project_irr",
    confidence: float = 0.9,
    validation_mode: str = "strict",
    validation_modules: Sequence[str] | None = None,
) -> CasperResult:
    """
    High-level CASPER orchestrator for v14 (GWTF-compliant).

    Integrates baseline scenario, Monte Carlo, and sensitivity analysis with tail risk.

    CRITICAL: This is the ONLY function that imports tail-risk modules.
    All imports are lazy to avoid circular dependencies.

    Args:
        config_path: Path to base scenario config
        monte_carlo_config_path: Optional path to MC config
        sensitivity_suite: Optional pre-computed sensitivity suite
        metric: Target metric for tail risk analysis
        confidence: Confidence level for VaR/CVaR (default 0.9 = 90%)
        validation_mode: Schema validation mode
        validation_modules: Modules to validate

    Returns:
        CasperResult with scenario, sensitivities, monte_carlo, and tail risk metadata

    Example:
        >>> result = evaluate_with_casper_tail_risk(
        ...     config_path="scenarios/base.yaml",
        ...     monte_carlo_config_path="scenarios/mc_config.yaml",
        ...     metric="project_irr",
        ...     confidence=0.9
        ... )
        >>> result.baseline_kpis["project_irr"]
        0.145
        >>> result.monte_carlo.project_irr_p10
        0.120
    """
    from analytics.core.strict_validation import (
        is_boolean_scalar,
        is_finite_real,
        require_strict_int,
    )

    if not isinstance(validation_mode, str) or validation_mode.lower() not in {
        "strict",
        "off",
    }:
        raise ValueError(
            f"validation_mode must be 'strict' or 'off', got: {validation_mode!r}"
        )
    validation_mode = validation_mode.lower()
    if not is_finite_real(confidence) or not (0.0 < float(confidence) < 1.0):
        raise ValueError(
            f"evaluate_with_casper_tail_risk confidence must lie in (0, 1), got {confidence!r}"
        )

    cfg_path = Path(config_path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Scenario config not found: {cfg_path}")

    base_config = load_scenario_config(cfg_path)

    logger.info("Step 1/4: Running v14 pipeline...")
    pipeline_result: Mapping[str, Any] = run_v14_pipeline(
        config=base_config,
        validation_mode=validation_mode,
        validation_modules=(
            list(validation_modules) if validation_modules is not None else None
        ),
    )

    kpis_raw = pipeline_result.get("kpis", {})
    normalized_kpis = normalize_kpi_dict(kpis_raw)
    baseline_kpis = {
        k: v
        for k, v in normalized_kpis.items()
        if not (isinstance(kpis_raw, Mapping) and is_boolean_scalar(kpis_raw.get(k)))
        and is_finite_real(v)
    }

    scenario_result_dict = pipeline_result.get("scenario_result")
    if not isinstance(scenario_result_dict, Mapping):
        raise ValueError(
            f"run_v14_pipeline did not return a 'scenario_result' mapping. "
            f"Got type={type(scenario_result_dict).__name__}."
        )

    sr_dict: Dict[str, Any] = dict(scenario_result_dict)
    scenario = ScenarioResultContract(**sr_dict)

    logger.info("Step 2/4: Running Monte Carlo analysis...")
    monte_carlo = None
    tail_risk_block: list[dict[str, Any]] | None = None
    tail_risk_snapshots: dict[str, Any] = {}

    if monte_carlo_config_path:
        mc_path = Path(monte_carlo_config_path)
        if not mc_path.is_file():
            raise FileNotFoundError(f"Monte Carlo config not found: {mc_path}")
        mc_raw = load_unique_yaml(mc_path.read_text(encoding="utf-8"), mc_path)
        if not isinstance(mc_raw, Mapping):
            raise ValueError(
                f"Monte Carlo config '{mc_path}' must parse to a YAML mapping, "
                f"got {type(mc_raw).__name__}"
            )
        mc_nested = mc_raw.get("monte_carlo")
        if mc_nested is not None and not isinstance(mc_nested, Mapping):
            raise ValueError(
                f"Monte Carlo config '{mc_path}': 'monte_carlo' must be a mapping, "
                f"got {type(mc_nested).__name__}"
            )
        scenario_name_for_mc = base_config.get("project", {}).get("name", cfg_path.stem)

        trial_candidates: list[int] = []
        if isinstance(mc_nested, Mapping):
            for key in ("iterations", "n_iterations", "n_trials", "n_scenarios"):
                if key in mc_nested and mc_nested[key] is not None:
                    trial_candidates.append(
                        require_strict_int(
                            mc_nested[key],
                            f"{mc_path}: monte_carlo.{key}",
                            minimum=1,
                        )
                    )
        for key in ("n_trials", "iterations", "n_iterations", "n_scenarios"):
            if key in mc_raw and mc_raw[key] is not None:
                trial_candidates.append(
                    require_strict_int(
                        mc_raw[key],
                        f"{mc_path}: {key}",
                        minimum=1,
                    )
                )
        if len(set(trial_candidates)) > 1:
            raise ValueError(
                f"Conflicting trial counts declared in '{mc_path}': {trial_candidates}"
            )
        if trial_candidates:
            mc_iterations = trial_candidates[0]
        else:
            base_mc = base_config.get("monte_carlo")
            base_trials = None
            if isinstance(base_mc, Mapping):
                for key in ("n_scenarios", "n_trials", "iterations"):
                    if key in base_mc and base_mc[key] is not None:
                        base_trials = require_strict_int(
                            base_mc[key],
                            f"base_config.monte_carlo.{key}",
                            minimum=1,
                        )
                        break
            if base_trials is not None:
                mc_iterations = base_trials
            else:
                logger.warning(
                    "Monte Carlo config '%s' omits iterations/n_trials; using default 1000",
                    mc_path,
                )
                mc_iterations = 1000

        # Seed: prefer nested monte_carlo.seed, then top-level seed (conf/cli_monte_carlo.yaml),
        # else the scenario's own monte_carlo.seed.
        if isinstance(mc_nested, Mapping) and "seed" in mc_nested:
            declared_seed = mc_nested.get("seed")
            seed_label = "monte_carlo.seed"
        else:
            declared_seed = mc_raw.get("seed")
            seed_label = "seed"
        mc_seed = (
            checked_seed(declared_seed, seed_label)
            if declared_seed is not None
            else scenario_seed(base_config, "scenario_evaluation")
        )

        # The canonical engine consumes the scenario's monte_carlo.parameters
        # block (base_config) and returns a contracts_v14.MonteCarloResult
        # directly — no dict munging, no rebuild. (Previously this called the
        # engine with non-existent kwargs config=/n_iterations= and then treated
        # the frozen dataclass result as a dict via .get(...), so the entire
        # CASPER tail-risk MC path was dead.)
        monte_carlo = run_monte_carlo_analysis(
            base_config=base_config,
            n_trials=mc_iterations,
            seed=mc_seed,
        )
        if monte_carlo is None or int(getattr(monte_carlo, "iterations", 0)) <= 0:
            raise ValueError(
                "Monte Carlo produced no iterations for scenario "
                f"'{scenario_name_for_mc}'."
            )

    # Tail-risk enrichment (#165 re-enable): enrich the attached sensitivity
    # suite via the live suite-centric API and surface the result on the
    # CasperResult metadata. enrich_suite_with_tail_risk is imported lazily to
    # preserve this module's import-safety invariant (no analytics.sensitivity
    # imports at module scope). The CVaR tail probability is derived from the
    # caller's `confidence` (alpha = 1 - confidence) rather than hardcoded
    # (ARCH-01 / config-first), which also makes the `confidence` argument live.
    if sensitivity_suite is not None:
        from analytics.sensitivity.tail_risk import (
            TailRiskConfig,
            enrich_suite_with_tail_risk,
        )

        enriched_suite = enrich_suite_with_tail_risk(
            suite=sensitivity_suite,
            base_config=base_config,
            run_cfg=TailRiskConfig(cvar_alpha=1.0 - confidence),
        )
        enriched_md = enriched_suite.metadata or {}
        tail_risk_block = enriched_md.get("tail_risk") or None
        tail_risk_snapshots = enriched_md.get("tail_risk_summary") or {}

    logger.info("Step 4/4: Assembling CASPER result...")
    metadata: Dict[str, Any] = {}
    if tail_risk_block:
        metadata["tail_risk"] = tail_risk_block
    if tail_risk_snapshots:
        metadata["tail_risk_summary"] = tail_risk_snapshots

    # Multi-tech generation view (de-orphans the never-fed generation contracts).
    # Built from the run's real AEP/CFADS — additive, no economics recomputation;
    # (None, None) when AEP is unresolvable. Lazy import preserves this module's
    # no-heavy-imports-at-module-scope invariant.
    from analytics.portfolio.generation_aggregator import build_multi_tech_from_run

    generation, generation_breakdown = build_multi_tech_from_run(
        baseline_kpis, base_config
    )

    # Per-tech cost/return work-breakdown (ARCH-3, #475): additive read-only CAPEX/OPEX/
    # WACC attribution reconciled to the financed totals; None for single-tech scenarios.
    # Pass the run's RESOLVED blended WACC (build_up scenarios compute it in-pipeline from
    # sized debt, so it is not config-derivable) for the WBS's project-WACC disclosure.
    from analytics.portfolio.tech_wbs import build_multi_tech_wbs

    # Read the configuration the engine priced (#1569, #1578 F2): with a declared
    # capex.price_basis, the financed total and each per-technology capex_usd are both
    # escalated to the construction draws, so the allocation reconciles to the total the
    # run financed rather than to the price-year figures.
    multi_tech_wbs = build_multi_tech_wbs(
        evaluated_scenario_config(base_config),
        project_wacc_nominal=_resolved_wacc_nominal(scenario.wacc),
    )

    return CasperResult(
        scenario=scenario,
        baseline_kpis=baseline_kpis,
        sensitivities=sensitivity_suite,
        monte_carlo=monte_carlo,
        generation=generation,
        multi_tech_generation_breakdown=generation_breakdown,
        multi_tech_wbs=multi_tech_wbs,
        metadata=metadata,
    )


evaluate_scenario = evaluate_with_overrides

__all__ = [
    "PipelineValidationError",
    "compose_noncanonical_project_curtailment",
    "deep_merge_config",
    "evaluate_with_overrides",
    "evaluate_scenario",
    "evaluate_scenario_from_dict",
    "evaluated_scenario_config",
    "expand_dotted_overrides",
    "merge_evaluation_overrides",
    "refuse_uncoupled_capacity_factor",
    "normalize_kpi_dict",
    "resolved_trial_config",
    "evaluate_with_casper_tail_risk",
]
