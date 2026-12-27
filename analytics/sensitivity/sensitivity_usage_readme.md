# `analytics.sensitivity` Usage Guide

Canonical v14 sensitivity analysis package providing one-way tornado sweeps, two-way
interaction grids, breakeven root-finding, multi-objective Pareto search, tail-risk
enrichment, and variance/distribution-based global sensitivity analysis (Morris, Sobol,
PAWN).

## Canonical Public Entrypoints

```python
from analytics.contracts_v14 import ParameterRangeConfig
from analytics.scenario_loader import load_scenario_config
from analytics.sensitivity import (
    ObjectiveSpec,
    ParameterGridSpec,
    TailRiskConfig,
    build_one_way_sensitivity_suite,
    enrich_suite_with_tail_risk,
    find_breakeven,
    run_interaction_grid,
    run_pareto_search,
    run_sensitivity_analysis,
    suite_to_records,
    suite_to_tables,
)

cfg = load_scenario_config("scenarios/example_a.yaml")
params = [
    ParameterRangeConfig(
        variable_name="capex.usd_total",
        label="CAPEX (USD)",
        base_value=float(cfg["capex"]["usd_total"]),
        low_pct=-10.0,
        high_pct=10.0,
    ),
]
suite = run_sensitivity_analysis(
    base_config=cfg,
    base_config_path="scenarios/example_a.yaml",
    parameters=params,
    metric_keys=["project_irr"],
)
enriched = enrich_suite_with_tail_risk(
    suite=suite,
    base_config=cfg,
    run_cfg=TailRiskConfig(enabled=True),
)
tables = suite_to_tables(enriched)
```

For file-path one-way tornado orchestration with scenario-derived driver ranges, use
`analytics.core.sensitivity_runner.run_sensitivity_analysis_from_path`.

---

## Global SA and `fx_calibrated` FX drivers (#582)

`build_problem` in `analytics/sensitivity/global_sa.py` builds a single SALib problem from
the scenario's `monte_carlo.parameters`, and all three global-SA methods — Morris
(`run_morris`), Sobol (`run_sobol`) and PAWN (`run_pawn`) — sample that same problem, so
its bounds (and its skips) govern all three alike.

Drivers whose `distribution`/`kind` is `fx_calibrated` are skipped by design, not by
omission. Their Monte Carlo dimension is a unit uniform mapped through the calibrated
two-regime inverse-CDF inside `CalibratedFXSampler`
(`analytics/fx/fx_calibration.py`), so they carry no authored `[low, high]` bound that
the SA samplers could sweep through `evaluate_with_overrides`. Skipped names are recorded
in `GlobalSAProblem.skipped` and logged as a warning. As of this note no committed
scenario authors an `fx_calibrated` entry in `monte_carlo.parameters` — FX is swept via
the explicit uniform `fx.start_lkr_per_usd` driver — so nothing is skipped in practice.

If a future SA run must include an `fx_calibrated` driver, derive a proxy bound from the
calibrated inverse-CDF at the 1st/99th percentiles:

```python
from analytics.fx.fx_calibration import CalibratedFXSampler

sampler = CalibratedFXSampler(calibration)
low, high = sampler.spot_from_unit(0.01), sampler.spot_from_unit(0.99)
```

and author it as an explicit `{name, low, high}` entry in `monte_carlo.parameters`.
Limitation: the SA sweep is then uniform over that range; the two-regime mixture shape
(crisis tail) remains a Monte-Carlo-only feature.

Sources
