"""Wind Analytics Package.

This package provides wind resource analysis and integration utilities for
the DutchBay v14 financial model, including AEP (Annual Energy Production)
loading and configuration integration. The standalone AEP Monte Carlo wrappers
were retired under #1615.

Modules:
    wind_integration: High-level wind-to-finance integration bridge.
                     Provides AEP loading and config injection functions.


Public API:
    # AEP Loading
    load_aep_for_project: Load AEP data from Data Lake with provenance

    # Configuration
    integrate_aep_into_config: Inject AEP data into finance config
    derive_capacity_factor_from_aep: Reverse-engineer CF from AEP

    # Constants
    WIND_MODULES_AVAILABLE: Flag for optional wind analytics availability

Usage:
    # AEP Loading
    from analytics.wind import load_aep_for_project

    aep_data = load_aep_for_project(
        aep_summary_path='tests/mocks/aep_summary_dutchbay.json'
    )

    # Config Integration
    from analytics.wind import integrate_aep_into_config

    config_updated = integrate_aep_into_config(
        config=base_config,
        aep_data=aep_data
    )

Framework Compliance:
    - GWTF ARCH-01: Config-driven (no hardcoded values)
    - GWTF R3: Type-safe with comprehensive docstrings
    - CASPER: Lender-grade AEP provenance tracking
    - CESSPIT: Fail-fast validation, clear error messages

Migration:
    - Priority 4 (Wind Modules)
    - 2 files moved from analytics/ root
    - 2 backward compatibility shims created
    - Clean isolation of wind analytics subsystem

Author: Dutch Bay Wind Farm Team
Date: December 2025
Version: 1.0.0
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
