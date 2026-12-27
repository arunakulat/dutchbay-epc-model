"""Cost-of-equity (ke) band sensitivity for the build-up WACC discount rate.

For a post-default frontier market like Sri Lanka there is no single defensible
cost of equity, and the project NPV sits on a knife-edge against the project IRR.
This sweeps ke, recomputes the build-up WACC (from the ACTUAL sized debt), and
reports the resulting project + equity NPV so the swing is explicit rather than
buried in one hardcoded discount rate.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

from analytics.core.strict_validation import require_finite_real
from analytics.evaluation_v14 import evaluate_with_overrides


def ke_band_npv(
    config_path: str,
    ke_values: Sequence[float],
    *,
    base_overrides: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Optional[float]]]:
    """Project/equity NPV + WACC across a cost-of-equity band (build_up mode).

    Args:
        config_path: Path to a v14 scenario config.
        ke_values: Cost-of-equity values to sweep (decimals, e.g. ``[0.12, 0.15]``).
        base_overrides: Extra dotted overrides applied at every point.

    Returns:
        One row per ke with ``ke``, ``wacc`` (achieved discount rate), ``project_npv``,
        ``equity_npv``, ``project_irr``, ``equity_irr`` — all floats, except that
        ``equity_irr`` is ``None`` when no rate solves the equity cashflows (#1436),
        and ``project_irr`` is ``None`` when none solves the project cashflows (#1494).
    """
    rows: List[Dict[str, Optional[float]]] = []
    for ke in ke_values:
        ke_val = require_finite_real(ke, name="ke")
        overrides: Dict[str, Any] = dict(base_overrides or {})
        overrides["wacc.mode"] = "build_up"
        overrides["wacc.drives_discount_rate"] = True
        overrides["wacc.cost_of_equity"] = ke_val
        kpis = evaluate_with_overrides(config_path, overrides=overrides)
        rows.append(
            {
                "ke": ke_val,
                "wacc": (
                    None
                    if kpis.get("discount_rate_used") is None
                    else float(kpis["discount_rate_used"])
                ),
                # #2914: None when uncomputed, never a 0.0 stand-in.
                "project_npv": (
                    None
                    if kpis.get("project_npv") is None
                    else float(kpis["project_npv"])
                ),
                "equity_npv": (
                    None
                    if kpis.get("equity_npv") is None
                    else float(kpis["equity_npv"])
                ),
                # #1494: the numeric KPI surface drops an undefined project IRR, so
                # absent means undefined here; report None, never a 0.0 stand-in.
                "project_irr": (
                    None
                    if kpis.get("project_irr") is None
                    else float(kpis["project_irr"])
                ),
                # #1436/#2914: None when absent or undefined, never a 0.0 stand-in.
                "equity_irr": (
                    None
                    if kpis.get("equity_irr") is None
                    else float(kpis["equity_irr"])
                ),
            }
        )
    return rows


__all__ = ["ke_band_npv"]
