"""
analytics.fx - Foreign Exchange Risk Analysis Package

Lazy-loaded exports to avoid circular import with contracts_v14.

IMPORTANT: This module uses PEP 562 lazy loading to break the import cycle:
  contracts_v14.py → fx_contracts.py → __init__.py → fx_integration.py → contracts_v14.py

Solution: Don't import fx_integration at module import time; defer until first access.
"""

from __future__ import annotations

from typing import Any

# DO NOT import fx_integration or hedging_schedule at import time (avoids circular imports)
_HEDGING_EXPORTS = frozenset(
    {
        "FxHedgeInstrument",
        "FxHedgingPeriodRow",
        "FxHedgingScheduleDefaults",
        "FxHedgingScheduleError",
        "FxHedgingScheduleResult",
        "FxHedgingScheduleSpec",
        "evaluate_facility_fx_hedging",
        "evaluate_fx_hedging_schedule",
        "load_fx_hedging_defaults",
    }
)
__all__ = ["integrate_fx_into_scenario_result", *sorted(_HEDGING_EXPORTS)]


def __getattr__(name: str) -> Any:
    """PEP 562: Lazy module attribute access.

    Defers importing fx_integration and hedging_schedule until first attribute use.
    This breaks the circular dependency chain.
    """
    if name == "integrate_fx_into_scenario_result":
        from .fx_integration import integrate_fx_into_scenario_result

        return integrate_fx_into_scenario_result
    if name in _HEDGING_EXPORTS:
        from . import hedging_schedule

        return getattr(hedging_schedule, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
