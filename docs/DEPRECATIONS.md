> **Scope note (updated 2026-12-27, #2966):** This register tracks active deprecation lifecycles under `REFACTOR-04` (currently `plan_debt()["raw_dscr_series"]` below). For retired modules across the codebase (e.g., `analytics.grid.ride_through_poc`, `analytics.pipeline_analytics_v14`, `analytics.sensitivity.dashboard_demo`) see [`docs/MODULE_COVERAGE_MAP.md`](MODULE_COVERAGE_MAP.md). Note that `api/` (`api/pipeline_api.py`, `api/sensitivity_api.py`, `api/path_safety.py`) is an **active** package mounted by `app/api/main.py` and consumed by `app/reports/`.

# Deprecated debt-series alias

`plan_debt()["raw_dscr_series"]` remains a plain-list value alias of the positional
`dscr_series` introduced with the F2/F3 contract in model version 15.5.0. Prefer
`dscr_series` for debt-period indexing or `dscr_periods` for explicit year labels and
folded covenant coverage. Compact `ScenarioResult.dscr_series` retains its existing
contract and is not a period index.

The plain dictionary/list result is required by the D3B/D3C exact JSON freeze.
Direct dictionary access therefore cannot warn without breaking that contract.
`finance.debt_v14.deprecated_raw_dscr_series` emits the tested DeprecationWarning;
direct alias access remains warning-free and is explicitly retained.

Removal is not part of F2/F3. Retain the alias for at least one subsequent release
and two completed sprints; no removal sprint is scheduled. The migration owner is
the finance maintenance coordinator. A separate reviewed removal must name its
sprint and establish zero remaining consumers, an announcement, and compatibility
acceptance. Known consumers to migrate include `api/pipeline_api.py`,
`analytics/executive_workbook.py`, `analytics/mc/engine.py`, and the result facade.
This conservative retention is the explicit lifecycle exception to assigning an
unverified sprint number. No release or lender authority is conferred.
