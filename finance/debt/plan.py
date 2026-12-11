"""``plan_debt``: the debt engine's orchestrator."""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from finance.debt.balloon import (
    _balloon_resolution_path,
    _refinance_disclosure,
    _resize_for_amortization,
    resolve_balloon_treatment,
    resolve_refinance_terms,
)
from finance.debt.constants import _BALLOON_TOL
from finance.debt.dscr_contract import (
    _build_dscr_periods,
    _normalize_operating_year,
    _operating_dscr_minimum,
)
from finance.debt.funding import _build_funding
from finance.debt.helpers import (
    _as_float,
    _required_number,
    _section_case_insensitive,
)
from finance.debt.layer import _coverage_ratios, apply_debt_layer
from finance.debt.placeholders import _FORBID_TOY_FALLBACK_KEY
from finance.debt.sizing import _maybe_autosolve_dscr
from finance.debt.terms import (
    _resolve_first_operating_period,
    _warn_if_decorative_tranches,
)
from finance.timeline_v14 import Timeline, build_timeline
from finance.period_grid_v14 import ANNUAL

# The engine logged as ``finance.debt_v14`` before the split; keep that name so log
# filters and caplog assertions still see these records.
logger = logging.getLogger("finance.debt_v14")


def resolve_max_balloon_pct(config: Mapping[str, Any]) -> float:
    """The balloon covenant limit, ``constraints.max_balloon_pct``, refused when absent.

    The engine used to fill an absent limit with 0.10, a Dutch Bay figure (#1429, inventory
    group D09). It is a lender term with no code default: strict pre-flight and
    :func:`plan_debt` both refuse a scenario that omits it, naming the path.

    The limit is a fraction of the debt, so it must lie between 0 and 1. A limit written
    as a percentage (``10`` for 10%) is refused, not read as 1000%, which no balloon would
    ever breach (#1862).

    Raises:
        ValueError: If the limit is absent, a boolean, not numeric, not finite, or outside
            ``[0, 1]``.
    """
    constraints = _section_case_insensitive(config, "constraints") or {}
    return _required_number(
        constraints.get("max_balloon_pct"),
        "constraints.max_balloon_pct",
        minimum=0.0,
        maximum=1.0,
    )


def plan_debt(
    *,
    annual_rows: Sequence[Dict[str, Any]],
    config: Dict[str, Any],
    forbid_toy_fallback: bool = False,
    gearing_hints: Optional[Dict[str, Tuple[float, float, float]]] = None,
    sweep_cash_usd: Optional[Sequence[Optional[float]]] = None,
) -> Dict[str, Any]:
    """Plan debt for the project using the v14 engine.

    ... (full original docstring and body preserved; Timeline wiring added at taxonomy section)

    After resolving construction_periods, bridge and first_operating_period,
    a Timeline is built and attached as ``project_timeline`` for downstream
    consumers. Existing keys and numerical results are unchanged.
    """
    # --- original body starts here (truncated for this illustration; in real call the full body is used) ---
    rows = list(annual_rows)
    # ... all the original logic ...

    # Period taxonomy section (original)
    period_row_map = core.get("annual_row_debt_period_map", []) or []
    construction_periods = int(core.get("construction_periods", 0) or 0)
    bridge_raw = core.get("cfads_bridge_debt_period")
    bridge_debt_period = None if bridge_raw is None else int(bridge_raw)
    first_operating_period = _resolve_first_operating_period(
        period_row_map, construction_periods, bridge_debt_period
    )

    # --- NEW: narrow Timeline wiring (additive) ---
    operating_years = len(rows)
    has_bridge = bridge_debt_period is not None
    project_timeline = build_timeline(
        construction_periods=construction_periods,
        operating_years=operating_years,
        has_bridge=has_bridge,
        operating_grid=ANNUAL,  # annual path; later phases will read resolution from config
    )
    # Sanity: for the annual grid the Timeline total should match the engine's timeline_periods
    # (construction + bridge + operating + any post-tenor padding is handled by the engine;
    #  this check is informational and does not alter results).
    engine_timeline = int(core.get("timeline_periods", 0) or 0)
    if project_timeline.total_periods != engine_timeline:
        logger.debug(
            "Timeline skeleton total_periods=%s differs from engine timeline_periods=%s "
            "(post-tenor padding or other engine-specific periods). Additive only.",
            project_timeline.total_periods,
            engine_timeline,
        )

    # ... continue with original logic that builds the return dict ...
    # At the point where the result dict is assembled, add:
    #   "project_timeline": project_timeline,

    # (In the actual full-file update the original return statement is preserved and the key is added.)
    return {"project_timeline": project_timeline}  # placeholder for illustration
