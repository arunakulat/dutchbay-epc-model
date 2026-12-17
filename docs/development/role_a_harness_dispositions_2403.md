# Role A local harness dispositions (#2403)

Issue #2403 asks for a disposition of each of the eight retained local Python
harnesses that the Role A codification audit (14 Dec 2026) found with no exact
blob on `main`. This page records that disposition against `main` at
`a687dedc` (17 Dec 2026). The harnesses stay private. They read pinned private
records, so only their file name and SHA-256 are cited here. Nothing in this
page grants acceptance, reliance, finance eligibility or a HOLD change.

Dispositions use the issue's vocabulary:

- **superseded**: a canonical module now does the same checks on any bundle.
- **equivalent**: the same property is already enforced by canonical producer
  code and its tests, so a consumer copy would duplicate it.
- **residual**: a genuine uncovered deterministic check, ported in this change.
- **evidence-only**: run-specific or host-specific; it produced a historical
  record and has no reusable check to port.

## Summary

| Harness | SHA-256 (first 16) | Disposition | Canonical home |
|---|---|---|---|
| `reconcile.py` (ANN-B finance) | `7f34f49413ec74a0` | superseded + residual | `scripts/ann_b_finance_parity.py` (#2406, extended here), `scripts/ann_b_consumer_parity.py` (#2404) |
| `reconcile_geo.py` (ANN-B GEO physical) | `5d8513cb48331ed5` | equivalent + evidence-only | `analytics/grid/qsts_chronological_absorption.py`, `analytics/grid/curtailment_qsts.py`, storage-dispatch contracts and their tests; `scripts/geo_native_ann_b.py` |
| `project_joint_ledger.py` (joint ledger projection) | `d7886375785900c8` | superseded | `scripts/ann_b_native_ledger.py` |
| `reconcile_risk.py` (joint risk, VAT, cash) | `c8f7da36724d5009` | superseded + equivalent | `scripts/ann_b_joint_risk_parity.py` (#2412), `scripts/ann_b_mc_downside_parity.py` (#2420), `scripts/ann_b_joint_cash_parity.py` (#2422); `analytics/contracts/ann_c_multi_mc.py` |
| `reconcile_report.py` (report and workbook) | `ea1c0112ffbaf38c` | superseded + equivalent | `scripts/ann_b_consumer_parity.py` (#2404), `scripts/ann_b_report_disclosure_parity.py` (#2417), `analytics/reproducible_workbook.py`, `app/reports/assembly_provenance.py` |
| `audit.py` (runtime YAML reconfirmation) | `8e934f0e2e464ad2` | superseded | `scripts/runtime_config_lineage.py` (#2431), `scripts/runtime_owner_source_parity.py` (#2433), `scripts/runtime_field_review_parity.py`, `scripts/runtime_field_source_binding.py`, `scripts/runtime_mc_band_review.py`, `scripts/runtime_emitter_request_review.py` |
| `build_scenarios.py` (synthetic diagnostic scenarios) | `6246760937b42258` | evidence-only | none: it writes two diagnostic scenarios from project terms, which stay private |
| `reconcile-release.py` (writer-handoff custody) | `00c78a336b58a645` | evidence-only | custody tooling stays with #2277 and #2402; nothing reusable |

## Detail

### `reconcile.py` (ANN-B finance)

Its checks were CSV parity, CFADS, IDC, funding, equity distributions, coverage
ratios and valuation identities. CSV, CFADS, IDC, funding and equity totals are
superseded by `ann_b_finance_parity` and `ann_b_consumer_parity`.

Residual, ported to `ann_b_finance_parity` in this change:

- A defined engine LLCR and PLCR equal their KPI copies.
- The headline `min_dscr` does not exceed a defined engine `min_dscr`. The
  harness asserted equality, but that only held for its one run: since the
  per-year covenant fold, `analytics.core.metrics` reports the minimum of the
  engine and period views, so the general invariant is "not above".
- A defined equity IRR zeroes the NPV of the disclosed equity cashflows.

Not ported, with reason:

- *Debt service annual total equals the debt timeline total.* The row-level
  series folds the bridge period into year 1 only under
  `bridge_period_treatment: historical_fold` (#1564), so equality is not a
  general property. The canonical module documents this timebase as out of
  scope.
- *Independent project NPV and project IRR root.* The project vector depends on
  the run's CAPEX basis and construction lag (`finance.irr.project_npv_from_cfads`
  and the valuation override in `analytics.core.metrics`), which a closed
  bundle does not disclose. A recompute would assert a convention rather than
  check one.

### `reconcile_geo.py` (ANN-B GEO physical)

It checked retained GEO wake, QSTS, dispatch, state of charge, export and GIS
outputs against pinned private manifests. Energy conservation (gross, operator
and self-shed totals), state-of-charge continuity, charge losses and PCS limits
are producer invariants already enforced by `analytics/grid` and the storage
dispatch contracts, with tests in `tests/grid/test_qsts_chronological_absorption.py`,
`tests/grid/test_curtailment_qsts_grid_free.py`,
`tests/contracts/test_storage_dispatch_contracts.py` and
`tests/analytics/test_storage_dispatch.py`. GIS raster identity, CRS and
extent checks are in `scripts/geo_native_ann_b.py`. The rest (manifest pins,
case census for one retained run) is evidence-only. Any consumer for retained
GEO bundles belongs to Role GEO under the RG-01–07 interfaces, not to this
issue.

### `project_joint_ledger.py`

It projected a verified joint report into the module ledger.
`scripts/ann_b_native_ledger.py` now does this for every supported emitter
root, including `emit_joint_spv`, with the same no-transitive-credit rule.

### `reconcile_risk.py`

Trial identity, population binding, raw percentiles, workbook population and
band sheets are superseded by `ann_b_joint_risk_parity`; downside-exceedance,
mean, sample standard deviation and breach fraction by `ann_b_mc_downside_parity`;
funding cents, IDC rounding, VAT conservation and closure, management cash and
broad-risk additivity by `ann_b_joint_cash_parity`. The driver census and
half-even multiplier rounding are producer behaviour
(`analytics/contracts/ann_c_multi_mc.py`, tested in
`tests/analytics/test_ann_c_multi_mc_2249.py`); the harness's version named
fixture-specific driver keys and is not general, so it is equivalent rather
than residual.

### `reconcile_report.py`

Summary, cashflow, debt, ratio and scenario cells, the run manifest and the
F-5 notice are superseded by `ann_b_consumer_parity` and
`ann_b_report_disclosure_parity`. Workbook epoch, ZIP CRC and fixed timestamps
are the contract of `analytics/reproducible_workbook.py`
(`tests/analytics/test_reproducible_workbook.py`). Assembly provenance and the
HTML locator exclusion use `app/reports/assembly_provenance.py`
(`tests/app/test_camp06_assembly_provenance_2029.py`). The retained-PDF refusal
was a property of one retained run, so it is evidence-only.

### `audit.py`

Submitted-versus-resolved YAML lineage, owner-source references, field review,
MC band review and emitter request review are superseded by the six
`scripts/runtime_*.py` G2 modules. It also read private term sheets, which stay
out of Git.

### `build_scenarios.py` and `reconcile-release.py`

Both are evidence-only. The first builds diagnostic scenarios from project terms
and a host worktree. The second reconciles one historical writer handoff against
private bundles and host worktrees. Reusable custody checks belong to #2277 and
#2402, and neither harness has one that those issues lack.

## What this does not close

#2403's done-when also asks for a fresh clean-room rebuild from protected
`main` with exact-byte and negative-control receipts, independent review and
landing. This page and its residual port are the disposition half. The
clean-room rebuild is a separate receipt, recorded on #2403 when it is run.
