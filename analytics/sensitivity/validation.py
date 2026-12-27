"""
validation.py – Parameter Range QA Checker for v14+ Sensitivity Pipelines

PURPOSE:
    Quickly checks that every lift-lower parameter sweep yields
    reasonable output values. Detects config/model errors (negative IRR,
    crazy outliers) and surface issues early in tests/CI.

USAGE:
    from analytics.sensitivity.validation import validate_parameter_ranges
    problems_df = validate_parameter_ranges(config_path, params)
    if not problems_df.empty:
        print("Suspicious parameter sweeps detected:", problems_df)

RETURNS:
    DataFrame with any param/point that failed basic sanity checks.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, List, Optional

try:
    import pandas as pd
except Exception:  # pragma: no cover
    pd = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from pandas import DataFrame

from analytics.contracts_v14 import ParameterRangeConfig
from analytics.core.strict_validation import is_boolean_scalar, require_finite_real
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.scenario_loader import load_scenario_config
from analytics.sensitivity.adapters import iter_param_cases_from_contract
from analytics.sensitivity.engine import coherent_overrides


def _nested_override(dotted_key: str, value: float) -> dict[str, Any]:
    """Expand a dotted key ('a.b.c') into a nested override dict."""
    parts = dotted_key.split(".")
    nested: dict[str, Any] = {}
    cursor = nested
    for part in parts[:-1]:
        cursor[part] = {}
        cursor = cursor[part]
    cursor[parts[-1]] = value
    return nested


def validate_parameter_ranges(
    base_config_path: str,
    parameters: List[ParameterRangeConfig],
    metric: str = "project_irr",
    *,
    min_acceptable: Optional[float] = None,
    max_acceptable: Optional[float] = None,
) -> "DataFrame":
    """Check low and high sweep points for suspicious or failed outputs via evaluation_v14.

    Supports both percentage (``low_pct``/``high_pct``) and absolute
    (``low_value``/``high_value``) parameter ranges and applies ``coherent_overrides``
    so hybrid capacity-factor and pro-rata CAPEX sweeps stay reconciled.

    Args:
        base_config_path: Path to the scenario YAML configuration.
        parameters: Parameter ranges to validate.
        metric: Target KPI name to inspect (default ``"project_irr"``).
        min_acceptable: Optional lower bound for ``metric``. Defaults to ``0.0`` when
            both bounds are omitted and ``metric`` is an IRR metric.
        max_acceptable: Optional upper bound for ``metric``. Defaults to ``0.5`` when
            both bounds are omitted and ``metric`` is an IRR metric.

    Returns:
        A ``pandas.DataFrame`` listing any sweep point that raised an error, produced a
        missing/non-finite metric, or fell outside the acceptable metric bounds.
    """
    if pd is None:
        raise RuntimeError("pandas is required for validate_parameter_ranges()")

    lo_bound = (
        require_finite_real(min_acceptable, name="min_acceptable")
        if min_acceptable is not None
        else (0.0 if "irr" in metric.lower() and max_acceptable is None else None)
    )
    hi_bound = (
        require_finite_real(max_acceptable, name="max_acceptable")
        if max_acceptable is not None
        else (0.5 if "irr" in metric.lower() and min_acceptable is None else None)
    )
    if lo_bound is not None and hi_bound is not None and lo_bound > hi_bound:
        raise ValueError(
            f"min_acceptable ({lo_bound}) must be <= max_acceptable ({hi_bound})"
        )

    if not parameters:
        return pd.DataFrame()

    base_cfg = load_scenario_config(base_config_path)
    errors: list[dict[str, Any]] = []
    for p in parameters:
        if (
            p.low_pct is None
            and p.high_pct is None
            and p.low_value is None
            and p.high_value is None
        ):
            continue
        for case_label, raw_ovr in iter_param_cases_from_contract(p):
            val = raw_ovr[p.variable_name]
            pct = (
                p.low_pct
                if case_label.endswith("=low")
                else (p.high_pct if case_label.endswith("=high") else None)
            )
            try:
                ovr = coherent_overrides(base_cfg, raw_ovr)
                out = evaluate_with_overrides(base_config_path, overrides=ovr)
                if metric not in out or out[metric] is None:
                    errors.append(
                        {
                            "var": p.variable_name,
                            "case": case_label,
                            "input": val,
                            "output": None,
                            "error": f"metric '{metric}' missing or undefined",
                            "pct": pct,
                        }
                    )
                    continue
                raw_met = out[metric]
                if is_boolean_scalar(raw_met) or not math.isfinite(float(raw_met)):
                    errors.append(
                        {
                            "var": p.variable_name,
                            "case": case_label,
                            "input": val,
                            "output": raw_met,
                            "error": f"metric '{metric}' is non-finite or boolean",
                            "pct": pct,
                        }
                    )
                    continue
                met = float(raw_met)
                if (lo_bound is not None and met < lo_bound) or (
                    hi_bound is not None and met > hi_bound
                ):
                    errors.append(
                        {
                            "var": p.variable_name,
                            "case": case_label,
                            "input": val,
                            "output": met,
                            "pct": pct,
                        }
                    )
            except Exception as exc:  # noqa: BLE001
                errors.append(
                    {
                        "var": p.variable_name,
                        "case": case_label,
                        "input": val,
                        "error": str(exc),
                        "pct": pct,
                    }
                )
    return pd.DataFrame(errors)
