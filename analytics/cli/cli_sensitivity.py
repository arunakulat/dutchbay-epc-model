"""⚠️ DEPRECATED: Use analytics/cli/cli_sensitivity_hydra.py instead.

This script uses argparse (not Hydra-compliant) and will be removed in Sprint 18.

MIGRATION PATH:

OLD (argparse):
    python analytics/cli/cli_sensitivity.py \\
        scenarios/dutchbay_lendercase_2025Q4.yaml \\
        --metric project_irr \\
        --output sensitivity_results.json

NEW (Hydra):
    python analytics/cli/cli_sensitivity_hydra.py \\
        config=scenarios/dutchbay_lendercase_2025Q4.yaml \\
        output_dir=_out/sensitivity \\
        write_artifacts=true

BENEFITS OF MIGRATION:
- ✅ GWTF R3 compliant (Hydra-only)
- ✅ Config-driven parameters (CCCDIR)
- ✅ Richer shock definitions
- ✅ Multiple metrics tracked
- ✅ JSON-first output (CLI-03)

CANONICAL LOCATION:
    analytics/cli/cli_sensitivity_hydra.py

REMOVAL PLANNED: Sprint 18 (Q1 2026)

Status: LEGACY (Argparse-based)
GWTF: R3 VIOLATION (Use Hydra wrapper instead)
"""

from __future__ import annotations

import sys
import warnings

# Issue deprecation warning on import
warnings.warn(
    "analytics.cli.cli_sensitivity is DEPRECATED and retired. "
    "Use analytics.cli.cli_sensitivity_hydra.py instead (Hydra-based). "
    "See module docstring for migration path.",
    DeprecationWarning,
    stacklevel=2,
)


def main() -> None:
    """Retired legacy sensitivity entrypoint (DEPRECATED).

    ⚠️ DEPRECATED: Use analytics/cli/cli_sensitivity_hydra.py instead.
    Argparse execution has been retired under GWTF R3 (Hydra-only).
    """
    print(
        "ERROR: analytics/cli/cli_sensitivity.py is retired (GWTF R3). "
        "Use: python analytics/cli/cli_sensitivity_hydra.py config=<scenario.yaml>",
        file=sys.stderr,
    )
    raise SystemExit(2)


if __name__ == "__main__":
    main()
