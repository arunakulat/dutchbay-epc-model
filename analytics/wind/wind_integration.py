#!/usr/bin/env python
"""Legacy, off-path AEP compatibility helpers (#1615).

Not a production wind-to-finance bridge. Use the canonical ``wind_resource``
frozen-export contract and ``wind_resource.cashflow_adapter`` for live finance.
These helpers retain historical behavior for existing compatibility callers.
The standalone AEP Monte Carlo driver and its wrappers were retired under #1615.
"""

from __future__ import annotations

import logging
import math
import numbers
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# Optional imports (graceful degradation if wind modules not available)
try:
    from analytics.loader.aep_loader import load_aep_from_summary

    WIND_MODULES_AVAILABLE = True
except ImportError:
    logger.warning(
        "Wind analytics modules not available; "
        "wind integration features will be disabled. "
        "Install wind modules or check import paths."
    )
    WIND_MODULES_AVAILABLE = False


# ═════════════════════════════════════════════════════════════════════════════
# AEP LOADING
# ═════════════════════════════════════════════════════════════════════════════


def load_aep_for_project(
    aep_summary_path: str,
    validate_manifest: bool = True,
) -> Dict[str, Any]:
    """Load AEP data from Data Lake with provenance validation.

    Wrapper around analytics.loader.aep_loader.load_aep_from_summary
    with project-specific conventions.

    Args:
        aep_summary_path: Path to AEP summary JSON file
        validate_manifest: If True, validates source_id against approved manifest

    Returns:
        AEP data dict with:
            - net_site_aep_gwh: Annual energy production (GWh)
            - capacity_factor: Net site capacity factor
            - n_turbines: Number of turbines
            - rated_power_kw: Rated power per turbine
            - source_id: Data source identifier
            - provenance: Audit trail metadata

    Raises:
        ImportError: If wind modules not available
        FileNotFoundError: If aep_summary_path not found
        KeyError: If source_id not in approved manifest

    Example:
        >>> aep_data = load_aep_for_project(
        ...     aep_summary_path='tests/mocks/aep_summary_dutchbay.json'
        ... )
        >>> aep_data['net_site_aep_gwh']
        485.32
        >>> aep_data['provenance']['iec_standard_version']
        '61400-12-1:2022'
    """
    if not WIND_MODULES_AVAILABLE:
        raise ImportError(
            "Wind analytics modules not available. "
            "Cannot load AEP from Data Lake. "
            "Ensure analytics.loader.aep_loader is installed."
        )

    logger.info("Loading AEP from Data Lake: %s", aep_summary_path)

    aep_data = load_aep_from_summary(
        path=aep_summary_path, validate_manifest=validate_manifest
    )

    logger.info(
        "AEP loaded: %.2f GWh, CF=%.2f%%, Source=%s",
        aep_data["net_site_aep_gwh"],
        aep_data["capacity_factor"] * 100,
        aep_data["source_id"],
    )

    return aep_data


# ═════════════════════════════════════════════════════════════════════════════
# CONFIG INTEGRATION
# ═════════════════════════════════════════════════════════════════════════════


def _require_finite_real(value: Any, name: str) -> float:
    """Validate that ``value`` is a finite real scalar (rejecting bool/np.bool_)."""
    if (
        isinstance(value, bool)
        or type(value).__name__ == "bool_"
        or not isinstance(value, numbers.Real)
    ):
        raise ValueError(f"{name} must be a finite real number, got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return out


def derive_capacity_factor_from_aep(
    net_aep_gwh: float,
    capacity_mw: float,
) -> float:
    """Reverse-engineer the (annual) capacity factor from net AEP.

    Formula (matches the implementation):
        CF = net_aep_gwh / (capacity_mw * 8.760)
    where 8.760 GWh/MW is one year at 100% output (8760 h). net_aep_gwh is an ANNUAL
    figure, so project life does not enter — the previous ``project_life_years`` parameter
    and the ``... * project_life_years / 1000`` docstring formula were both dead/wrong (the
    code never used the parameter).

    Args:
        net_aep_gwh: Net ANNUAL energy production (GWh/year)
        capacity_mw: Installed capacity (MW)

    Returns:
        Capacity factor (0-1 decimal)

    Raises:
        ValueError: If inputs invalid or CF outside realistic range

    Example:
        >>> cf = derive_capacity_factor_from_aep(net_aep_gwh=473.8, capacity_mw=150.0)
        >>> round(cf, 3)
        0.36
    """
    capacity_val = _require_finite_real(capacity_mw, "capacity_mw")
    if capacity_val <= 0.0:
        raise ValueError(f"capacity_mw must be positive, got {capacity_mw}")

    net_aep_val = _require_finite_real(net_aep_gwh, "net_aep_gwh")
    if net_aep_val < 0.0:
        raise ValueError(f"net_aep_gwh cannot be negative, got {net_aep_gwh}")

    # Annual energy at 100% CF (GWh/year)
    max_annual_energy_gwh = capacity_val * 8.760  # 8760 hours = 8.76 MWh/MW

    # Capacity factor (average over project life)
    cf = net_aep_val / max_annual_energy_gwh

    # Validation: CF should be in [0, 1]
    if cf < 0 or cf > 1:
        raise ValueError(
            f"Derived capacity factor {cf:.3f} outside valid range [0, 1]. "
            f"Check inputs: net_aep_gwh={net_aep_gwh}, capacity_mw={capacity_mw}"
        )

    # Warn if CF outside typical wind range
    if cf < 0.15 or cf > 0.60:
        logger.warning(
            "Derived capacity factor %.2f%% outside typical wind range [15%%, 60%%]. "
            "Verify AEP data quality.",
            cf * 100,
        )

    return cf


def integrate_aep_into_config(
    config: Dict[str, Any],
    aep_data: Optional[Dict[str, Any]] = None,
    aep_summary_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a legacy AEP configuration block for off-path compatibility.

    This does not establish canonical frozen-export provenance or authorize
    production finance consumption. Use the wind_resource adapter instead.

    Two modes supported:
    1. Direct AEP data injection (aep_data provided)
    2. Load from Data Lake (aep_summary_path provided)

    Args:
        config: Finance config dict
        aep_data: Pre-loaded AEP data (from load_aep_for_project)
        aep_summary_path: Path to load AEP from Data Lake

    Returns:
        Updated config with 'aep' block:
            - net_aep_gwh: Annual energy production
            - capacity_factor: Derived CF (for reference)
            - source_id: Data source identifier
            - provenance: Audit trail

    Example:
        >>> # Mode 1: Direct injection
        >>> config_updated = integrate_aep_into_config(
        ...     config=base_config,
        ...     aep_data={'net_site_aep_gwh': 485.32, ...}
        ... )

        >>> # Mode 2: Load from Data Lake
        >>> config_updated = integrate_aep_into_config(
        ...     config=base_config,
        ...     aep_summary_path='tests/mocks/aep_summary_dutchbay.json'
        ... )
    """
    # Make a copy to avoid mutating input
    config = dict(config)

    # Determine mode
    if aep_data is None and aep_summary_path is not None:
        # Load from Data Lake
        aep_data = load_aep_for_project(aep_summary_path)

    if aep_data is None:
        logger.warning(
            "No AEP data provided; config will use capacity_factor as fallback"
        )
        return config

    # Extract capacity from config
    capacity_mw = None
    for path in [
        ("project", "capacity_mw"),
        ("project", "capacity"),
        ("parameters", "capacity_mw"),
    ]:
        val: Any = config
        for key in path:
            val = val.get(key)
            if val is None:
                break
        if val is not None:
            capacity_mw = float(val)
            break

    if capacity_mw is None:
        raise ValueError(
            "Cannot integrate AEP: capacity_mw not found in config. "
            "Provide project.capacity_mw or parameters.capacity_mw."
        )

    # Determine AEP value (the summary's P50 net site AEP)
    net_aep_gwh = aep_data["net_site_aep_gwh"]

    # Derive capacity factor
    cf_derived = derive_capacity_factor_from_aep(
        net_aep_gwh=net_aep_gwh, capacity_mw=capacity_mw
    )

    # Build AEP block for config
    aep_block = {
        "net_aep_gwh": net_aep_gwh,
        "capacity_factor_derived": cf_derived,
        "source_id": aep_data.get("source_id"),
        "source_type": aep_data.get("source_type"),
        "provenance": aep_data.get("provenance"),
    }

    config["aep"] = aep_block

    logger.info(
        "Integrated AEP into config: %.2f GWh (CF=%.2f%%)",
        net_aep_gwh,
        cf_derived * 100,
    )

    return config


__all__ = [
    "WIND_MODULES_AVAILABLE",
    "load_aep_for_project",
    "derive_capacity_factor_from_aep",
    "integrate_aep_into_config",
]
