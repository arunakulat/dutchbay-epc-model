"""Probabilistic CAPEX — Monte Carlo over the cost distribution through the finance engine.

Best practice (and the AACE QRA spirit) treats CAPEX as a distribution, not a point
estimate, and propagates it to P-level economics. This samples total CAPEX ~ Normal(base,
sigma) — sigma from the QRA (``capex.contingency.base_cost_uncertainty_pct``) or
``capex.uncertainty_pct`` or an explicit override — runs the v14 pipeline per draw (so the
dual-DSCR debt sizer re-solves at each cost), and returns the percentile economics.

Percentile convention: STRAIGHT percentiles (p10/p50/p90 = numpy.percentile(arr, 10/50/90)).
For CAPEX, p90 is the HIGH (adverse) cost; for project/equity IRR, NPV and min DSCR
(higher = better), p10 is the ADVERSE (downside) value.
"""

from __future__ import annotations

import copy
import logging
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Union

from analytics.random_seeds import SEEDS

logger = logging.getLogger(__name__)


def _apply_estimate_class_floor(config: Mapping[str, Any], sigma_pct: float) -> float:
    """Sanity-floor the CAPEX 1-sigma to the AACE estimate class's implied spread.

    A configured spread tighter than the estimate's class implies understates cost risk;
    the band (config/defaults.yaml) provides the floor and a warning. Resolution failures
    are non-fatal (the floor is a guard, not a gate).
    """
    try:
        from analytics.cost.estimate_class import resolve_accuracy_band

        band = resolve_accuracy_band(config)
    except Exception:  # pragma: no cover - missing/blank config must not break the MC
        return sigma_pct
    implied = band.implied_sigma_pct
    if sigma_pct < implied:
        logger.warning(
            "CAPEX MC sigma %.2f%% is tighter than AACE Class %d implies (%.2f%%); "
            "flooring to the class band.",
            sigma_pct,
            band.estimate_class,
            implied,
        )
        return implied
    return sigma_pct


@dataclass(frozen=True)
class CapexMcResult:
    n_samples: int
    sigma_pct: float
    base_capex_usd: float
    seed: int
    capex_usd: Dict[str, float]
    project_irr: Dict[str, float]
    equity_irr: Dict[str, float]
    project_npv_usd: Dict[str, float]
    min_dscr: Dict[str, float]

    def as_dict(self) -> Dict[str, Any]:
        return {
            "n_samples": self.n_samples,
            "sigma_pct": self.sigma_pct,
            "base_capex_usd": round(self.base_capex_usd, 2),
            "seed": self.seed,
            "capex_usd": self.capex_usd,
            "project_irr": self.project_irr,
            "equity_irr": self.equity_irr,
            "project_npv_usd": self.project_npv_usd,
            "min_dscr": self.min_dscr,
        }


def resolve_capex_sigma_pct(
    config: Mapping[str, Any], override: Optional[float] = None
) -> float:
    """The 1-sigma % on CAPEX: explicit override, else the QRA uncertainty, else uncertainty_pct."""
    if override is not None:
        return float(override)
    capex = config.get("capex")
    capex = capex if isinstance(capex, Mapping) else {}
    cont = capex.get("contingency")
    cont = cont if isinstance(cont, Mapping) else {}
    for candidate in (
        cont.get("base_cost_uncertainty_pct"),
        capex.get("uncertainty_pct"),
    ):
        if candidate is not None:
            return float(candidate)
    raise ValueError(
        "No CAPEX uncertainty found: set capex.contingency.base_cost_uncertainty_pct, "
        "capex.uncertainty_pct, or pass sigma_pct."
    )


def run_capex_mc(
    config: Union[str, Mapping[str, Any]],
    *,
    n_samples: int = 200,
    sigma_pct: Optional[float] = None,
    seed: int = SEEDS["capex"],
    percentiles: Sequence[int] = (10, 50, 90),
) -> CapexMcResult:
    """Monte Carlo the total CAPEX and propagate to percentile finance KPIs."""
    import numpy as np

    from analytics.core.strict_validation import (
        require_nonnegative_finite_real,
        require_strict_int,
    )
    from analytics.evaluation_v14 import (
        evaluate_with_overrides,
        evaluated_scenario_config,
    )
    from analytics.scenario_loader import load_scenario_config
    from finance.capex_price_basis import PRICE_BASIS_KEY
    from finance.debt_v14 import _extract_capex_usd

    n_samples_checked = require_strict_int(n_samples, "n_samples", minimum=1)
    seed_checked = require_strict_int(seed, "seed", minimum=0)
    if sigma_pct is not None:
        require_nonnegative_finite_real(sigma_pct, "sigma_pct")

    cfg: Dict[str, Any] = (
        dict(load_scenario_config(config)) if isinstance(config, str) else dict(config)
    )
    sigma = resolve_capex_sigma_pct(cfg, sigma_pct)
    sigma = _apply_estimate_class_floor(cfg, sigma)
    # #738 no-double-count: perturb the PRE-LEVY base. Each trial writes
    # base*factor to capex.usd_total (below) and the pipeline re-applies the
    # taxes_indirect levies on the perturbed base (duties scale with capex
    # overruns — correct). Grossing here would write a levy-inclusive total back
    # as the base and levy it AGAIN per trial. base_capex_usd in the result is
    # therefore the PRE-LEVY base.
    # #1899: each trial perturbs the STATED (price-year) capex and the pipeline then
    # applies a declared capex.price_basis to it (and adds a declared headline battery,
    # #1823). The capex percentiles and base_capex_usd are reported on the FINANCED basis:
    # each trial's configuration passed through evaluated_scenario_config, the capex its
    # KPIs were computed on.

    def financed_capex(run: Dict[str, Any]) -> float:
        return float(
            _extract_capex_usd(
                evaluated_scenario_config(copy.deepcopy(run)),
                include_import_levies=False,
            )
        )

    stated_cfg = copy.deepcopy(cfg)
    stated_capex = stated_cfg.get("capex")
    if isinstance(stated_capex, dict):
        stated_capex.pop(PRICE_BASIS_KEY, None)
    base = _extract_capex_usd(
        stated_cfg, include_import_levies=False, include_bess_fold=False
    )
    if base <= 0:
        raise ValueError("base CAPEX must be > 0 for a probabilistic run")

    rng = np.random.default_rng(seed_checked)
    factors = np.clip(rng.normal(1.0, sigma / 100.0, n_samples_checked), 0.4, 2.5)

    capex_s: List[float] = []
    irr: List[float] = []
    eqirr: List[float] = []
    npv: List[float] = []
    dscr: List[float] = []
    for factor in factors:
        run_cfg = copy.deepcopy(cfg)
        cap = dict(run_cfg.get("capex", {}))
        if "native_input_applied" in cap:
            raise ValueError(
                "CAPEX Monte Carlo requires the authored capex.input, not an already resolved configuration"
            )
        if "input" in cap:
            cap["input"]["amount"] *= float(factor)
        else:
            cap.pop("derive_from_breakdown", None)  # scale the total via usd_total
            cap["usd_total"] = base * float(factor)
        run_cfg["capex"] = cap
        eval_out = evaluate_with_overrides(raw_config=run_cfg, return_full_result=True)
        assert isinstance(eval_out, Mapping)
        kpis = eval_out["kpis"]
        if not isinstance(kpis, Mapping):
            raise TypeError(
                f"Expected evaluate_with_overrides['kpis'] mapping, got {type(kpis).__name__}"
            )
        capex_s.append(financed_capex(run_cfg))
        if kpis.get("project_irr") is None:
            # #1494: an undefined project IRR has no number to put in a percentile;
            # refuse rather than coerce it to 0.0 (break-even) or drop the trial.
            raise ValueError(
                f"project IRR is undefined (the solver resolved no rate for the project "
                f"cashflows) at capex factor {float(factor):.6f}; the capex "
                f"Monte Carlo cannot place it in a percentile. Narrow capex_sigma_pct or "
                f"inspect the scenario's CFADS against its capex."
            )
        irr.append(float(kpis["project_irr"]))
        if kpis["equity_irr"] is None:
            # #1436: an undefined equity IRR has no number to put in a percentile;
            # refuse rather than coerce it to 0.0 (break-even) or drop the trial.
            raise ValueError(
                f"equity IRR is undefined (no rate solves the equity cashflows) at "
                f"capex factor {float(factor):.6f}; the capex Monte Carlo cannot "
                "report equity IRR percentiles for this scenario."
            )
        eqirr.append(float(kpis["equity_irr"]))
        if kpis.get("project_npv") is None:
            # #2914: an uncomputed project NPV has no number to put in a percentile;
            # refuse rather than raising TypeError on float(None) or coercing to 0.0.
            raise ValueError(
                f"project NPV is unavailable (missing capex/CFADS or calculation "
                f"failure) at capex factor {float(factor):.6f}; the capex Monte Carlo "
                "cannot place it in a percentile."
            )
        npv.append(float(kpis["project_npv"]))
        raw_dscr = kpis.get("min_dscr")
        if (
            raw_dscr is None
            or isinstance(raw_dscr, bool)
            or not math.isfinite(float(raw_dscr))
        ):
            raise ValueError(
                f"min_dscr is unavailable or non-finite ({raw_dscr!r}) at capex factor "
                f"{float(factor):.6f}; the capex Monte Carlo cannot place it in a percentile."
            )
        dscr.append(float(raw_dscr))

    def pcts(arr: List[float]) -> Dict[str, float]:
        return {f"p{p}": float(np.percentile(arr, p)) for p in percentiles}

    return CapexMcResult(
        n_samples=n_samples_checked,
        sigma_pct=sigma,
        base_capex_usd=financed_capex(cfg),
        seed=seed_checked,
        capex_usd=pcts(capex_s),
        project_irr=pcts(irr),
        equity_irr=pcts(eqirr),
        project_npv_usd=pcts(npv),
        min_dscr=pcts(dscr),
    )


__all__ = ["CapexMcResult", "run_capex_mc", "resolve_capex_sigma_pct"]
