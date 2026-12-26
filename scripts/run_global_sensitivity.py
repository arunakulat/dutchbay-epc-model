#!/usr/bin/env python
"""Run a GLOBAL (variance-based) sensitivity analysis on a scenario — review chunk C6.

A thin, CASPER/GWTF-compliant CLI around :mod:`analytics.sensitivity.global_sa`. Unlike the
one-way tornado (``scripts/run_multi_tech_tornado.py`` / ``analytics.sensitivity``), which is
LOCAL and cannot see driver interactions, this runs SALib **Morris** screening (cheap, ranks
drivers) or **Sobol** indices (first-order ``S1`` vs total-order ``ST`` — ``ST >> S1`` flags
interactions) over the SAME ``monte_carlo.parameters`` drivers via the canonical
``evaluate_with_overrides`` gateway. Opt-in, additive, KPI-neutral.

Examples
--------
Morris screening (default, cheap) to stdout::

    python scripts/run_global_sensitivity.py \\
      --config scenarios/dutchbay_lendercase_2025Q4.yaml --method morris

Sobol indices for one metric to a CSV (cost ~ n*(D+2) pipeline runs)::

    python scripts/run_global_sensitivity.py \\
      --config scenarios/dutchbay_lendercase_2025Q4.yaml \\
      --method sobol --metric project_irr --n 256 --output out/global_sa.csv

PAWN (moment-independent, KS-based) — robust on skewed / covenant-pinned KPIs where
Sobol misbehaves (cost ~ n pipeline runs)::

    python scripts/run_global_sensitivity.py \\
      --config scenarios/dutchbay_lendercase_2025Q4.yaml \\
      --method pawn --metric min_dscr --n 256 --s 10

Morris with an OPTIMISED trajectory subset (#617 — Campolongo/Ruano spread-maximising
selection; cost ~ optimal_trajectories*(D+1) runs, OSeMOSYS "10-from-100" guidance)::

    python scripts/run_global_sensitivity.py \\
      --config scenarios/dutchbay_lendercase_2025Q4.yaml \\
      --method morris --n 100 --optimal-trajectories 10

See ``docs/SENSITIVITY_DECISION_TREE.md`` for which method to reach for.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, List, Mapping

# Repo-root bootstrap so "python scripts/..." works before an editable install.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from analytics.sensitivity.global_sa import DEFAULT_METRICS  # noqa: E402

_DEFAULTS_PATH = REPO_ROOT / "config" / "defaults.yaml"


def _default_global_sa_counts(path: Path = _DEFAULTS_PATH) -> dict[str, int]:
    """Load default Morris/Sobol/PAWN sample counts from ``config/defaults.yaml``."""
    import yaml

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    defaults = raw.get("defaults") if isinstance(raw, Mapping) else None
    block = (
        defaults.get("global_sensitivity") if isinstance(defaults, Mapping) else None
    )
    if not isinstance(block, Mapping):
        raise ValueError(f"{path}: missing defaults.global_sensitivity block")
    keys = ("morris_trajectories", "sobol_n", "pawn_n", "pawn_slices")
    out: dict[str, int] = {}
    for key in keys:
        val = block.get(key)
        if isinstance(val, bool) or not isinstance(val, int) or val < 1:
            raise ValueError(
                f"{path}: defaults.global_sensitivity.{key} must be a positive integer; got {val!r}"
            )
        out[key] = int(val)
    return out


def _parse_args(argv: List[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Global (Morris/Sobol) sensitivity analysis."
    )
    p.add_argument(
        "--config",
        required=True,
        help="Scenario YAML (with a monte_carlo.parameters block).",
    )
    p.add_argument(
        "--method",
        choices=["morris", "sobol", "pawn"],
        default="morris",
        help=(
            "morris = cheap screening (default); sobol = S1/ST variance "
            "decomposition; pawn = moment-independent KS index (robust on "
            "skewed / covenant-pinned KPIs where Sobol misbehaves)."
        ),
    )
    p.add_argument(
        "--metric",
        action="append",
        dest="metrics",
        help=f"KPI to decompose (repeatable). Default: {', '.join(DEFAULT_METRICS)}.",
    )
    p.add_argument(
        "--n",
        type=int,
        default=None,
        help=(
            "Sobol base sample N or PAWN LHS sample N (default 256); Morris "
            "trajectories (default 16)."
        ),
    )
    p.add_argument(
        "--s",
        type=int,
        default=None,
        help="PAWN conditioning slices S (default 10); ignored for morris/sobol.",
    )
    p.add_argument(
        "--optimal-trajectories",
        type=int,
        default=None,
        dest="optimal_trajectories",
        help=(
            "Morris only: select this many optimised trajectories (Campolongo/Ruano "
            "spread-maximising subset) from the --n candidate pool; must be "
            "2 <= k < n_trajectories. Omit for vanilla Morris."
        ),
    )
    p.add_argument("--output", default=None, help="CSV output path (default: stdout).")
    args = p.parse_args(argv)
    if args.optimal_trajectories is not None and args.method != "morris":
        p.error(
            "--optimal-trajectories is a Morris-only knob (SALib's optimal-trajectory "
            f"subset selection); it cannot be combined with --method {args.method}."
        )
    return args


def _flag_suffix(block: Mapping[str, Any]) -> str:
    """Human ' (FLAG: reason)' suffix disclosing a flat / NaN-poisoned metric block.

    CESSPIT fail-loud: a metric flagged ``flat_metric`` (covenant-pinned / degenerate)
    or ``nan_poisoned`` (#644) carries zeroed indices and an insertion-order ranking —
    the headline must say so, not present the zeroed ranking as an influence ranking.
    Returns an empty string for a normally-analyzed block.
    """
    if block.get("nan_poisoned"):
        reason = block.get("nan_poisoned_reason", "non-finite outputs over the sweep")
        return f" (NaN-POISONED: {reason})"
    if block.get("flat_metric"):
        reason = block.get("flat_metric_reason", "the metric does not move")
        return f" (FLAT: {reason})"
    return ""


def _remaining(total: object, excluded: object) -> int | None:
    """Keep unknown coverage unknown rather than fabricate a zero count."""
    if type(total) is int and type(excluded) is int:
        return total - excluded
    return None


def _morris_disclosure(block: Mapping[str, Any]) -> dict[str, Any]:
    """Describe metric availability and the actually retained trajectory sample."""
    coverage = block.get("coverage") or block.get("masked") or {}
    if block.get("nan_poisoned"):
        status = "unavailable"
        reason = block.get("nan_poisoned_reason") or "non-finite outputs over the sweep"
    elif block.get("flat_metric"):
        status = "flat"
        reason = block.get("flat_metric_reason") or "the finite metric does not move"
    elif block.get("ranking_available") is False:
        status = "unavailable"
        reason = (
            block.get("ranking_unavailable_reason") or "Influence ranking unavailable."
        )
    elif coverage.get("n_units_dropped"):
        status = "finite_subset"
        reason = "Computed on complete finite trajectories only."
    else:
        status, reason = "computed", ""
    return {
        "status": status,
        "reason": reason,
        "n_rows": coverage.get("n_rows"),
        "n_defined_rows": _remaining(
            coverage.get("n_rows"), coverage.get("n_nonfinite_rows")
        ),
        "n_used_rows": coverage.get("n_analyzed_rows"),
        "n_retained_rows": _remaining(
            coverage.get("n_rows"), coverage.get("n_rows_dropped")
        ),
        "n_trajectories": coverage.get("n_units"),
        "n_used_trajectories": coverage.get("n_analyzed_trajectories"),
        "n_retained_trajectories": _remaining(
            coverage.get("n_units"), coverage.get("n_units_dropped")
        ),
        "n_nonfinite_rows": coverage.get("n_nonfinite_rows"),
        "n_dropped_trajectories": coverage.get("n_units_dropped"),
        "ranking_available": block.get(
            "ranking_available",
            not (block.get("nan_poisoned") or block.get("flat_metric")),
        ),
    }


def _rows(result: Mapping[str, Any]) -> List[dict[str, Any]]:
    """Export units, Morris status and coverage; leave unavailable influence cells missing.

    Morris gains additive disclosure columns. Its finite numeric columns retain their
    existing rounding; unavailable compatibility placeholders become missing cells.
    The other methods keep their existing row schema.
    """
    out: List[dict[str, Any]] = []
    method = result["method"]
    for metric, block in result["metrics"].items():
        for driver, vals in block["drivers"].items():
            row = {
                "metric": metric,
                "metric_unit": result["response_units"][metric],
                "driver": driver,
                "method": method,
            }
            unavailable = (
                method == "morris"
                and _morris_disclosure(block)["status"] == "unavailable"
            )
            row.update(
                {
                    k: (
                        None
                        if unavailable
                        else round(v, 6) if isinstance(v, float) else v
                    )
                    for k, v in vals.items()
                }
            )
            if method == "morris":
                row.update(_morris_disclosure(block))
            out.append(row)
    return out


def main(argv: List[str] | None = None) -> int:
    args = _parse_args(argv)
    metrics = tuple(args.metrics) if args.metrics else DEFAULT_METRICS

    # CASPER: SALib is optional — fail with a clear, actionable message, not a stack trace.
    try:
        from analytics.sensitivity.global_sa import (
            run_morris,
            run_pawn,
            run_sobol,
        )

        defaults = (
            _default_global_sa_counts()
            if (args.n is None or (args.method == "pawn" and args.s is None))
            else {}
        )
        if args.method == "morris":
            result = run_morris(
                args.config,
                metrics=metrics,
                n_trajectories=(
                    args.n if args.n is not None else defaults["morris_trajectories"]
                ),
                optimal_trajectories=args.optimal_trajectories,
            )
        elif args.method == "pawn":
            # run_pawn takes n= (LHS sample) and s= (conditioning slices) — NOT
            # n_trajectories=. See analytics.sensitivity.global_sa.run_pawn.
            result = run_pawn(
                args.config,
                metrics=metrics,
                n=args.n if args.n is not None else defaults["pawn_n"],
                s=args.s if args.s is not None else defaults["pawn_slices"],
            )
        else:
            result = run_sobol(
                args.config,
                metrics=metrics,
                n=args.n if args.n is not None else defaults["sobol_n"],
            )
    except ImportError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except (ValueError, FileNotFoundError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    import pandas as pd

    df = pd.DataFrame(_rows(result))
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(args.output, index=False)
        print(
            f"Wrote {len(df)} rows to {args.output} ({result['n_runs']} pipeline evals).",
            file=sys.stderr,
        )
    else:
        print(df.to_string(index=False))

    # What the numbers mean, and what this run did not test (#1991, R09).
    print(f"Indices: {result['index_scale']}.", file=sys.stderr)
    for driver, reason in result["drivers_not_varied"].items():
        print(f"Held at base: {driver} ({reason}).", file=sys.stderr)

    # Lender headline to stderr.
    for metric, block in result["metrics"].items():
        if args.method == "sobol":
            flag = (
                " (INTERACTIONS present: ST >> S1)"
                if block.get("interactions_present")
                else ""
            )
            ranked = sorted(
                block["drivers"], key=lambda k: block["drivers"][k]["ST"], reverse=True
            )
            print(
                f"[{metric}] total-order (ST) ranking: {ranked}{flag}", file=sys.stderr
            )
        elif args.method == "pawn":
            # PAWN ranks by the median KS statistic per driver (block["ranking"] is
            # already median-sorted by run_pawn). Disclose the flat / NaN-poisoned
            # flags (CESSPIT: a zeroed ranking on a covenant-pinned or NaN-poisoned
            # metric is not evidence of driver influence).
            flag = _flag_suffix(block)
            print(
                f"[{metric}] PAWN median-KS ranking: {block['ranking']}{flag}",
                file=sys.stderr,
            )
        else:
            disclosure = _morris_disclosure(block)
            ranking = (
                block["ranking"] if disclosure["ranking_available"] else "unavailable"
            )
            coverage = (
                f"used trajectories {disclosure['n_used_trajectories']}/"
                f"{disclosure['n_trajectories']}, used rows {disclosure['n_used_rows']}/"
                f"{disclosure['n_rows']}, finite rows {disclosure['n_defined_rows']}/"
                f"{disclosure['n_rows']}"
            )
            print(
                f"[{metric}] mu_star ranking: {ranking}{_flag_suffix(block)}; {coverage}; {disclosure['reason']}",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
