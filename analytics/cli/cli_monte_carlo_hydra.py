"""Hydra CLI wrapper for Monte Carlo analysis.

CANONICAL ENTRYPOINT: Use this instead of monte_carlo_v14.py (legacy CLI).

Wired to analytics.mc.engine.run_monte_carlo_analysis (the canonical functional
entrypoint over analytics.mc.engine.MonteCarloEngine).

Usage:
    python analytics/cli/cli_monte_carlo_hydra.py \\
        config=scenarios/dutchbay_lendercase_2025Q4.yaml \\
        n_trials=10000 \\
        seed=42 \\
        output_dir=_out/monte_carlo

Config:
    See conf/cli_monte_carlo.yaml for all parameters:
    - config: Scenario YAML file path (required)
    - n_trials: Number of Monte Carlo simulations (default: conf/cli_monte_carlo.yaml)
    - seed: Random seed for reproducibility (default: the scenario's own)
    - output_dir: Where to write results
    - write_artifacts: Write the result JSON to output_dir (default: true)

    The stochastic distributions are read from the scenario's
    ``monte_carlo.parameters`` block by analytics.mc.engine — NOT from this CLI
    config — so there is no stochastic_params/output_metrics knob here.

Output:
    Prints JSON to stdout (raw per-trial arrays are written only to the
    artifact file, not stdout). The top-level ``n_trials`` is the trial count
    actually evaluated (== ``metadata.n_trials``): on the opt-in Sobol sampler
    a non-power-of-two request is rounded UP to the next 2**m (#589), and the
    divergence is disclosed via ``metadata.sobol_n_requested`` /
    ``metadata.sobol_n_used`` (#647 — one artifact, one honest trial count):
    {{
      "status": "success",
      "n_trials": 10000,
      "seed": 42,
      "execution_time_seconds": 4.21,
      "summary": {{
        "project_npv": {{
          "mean": 45200000.0,
          "std": 6100000.0,
          "min": 31000000.0,
          "max": 58000000.0,
          "percentiles": {{"5": ..., "10": 38000000.0, "90": 52000000.0, "95": ...}}
        }},
        "project_irr": {{"mean": 0.145, ...}},
        "dscr_min": {{"mean": 1.42, ...}}
      }},
      "percentiles": {{"10": {{"project_npv": 38000000.0, ...}}, ...}},
      "metadata": {{"seed": 42, "sampler": "lhs", "n_trials": 10000, ...}},
      "config_path": "scenarios/dutchbay_lendercase_2025Q4.yaml",
      "output_dir": "_out/monte_carlo"
    }}

GWTF:
    - R3: Hydra-only (no argparse)
    - CLI-03: JSON outputs
    - R24: Google-style docstrings

CASPER:
    - Deterministic: seed parameter ensures reproducibility
    - Traceable: Logged trial count and distributions
    - Reproducible: Same seed + config → identical results

Author: Dutch Bay Wind Farm Team
Date: December 2025
Version: 1.1.0 (Wired to canonical analytics.mc.engine API)
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Mapping, cast

import hydra
from omegaconf import DictConfig, OmegaConf

from analytics.contracts_v14 import MonteCarloResult

# Canonical Monte Carlo engine (analytics.monte_carlo_v14 is a deprecated shim).
from analytics.mc.engine import run_monte_carlo_analysis
from analytics.output_paths import DEFAULT_MC_OUTPUT_ROOT, resolve_output_dir
from analytics.random_seeds import scenario_seed

logger = logging.getLogger(__name__)


def _derive_run_status(
    iterations: int,
    failed_iterations: int,
    toy_fallback_count: int,
    partial_trial_count: int = 0,
) -> str:
    """Classify an MC run for the CLI payload instead of hardcoding "success".

    - ``degenerate``: every trial fell back to TOY KPIs (no real evaluation succeeded) —
      the reported metrics are fabricated and must not read as a clean success.
    - ``degraded``: failed/toy trials or incomplete per-metric observations.
    - ``success``: all trials evaluated for real with complete metric coverage.
    """
    if iterations > 0 and toy_fallback_count >= iterations:
        return "degenerate"
    if toy_fallback_count > 0 or failed_iterations > 0 or partial_trial_count > 0:
        return "degraded"
    return "success"


@hydra.main(
    version_base="1.3",
    config_path="../../conf",
    config_name="cli_monte_carlo",
)
def main(cfg: DictConfig) -> None:
    """Hydra entrypoint for Monte Carlo analysis.

    Args:
        cfg: Hydra configuration from conf/cli_monte_carlo.yaml.
            Required:
                - config: Path to scenario YAML file
            Optional:
                - n_trials: Number of simulations (default: conf/cli_monte_carlo.yaml)
                - seed: Random seed (default: the scenario's own)
                - output_dir: Output directory (default: _out/monte_carlo)
                - write_artifacts: Write files (default: true)
                - run_scoped: Group artifacts under a per-run subdirectory of
                  output_dir (#735 slice-2; default false → path unchanged,
                  byte-identical).
                - run_id: Explicit run-scope subdirectory name; defaults to
                  analytics.output_paths.default_run_id() when run_scoped is set
                  and this is omitted. Ignored when run_scoped is false.
            Stochastic distributions come from the scenario's
            monte_carlo.parameters block (analytics.mc.engine), not this CLI.

    Returns:
        None. Prints JSON to stdout, optionally writes artifacts.

    Raises:
        SystemExit: If config validation fails or the simulation errors.

    Example:
        >>> python analytics/cli/cli_monte_carlo_hydra.py \\
        ...     config=scenarios/dutchbay_lendercase_2025Q4.yaml \\
        ...     n_trials=10000 \\
        ...     seed=42
        >>> # Output: {{"status": "success", "summary": {{...}}}}
    """
    # Validate the required parameters. The trial count stands in conf/cli_monte_carlo.yaml.
    config_path = cfg.get("config")
    declared_trials = cfg.get("n_trials")
    missing = "config" if not config_path else "n_trials"
    if not config_path or declared_trials is None:
        error_result: dict[str, Any] = {
            "status": "error",
            "error": f"Missing '{missing}' parameter",
            "usage": (
                "python analytics/cli/cli_monte_carlo_hydra.py "
                "config=scenarios/example.yaml "
                "[n_trials=<number>] "
                "[seed=<number>] "
                "[output_dir=_out/monte_carlo]"
            ),
        }
        print(json.dumps(error_result, indent=2))
        raise SystemExit(1)

    # Extract parameters from config. #735 slice-2: route output_dir through the single-source
    # resolver so this CLI's artifacts co-scope with the rest of a run. At the default
    # (run_scoped=False) the resolver returns the configured root unchanged (DEFAULT_MC_OUTPUT_ROOT
    # == "_out/monte_carlo"), so existing runs write to the same path — byte-identical; opt-in
    # run_scoped/run_id cfg knobs (default off/none) group the run under a per-run subdirectory.
    output_dir = resolve_output_dir(
        cfg.get("output_dir", DEFAULT_MC_OUTPUT_ROOT),
        run_scoped=bool(cfg.get("run_scoped", False)),
        run_id=cfg.get("run_id", None),
    )
    write_artifacts = bool(cfg.get("write_artifacts", True))
    n_trials = int(declared_trials)
    declared_seed = cfg.get("seed")
    seed = None if declared_seed is None else int(declared_seed)

    logger.info(
        "Monte Carlo analysis: config=%s, n_trials=%d, seed=%s, output_dir=%s",
        config_path,
        n_trials,
        seed,
        output_dir,
    )

    try:
        # =====================================================================
        # WIRED TO ENGINE: analytics.mc.engine.run_monte_carlo_analysis
        # =====================================================================

        # Load scenario as a DictConfig. MonteCarloEngine deep-converts this to
        # a plain dict internally, so the OmegaConf object can be passed as-is.
        cfg_obj = OmegaConf.load(str(config_path))
        if not isinstance(cfg_obj, DictConfig):
            raise TypeError(
                f"Config root must be a mapping (DictConfig), got {type(cfg_obj).__name__}"
            )

        if seed is None:
            seed = scenario_seed(cast("Mapping[str, Any]", cfg_obj), "command_line")

        # Run simulation via the canonical functional entrypoint. n_trials and
        # seed are passed through to MonteCarloEngine(seed=...).run(n_trials=...).
        start = time.perf_counter()
        result: MonteCarloResult = run_monte_carlo_analysis(
            base_config=cast("Mapping[str, Any]", cfg_obj),
            n_trials=n_trials,
            seed=seed,
        )
        execution_time_seconds = time.perf_counter() - start

        # MonteCarloResult is a frozen dataclass (analytics.contracts_v14), not a
        # dict: consume its attributes rather than subscripting. There is no
        # execution_time_seconds field on the result, so the CLI measures it.
        #
        # Derive status from the actual run instead of hardcoding "success": a run where
        # every trial fell back to TOY KPIs (real evaluation failed on all of them) was
        # previously reported as success with fabricated metrics. toy_fallback_count ==
        # iterations means NO real evaluation succeeded -> degenerate; any toy fallback or
        # failed trial -> degraded; otherwise -> success.
        iterations = result.iterations or n_trials
        toy_fallback_count = int(
            (result.metadata or {}).get("toy_fallback_count", 0) or 0
        )
        success_rate_pct = result.success_rate()
        partial_trial_count = int(result.metadata.get("partial_trial_count", 0))
        status = _derive_run_status(
            iterations,
            result.failed_iterations,
            toy_fallback_count,
            partial_trial_count,
        )

        # #647: report the trial count actually EVALUATED, not the request. The engine
        # re-derives n from the sample matrix (the opt-in Sobol sampler rounds a
        # non-power-of-two request UP to the next 2**m and uses ALL points, #589) and
        # stamps it in metadata["n_trials"], disclosing any divergence via
        # metadata["sobol_n_requested"]/["sobol_n_used"]. Echoing the requested count at
        # the top level put two conflicting n_trials in the same artifact; source it
        # from the result so the artifact tells one story. Default lhs path: used ==
        # requested, so this is a no-op there.
        n_trials_used = int((result.metadata or {}).get("n_trials", n_trials))

        payload: dict[str, Any] = {
            "status": status,
            "success_rate_pct": round(success_rate_pct, 2),
            "failed_iterations": result.failed_iterations,
            "toy_fallback_count": toy_fallback_count,
            "partial_trial_count": partial_trial_count,
            "n_trials": n_trials_used,
            "seed": seed,
            "execution_time_seconds": round(execution_time_seconds, 4),
            "summary": result.summary,
            "percentiles": result.percentiles,
            "metadata": result.metadata,
            "config_path": str(config_path),
            "output_dir": str(output_dir),
        }

        if status != "success":
            logger.warning(
                "Monte Carlo run is %s: %d/%d toy trials, %d failed, %d with partial "
                "metric coverage (evaluation success_rate=%.1f%%). Inspect metric_coverage "
                "before relying on metric-specific bands.",
                status,
                toy_fallback_count,
                iterations,
                result.failed_iterations,
                partial_trial_count,
                success_rate_pct,
            )

        logger.info(
            "Monte Carlo analysis complete: %d trials, execution_time=%.2fs",
            n_trials_used,
            execution_time_seconds,
        )

        # Optional artifact writing. Reaching this point means the run
        # succeeded (a failure would have raised and been caught below). The
        # artifact carries the full result, including raw per-trial arrays for
        # lender-grade downstream analytics (breach probability, downside).
        if write_artifacts:
            output_dir.mkdir(parents=True, exist_ok=True)

            artifact = dict(payload)
            artifact["trials"] = result.trials

            summary_path = output_dir / "monte_carlo_summary.json"
            summary_path.write_text(
                json.dumps(artifact, indent=2, sort_keys=True), encoding="utf-8"
            )
            logger.info("Wrote Monte Carlo results to %s", summary_path)

        # Print JSON to stdout (CLI-03 compliance). Raw trial arrays are
        # intentionally omitted from stdout to keep it consumable by CI tooling.
        print(json.dumps(payload, indent=2, sort_keys=True))

    except Exception as e:
        # Error handling with structured JSON output
        error_result = {
            "status": "error",
            "error": str(e),
            "error_type": type(e).__name__,
            "config_path": str(config_path),
            # REQUESTED count: the run failed before producing a result, so there is no
            # engine metadata (and no evaluated/Sobol-rounded count) to report (#647).
            "n_trials": n_trials,
            "seed": seed,
        }
        print(json.dumps(error_result, indent=2))
        logger.exception("Monte Carlo analysis failed")
        raise SystemExit(1) from e


if __name__ == "__main__":
    main()
