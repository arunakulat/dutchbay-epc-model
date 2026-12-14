"""Wind analytics utilities and legacy compatibility exports.

Production wind-to-finance integration uses the canonical ``wind_resource``
frozen-export contract and ``wind_resource.cashflow_adapter``. The re-exported
``integrate_aep_into_config`` is retained solely for off-path compatibility;
it is not a supported production integration route. New production callers
must not import it or the legacy ``wind_integration`` module (#1615).
"""

from __future__ import annotations

# Public API: Wind Integration Functions
from analytics.wind.wind_integration import (
    WIND_MODULES_AVAILABLE,
    derive_capacity_factor_from_aep,
    integrate_aep_into_config,
    load_aep_for_project,
)

__all__ = [
    # Constants
    "WIND_MODULES_AVAILABLE",
    # AEP Loading
    "load_aep_for_project",
    # Configuration
    "integrate_aep_into_config",
    "derive_capacity_factor_from_aep",
]
