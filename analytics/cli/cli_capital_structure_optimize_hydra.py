"""Hydra CLI for the OPT-IN capital-structure optimizers (#740).

CANONICAL ENTRYPOINT for running the debt-tranche-mix and capex-contingency
optimizers from the command line. This is an ANALYSIS tool: it is invoked
explicitly and never participates in ``run_v14_pipeline``, so committed
scenarios are byte-identical whether or not this CLI is ever run.

Usage (run with the repo root on PYTHONPATH, as with the sibling Hydra CLIs):
    # Maximize equity NPV over the debt mix, DSCR + LLCR covenants (#1456: equity
    # NPV is the default objective; equity IRR can rank mixes backwards when the
    # equity cashflows change sign more than once):
    PYTHONPATH=. python analytics/cli/cli_capital_structure_optimize_hydra.py \\
        config=scenarios/dutchbay_lendercase_2025Q4.yaml \\
        mode=debt_mix objective_key=equity_npv direction=max \\
        'constraints=[{key: min_dscr_period, minimum: 1.30, maximum: null}, {key: llcr, minimum: 1.0, maximum: null}]'

    # Search the capex contingency fraction against the same objective:
    PYTHONPATH=. python analytics/cli/cli_capital_structure_optimize_hydra.py \\
        config=scenarios/dutchbay_lendercase_2025Q4.yaml \\
        mode=capex_contingency base_capex_usd=157206000 \\
        'contingency_bounds=[0.0, 0.15]' n_steps=6

Config:
    See conf/cli_capital_structure_optimize.yaml.

Output:
    Prints the ``CapitalStructureOptimizationResult`` payload as JSON to stdout
    (sorted keys), plus CLI metadata (``status``, ``config_path``, ``mode``).
    On a fail-loud infeasible search the payload still has ``status="success"``
    but ``feasible=false`` and a populated ``infeasible_reason`` (the search
    completed; no candidate met the covenants). Bad input / crashes print
    ``{"status": "error", ...}`` and exit 1. Hydra INFO logging may precede the
    JSON; parse from the first "{" line.

GWTF:
    - R3: Hydra-only (no argparse)
    - CLI-03: JSON outputs
    - CCCDIR/ARCH-04: scores only via analytics.evaluation_v14
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

import hydra
import yaml
from omegaconf import DictConfig, OmegaConf

from analytics.capital_structure_optimizer_v14 import (
    DEFAULT_OBJECTIVE_KEY,
    optimize_capex_contingency,
    optimize_debt_mix,
)
from analytics.contracts_v14 import CapitalStructureOptimizationResult
from app.reports.risk_debt_emit import parse_constraints, run_model_risk_debt

logger = logging.getLogger(__name__)

_CLI_CONF_PATH = (
    Path(__file__).resolve().parents[2] / "conf" / "cli_capital_structure_optimize.yaml"
)


def default_n_steps(path: Path = _CLI_CONF_PATH) -> int:
    """Load default grid resolution ``n_steps`` from ``conf/cli_capital_structure_optimize.yaml``."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    val = raw.get("n_steps") if isinstance(raw, Mapping) else None
    if isinstance(val, bool) or not isinstance(val, int) or val < 2:
        raise ValueError(f"{path}: n_steps must be an integer >= 2; got {val!r}")
    return int(val)


_MODES = ("debt_mix", "capex_contingency", "model_risk_debt")


def _pair(raw: Any, name: str) -> tuple[float, float]:
    """Coerce a 2-element config sequence to a ``(low, high)`` float tuple."""
    seq = OmegaConf.to_container(raw, resolve=True) if raw is not None else None
    if not isinstance(seq, (list, tuple)) or len(seq) != 2:
        raise ValueError(f"{name} must be a 2-element [low, high] list, got {raw!r}")
    return float(seq[0]), float(seq[1])


@hydra.main(
    version_base="1.3",
    config_path="../../conf",
    config_name="cli_capital_structure_optimize",
)
def main(cfg: DictConfig) -> None:
    """Hydra entrypoint for the capital-structure optimizers.

    Args:
        cfg: Config from conf/cli_capital_structure_optimize.yaml. Required:
            ``config`` (scenario path). Key knobs: ``mode`` (``debt_mix`` |
            ``capex_contingency``), ``objective_key``, ``direction``,
            ``constraints``, ``n_steps``, the mode-specific bounds, and
            (for capex mode) ``base_capex_usd``.

    Returns:
        None. Prints the JSON result payload to stdout; optionally writes it.

    Raises:
        SystemExit: On missing/invalid config (exit 1).
    """
    config_path = cfg.get("config")
    mode = str(cfg.get("mode", "debt_mix"))
    if not config_path:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": "Missing 'config' parameter",
                    "usage": (
                        "python analytics/cli/cli_capital_structure_optimize_hydra.py "
                        "config=scenarios/example.yaml mode=debt_mix"
                    ),
                },
                indent=2,
            )
        )
        raise SystemExit(1)

    try:
        if mode not in _MODES:
            raise ValueError(f"mode must be one of {_MODES}, got {mode!r}")

        objective_key = str(cfg.get("objective_key", DEFAULT_OBJECTIVE_KEY))
        direction = str(cfg.get("direction", "max"))
        raw_n_steps = cfg.get("n_steps")
        if isinstance(raw_n_steps, bool):
            raise ValueError("n_steps must be an integer >= 2")
        n_steps = default_n_steps() if raw_n_steps is None else int(raw_n_steps)
        constraints = parse_constraints(cfg.get("constraints"))

        result: CapitalStructureOptimizationResult
        if mode == "model_risk_debt":
            request_path = cfg.get("risk_request")
            if not request_path:
                raise ValueError("model_risk_debt requires risk_request JSON")
            payload = run_model_risk_debt(
                str(config_path),
                str(request_path),
                constraints,
                (
                    Path(str(cfg.get("risk_annexure_dir")))
                    if cfg.get("risk_annexure_dir")
                    else None
                ),
            )
        elif mode == "debt_mix":
            result = optimize_debt_mix(
                str(config_path),
                objective_key=objective_key,
                direction=direction,
                constraints=constraints,
                lkr_bounds=_pair(cfg.get("lkr_bounds"), "lkr_bounds"),
                dfi_bounds=_pair(cfg.get("dfi_bounds"), "dfi_bounds"),
                n_steps=n_steps,
            )
        else:
            base_capex_usd: Optional[float] = cfg.get("base_capex_usd")
            if base_capex_usd is None:
                raise ValueError(
                    "mode=capex_contingency requires 'base_capex_usd' (the base "
                    "capex USD excluding contingency)"
                )
            result = optimize_capex_contingency(
                str(config_path),
                base_capex_usd=float(base_capex_usd),
                objective_key=objective_key,
                direction=direction,
                constraints=constraints,
                contingency_bounds=_pair(
                    cfg.get("contingency_bounds"), "contingency_bounds"
                ),
                n_steps=n_steps,
            )

        if mode != "model_risk_debt":
            payload = asdict(result)
        payload["status"] = "success"
        payload["config_path"] = str(config_path)
        payload["mode"] = mode

        if bool(cfg.get("write_artifacts", True)):
            output_dir = Path(
                str(cfg.get("output_dir", "_out/capital_structure_optimize"))
            )
            output_dir.mkdir(parents=True, exist_ok=True)
            out_path = output_dir / f"capital_structure_optimize_{mode}.json"
            out_path.write_text(
                json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8"
            )
            logger.info("Wrote optimizer result to %s", out_path)

        print(json.dumps(payload, indent=2, sort_keys=True))

    except Exception as exc:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                    "config_path": str(config_path),
                    "mode": mode,
                },
                indent=2,
            )
        )
        logger.exception("Capital-structure optimization failed")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
