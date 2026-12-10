- **Lender report states the run's own operating reserve (#1399)** — when no DSRA is funded at
  close, the funding note now quotes the reserve months the run's equity waterfall actually
  builds, from `equity_distribution.equity_summary`, and names the scenario key that set them
  (with "an assumption; no term sheet" for the committed basis). An equity-section
  `min_reserve_months` override is no longer reported as the financing-side `dsra_months`. A
  zero target reads "sets no operating reserve target", and a report built without a run
  result says the run's reserve is not shown. No engine, API, scenario, cash-flow or KPI change.
