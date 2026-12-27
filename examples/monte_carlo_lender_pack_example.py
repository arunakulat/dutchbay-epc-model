#!/usr/bin/env python
"""
Monte Carlo Lender Pack Example

Demonstrates complete end-to-end workflow for generating lender-grade
Monte Carlo risk analytics using the Sprint 18 MC refactoring.

Workflow:
1. Load base scenario configuration
2. Run Monte Carlo simulation with LHS sampling + optional correlation
3. Generate lender risk table with covenant breach metrics
4. Build CASPER-ready payload blocks
5. Export to Excel for lender packs

Usage:
    python examples/monte_carlo_lender_pack_example.py \
      --config scenarios/example_a.yaml \
      --n-trials 1000 \
      --output lender_pack.xlsx

Requirements:
    - analytics.mc (Sprint 18 refactored MC engine)
    - pandas (for DataFrame exports)
    - openpyxl (for Excel export)

Framework Compliance:
    GWTF R24: Docstring-first, minimal external docs
    CASPER: Pure workflow, no hidden side effects
    CESSPIT: Fail-fast on missing data
"""

from __future__ import annotations

import argparse
import math
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Mapping, Sequence

try:
    import pandas as pd
except ImportError:
    print("ERROR: pandas is required. Install with: pip install pandas")
    sys.exit(1)

try:
    import yaml
except ImportError:
    print("ERROR: PyYAML is required. Install with: pip install pyyaml")
    sys.exit(1)

from analytics.mc import (
    CovenantSpec,
    build_casper_risk_blocks,
    load_correlation_from_config,
    run_monte_carlo_analysis,
)
from analytics.mc.covenant import MIN_DSCR_COVENANT_PATHS, resolve_mc_section


def load_config(config_path: Path) -> Dict[str, Any]:
    """Load YAML configuration file.

    Args:
        config_path: Path to scenario YAML file

    Returns:
        Configuration dictionary

    Raises:
        FileNotFoundError: If config file doesn't exist
        yaml.YAMLError: If config is invalid YAML
    """
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with open(config_path, "r") as f:
        cfg = yaml.safe_load(f)

    if not isinstance(cfg, dict):
        raise ValueError(f"Config must be a dictionary, got {type(cfg)}")

    return cfg


def run_monte_carlo_simulation(
    *,
    config: Dict[str, Any],
    n_trials: int,
    seed: int,
) -> Any:
    """Run Monte Carlo simulation.

    Args:
        config: Base scenario configuration
        n_trials: Number of Monte Carlo trials
        seed: Random seed for reproducibility

    Returns:
        MonteCarloResult with raw trials + summary statistics

    Note:
        This function wraps analytics.mc.run_monte_carlo_analysis()
        and adds progress reporting.
    """
    print(f"\nRunning {n_trials} Monte Carlo trials...")

    # Load optional correlation from config
    correlation = load_correlation_from_config(config)
    if correlation and correlation.enabled:
        print(f"  ✓ Correlation enabled ({correlation.method})")

    # Run simulation
    result = run_monte_carlo_analysis(
        base_config=config,
        n_trials=n_trials,
        seed=seed,
        common_random_numbers=True,
        correlation=correlation,
    )

    print("  ✓ Simulation complete\n")
    return result


def generate_lender_pack(
    *,
    result: Any,
    covenant_floor: float,
    output_path: Path,
) -> None:
    """Generate lender pack Excel file.

    Args:
        result: MonteCarloResult from simulation
        covenant_floor: DSCR covenant floor (e.g., 1.30)
        output_path: Path for Excel output

    Creates:
        Excel file with multiple sheets:
        - Risk Table: P50/P90/P95 metrics + covenant stats
        - Covenant Summary: Breach probability and worst-case metrics
        - Metadata: Simulation parameters and execution info
    """
    print("Generating lender pack...")

    # Build CASPER-ready blocks
    covenant_spec = CovenantSpec(dscr_floor=covenant_floor)
    blocks = build_casper_risk_blocks(result, covenant=covenant_spec)

    # Extract components
    risk_table = blocks["lender_risk_table"]
    covenant_metrics = blocks["covenant"]

    # Display risk table
    print("\nLender Risk Table:")
    print(risk_table.to_string(index=False))

    # Display covenant metrics
    print("\nCovenant Metrics:")
    print(f"  DSCR Floor: {covenant_metrics['dscr_floor']:.2f}")
    print(f"  Breach Probability: {covenant_metrics['prob_breach']:.1%}")
    print(
        f"  Worst-Year DSCR (P95 downside): {covenant_metrics['worst_year_dscr_p95_downside']:.2f}"
    )
    print(f"  Number of Trials: {covenant_metrics['n_trials']}")

    # Export to Excel
    try:
        with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
            # Sheet 1: Risk Table
            risk_table.to_excel(writer, sheet_name="Risk Table", index=False)

            # Sheet 2: Covenant Summary
            covenant_df = pd.DataFrame(
                [{"Metric": k, "Value": v} for k, v in covenant_metrics.items()]
            )
            covenant_df.to_excel(writer, sheet_name="Covenant Summary", index=False)

            # Sheet 3: Metadata
            metadata = result.metadata
            metadata_df = pd.DataFrame(
                [{"Parameter": k, "Value": str(v)} for k, v in metadata.items()]
            )
            metadata_df.to_excel(writer, sheet_name="Metadata", index=False)

        print(f"\n✓ Lender pack exported to: {output_path}\n")

    except Exception as e:
        print(f"\nWARNING: Excel export failed: {e}")
        print("Ensure openpyxl is installed: pip install openpyxl\n")


def _require_positive_finite_float(raw: Any, label: str) -> float:
    """Validate that ``raw`` is a non-boolean, finite, strictly positive real number."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(
            f"{label} must be a finite positive number, got {type(raw).__name__}"
        )
    value = float(raw)
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{label} must be a finite positive number, got {raw!r}")
    return value


def _require_strict_int(raw: Any, label: str, *, minimum: int) -> int:
    """Validate that ``raw`` is a non-boolean integer at or above ``minimum``."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"{label} must be an integer, got {type(raw).__name__}")
    if raw < minimum:
        raise ValueError(f"{label} must be >= {minimum}, got {raw!r}")
    return int(raw)


def resolve_dscr_floor(config: Mapping[str, Any], cli_floor: Any = None) -> float:
    """Resolve the DSCR covenant floor using canonical ``MIN_DSCR_COVENANT_PATHS`` precedence.

    Args:
        config: Parsed scenario configuration mapping.
        cli_floor: Optional explicit ``--dscr-floor`` CLI override.

    Returns:
        Finite positive DSCR covenant floor as a ``float``.

    Raises:
        ValueError: If ``cli_floor`` or any declared YAML covenant candidate is boolean,
            non-numeric, non-finite, or non-positive, or if no covenant is declared.
    """
    if cli_floor is not None:
        return _require_positive_finite_float(cli_floor, "--dscr-floor")
    if not isinstance(config, Mapping):
        raise ValueError("scenario configuration must be a mapping")

    mc_section = resolve_mc_section(config)
    candidates: list[float] = []
    for dotted in MIN_DSCR_COVENANT_PATHS:
        section_name, key = dotted.split(".", 1)
        if section_name == "monte_carlo":
            block: Any = mc_section
        else:
            block = config.get(section_name)
            if block is not None and not isinstance(block, Mapping):
                raise ValueError(f"{section_name} section must be a mapping")
        if not isinstance(block, Mapping) or block.get(key) is None:
            continue
        candidates.append(_require_positive_finite_float(block[key], dotted))

    if candidates:
        return candidates[0]

    raise ValueError(
        "No DSCR covenant floor declared in scenario ("
        + ", ".join(MIN_DSCR_COVENANT_PATHS)
        + "); pass --dscr-floor explicitly."
    )


def resolve_n_trials(
    config: Mapping[str, Any], cli_trials: Any = None, default: int = 1000
) -> int:
    """Resolve trial count from CLI override, scenario ``monte_carlo`` block, or default."""
    default_count = _require_strict_int(default, "default", minimum=1)
    if cli_trials is not None:
        return _require_strict_int(cli_trials, "--n-trials", minimum=1)
    if not isinstance(config, Mapping):
        raise ValueError("scenario configuration must be a mapping")

    mc_block = resolve_mc_section(config)
    resolved: list[int] = []
    for key in ("n_scenarios", "n_trials"):
        if key in mc_block and mc_block[key] is not None:
            resolved.append(
                _require_strict_int(mc_block[key], f"monte_carlo.{key}", minimum=1)
            )
    return resolved[0] if resolved else default_count


def resolve_seed(
    config: Mapping[str, Any], cli_seed: Any = None, default: int = 123
) -> int:
    """Resolve RNG seed from CLI override, scenario ``monte_carlo.seed``, or default."""
    default_seed = _require_strict_int(default, "default", minimum=0)
    if cli_seed is not None:
        return _require_strict_int(cli_seed, "--seed", minimum=0)
    if not isinstance(config, Mapping):
        raise ValueError("scenario configuration must be a mapping")

    mc_block = resolve_mc_section(config)
    if "seed" in mc_block and mc_block["seed"] is not None:
        return _require_strict_int(mc_block["seed"], "monte_carlo.seed", minimum=0)
    return default_seed


def build_parser() -> argparse.ArgumentParser:
    """Build the scenario-neutral CLI parser for Monte Carlo lender pack generation."""
    parser = argparse.ArgumentParser(
        description="Generate Monte Carlo lender pack with covenant breach analytics",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Basic usage (reads DSCR floor, trial count, and seed from the scenario when present)
  python examples/monte_carlo_lender_pack_example.py \\
    --config scenarios/example_a.yaml \\
    --n-trials 1000

  # Custom DSCR floor and output path
  python examples/monte_carlo_lender_pack_example.py \\
    --config scenarios/example_a.yaml \\
    --n-trials 5000 \\
    --dscr-floor 1.25 \\
    --output custom_lender_pack.xlsx

  # Reproducible results with explicit seed
  python examples/monte_carlo_lender_pack_example.py \\
    --config scenarios/example_a.yaml \\
    --n-trials 1000 \\
    --seed 42
        """,
    )

    parser.add_argument(
        "--config",
        "--scenario",
        dest="config",
        type=Path,
        required=True,
        help="Path to scenario YAML configuration",
    )
    parser.add_argument(
        "--n-trials",
        type=int,
        default=None,
        help="Number of Monte Carlo trials (defaults to scenario monte_carlo count or 1000)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Random seed for reproducibility (defaults to scenario monte_carlo.seed or 123)",
    )
    parser.add_argument(
        "--dscr-floor",
        type=float,
        default=None,
        help="DSCR covenant floor (defaults to scenario min_dscr_covenant)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output Excel path (default: lender_pack_<scenario>_<date>.xlsx)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    """Main entry point for lender pack generation."""
    parser = build_parser()
    args = parser.parse_args(argv)

    # Banner
    print("=" * 50)
    print("  Monte Carlo Lender Pack Generator")
    print("  Sprint 18 - Lender-Grade Risk Analytics")
    print("=" * 50)

    try:
        # 1. Load configuration
        print(f"\nLoading config: {args.config}")
        config = load_config(args.config)
        scenario_name = config.get("scenario_name", args.config.stem)
        n_trials = resolve_n_trials(config, args.n_trials)
        seed = resolve_seed(config, args.seed)
        dscr_floor = resolve_dscr_floor(config, args.dscr_floor)
        print(f"  ✓ Scenario: {scenario_name}")

        # 2. Run Monte Carlo
        result = run_monte_carlo_simulation(
            config=config,
            n_trials=n_trials,
            seed=seed,
        )

        # 3. Determine output path
        if args.output is None:
            timestamp = datetime.now().strftime("%Y%m%d")
            output_path = Path(f"lender_pack_{scenario_name}_{timestamp}.xlsx")
        else:
            output_path = args.output

        # 4. Generate lender pack
        generate_lender_pack(
            result=result,
            covenant_floor=dscr_floor,
            output_path=output_path,
        )

        print("=" * 50)
        print("  ✓ Lender Pack Generation Complete")
        print("=" * 50)

    except Exception as e:
        print(f"\nERROR: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
