- **Retired the standalone AEP Monte Carlo driver (#1615 Phase 1)** — deleted
  `analytics/simulation/monte_carlo_aep.py` and its only consumers, the
  `analytics/wind/wind_integration.py` wrappers `run_aep_monte_carlo` and
  `compute_aep_p_values` and the `monte_carlo_config` mode of `integrate_aep_into_config`
  (now a `TypeError`). No live entrypoint called any of them. The lender report's labelled
  resource sensitivity is unchanged and still uses `analytics/wind/mc_aep_weibull.py`.
