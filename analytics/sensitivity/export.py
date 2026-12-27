"""
analytics.sensitivity.export

Suite -> tables (dataframes / records) suitable for CSV/Excel/JSON exports.

Design:
- Pure transforms only (no evaluation)
- Optional pandas dependency (guarded import)
- CASPER-friendly: return dict-of-tables

Public API (keep stable):
- suite_to_tables(...)
- suite_to_records(...)
"""

from __future__ import annotations

import copy
from typing import Any, Dict

try:
    import pandas as pd
except Exception:  # pragma: no cover
    pd = None  # type: ignore[assignment]

from analytics.contracts_v14 import SensitivitySuite


def suite_to_records(
    suite: SensitivitySuite,
) -> Dict[str, Any]:
    """Convert SensitivitySuite to JSON-friendly records while preserving disclosures.

    Copies ``suite.metadata`` (e.g. ``tail_risk``, ``undefined_*``, ``flat_metric*``,
    ``not_computed_drivers``) and per-tornado ``metadata``, iterates every shock in
    ``t.shock_results``, and emits ``None`` (never a fabricated ``0.0``) when a tornado
    bar carries no shock results.
    """
    meta: Dict[str, Any] = {
        "metric": suite.metric,
        "base_config_path": suite.base_config_path,
    }

    if suite.base_kpis:
        meta["base_kpis"] = copy.deepcopy(dict(suite.base_kpis))

    suite_md = getattr(suite, "metadata", None)
    if isinstance(suite_md, dict) and suite_md:
        for k, v in suite_md.items():
            if k not in meta:
                meta[k] = copy.deepcopy(v)

    out: Dict[str, Any] = {"metadata": meta}

    rows = []
    for t in suite.tornado_results:
        t_md = getattr(t, "metadata", None)
        has_t_md = isinstance(t_md, dict) and bool(t_md)
        if t.shock_results:
            multi = len(t.shock_results) > 1
            for shock in t.shock_results:
                shock_impact_abs = (
                    shock.impact_abs
                    if (multi and shock.impact_abs is not None)
                    else (
                        t.impact_abs
                        if t.impact_abs is not None
                        else abs(float(shock.impact))
                    )
                )
                row: Dict[str, Any] = {
                    "parameter": (
                        shock.variable_name
                        if (multi and getattr(shock, "variable_name", None))
                        else t.metric_name
                    ),
                    "label": (
                        (shock.label or shock.variable_name)
                        if (
                            multi
                            and (
                                getattr(shock, "label", None)
                                or getattr(shock, "variable_name", None)
                            )
                        )
                        else (t.label or t.metric_name)
                    ),
                    "metric": getattr(shock, "metric_name", None) or suite.metric,
                    "base_value": t.base_metric,
                    "low_value": shock.low_case,
                    "high_value": shock.high_case,
                    "impact": shock.impact,
                    "impact_abs": shock_impact_abs,
                }
                if has_t_md:
                    row["metadata"] = copy.deepcopy(dict(t_md))  # type: ignore[arg-type]
                rows.append(row)
        else:
            # No shock results — emit None rather than fabricating a zero-impact bar.
            empty_row: Dict[str, Any] = {
                "parameter": t.metric_name,
                "label": t.label or t.metric_name,
                "metric": suite.metric,
                "base_value": t.base_metric,
                "low_value": None,
                "high_value": None,
                "impact": None,
                "impact_abs": None,
            }
            if has_t_md:
                empty_row["metadata"] = copy.deepcopy(dict(t_md))  # type: ignore[arg-type]
            rows.append(empty_row)

    out["tornado_rows"] = rows
    return out


def suite_to_tables(
    suite: SensitivitySuite,
) -> Dict[str, Any]:
    """Convert suite into a dict-of-tables (DataFrames when pandas is available)."""
    rec = suite_to_records(suite)

    if pd is None:
        return rec

    meta = rec.get("metadata", {})
    tables: Dict[str, Any] = {"metadata": meta}

    rows = rec.get("tornado_rows", [])
    tables["tornado_rows"] = pd.DataFrame(rows)

    tail_risk = meta.get("tail_risk") if isinstance(meta, dict) else None
    if isinstance(tail_risk, list):
        tables["tail_risk"] = pd.DataFrame(tail_risk)

    return tables
