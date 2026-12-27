# Changelog

All notable changes to this project will be documented here.

## [Unreleased]

### Changed
- The lender case's Monte Carlo now runs fixed-debt stress (#962 item 4, owner ruling
  2026-11-15). `scenarios/dutchbay_lendercase_2025Q4.yaml` declares
  `monte_carlo.fixed_debt_stress: true`, so each trial's CFADS is also tested against the debt
  service committed at financial close, not only against debt re-sized for that trial. The
  result is internal model metadata, written only to the run's `metadata.fixed_debt_stress`.
  No report, KPI or summary reads it, and no summary or trial value changes. The one other
  metadata change on a lender run with the stress on is that `metadata.var_cvar` no longer
  lists `wacc_is_real`, a boolean flag with no meaningful VaR, because the stress path
  evaluates full results.
- Web-app Monte Carlo jobs never run the stress (owner decision 2026-11-15). They are seeded
  from the lender case, but they are screening runs, and the job returns the whole metadata
  block to API clients with no basis label. `app/jobs/analysis_runner.py` therefore sends the
  engine a copy of the assessed scenario with `monte_carlo.fixed_debt_stress` set to false, so
  a web job's result is as before this change (except the config hash, which any edit to the
  scenario file moves). The stress stays on the main lender case only: the 5 US-cent variant
  and the Kalpitiya lender case do not declare it (owner decision 2026-11-15).
- What the diagnostic measures: the minimum, over the periods with committed debt service, of
  trial CFADS divided by that period's committed service, on an unfolded per-period basis. It
  is not the covenant basis. The covenant test folds the bridge period's service into
  operating year 1, which is where the deterministic case's 1.22x minimum DSCR comes from; the
  stress does not fold, so it reads that year at about 2.4x. At the base case the stress
  minimum sits exactly at the 1.30x covenant, because debt is sculpted to leave no headroom in
  operating years 2 to 14, so any trial with a CFADS shortfall in one of those 13 years shows
  as a breach. Bringing the stress onto the covenant basis is a separate engine change
  (#1728). Under F-5 the diagnostic supports no covenant, lender or IC representation.
- The fixed-debt test fixture's "off" case now sets the stress off explicitly, since the lender
  case turns it on. A new test pins that turning the stress on leaves the lender case's Monte
  Carlo summary and trials unchanged, and another that a web job sends the stress off.

- The lender cases' Monte Carlo no longer substitutes toy KPIs for a failed trial (#962 item 1,
  owner ruling 2026-11-15, extended the same day to the 5 US-cent variant and Kalpitiya).
  `scenarios/dutchbay_lendercase_2025Q4.yaml`, `scenarios/dutchbay_lendercase_5usc_fixed_lkr.yaml`
  and `scenarios/kalpitiya_lendercase_160m_fitted.yaml` now declare
  `monte_carlo.allow_toy_fallback: false`, so a trial whose full v14 evaluation raises stops the
  run instead of reporting fabricated figures. The web app's `lendercase` Monte Carlo jobs are
  seeded from the first file, so they stop on a failed trial too.
- A healthy run is unchanged. On main and on this change, a 64-trial lender run (seed 42) gives
  an identical summary with no failed or toy trials, and a 16-trial Kalpitiya run (seed 42)
  gives an identical summary with the fallback on and off, with no failed or toy trials.
- The 5 US-cent variant's Monte Carlo now stops. It derives CAPEX from its breakdown
  (`capex.derive_from_breakdown`), so every trial refuses the sampled `capex.usd_total`. On main,
  every trial of that run fell back to toy KPIs: 16 of 16 at seed 42. The fix belongs to a
  follow-up on #962.
- The engine default and declared run modes are unchanged. This settles the lender cases only,
  without declaring `run.mode: lender`, whose report grade would imply lender reliance under
  the F-5 HOLD.

- The Monte Carlo engine's toy fallback is now off by default (#962, owner decision
  2026-11-21). A config that does not declare `monte_carlo.allow_toy_fallback` stops at the
  first trial whose full evaluation fails, with that trial's error, instead of reporting a
  fabricated toy metric. A smoke config that exercises the toy path opts in with
  `allow_toy_fallback: true`; declared lender and IC run modes refuse it even then. No
  committed scenario's trials fail, so no committed KPI or Monte Carlo trial moves; only
  the recorded `metadata.allow_toy_fallback` of the twelve committed scenarios that did not
  declare the key changes from true to false.

- Blue Whale: the solar + BESS battery fades and is augmented (#1578 L-11). Owner, 14 Nov
  2026: take the fade from the OEM's performance curve in the private corpus; augment "when
  capacity falls below 80%"; for the augmentation cost, "use an assumption". KPIs applied under
  the owner's delegation of 7 Nov 2026. No VERSION bump (#1625).
  - `solar_resource/pv_bess_sizing.py`: a strict `battery_health` block in the project sizing
    config. The battery loses `fade_pct_per_year` of its nameplate energy a year, linearly,
    plus each trial's residual fade; before any year that would start below
    `augment_below_soh`, cells restore `restore_to_soh`, at `augmentation_usd_per_kwh` per kWh
    added, paid in that year (the engine's `augmentation_schedule`, written so that it moves the
    cash only) and in the unit's own cash flow. With `replaces_price_reserve` every BESS price
    drops the augmentation reserve the all-in holds. Two new one-at-a-time inputs move the fade
    rate and the augmentation price. PR 3's sizing is unchanged.
  - `conf/blue_whale_solar_bess_project_sizing.yaml`: fade 1.5533%/yr, a linear rate derived from
    the OEM curve (the curve stays outside the repository; a test re-derives the rate when
    `DUTCHBAY_BLUE_WHALE_PRIVATE_SOH_CURVE` names it); augment below 80% SoH to the nameplate;
    USD 103.55/kWh added (ASSUMPTION: the pricing config's equipment line, paid as stated); the
    USD 8.89/kWh reserve removed; residual fade 0/0/0.5%/yr (was 0/0/2); three new cases.
  - Result (seed 20261101, 256 trials, 514 points): the choice does not move, 107 tables,
    3.5 MW AC and 0.1 MW / 0.4 MWh, still the grid floor. P50 after-tax project NPV USD
    -4,440,814 (was -4,441,537), P90 -4,721,216 (was -4,721,153). The floor beats 0.2 MW by
    USD 17,539 and 1.0 MW by 164,883 (paired P50, 100% of trials). 17 of 18 one-at-a-time
    cases keep it; a 10% higher priority rate picks 0.3 MW by USD 418, a near tie. In the base
    case, 0.2 MW overtakes it at a BESS all-in of USD 115.8/kWh (published basis) or a priority
    rate of LKR 54.99/kWh. The sizing config's recommendation comment no longer restates run figures,
    because the summary records its digest.
  - Solar + BESS scenario v0.10: bess_1 capex 56,296 -> 52,740 (USD 131.85/kWh); an
    augmentation of USD 8,363.90 before year 14; fade 0.0004990 -> 0.0110508; solar degradation
    0.362809 -> 0.359233. Project NPV USD -4,477,787 -> -4,479,214; equity NPV -4,557,056 ->
    -4,557,964; min DSCR 0.8717 -> 0.8719; equity multiple -0.099 -> -0.103; IRRs stay
    undefined. Wind and the hybrid do not move.
  - Not modelled: the RTE's decline with age, the curve's duty scaled to this battery's
    cycling (the residual fade stands for it), O&M on added cells.

- Blue Whale: the solar + BESS battery is searched, not fixed, and the committed size is the
  search grid's floor, not an optimum. Owner, 7 Nov 2026, on PR 7's "Fix 5 MW / 20 MWh": "This
  should not be a fixed choice. It needs an MC run and a sensitivity analyze to optimize"; on
  the size to commit: "Whatever the optimiser picks"; 14 Nov 2026, after the review lanes found
  the first floor (0.5 MW) beaten by a smaller battery: "Battery floor 0.1 MW, PV unchanged".
  Work item: #1578 lines L-6, L-10, L-11 and the pricing half of W-4 (#1353 comments 6715108541
  and 6872251348). KPIs applied under the owner's delegation of 7 Nov 2026. No VERSION bump
  (#1625).
  - `solar_resource/pv_bess_sizing.py`: one-at-a-time sensitivity cases
    (`sensitivities.one_at_a_time`: any trial input, tariff, priority term, RTE, BESS O&M rate or
    dotted scenario key) and break-even searches by bisection (`sensitivities.break_even`); a
    best-PV-per-battery profile with paired-trial comparisons in each reading's recommendation;
    an `at_grid_edge` flag for the PV tables, PV AC and battery power of each choice. A BESS O&M
    shift re-prices the `bess_om` component of #1646's scenario O&M basis, so it cannot be
    silently overridden. Every block is strict: unknown keys, duplicate names, empty or
    non-physical shifts are refused. The fixed-battery child config and its summary are retired.
  - `scripts/run_blue_whale_pv_bess_sizing_v14.py`: each summary records the code that ran by
    content (`spec.code_sha256`: a `sha256sum` listing of every repository module imported, its
    tree digest and any files that differed from `git_sha`), because a squash merge leaves the
    run's commit outside `main` (MRM-02). A repository module imported from outside the
    checkout is refused rather than dropped.
  - Result (seed 20261101, 256 trials, 514 points, BESS 0.1-10 MW, on main after #1646): both
    readings of the 10 MW limit choose 107 tables (4.01464 MWp), 3.5 MW AC and 0.1 MW / 0.4 MWh,
    the lowest value of all three decision variables on the grid. P50 after-tax project NPV
    USD -4,441,537 (P90 -4,721,153). Every extra unit of battery, PV DC or PV AC lowers the NPV,
    so a smaller battery, or none, would lose less; the minimum admissible battery (input B18)
    is reopened as an owner decision. The comparisons are against larger batteries only: 14 of
    15 one-at-a-time cases stay on the floor (a 10% higher priority rate picks 0.5 MW, a near
    tie); 0.2 MW overtakes 0.1 MW at BESS capex USD 118.9/kWh or a priority rate of LKR
    54.14/kWh.
  - Solar + BESS scenario v0.9: project NPV USD -5,579,964 -> -4,477,787; equity NPV -6,167,137
    -> -4,557,056; min DSCR 0.8682 -> 0.8717; equity multiple 0.427 -> -0.099; discount rate
    11.49% -> 11.79%; equity and project IRR stay undefined; capex 8,292,579 -> 4,504,776. No
    corporate tax is paid at this size. Wind and the hybrid do not move. PR 3's sizing summary
    is not regenerated here: a re-run on the #1646 basis moves its choice, which is outside this
    change.
  - Disclosed, not modelled: L-10 (a utility-scale per-kWh BESS price applied at 0.4 MWh
    flatters a small battery) and L-11 (no fade or augmentation; cycling after the priority
    term). L-6: `conf/blue_whale_solar_bess.yaml` keeps PR 2's illustrative 5 MW / 30 MWh,
    DC/AC 1.2 and 0.96 inverter, now labelled, and a test shows the sizing ignores them. The
    PUCSL config's stale note on O&M indexation is corrected. W-4's pricing half is recorded in
    STATUS; the pricing config's own comments keep their wording until PR 3's summary, which
    pins its bytes, is regenerated, so it stays open on #1578.

De-duplicate redundant 8,760-hour standalone shared-BESS and repeated solar-assessment test sweeps, suspend ``coverage.py`` parser-frame tracing during read-only ``CST-01`` LibCST lint scans, and refresh ``.hosted_test_timing.json`` through ``loadgroup`` run ``49123665700``.

Order intra-shard scheduling units by descending LPT weight and switch the sharded CI test runner from file-serializing `--dist loadscope` to fixture-only `--dist loadgroup --no-loadscope-reorder`, eliminating single-worker tail stranding on multi-test stateless files and low-test-count heavy modules while preserving scoped fixture affinity and JUnit timing profile parity.

Consolidate four green Dependabot lockfile bumps in `requirements.txt` (`contourpy==1.4.0` from #1964, `pyomo==6.11.0` from #1965, `pyparsing==3.3.3` from #1962, and `Send2Trash==2.2.0` from #1963).

Consolidate compatible Dependabot lock bumps in `requirements.txt`: `reportlab` `5.0.1 -> 5.1.2` (#2045), `blosc2` `4.11.0 -> 4.17.0` (#2046), and `pycparser` `3.0 -> 3.12` (#2047). Incompatible bumps `#2044` (`pdfplumber==0.11.11` requires `pypdfium2>=5.15.2` vs pinned `5.13.0`) and `#2048` (`watchdog==7.1.1` conflicts with `streamlit 1.66.1`'s `watchdog<7`) are excluded. Zero financial or KPI changes (`VERSION` remains `15.37.0`).

- Consolidated weekly Dependabot `requirements.txt` lockfile bumps: `absl-py==2.5.1` (#2263), `fastapi==0.165.2` with required runtime dependency `opentelemetry-api==1.46.1` (#2261), `httpx==0.29.0` (#2262), and `scikit-learn==1.9.1` (#2264).

- Consolidate green Dependabot `requirements.txt` lockfile bumps: `annotated-doc` (`0.0.5` -> `0.0.7`, #2538), `cyclonedx-python-lib` (`11.12.0` -> `11.14.0`, #2536), `fsspec` (`2026.7.0` -> `2026.9.0`, #2537), `jsonpointer` (`3.1.1` -> `3.12`, #2534), and `markdownify` (`1.2.3` -> `1.2.4`, #2535).

- Declared temporary `SECDEP-01` `pip-audit` ignore for unpatched `CVE-2026-137940` on `pillow==13.0.0` (`cap: no-fix-published`, `lifted-by: unknown`, zero `PIL.ImageMath` usage in repository; latest published PyPI release is `13.0.0`) (#2541).

Add proportionate daily analytical and engineering execution guidance to both synchronized STEWARD skills; preserve existing governance and review requirements. (#1353)

Require supervised live GitHub CLI CI watching in both STEWARD skill mirrors, with immediate failure triage, exact-head revalidation and authority-preserving handoff.
Add bounded supervised parallel tracker watching with fail-closed reads and explicit authority reconciliation.

Narrow `TRAIN-01`'s shared-input test for merge trains. A runtime input shared by loading it, such as `VERSION`, `pyproject.toml`, a module `tests/conftest.py` loads, or an installed library, now links two cars only when one car's changed bytes are consumed by the other's code or tests, shown in both directions by `RECRUIT-01` module 3 §8's consumption artifact (the changed bytes with their old and new values, a reference search, and a differential run). Two kinds of change stay links whatever the artifact shows: a changed file that imports a module the other side changes, and a change that acts when files load or tests are collected (a `conftest.py` hook or autouse fixture, a module-level side effect, pytest's or coverage's configuration). Without the artifact the input is still a link. Single pull requests keep §7 unchanged, and the train's other limits stay as they were.

Reconcile the 11 October capability roadmap with the subsequent PR queue, live tracker and carried-forward handover work without changing financial behavior or release authority.

- **A `cashflow.within_year_profile` declared with no `cashflow.resolution` is now refused at
  pre-flight rather than ignored** (`F-03`, #1394). It is the one behaviour change the F-03 gate
  produces, recorded here rather than under Added because an operator holding such a file looks
  for it under Changed. Previously the config resolved to the default annual grid, whose single
  period per year never consulted the profile, so the run completed and returned an annual answer
  under a sub-annual label. It now fails before evaluation begins, naming the config path and the
  accepted values. No committed scenario declares either key -- no committed scenario has a
  `cashflow:` block at all -- so no committed KPI moves and every canonical figure is bit-identical
  across this change. What moves is a config held outside the repository: it gets a hard failure
  that names the fix instead of a plausible wrong answer. The same gate also refuses an unsupported
  `cashflow.resolution`, which previously reached evaluation before anything objected. `validation_mode="off"`
  still skips pre-flight entirely, as it did for every other check.

- Resolve the lender case's scheduled-maturity balloon by refinance instead of cash sweep
  (#1396 part B, audit P3-COV-03, owner decision 1A). Since #1397 the structural balloon
  is USD 28.63m. Cash sweep retired USD 18.83m of it and left USD 9.80m unpaid at project
  end. `scenarios/dutchbay_lendercase_2025Q4.yaml` now sets `balloon_treatment: refinance`
  on the YAML terms `constraints.refinancing` (3 years, +2% over the average debt rate,
  12.18%), and raises `max_refinance_pct` from 0.10 to 0.50 so the cap admits the ~39%
  balloon. Both are ASSUMPTIONS with no term-sheet basis, and `max_refinance_pct` is not
  read by any engine code yet.
- **The refinanced tranche is not serviceable on these terms.** Its service is USD 11.96m
  a year against USD 3.29-4.09m of cash available, so coverage is 0.28-0.34x against the
  1.30 floor, and `debt_result.refinance.coverage_breach` is `true`. Equity funds the
  shortfall of about USD 24.8m. Owner F-5 boundary call (2026-10-28, option A): the
  block stays in the engine output, annual, labelled `assumption_no_term_sheet`, and
  supports no covenant, lender or IC representation until the within-year event
  calendar (#1395) and real refinance terms land. It shows these terms do not work. The
  lender report does not show the block yet; surfacing it there with that caveat is
  #1491.
- Canon re-baseline (15.8.0): equity IRR -9.99% -> -30.54%, equity NPV -USD 93.09m ->
  -USD 95.64m. Project IRR, project NPV, `min_dscr`, LLCR, PLCR and total CFADS are
  unchanged, because balloon resolution sits below CFADS and outside scheduled service.
- **One directional pin no longer holds, and is replaced rather than hidden.** With the
  full import-levy stack paid, equity NPV falls (-USD 95.6m -> -USD 125.8m) but equity IRR
  rises slightly (-30.54% -> -30.12%). The balloon is almost unchanged (USD 28.61m vs
  28.63m): at a ~-30% rate the equity injections in operating years 17-19 dominate the
  IRR, so it no longer ranks outcomes (#1456). The test now asserts that equity NPV
  falls. With interest deductibility off, the equity gap widens to +537bps, because the
  smaller facility leaves a larger balloon (USD 31.55m) to refinance.
- **Two optimiser tests now optimise equity NPV instead of equity IRR.** Under the
  refinance canon the late equity injections dominate a ~-30% IRR: maximising equity IRR
  picks the dearest debt mix (60% LKR, no DFI), and it is non-monotone in contingency.
  Equity NPV keeps the correct ordering (cheap DFI first, contingency strictly costly).
  The analytical finding is #1456. The tornado crash this exposes on an assessed
  low-wind case is fixed separately under #1457, which lands first.

- Require explicit YAML `power_mw` and `duration_h` for BESS at v14 preflight and
  finance resolution. One immutable nameplate contract derives omitted
  `energy_mwh` and reconciles authored energy within the existing 1% tolerance;
  revenue, LCOS and future dispatch share that basis. Missing, null, non-finite,
  boolean or inconsistent ratings fail loudly. The hybrid's 50 MW input is
  explicitly illustrative. Committed scenario ratings and KPIs are unchanged;
  legacy power-only or energy-only diagnostic configs must author duration.

- Require `returns.project_discount_rate` in every v14 scenario and remove the hard-coded
  `DEFAULT_DISCOUNT_RATE = 0.10` (#1429). The pipeline now discounts at the declared rate
  whenever `wacc.drives_discount_rate` is not set, and falls back to it, rather than to
  0.10, when a driving WACC resolves no `wacc_nominal`. One resolver serves pre-flight and
  the KPI pass. A missing, null, boolean, non-numeric, non-finite or out-of-range
  (outside `[0, 1)`) value fails at pre-flight wherever the `cashflow` module is
  validated (every pipeline run), naming the path. `calculate_scenario_kpis`
  no longer assumes a rate: a caller passes one or a config that declares one.
  `scenarios/edge_extreme_stress.yaml` declared 0.12 but was discounted at 0.10. It is
  now discounted at 0.12, so its project NPV moves from USD -110.99m to -119.80m; its
  equity IRR is unchanged. Five scenarios that declared no rate (`example_a`,
  `example_b`, `good_unit_test`, `test_base_scenario` and `test/base_scenario`) now
  declare 0.10 and do not move. Every other committed scenario is byte-identical,
  including the canonical lender case. The 12 committed scenario files that already
  failed pre-flight still fail with the same exception type; 10 of them (six top-level
  scenarios, the three `scenarios/overrides/` fragments and one scratch file) now also
  name the missing rate in the same error. Released as 15.27.0.

- **The required `Security Scan` is hardened against a stale, partial or one-sided advisory
  answer (#1464).** On 2026-10-27 the gate reported a lock pinning `hydra-core==1.3.7` clean
  minutes after the same workflow redded the same pin on `GHSA-wf6j-7hvr-gr93` (#1353 D-10).
  The cause is still unknown, and this change does not claim one. It removes known
  weaknesses instead. Neither job that runs `make security` restores pip's cache any more,
  which kept state from other branches in the gate job; pip-audit's advisory lookups were
  never in that cache, since pip-audit 2.10.1 keeps them in its own cache directory.
  `make security` gained a third pass that asks OSV rather than PyPI, sharing the same
  allowlist. A new canary step, `scripts/ci/check_audit_canary.py`, fails the job unless
  every feed reports two known advisories before the gate's own verdict is trusted.
  `bandit` and `pip-audit` are installed from one pins file held to the lock, with their
  versions printed to the log. `tests/lint/test_security_gate_coverage.py` and
  `tests/lint/test_pip_audit_allowlist.py` hold all of it, with negative controls.

- The new `tests/finance/test_gearing_warm_start_walk.py` pins the warm-started
  gearing walk's one-step boundaries (a hint one grid step above or below the answer,
  and a hint at the step floor) and the walk up to a binding `debt_ratio` cap (#1514
  follow-up to #1527, review findings A-1 and D-1). Seven walk mutants, including the
  two that survived #1527's tests, now each fail a test. Three code comments about the
  warm start are corrected. No engine behaviour changes.

- **Capex and opex price dates (15.26.0, #1569).** A scenario can now state the year its capex
  and opex are priced in, and the engine escalates from there. Before, capex was spent at the
  amount it was priced at, whatever the year, and opex was stated at COD.
  - `capex.price_basis` (`price_year`, `escalation_pct`, `source`) escalates
    `capex.usd_total` from the price year to each construction draw. The draws run from
    financial close (`project.cod_year` less the construction periods), one per year, with the
    phasing shares of `Financing_Terms.construction_schedule` or the sized placeholder:
    `usd_total * sum_i w_i (1 + e) ** (close + i - price)`. The block is resolved once on the
    evaluated configuration and recorded as `capex.price_basis_applied`. A price year after
    financial close, a price year that contradicts `capex.cost_basis_year`, an unknown key or a
    missing `project.cod_year` is refused. The canonical pipeline and the batch scenario
    analytics both apply it, and so does the report gateway (`build_report_context`), because
    the out-of-band report emitters re-load the scenario YAML: their three statements now book
    PP&E and paid-in equity on the capex the engine financed, and their FX methodology is no
    longer withheld for a dated scenario.
  - `opex.price_year` makes every opex escalation run from the price year: operating year 1
    carries `cod_year - price_year` years. The USD share of a currency split keeps the
    engine's own FX path, anchored at the financial-close spot.
  - Both live Blue Whale projects declare 2026 for capex and opex (input B36, placeholder),
    capex escalating at 5%/yr (B29), and start the PUCSL O&M index at 2026 too
    (`tariff.om_indexation.pre_operation_years` wind 2, solar + BESS 3; a test checks it equals
    `cod_year - opex.price_year`). Wind: capex x 1.05 to the 2027 draw, project IRR 13.13% ->
    12.41%, equity IRR 11.55% -> 10.55%, project NPV USD 1.96M -> 1.40M. Solar + BESS: capex x
    1.1025 to the 2028 draw, project NPV USD -4.44M -> -5.58M, equity NPV USD -5.08M -> -6.17M,
    and the equity cash flows no longer have an IRR (their NPV is negative at every rate; it was
    -5.00%). Every other scenario, the superseded hybrid and the canonical lender case included,
    is bit-identical. Applied under the owner's KPI delegation of 2026-11-07.

- **The construction-period count must equal the declared build time (15.24.0, #1570).**
  `finance/debt/terms.py::_resolve_construction_periods` read only the financing section and
  fell back to two periods, so a scenario that declared a one-year build in
  `timeline.construction_years` and no count under `Financing_Terms` ran on two. That count
  drives the debt draw, IDC, the CFADS timeline, the FX start and the project NPV/IRR lag.
  - A financing count (`construction_periods`, or the legacy `construction_years`) that
    disagrees with `timeline.construction_years`, or two `Financing_Terms` keys that disagree,
    is now refused with both values named, in every run mode.
  - A scenario that declares only `timeline.construction_years` now runs on it. A scenario
    that declares neither keeps the default of two.
  - The placeholder draw and capex phasing, used when a scenario supplies neither, are sized
    to the count. Two periods keep `[0.5, 0.5]` and `[40, 60]`. One period draws half the debt
    at financial close and the rest at COD, so IDC is a year's interest on the average balance
    (`0.5 * D * r`): the figure the engine already gave, now a stated convention rather than
    the side effect of a two-entry list meeting a one-period window.
  - KPIs move only for the three scenarios that declared a one-year build in `timeline` alone:
    the superseded Blue Whale hybrid (project IRR 9.28% -> 10.61%, NPV USD -2.07M -> -0.21M),
    `ceb_bess_10mw_capacity_charge` (project NPV USD -3.54M -> -3.23M) and
    `ceb_solar_bess_nightpeak_10mw` (project IRR 10.04% -> 13.10%, equity NPV USD -0.35M ->
    +0.25M, covenant FAIL with four breach years -> REVIEW with one). The canonical lender case,
    both live Blue Whale projects, every DutchBay and NSO 250 scenario are bit-identical.
    Applied under the owner's KPI delegation of 2026-11-07.

- DutchBay drops from 15 to 14 turbines, because the Blue Whale turbine stands on T2 (15.24.0 ->
  15.25.0). Owner decision of 8 Nov 2026, asked "does DutchBay drop to 14 turbines now that
  Blue Whale replaces T2?": "yes". Work item #1577 (#1353 comment 6716047327).
  - Six scenarios on the IEA 10 MW layout move: the lender case, the 5 US-cent case, the two
    capex cases and the two hybrids. 14 x 10.6383 MW = 148.9 MW (was 159.6); the hybrids are
    198.9 MW (was 209.6).
  - Wake: 7.28% -> 7.32%. The 15-turbine value is scaled by a live PyWake ratio on the
    recorded layout, with the turbine at T2 kept in the flow as a waker and out of the energy
    count (`model_wake_loss(counted=...)`, new). Inputs in `conf/dutchbay_wake_14_turbines.yaml`;
    results in `docs/wind/dutchbay_14_turbine_wake_summary.json`, from
    `scripts/run_dutchbay_wake_rebaseline_v14.py`. The turbine at T2 is modelled with the IEA
    machine as a proxy. Sensitivities: 7.15% with T2 removed from the flow, 7.24% on the 650 m
    row. The owner's 2026-11-07 zero-wake decision covers the Blue Whale turbine's own yield
    only; it does not stop that turbine waking DutchBay's T1 and T3, which is what this counts.
    On the recorded layout the live PyWake absolute wake is about 19.3%, far above the frozen
    7.28% calibration; the ratio method keeps the calibration, and the gap is open (#1589).
  - Energy: gross 554.1 -> 517.2 GWh; modelled net P50 473.8 -> 442.1; bankable P50 464.3 ->
    433.2; P90 (1 yr) 404.4 -> 377.3; net CF 0.332 (unchanged). Hybrid P50 538.1 -> 507.0.
  - Costs: the per-turbine capex lines (WTG supply, foundations, erection) and opex lines (O&M
    contract, land lease) take 14/15 of their 15-turbine figures; the site-wide lines stay. The
    lender capex is USD 151.41M (was 159.6M, now USD 1,016.84/kW) and opex USD 2.85M/yr (was
    3.0M). The lender import share follows the WTG share, 0.69 -> 0.6788. Monte Carlo capex and
    opex bands are re-centred on the new bases.
  - The grid screen's plant rating is 148.9 MVA. The "150 MW" label stays. The grid connection
    is not re-sized: its capex is site-wide and the CEB interconnection study is pending.
  - Lender case: project IRR -0.060% -> -0.251%; equity IRR -23.01% -> -23.37%; project NPV
    USD -91.40M -> -88.03M; min DSCR 1.2196 -> 1.2214; total CFADS USD 166.93M -> 155.46M;
    senior debt USD 63.37M -> 58.87M.
  - Lender covenant: the published `debt_covenants` snapshot is FAIL both before and after
    (breach years 3 -> 4; last breach year 7 -> 14). Only operating year 1 is a real breach
    (1.2196 -> 1.2214); the other counted years read one or two ULP under 1.30 and are
    counted by the snapshot's strict `<`, a pre-existing boundary fragility (#1588). The bare
    `plan_debt` view, which folds the bridge period into year 1, moves PASS -> REVIEW
    (year-1 coverage 1.3024 -> 1.2961).
  - The web wizard's prefilled form is 148.9 MW at CF 0.332 and USD 159.12M. Its former
    150 MW x 0.35 (460 GWh) no longer reconciles with the 433.2 GWh lender AEP, so a
    one-click run would have been refused.
  - The #923 synthetic feeder keeps a 15-turbine basis, frozen byte-for-byte at
    `legacy_scenarios/dutchbay_lendercase_2025Q4_15_turbines.yaml`: it exercises a 150 MW
    export cap that a 148.9 MW plant never reaches.
  - Not solved: T1 and T3 stand about 2.5-3 rotor diameters from the turbine at T2, a loads and
    site-suitability question as well as a wake one (#1568 domain review N-1).

- Blue Whale met-mast transfer: the last mast heights that were fixed in code or inferred from channel order now come from the config (#1578, L-4 remainder; #1592 domain F-1 to F-4, assurance A-1, A-2 and A-5). For the committed config, no output, scenario or KPI moves.
  - `measured_profiles` labels its two log-law fits from the heights they use: every `mast.speed_avg` channel, and the channels from the new `shear.log_fit_upper_from_height_m` up. Before, the upper fit took the third channel onwards and was always labelled 80-120 m, and the basis text always said "five" speeds.
  - The pressure and RH channels become height-keyed maps, `mast.pressure_kpa` and `mast.humidity_pct` (replacing `pressure_10m_kpa` and `humidity_10m_pct`). The air-density step reads them at `air_density.sensor_height_m` and refuses a height with no such channel. Before, a sensor height of 120 m was accepted and moved the 10 m pressure as if it had been measured at 120 m. The clock-offset evidence reads its pressure channel at the new `timezone.pressure_height_m`, and its month floor is the new `timezone.monthly_phase_min_days` (20, as before).
  - The turbulence tables are built by `turbulence_tables()`, which the tests call directly. New tests move each configured height off its committed value.

- Blue Whale met-mast transfer: the shear pair and more of the mast heights move from code to YAML (#1578, lane residual L-4 follow-up; #1585 domain D-1 and D-2, assurance A-2). For the committed config, no output, scenario or KPI moves.
  - `scripts/run_blue_whale_met_mast_transfer_v14.py`: the transfer chain's shear table read the 100 m and 120 m hourly columns whatever `shear.low_height_m` and `high_height_m` said. It now reads the configured pair's columns, or refuses a height with no channel. Before, setting the low height to 80 m would have mislabelled the 100-120 m speeds as an 80-120 m pair, with no error (D-1).
  - The shear-uncertainty term is now `shear_uncertainty_pct()`. It is based on the correlated height the chain extrapolates from, `mcp.primary_height_m`, rather than the top of the measured pair. Both are 120 m in the committed config (D-2).
  - The turbulence heights (`turbulence.heights_m`), the clock-offset evidence's speed and temperature channels (`timezone.scan_speed_height_m`, `anomaly_speed_height_m`, `temperature_height_m`) and the air-density temperature and sensor heights (new `air_density` block) are read from the config. The two temperature channels are now one height-keyed map, `mast.temperature_c`, like `mast.speed_avg` (A-2).

- Blue Whale wind siting and met-mast transfer: site inputs move from code to YAML (#1578, lane residuals L-2 and L-4). No KPI moves, and every committed scenario is unchanged.
  - `analytics/gis/shadow_flicker.py`: the coastal placement and the coast-aligned lot take a required `sea_side_bearing_deg` (the bearing from land to sea) instead of assuming the sea lies to the west. The west-facing geometry is unchanged. Any other bearing is solved by rotating the coastline to west-facing and rotating the result back. `conf/blue_whale_wind_siting.yaml` declares `site.sea_side_bearing_deg: 270.0` (#1530 domain D-2).
  - `scripts/run_blue_whale_wind_siting_v14.py`: the site GeoJSON's names and derivation texts now come from a new strict `labels` block. The run fills in the area, latitude, setback and distance from the config. The edge keys are named for the sea side (`west_edge_*` for this site). The committed `docs/blue_whale/site_placeholder_lot5b.geojson` is reproduced exactly.
  - `scripts/run_blue_whale_met_mast_transfer_v14.py` previously hard-coded the hub height, the measured shear pair, the sector count and the day window. It now reads them from `shear.hub_height_m`, `shear.low_height_m` / `high_height_m`, `mcp.n_sectors` and `shear.day_start_local_h` / `day_end_local_h`. These were the #1530 ERA5 comparison, the mast-density sensitivity, the shear-uncertainty term and the measured-profile block. The summary keys that name the hub height are built from the config, and for the committed config they are the same keys as before. The run now refuses to start if `reference.points.turbine` differs from the position where the siting config places the turbine. The tolerance is `transfer.turbine_point_tolerance_deg`, 1e-6 degrees (#1538 domain D-1).

- Blue Whale capex blend and solar resource (15.17.0). On the owner's request and decision of
  1 Nov 2026 (#1353 comment 6556975196, "Derived blend may publish"), the wind and BESS capex
  become blends of China FOB pricing and internal anchors, and the solar resource at the site is
  reported with cross-checks. The disclosure surface moves on the owner's authority: the
  published figures are blends that include private commercial inputs, and those inputs can be
  recovered exactly from the published figures. The owner accepted that disclosure on
  7 Nov 2026 (#1353 comment 6702419885).
  - New `solar_resource/blue_whale_site_inputs.py`, `conf/blue_whale_capex_solar_resource.yaml`
    and the Hydra CLI `scripts/run_blue_whale_capex_solar_resource_v14.py`. The landed-cost
    build-up uses the repository's own levy postures (bonded, prudent, full stack paid) and
    reads the private anchors at run time from outside the repository.
  - Wind, single 9.5 MW turbine excluding the B26 line: 728.16 / 936.84 / 1,341.16 USD/kW
    (was the 1,300 placeholder). BESS, 4 h all-in: 129.13 / 140.74 / 202.51 USD per kWh
    contracted (was 78.75 / 135.00 / 143.41). PV prices unchanged.
  - Solar resource at the PV centroid (pvlib 0.16.1 on the frozen TMY, which is PVGIS-ERA5,
    not SARAH3): GHI 1,871 kWh/m2, POA 1,886, specific yield 1,536 kWh/kWp, PR 0.815, AC CF
    21.06%; PVGIS 1,473, Global Solar Atlas PVOUT 1,633, satellite GHI about 9% above ERA5.
    Outputs and methods in `docs/blue_whale/`.
  - The solar + BESS sizing, re-run unchanged, moves to 107 tables (4.01464 MWp), 3.5 MW AC
    and 1.0 MW / 4.0 MWh under both readings (was 160 tables, 5.0 MW AC, 4.5 MW / 18 MWh);
    every eligible size has a negative P50 unit NPV. PR 3's hybrid sizing does not move.
  - Wind v0.3, solar + BESS v0.2 and hybrid v0.8. Wind project IRR 7.80% -> 10.81%; hybrid
    6.90% -> 8.73%; solar + BESS project NPV USD -4.77M -> -4.03M (no project IRR).
  - The handling notes NSO250MW-OFFERS-HANDLING-2026-09-04 and
    KALPITIYA60MW-WIND-HANDLING-2026-09-21 record the decision; parent manifest pins refreshed.

- Blue Whale solar + BESS: the owner's 5 MW / 20 MWh battery, ranked on the after-tax project
  NPV (15.17.0 -> 15.18.0). Owner decisions of 1 Nov 2026 (#1353 comment 6563070978):
  "Fix 5 MW / 20 MWh", "After-tax project NPV (Recommended)" and "Keep ERA5, fix README
  (Recommended)".
  - `conf/blue_whale_solar_bess_project_sizing.yaml` ranks on the P50 of the engine's after-tax
    project NPV (through `evaluate_with_overrides`); PR 4's unit pre-tax NPV stays selectable and
    off by default. `solar_resource/pv_bess_sizing.py` records the objective's P50 and P90 at each
    choice and the metrics the config reports beside it (`objective.report_beside`).
  - New `conf/blue_whale_solar_bess_fixed_bess_sizing.yaml` (a Hydra child of the project config):
    BESS 5.0 MW / 20.0 MWh, PV AC 5.0 MW (reading A at its 10 MW limit), PV DC 134-191 tables;
    same seed and 256 trials. It chooses 151 tables (5.66552 MWp, DC/AC 1.1331): after-tax project
    NPV P50 USD -5,326,884, P90 -5,911,801; no project IRR.
  - The full grid, re-run under the new objective (every grid row identical to PR 6's run), gives
    the value-based size: 107 tables, 3.5 MW AC, 1.0 MW / 4.0 MWh (P50 -4,079,718, P90
    -4,321,796). The owner's battery costs USD 1,247,165 at P50 and 1,590,005 at P90.
  - Solar + BESS scenario v0.3: capex 8,270,743 (was 5,011,440); project NPV USD -4,992,409 (was
    -4,027,656); equity IRR -3.58% (was -11.32%); no project IRR. Wind and hybrid unchanged.
  - `inputs/solar_tmy/README.md` now names PVGIS-ERA5, not SARAH3 (#1540's finding), with the
    satellite figures as upside; no data file changed.

- Blue Whale wind resource from met mast 617725 (15.16.0). On the owner's direction of 1 Nov
  2026 (#1353 comment 6556910250), the Kalpitiya met-mast record is transferred 26.7 km to the
  Blue Whale turbine and its yield re-derived. Not lender-grade: the met-mast package's HOLD on
  annual, P50/P90 and lender use stands.
  - New `analytics/wind/met_mast_transfer.py`, `conf/blue_whale_met_mast_transfer.yaml` and the
    Hydra CLI `scripts/run_blue_whale_met_mast_transfer_v14.py`: the private mast is
    hash-checked against the package's private-source manifest and the public NASA POWER /
    MERRA-2 hourly reference (2015-2025) against per-year data pins; mast clock established as
    UTC+05:30 from the S2 pressure tide and checked on every run; variance-ratio MCP at 120 m
    by 16 reference sectors (hourly R^2 0.610, daily r 0.881) reusing `wind_resource.mcp`;
    direction carried by the measured residual deciles; long-term 2015-2025 hour by hour;
    shear to 130 m by sector and day/night; transfer through the reference's turbine/mast
    cell ratio and veer.
  - Results, aggregates only, in `docs/blue_whale/met_mast_transfer_summary.json`, the 16-sector
    rose `docs/blue_whale/met_mast_wind_rose_130m.csv` and `.png`, and the methods note
    `docs/blue_whale/MET_MAST_TRANSFER_METHODS.md`: mean 8.243 m/s at 130 m, Weibull A 9.207,
    k 3.044; SW 26.6% of hours. Net AEP 40.57 GWh, CF 0.487560 (was 31.15 GWh, 0.374256 on
    #1530's ERA5 basis); P90 33.73 GWh (1 year), 33.92 GWh (20 years).
  - `analytics/gis/shadow_flicker.py` gains a yawed-rotor expected case; at the placeholder lot
    the west-edge midpoint falls from 1,816 to 826 expected h/yr (worst case 2,054).
  - Wind scenario v0.2 and the superseded hybrid v0.7 (wind block mirrored; project CF and
    tariff blend by their formulas). Wind project IRR 4.09% -> 7.80%; hybrid 4.26% -> 6.90%.
  - The met-mast package README records the promotion and the HOLD; its manifest pin is
    refreshed. Four existing Blue Whale tests are re-pointed under the coordinator's ruling:
    two KPI re-pins, PR 3's tariff oracle (now the blend formula, with PR 3's frozen value
    still reproduced) and #1530's private-curve check (now against the recorded ERA5 basis).

- Blue Whale solar + BESS sizing (15.14.0). Owner decisions of 1 Nov 2026: fix the turbine and
  run a new Monte Carlo to size the solar array and the BESS on current prices, pricing the
  inverter from Huawei or another tier-1 maker matched to the JinkoSolar string; the BESS
  windows stay 17:30-21:30 (priority) and 05:30-07:30.
  - New `solar_resource/pv_bess_sizing.py`: a decision grid (DC/AC 1.0-1.4 on 5 MW AC, BESS 10-40 MWh
    at 5 MW) over seeded LHS trials (`analytics.mc.samplers`, common random numbers). An array
    form of PR 2's dispatcher, checked against it, runs every trial and year at once. PR 2's
    `engine_representation` and `evaluate_with_overrides` evaluate each trial, and a unit-only
    pre-tax NPV and IRR come from `finance.irr`. The module matches the inverter to the
    datasheet, checks the lot fit, and admits only sizes that can export the full 4 h priority
    window.
  - New `conf/blue_whale_pv_bess_pricing.yaml`: every price frozen with its URL, retrieval date
    and figure. Modules USD 0.104-0.119/Wp FOB (OPIS via pv magazine, Jul-Aug 2026). Huawei
    SUN2000-330KTL-H1 datasheet, with an inverter price range of USD 0.020-0.045/W that is an
    assumption (one retail listing and the Wood Mackenzie floor). PV BoP and EPC USD
    0.354-0.545/Wp derived from IRENA 2024 installed costs. BESS USD 78.75-143.41/kWh all-in
    (mode 135.00) from the public NSO 250 scenarios. No private offer or turbine price was used.
  - New `conf/blue_whale_pv_bess_sizing.yaml` and `scripts/run_blue_whale_pv_bess_sizing_v14.py`
    (Hydra, JSON, explicit seed, requested and effective counts). The committed result is
    `docs/blue_whale/pv_bess_sizing_summary.json`: 10,320 evaluations, statistics only.
  - Result: DC/AC 1.1 (147 tables, 5.51544 MWp) with 5 MW / 24 MWh. P50 project NPV USD
    -8,499,899 and P90 -8,962,702; P50 project IRR 4.42% and P90 4.13%. It beats DC/AC 1.2 in
    90.6% of paired trials, by USD 29k at the median. The 4 h rule binds: without it the P50
    NPV favours DC/AC 1.0 with 10 MWh, a battery that cannot serve the window. Every size has a
    negative project NPV.
  - `scenarios/blue_whale_hybrid_lot5b_2026.yaml` v0.6 carries the chosen size's base case: solar
    capex USD 3,368,596 and CF 0.165096; BESS 24 MWh / 4.8 h, capex USD 3,240,000, 325.4723 cycles;
    tariff blend 24.786; capex USD 20,958,596; O&M USD 615,154 (placeholder rates scaled). The
    wind is unchanged.
  - KPI change, Blue Whale only: project IRR 3.58% -> 4.26%, equity IRR 0.92% -> 1.58%, minimum
    DSCR 0.868 -> 0.868, project NPV USD -10.20M -> -8.84M. Pinned in
    `tests/finance/test_blue_whale_scenario_kpis.py`, which now has capex responsiveness guards.
    PR 2's dispatcher tests run at the chosen size. The VERSION digests in the synthetic feeder
    placeholder and the D3B success digest move with the version only.

- Blue Whale wind: turbine, placeholder site, coastal placement, setbacks and shadow
  flicker (15.12.0). Owner decisions of 1 Nov 2026: the Envision EN-206/10.5 de-rated to
  9.5 MW, its yield derived from the confidential curve PMD-004447 Rev A; an assumed square
  site, flagged; the turbine pushed west to the coast-conservation setback.
  - `scenarios/blue_whale_hybrid_lot5b_2026.yaml` v0.4: wind 9.5 MW, net CF 0.374256 and
    31.15 GWh (was 10 MW at 0.35), generation 14.5 MW, wind capex $12.35M at the unchanged
    $1,300/kW placeholder, tariff blend 24.77 (was 24.76). Gross 33.77 GWh, CF 40.58%, on the
    DutchBay ERA5 Weibull moved from 150 m to 130 m with shear 0.14 and the curve corrected
    from 1.148 to 1.15 kg/m3; losses 7.77% (availability 97%, electrical 2%, curtailment 2%,
    other 1%, no wake). The de-rate is modelled as the curve clipped at 9,500 kW.
  - The curve is read at run time from a path outside the repository and is never
    committed, printed or hashed (`KALPITIYA60MW-WIND-HANDLING-2026-09-21`). Publication of
    derived figures rests on the owner's decision of 1 Nov 2026. Section 4 of that handling
    note now records this promotion; its parent pin in
    `docs/source_materials/kalpitiya_60mw_2026/MANIFEST.sha256` is refreshed.
  - New `scripts/run_blue_whale_wind_siting_v14.py` (Hydra, JSON) and
    `conf/blue_whale_wind_siting.yaml`. The yield reuses `gross_aep_farm_gwh`,
    `density_velocity_factor` and `apply_losses`, and is cross-checked against the
    independent `gross_aep_weibull` (agreement 0.002%).
  - New `analytics/gis/shadow_flicker.py`: westernmost placement at a coastal setback, a
    coast-aligned square lot, a tip-height setback screen built on
    `analytics.gis.exclusion_mask.build_setback_zone`, and astronomical worst-case and
    expected shadow flicker from pvlib sun positions. Thresholds and their sources are in
    config: 30 h/yr and 30 min/day worst case, 8 h/yr expected (LAI 2002).
  - Placeholder site in `docs/blue_whale/`: the OpenStreetMap coastline near DutchBay T2
    (ODbL), the lot and turbine GeoJSON (`surveyed: false`, `placeholder: true`) and the
    flicker grid. The turbine is at 8.292500 N, 79.752666 E, 60 m from the mapped coastline
    under CZ&CRMP 2024-2029 Table 6-1 segment 2 (25 m reservation and 35 m restricted area).
    That is a westernmost bound: the plan measures from the vegetation line, which is not
    mapped. The 233 m tip-height setback is breached on three lot edges, and worst-case
    flicker exceeds 30 h/yr at six of eight boundary points. Rotor overhang over the sea,
    the reservation and land outside the lot is an open question.
  - KPI change, Blue Whale only: project IRR 2.77% -> 3.15%, equity IRR 0.06% -> 0.51%,
    minimum DSCR 0.869 -> 0.869. Pinned in `tests/finance/test_blue_whale_scenario_kpis.py`
    with responsiveness guards. The VERSION digests in the synthetic feeder placeholder and
    the D3B success digest move with the version only.

- Blue Whale solar + BESS unit (15.13.0). Owner decisions of 1 Nov 2026: a 5 MW PV array on
  the latest JinkoSolar panel and a 5 MW x 6 h BESS, run as one unit beside the turbine; the
  BESS discharged 17:30-21:30 at the priority rate and 05:30-07:30 at the other rate.
  - New `analytics/gis/pv_array_layout.py`: module warranty path, cold-Voc string length,
    tables, no-shading row pitch from pvlib solar position with a clear-aisle floor, the
    fenced area of a compact block with roads, MV stations and a containerised BESS pad, and
    a packed fit on PR 1's placeholder lot less the coastal setback, the turbine foundation
    and its crane hardstand.
  - New `solar_resource/pv_bess_dispatch.py`: the hourly series of `compute_solar_aep`'s
    pvlib chain, pinned to its annual energy; a PV-only-charging BESS dispatcher with a
    combined export limit and a repeating TMY year; energy and revenue by rate; the
    degradation path; and the mapping of the unit onto the engine's `solar` and `bess_1`
    blocks without engine code. It stays scenario-local because #1472's hourly ledger is not
    on `main`. PV shading by the turbine is #1520's and is not modelled; nor is bifacial gain.
  - New `scripts/run_blue_whale_solar_bess_v14.py` (Hydra, JSON) and
    `conf/blue_whale_solar_bess.yaml`, with the module's datasheet values and every
    assumption marked. Generated `docs/blue_whale/pv_bess_hourly_tmy.csv` and
    `docs/blue_whale/pv_bess_layout_lot5b.geojson`.
  - Results: 160 tables of 56 modules (8,960, 6.0032 MWp), strings of 28 (1,461.7 V at
    15 C); pitch 6.74 m, GCR 0.71 (the no-shading rule alone gives 5.31 m); 4.10 ha fenced;
    191 table positions fit the usable 5.97 ha of the lot. PV 8.9745 GWh (CF 20.49% on AC).
    Year 1: discharge 6,774 MWh evening and 598 MWh morning, PV direct export 211 MWh, no
    curtailment, 289 equivalent full cycles, unit revenue LKR 357.2M (341.1M priority,
    16.0M other).
  - `scenarios/blue_whale_hybrid_lot5b_2026.yaml` v0.5: solar 5 MW AC at CF 0.173144 (the
    unit's export) and degradation 0.364946%; `bess_1` 5 MW / 30 MWh / 6 h as an
    `energy_tariff` priority premium of 29.38 on 267.0335 cycles for 15 years; tariff blend
    24.749 (was 24.77); BESS capex placeholder scaled to 30 MWh ($3.75M, was $5.0M). The
    wind is unchanged. The engine reproduces the dispatcher's revenue in year 1 and within
    0.16% in later years.
  - KPI change, Blue Whale only: project IRR 3.15% -> 3.58%, equity IRR 0.51% -> 0.92%,
    minimum DSCR 0.869 -> 0.868. With the capex held, project IRR is 3.09%. Pinned in
    `tests/finance/test_blue_whale_scenario_kpis.py` with responsiveness guards and an
    engine-against-dispatcher revenue test. The VERSION digests in the synthetic feeder
    placeholder and the D3B success digest move with the version only.

- Blue Whale split into two projects and the solar + BESS sized under the PUCSL 2026 rules
  (15.15.0). Owner decisions of 1 Nov 2026 (#1353 comment 6556854201): the 9.5 MW turbine is a
  separate project built first; maximise the BESS within the solar + BESS parameters for the
  PUCSL evening tariff band; "Max value, MC decides"; model both readings of the 10 MW limit
  and flag the turbine's cumulative risk.
  - New `scenarios/blue_whale_wind_lot5b_2026.yaml` (the turbine: #1530's CF 0.374256 and
    31.15 GWh, wind FiT 25.73, capex USD 14.35M with the USD 2.0M grid placeholder) and
    `scenarios/blue_whale_solar_bess_lot5b_2026.yaml`. The hybrid scenario is kept, unchanged
    apart from a header note, as the superseded combined view. Section 4 of handling note
    `KALPITIYA60MW-WIND-HANDLING-2026-09-21` now names the wind scenario beside the hybrid as
    carrying the derived AEP and CF, and its parent manifest pin is refreshed.
  - New `conf/blue_whale_pucsl_fit_2026.yaml`: the PUCSL methodology, consultation and Annex 2
    figures and the Electricity Act No. 36 of 2024 and Amendment Act No. 14 of 2025 clauses,
    each with its URL, section, PDF SHA-256 and verbatim text, checked by
    `solar_resource.pv_bess_sizing.RegulatoryBasis`.
  - BESS rules: 4 h at nominal capacity (energy = 4 x power, delivered energy, the loss booked
    on charge), PV-only charging, discharge only 17:30-21:30 at 50.10 for 15 years; every other
    kWh at 20.72. The 05:30-07:30 window is superseded. RTE stays 0.85 (0.90 is a sensitivity).
  - PR 3's seeded Monte Carlo (seed 20261101, 256 LHS trials, cited prices and ranges unchanged)
    re-run through `run_project_sizing` over 325 sizes of PV DC (to the lot's maximum, 191
    tables), PV AC and BESS power, under reading A (PV AC + BESS <= 10 MW) and reading B
    (export <= 10 MW): 84,175 evaluations; summary in
    `docs/blue_whale/solar_bess_project_sizing_summary.json`.
  - Result on the P50 unit NPV: reading A (committed) 160 tables (6.0032 MWp), 5.0 MW AC and
    4.5 MW / 18 MWh; reading B 191 tables, 6.0 MW AC and 5.5 MW / 22 MWh. The revenue maximum,
    9 MW / 36 MWh, needs reading B. Every size sits near zero unit NPV at P50 and below it at
    P90, and the engine finds no project IRR for the solar + BESS project.
  - KPIs: hybrid unchanged; wind project IRR 4.09%; solar + BESS project NPV USD -4.77M,
    equity IRR -3.28%, no project IRR. Pinned with responsiveness guards in
    `tests/solar/test_solar_bess_project_sizing.py`.

- Blue Whale: the turbine stands on DutchBay T2, with zero wake (15.21.0 -> 15.22.0). Owner
  decision of 7 Nov 2026: "Blue Whale Turbine is replacing the T2 Dutchbay turbine - its on the
  exact same location - if not, recalculate location to match T2 location. As such wake does
  not apply"; on wake from T1 and T3, "Zero wake, disclose T1/T3 risk". Work item: #1353
  comment 6705598736.
  - `analytics/gis/shadow_flicker.py` gains a placement rule, `site.turbine_placement`:
    `reference_point` stands the tower on the configured reference point (DutchBay T2,
    8.2925 N, 79.7547 E, from `scripts/process_era5_wind_data.py`) and refuses one inside the
    coastal setback; `coastal_setback` keeps the earlier westward search. The turbine moves
    224 m east, 108 m from the nearest mapped coastline.
  - `analytics/gis/pv_array_layout.py` gains `site_fit.crane_pad_side` (east or west); the
    hardstand goes west of the tower, an assumption until a crane plan exists.
  - The wind yield does not change: the ERA5 cell and the NASA POWER blocks are identical at
    both positions. Wake stays zero, and the T1/T3 wake risk is disclosed in STATUS.md, not
    quantified.
  - Shadow flicker: 5 of 8 boundary points exceed 30 h/yr worst case; expected 733 h/yr at the
    north-east corner.
  - The lot's land maximum at 5 MW / 20 MWh falls from 191 to 186 tables. The turbine's shadow
    costs the solar + BESS array 0.203% of plane-of-array irradiance (was 0.130%). The
    fixed-battery sizing moves from 151 to 152 tables (a near tie); PR 3's and PR 4's sizes do
    not change.
  - Solar + BESS v0.7 (on 15.20.0's opex split and one construction period and 15.21.0's O&M
    indexation): project NPV USD -4,439,870 -> -4,440,000; equity IRR -5.12% -> -5.00%; solar O&M
    on 5,703.04 kWp. Hybrid v0.11 (superseded): project IRR 9.2829% -> 9.2817%. Wind is
    unchanged.
  - The sizings keep the basis they have had since 15.19.0 (single-currency opex, two
    construction periods, flat tariffs); the battery-size work moves them to the current basis.

- Blue Whale: the turbine's shadow on the PV, input B33 (15.18.0 -> 15.19.0). Owner decisions of
  2 Nov 2026: "#1520 as is, Blue Whale PR next" and "This PR has a material effect on Blue
  Whale". Work item: #1353 comment 6568242480.
  - New `solar_resource/pv_array_turbine_shading.py` runs #1518's shadow geometry on each PV
    table of the layout. The rotor yaw is weighted by the 130 m wind rose. The result is an
    hourly retention of plane-of-array irradiance, applied before PVWatts and before BESS
    dispatch (`hourly_pv(..., poa_retention=...)`) in the unit runner and in all three sizings.
    `conf/blue_whale_solar_bess.yaml` declares the block, `turbine_shading_modelled: true` and
    the electrical-mismatch treatment (the optical floor, x1).
  - `solar_resource/turbine_shading.py` (#1518) addresses its review findings:
    - blade shadow is counted only outside the tower strip (A-1);
    - integer counts and a non-mapping block are refused instead of truncated (A-2);
    - the sun-facing case is documented as unattainable (D-2);
    - a ray-trace test pins the yaw convention (D-5).
  - Solar + BESS project (151 tables): 0.130% of plane-of-array irradiance, 0.136% of AC energy.
    Sizes are unchanged in all three re-runs. Scenario v0.4: project NPV USD -4,992,409 ->
    -4,997,611; equity IRR -8.32% -> -8.44%. A x3 mismatch stress gives -5,008,092.
  - Hybrid v0.9 (superseded): project IRR 8.7349% -> 8.7315%. Wind is unchanged.

- **Governance (`CLEANUP-01`)**: post-merge cleanup now closes only the focused issue named by number on the merged pull request's own `Work item:` or closing line, and only when its deliverable is complete. A `Work item:` that names a #1353 comment closes nothing, and cleanup never closes tracker #1353 or any pull request. Closing an unmerged pull request needs a cited owner decision, posted as a comment on it before it is closed. The one exception is a `TRAIN-01` car, closed only after the train's post-landing check proves its commit is on `origin/main`. A branch is deleted only when its pull request's `merged_at` is set, its `head.ref` names the branch, every ref still present (remote and local) equals the merged head, and no open pull request uses the branch as its base. A remote ref that GitHub already auto-deleted is skipped. The steward skill carries this as a fail-closed block that takes its inputs as validated environment variables and opens with the same Git hygiene lines as the merge and train checks. A failed GitHub call stops it before any delete, a train car's branch is deleted only when the train carries the car's landed commit, and the remote delete is leased to the checked head. `tests/lint/test_gwtf_canonical_source.py` runs that block against stubbed `gh` and `git`, including a failure of each GitHub call. Cleanup synchronizes the clean primary checkout only when no other session is using it. The row now quotes the owner's decisions: her 2026-11-06T02:22:07Z instruction that created the rule, her confirmation of the rule with amendments ("clean and amend please", 11:06:49Z), her approval of the guards (05:29:05Z) and the train-car exception (05:33:39Z). This follows the 2026-11-05 closure of #1520 and #1525, which were closed unmerged seconds after #1531 and #1537 merged. The rule text, `AGENTS.md`, `CLAUDE.md`, the steward skill, `docs/governance/agent_session_routing.md`, RECRUIT-01 module 2 §8 and `Rules to follow.md` carry the guards, and the same test pins each of them. The ruleset still has 79 active rules, and no model output changes.

- **Four dependency bumps in one lock change, two frozen surfaces re-cleared** — `pymupdf`
  1.28.2 → 2.0 with `markitdown` 0.1.8 → 0.1.9 (the ingestion surface), `hiredis` 3.4.2 → 3.5.0
  (the report/jobs surface), `soupsieve` 2.9.2 → 3.0.4 and `pandera` 0.32.1 → 0.34.1. They replace
  Dependabot's #1440, #1441, #1443 and #1444 so the lock costs one full CI run instead of four.
  `pymupdf`, `markitdown` and `hiredis` are frozen by name in `constraints.txt`, so all three
  freeze sites move together: `constraints.txt`, `requirements.txt` and the hardcoded `version()`
  assertions in `tests/integration/test_ingestion_tooling.py` and
  `tests/integration/test_report_jobs_tooling.py`.
- **`pymupdf` 2.0 adds three packages to the lock**: `pymupdf_layout==2.0` and `pymupdf4llm==2.0`
  (empty compatibility shells, since 2.0 now carries the layout and 4llm code itself) and
  `tabulate==0.10.0`. Its other new requirements (`networkx`, `numpy`, `onnxruntime`, `pyyaml`,
  `psutil`) were already pinned. #1440 omitted all three, so its lock was not closed. 2.0 fixes
  CVE-2026-82035 (path traversal in the PyMuPDF command-line font extraction, which this
  repository does not call). The `[ingestion]` range in `pyproject.toml` moves from
  `pymupdf>=1.28,<1.29` to `pymupdf>=2.0,<2.1`. Licence is unchanged (AGPL-3.0 or Artifex
  commercial). `import pymupdf` now loads the layout analyser and `onnxruntime` eagerly.
- **`soupsieve` 3.0 is a major release.** Its two breaking changes (strict `:has()` and ordered
  custom selectors) touch no code path here: this repository never imports `bs4` or `soupsieve`,
  and no installed dependent passes a `:has()` selector or custom selectors.
- `pandera` arrives only through `pandapower` (`pandera~=0.32`), which admits 0.34.1.

- **Five dependency bumps in one lock change** — `starlette` 1.9.0 → 1.10.0, `types-pytz`
  2026.3.1.20260727 → 2026.5.0.20261006, `cryptography` 50.0.0 → 50.0.2, `debugpy` 1.8.21 →
  1.8.22 and `fonttools` 4.63.0 → 4.67.0. They supersede Dependabot's #1467, #1468, #1469, #1470
  and #1471 so the lock costs one full CI run instead of five. None of the five is frozen or
  capped in `constraints.txt`, and the lock gains and loses no package.
- **`cryptography` 50.0.2** only rebuilds its wheels against OpenSSL 4.0.3 (50.0.1 was 4.0.2).
- **`starlette` 1.10.0** stays inside streamlit's `<2` ceiling. Its behaviour changes (multidict
  equality keeps the order of repeated values, `FormMessage` is deprecated, `Config` strips one
  pair of outer quotes, `url_path_for()` keeps placeholder-like values) touch no code path here:
  the application never parses forms through Starlette, never compares `QueryParams` or
  `FormData`, and does not use `starlette.config`.
- `types-pytz` reaches the lock only through `pandas-stubs`; this repository never imports
  `pytz`. `debugpy` arrives through `ipykernel`. `fonttools` arrives through WeasyPrint
  (`>=4.59.2`) and matplotlib (`>=4.28.2`), both of which admit 4.67.0.

- **Five dependency bumps in one lock change** — `hybgensea` 0.1.1 → 0.2.0, `topfarm` 2.6.2 →
  2.7.1, `kiwisolver` 1.5.0 → 1.5.1, `tzdata` 2026.3 → 2026.6 and `rasterio` 1.5.1 → 1.5.2. They
  supersede Dependabot's #1543, #1544, #1545, #1546 and #1547, which all edit `requirements.txt`
  and so cannot ride one merge train as separate cars. None of the five is frozen or capped in
  `constraints.txt`, and the lock gains and loses no package. `make lock` from a clean venv
  reproduces exactly these five moves, so the `[solar]` pins for `pvlib` and `h5py` hold.
- **`topfarm` 2.7.1** widens its `openmdao` requirement from `==3.39.*` to `>=3.39,<3.45`. The lock
  keeps `openmdao` 3.39.0, so nothing else moves, but the `openmdao` ignore rule in
  `.github/dependabot.yml` now names a topfarm constraint that no longer holds. The rule still
  blocks the minor bumps, so it is left for a separate change.
- `hybgensea` reaches the lock only through `optiwindnet` (`>=0.1.1`), the cable-routing solver
  under `topfarm`; nothing here calls it directly. Its 0.2.0 changes are additive (warm-start
  solutions, an exposed feasible population) plus clearer error types.
- **`tzdata` 2026.6** leaves every zone this repository names byte-identical to 2026.3:
  `Asia/Colombo`, `Asia/Kathmandu`, `Australia/Lord_Howe`, `Etc/UTC`, `Europe/London` and
  `America/New_York`.
- `kiwisolver` arrives through matplotlib and `rasterio` 1.5.2 is a patch release of the
  `[gis]` extra; both stay within every dependent's range.
- **`rasterio` 1.5.2 raises its Apple-silicon wheel floor** from macOS 14 (`macosx_14_0_arm64`)
  to macOS 15 (`macosx_15_0_arm64`). On an arm64 Mac older than macOS 15, pip finds no wheel and
  falls back to building from source, which needs a local GDAL. Linux CI is unaffected.

- Tightened the test-side guards around the `finance.debt` package (the #1502 review's
  P-7 and P-8 follow-up; tests only, no engine byte changes). The boundary lint's rule 2
  no longer advises patching the module that defines a function, which misses the calls
  from the other engine modules that import it. It now points to a shared helper,
  `tests/_debt_seams.wrap_everywhere`, which replaces a function in every engine module
  that binds it, found by identity so a binding under another name is caught too. The
  #1516 config-copy test and the #1527 warm-start test use that helper, and a new test
  shows that a patch on the defining module alone records no calls. Rule 2 now also catches `mocker` and fully spelled
  `unittest.mock` patches, `delattr`, `del`, `patch.multiple`, `patch.dict` and writes to
  the façade's `__dict__`, plus `finance.debt_v14.<name>` after `import finance`. Rule 1
  catches a `finance.debt.<module>` attribute chain in production code. A new rule 3
  makes the package's own modules import names, never another package module as a
  module, so a seam can't be called through a module attribute. The refinance
  no-default guard and the #586a header guard now read `finance/debt/__init__.py` too.

- Split the debt engine's code out of `finance/debt_v14.py` into the `finance.debt`
  package (14 modules) without changing it. `scripts/refactor/split_debt_v14.py` copies
  every top-level statement verbatim, with its docstring and the comments above it, and
  `--check` regenerates the package from the source commit to prove the committed files
  match. `finance.debt_v14` stays the public surface and re-exports every name it defined,
  so no import changes. The one exception is `_warned_decorative_tranches`, a flag that a
  function rebinds: it is read from `finance.debt.terms`, and the two tests that reset it
  now do so there. Two guards that read only `finance.debt_v14` now also scan every
  module behind it: the #1396 no-refinance-default check and the #586a header check. A
  LibCST lint keeps production code importing the engine only through the façade
  (relative imports included) and fails any write to the façade, which the engine
  would never read. No computed value moves. Every committed scenario that runs gives the
  same output at every key before and after, and VERSION is unchanged.

- Opex split by currency (15.19.0 -> 15.20.0). Owner rule of 2 Nov 2026: "all CAPEX is fixed at
  project start in LKR. The debt will be in LKR. However, a percentage of OPEX will be in USD".
  Work item #1353 comment 6702129557.
  - `finance.cashflow_v14_params` reads an optional `opex.currency_split`: `usd_share` (or
    amount-weighted `components`, each `usd_per_year` or `usd_per_unit_year` x `units`, with its
    own `usd_share`), `usd_escalation_pct`, `lkr_escalation_pct` (percent, always) and an optional
    `usd_lkr_depreciation_pct`: a percent, or `relative_ppp` to derive it from the two inflation
    inputs, `(1 + lkr) / (1 + usd) - 1`. It fails loud on unknown keys, out-of-range values, both or
    neither of `usd_share` and `components`, and an `opex.escalation_pct` that disagrees with
    `lkr_escalation_pct`.
  - `finance.cashflow_v14_production.opex_for_year` is the one opex line both row builders call.
    The USD share escalates in USD and is translated at the year's model FX, or on its own path
    (the financial-close spot depreciating at `usd_lkr_depreciation_pct`, advanced through
    construction as the model curve is). The LKR share is fixed in LKR at the financial-close FX
    and escalates at LKR inflation. Without the block the line is the original expression; a
    repr-exact KPI comparison over all 32 runnable committed scenarios is identical.
  - Blue Whale wind v0.4: wind O&M 350k at 70% USD, insurance, land and SPV 150k LKR (49% USD);
    USD 2.5%/yr, LKR 5%/yr, USD share on relative PPP, 2.44%/yr (owner, 2026-11-07). Project IRR
    10.81% -> 12.41%, equity IRR 8.63% -> 10.54%, project NPV USD 69,109 -> 1,342,632
    (construction period +1,312,984; opex split -39,461).
  - Blue Whale solar + BESS v0.5: BESS O&M at USD 1.80/kWh-yr on 22,000 kWh DC (39,600; was
    USD 2.5/kWh-yr on 20,000 kWh), converted to LKR at the wind project's value date (333.79,
    LKR 13,218,084/yr; owner, 2026-11-07); every line in LKR; total 256,655 -> 246,255.2.
    Against 15.19.0 (with the turbine's shadow): project NPV USD -4,997,611 -> -4,517,261
    (construction period +389,782; opex +90,568); equity IRR -8.44% -> -7.00%.
  - Both Blue Whale projects set `Financing_Terms.construction_periods: 1`, equal to their
    `timeline.construction_years` (input B30). The engine reads the period only from
    `Financing_Terms` and had defaulted to 2 for the debt drawdown, interest during
    construction and the FX start (owner, 2026-11-07: "Set 1 year for the whole model now").
    The superseded hybrid keeps the default. The sizing runs are
    not re-run; the test that ties the scenario to them now evaluates it on their opex basis.

- PUCSL escalable O&M tariff indexed yearly (15.20.0 -> 15.21.0). Audit residual L-9 (#1537 domain
  F-3). The owner answered "should it be indexed?" with "yes" on 2026-11-07. Work item #1353
  comment 6705449182.
  - `finance.tariff_indexation` reads an optional `tariff.om_indexation`. It holds
    `escalable_om_lkr_per_kwh`, `basis` and `pre_operation_years`, plus the basis inputs:
    `ccpi_fx_weighted` takes `ccpi_weight`, `lkr_usd_weight`, `ccpi_inflation_pct` and
    `lkr_usd_depreciation_pct` (a percent, or `relative_ppp` with `usd_inflation_pct`), and
    `fixed_rate` takes `annual_rate_pct`. It fails loud on unknown keys, missing inputs, weights
    that do not sum to 1, out-of-range rates and an escalable part above the tariff. The year's
    tariff is `lkr_per_kwh + escalable x ((1 + g) ** (t + pre_operation_years) - 1)`, so an
    override of `tariff.lkr_per_kwh` moves only the non-escalable base.
  - Both annual-row builders apply the indexed tariff. An `energy_tariff` BESS block may declare
    `escalable_om_lkr_per_kwh`, which rides the same index. A block that declares it without the
    scenario index is refused. Without either block the output is identical.
  - Basis: the PUCSL *Methodology for RE Feed-in Tariffs 2026 (Approved)*, s.3.1 item 2. The
    Commission publishes the yearly rate "considering CCPI and LKR/USD exchange rate variations".
    No weights are published. The placeholder (input B35) is the methodology's own 70% LKR/USD /
    30% CCPI weighting for the non-escalable adjustment, on CCPI 5% (B29) and LKR/USD 2.44%
    (relative PPP on USD 2.5%, B34): 3.21%/yr from operating year 1. The consultation assumed
    3.85%/yr O&M escalation in its BESS case.
  - Blue Whale wind v0.5 (4.93 of 25.73 indexed): project IRR 12.41% -> 13.13%, equity IRR
    10.54% -> 11.55%, project NPV USD 1,342,632 -> 1,956,797.
  - Blue Whale solar + BESS v0.6 (2.72 of 20.72, and 0.30 of the 29.38 premium: the priority
    rate's 3.02 is 2.72 / 0.90 RTE): project NPV USD -4,517,261 -> -4,439,870, equity IRR
    -7.00% -> -5.12%. The sizing runs priced flat tariffs and are not re-run; the battery-size PR
    re-runs them on this basis.
  - Hybrid v0.10 (superseded; the blend 4.596111 of 24.97308): project IRR 8.73% -> 9.28%.
  - Year-1 DSCR does not move in any scenario: the index is 1.0 in operating year 1.
  - Not modelled: the month-12 FX/CCPI adjustment of the non-escalable part, the three-yearly
    true-up to market rates and any escalation between the 2026 base year and COD.

`RECRUIT-01` module 3 §1 now states that a reviewer supplies findings, not subject bytes: where a
reviewer demonstrates a gap with code, that snippet is a description of the gap and the writer
reimplements it in its own terms rather than committing the reviewer's lines. The steward skill
carries the same instruction to the writer at the step where a review forces a change.

This closes a gap #1381 exposed, where a writer committed test lines copied verbatim from a
reviewer's record and nothing said who reviewed those lines. A writer that adopts them makes the
reviewer a co-author of the subject, so that lane's disposition on those bytes is a pass over its
own work rather than an independent review, and the two required dispositions stop being
independent. Reimplementing is what keeps the lane eligible to review the result, which is the
point: the reviewer who found the gap is usually best placed to judge whether the writer's own
version closes it. The finding stays credited to the reviewer.

The rule is a clarification of `RECRUIT-01`'s existing independence requirement rather than a new
canonical rule row, and `tests/lint/test_recruit_01_reviewer_supplied_code.py` pins the text,
its placement in the independence section, and its resistance to an exception added beside it.

- Apply the November 2026 tariff and BESS research to four scenarios (15.11.0). Source: the
  owner's research record "Sri Lanka small-plant tariffs, BESS methodology and curtailment
  (Nov 2026)" and, for the capacity charge, the repository's own NSO 250 MW record.
  - `scenarios/ceb_solar_bess_nightpeak_10mw.yaml` moves from CEB's 2025 night-peak scheme
    (45.80 LKR/kWh, 10 years) to the PUCSL feed-in tariff effective 25 Aug 2026 for ground
    solar + 4 h BESS: 50.10 LKR/kWh (47.08 + 3.02) in the prioritised window for 15 years
    (PUCSL Annex 2). Life, PPA term and timeline move to 15 years. The 2025 scheme is treated
    as superseded and kept only as a sensitivity. The window hours (18:30-22:30) and 365
    cycles remain assumptions: no official figure exists, internally or publicly.
    **The case books no cost for the PV energy that charges the BESS.** Under one SPPA each
    stored kWh is PV not sold at the other-period rate (20.72); netting it takes project IRR
    from 10.04% to 0.82%, so the 10.04% is an upper bound. Its FiT eligibility is also open:
    a 10 MW / 40 MWh BESS plus its PV is not under the FiT's 10 MW limit on either reading.
  - The BESS capacity charge in `ceb_bess_10mw_capacity_charge.yaml` (was 2,500,000),
    `dutchbay_hybrid_bess_2025Q4.yaml` (was 5,000,000) and `blue_whale_hybrid_lot5b_2026.yaml`
    (input F06, was 5,000,000) becomes 1,752,500 LKR/MW/month: the capacity-weighted average
    of the 24 L1 bids at the NSO 250 MW tender's bid opening, already published in
    `scenarios/nso250_ltl_unit_base.yaml`. It is a bid-clearing level, not an award; no
    awarded rate is public.
  - Blue Whale (scenario v0.3): tariff 20.3 -> 24.76 LKR/kWh (input F03), the
    energy-weighted blend of the PUCSL 2026 wind (25.73) and ground-solar (20.72) tariffs;
    offtaker -> National System Operator (Private) Limited (input F02, Gazette 2479/36).
    Whether the < 10 MW limit counts per technology or per plant is unresolved; if per
    plant, the FiT does not apply to this 15 MW plant.
- KPI effect (project IRR): solar + BESS 6.61% -> 10.04% (with charging energy free; 0.82%
  if it is netted at 20.72); standalone BESS -1.29% -> -6.27%;
  DutchBay hybrid + BESS 1.77% -> 0.16%; Blue Whale 4.59% -> 2.77%. At the new rate the
  DutchBay hybrid's battery lowers project IRR below the plain hybrid (0.307%); it raised
  it before, and `tests/analytics/test_tech_comparison_scenarios_821.py` now asserts the new
  direction. Covenant snapshots: CEB BESS (3 breaches, FAIL) -> (1, REVIEW); solar + BESS
  (2, REVIEW) -> (4, FAIL). The covenant-mechanics tests keep their former CEB FAIL fixture
  by pinning the former rate as fixture input; their expected values are unchanged. The
  canonical lender case is unchanged.

- **Blue Whale wind carries its held battery in the headline KPIs (15.30.0, #1823).** A
  scenario's `storage_options.headline_option` names one held battery option, and the
  evaluation adds it to the project (capex and O&M only) exactly as the wind battery options
  analysis builds it. `scenarios/blue_whale_wind_lot5b_2026.yaml` (v0.7) names the recommended
  held 0.5 MW / 0.5 MWh option: project IRR 12.41% -> 12.31%, equity IRR 10.55% -> 10.42%,
  project NPV USD 1,398,803 -> 1,319,305, min DSCR 0.8671 -> 0.8678. No other committed
  scenario moves. Tariff basis, a working assumption: no storage tariff (PUCSL's BESS tariff
  names solar PV only). HOLDs that survive: the met-mast HOLD; the F-5 covenant bar (no
  quarterly CFADS or intra-year DSCR figure supports a lender representation); #1110's Board
  and lender circulation hold; and the `v15.6.1` release hold. Detail in the compiled fragment.
- **One cash basis for the post-maturity sweep and the senior-fee deferral (15.29.0,
  #1736).** A cash sweep's post-maturity balloon payments and its senior-fee deferral are now
  decided on the cash the SPV actually has (owner ruling of 2026-11-15): the year's cash after
  scheduled service and grossed-up interest WHT on the equity-facing rows, plus the reserve,
  lockup-trapped cash and retentions. The debt engine and the equity waterfall now agree on
  it; before, the engine swept on the sizing-basis CFADS while the waterfall paid from its own
  cash, so the reserve release and trapped cash reached equity while the balloon stayed
  unpaid. Equity KPIs move on the six committed scenarios that sweep a balloon after maturity:
  the DutchBay base case equity IRR goes from -3.14% to -7.52% (balloon residual USD 120.74M
  to 104.46M), master config v14 2.07% to 1.51%, optimistic 1.71% to 1.11%, the 5 US-cent
  fixed-LKR lender case -16.44% to -17.59%, Mullikulam -19.24% to -20.61% and the Kalpitiya
  fitted lender case -5.87% to -5.72%. Project IRR, DSCR and the sized debt do not move; LLCR
  and PLCR move in the fourth decimal place on some; the refinance lender case does not move.
  On the base case the equity IRR no longer responds to the corporate tax rate: its only taxed
  years are locked up, and their cash now pays the unpaid balloon. The reported
  `wht_on_interest` is on the interest paid (#1539 DOM-4). Limit: a deferred fee still unpaid
  is not accrued in the three statements. HOLDs that survive: #1110's Board and lender
  circulation hold; the F-5 covenant bar (no quarterly CFADS or intra-year DSCR figure
  supports a lender representation); and the `v15.6.1` release hold. Detail in the compiled
  fragment.
- **Capex price dates reach the per-technology capex (15.28.0, #1578).** A declared
  `capex.price_basis` now escalates each `generation.technologies.<name>.capex_usd` by the
  factor `capex.usd_total` takes (ruling of 2026-11-15), and records the stated amounts under
  `capex.price_basis_applied.technology_capex_at_price_year`. One committed figure moves: the
  batch LCOS of Blue Whale solar + BESS goes from USD 45.03 to 49.46 per MWh. The
  per-technology work-breakdown of both dated Blue Whale scenarios now reconciles to the
  escalated total, and the CASPER gateway's work-breakdown reads the financed configuration.
  No project or equity KPI, annual row or debt figure of any committed scenario moves. The
  `project` section's capex totals join the automatically escalated aliases, the warning
  wording follows the #1704 review, and batch results carry the `capex_price_basis`
  disclosure. HOLDs that survive: #1110's Board and lender circulation hold; the F-5 covenant
  bar (no quarterly CFADS or intra-year DSCR figure supports a lender representation); and
  the `v15.6.1` release hold. Detail in the compiled fragment.
- **The project discount rate is a required scenario input (15.27.0, #1429).**
  `returns.project_discount_rate` must be declared and is validated as a fraction in `[0, 1)`;
  the hard-coded `DEFAULT_DISCOUNT_RATE = 0.10` is gone. A scenario whose WACC does not drive
  the rate is discounted at the declared rate. One committed KPI moves: the
  `edge_extreme_stress` fixture declared 12% but was discounted at 10%, so its project NPV
  goes from USD -110.99M to -119.80M (equity IRR unchanged). The canonical lender case and
  every other committed scenario are unchanged; five scenarios that declared no rate now
  declare the 10% they were discounted at. HOLDs that survive: #1110's Board and lender
  circulation hold; the F-5 covenant bar (no quarterly CFADS or intra-year DSCR figure
  supports a lender representation); and the `v15.6.1` release hold. Detail in the compiled
  fragment.
- **Blue Whale capex and opex price dates (15.26.0, #1569).** `capex.price_basis` escalates
  capex from its price year to the construction draws, and `opex.price_year` escalates opex from
  its price year rather than from COD. Both live Blue Whale projects declare 2026 (input B36) and
  start the PUCSL O&M index there too. Wind project IRR 13.13% -> 12.41% (NPV USD 1.96M ->
  1.40M); solar + BESS project NPV USD -4.44M -> -5.58M, and its equity IRR no longer exists.
  Every other scenario, the canonical lender case included, is bit-identical. Detail in the
  compiled fragment.
- **DutchBay drops to 14 turbines (15.25.0, #1577).** Owner decision of 8 Nov 2026: the Blue Whale
  turbine stands on T2, so DutchBay keeps T1 and T3-T15, 148.9 MW (was 159.6). Wake 7.28% ->
  7.32% (the turbine at T2 still wakes T1 and T3); bankable P50 464.3 -> 433.2 GWh; per-turbine
  capex and opex lines at 14/15. Lender case project IRR -0.06% -> -0.25%, equity IRR -23.0% ->
  -23.4%, project NPV USD -91.4M -> -88.0M, min DSCR 1.220 -> 1.221. Detail in the compiled
  fragment.
- **Construction-period count tied to the declared build time (15.24.0, #1570).** A financing
  count that disagrees with `timeline.construction_years` is refused; a scenario that declares
  only the timeline runs on it instead of the engine's default of two; the placeholder draw and
  phasing are sized to the count, with the one-year IDC convention stated. Only the superseded
  Blue Whale hybrid and the two CEB 10 MW scenarios move (hybrid project IRR 9.28% -> 10.61%).
  The lender case and both live Blue Whale projects are bit-identical. Detail in the compiled
  fragment.
- **An unresolved project IRR is reported as undefined, not 0.0 (15.23.0, #1494).** New
  `kpis.project_irr_status` (`computed`, `undefined`, `not_computed`); `ScenarioResult.project_irr`
  is `float | None`; API contract 2.0 -> 2.1. One committed KPI moves: the Blue Whale solar +
  BESS project IRR, 0.0 -> undefined (its NPV changes sign twice, at two negative rates).
  `approx_project_irr` now accepts a bisection bracket narrower than 1e-10 in rate. The
  lender KPI vector has 42 keys. HOLDs that survive: #1110's Board and lender circulation
  hold; the F-5 covenant bar (no quarterly CFADS or intra-year DSCR figure supports a lender
  representation); and the `v15.6.1` release hold. Detail in the compiled fragment.
- **Blue Whale: the turbine stands on DutchBay T2, with zero wake (15.22.0).** Owner decision
  of 7 Nov 2026: the turbine replaces T2 at T2's position, so T2 casts no wake; the T1/T3 wake
  risk is disclosed, not quantified. The wind yield is unchanged. The lot holds 186 PV tables
  (was 191), the shadow on the PV rises to 0.20% of irradiance, and the owner's battery takes
  152 tables (was 151). Solar + BESS project NPV USD -4.44M (unchanged to 2 dp); hybrid project
  IRR 9.28% (unchanged to 2 dp). Detail in the compiled fragment.
- **PUCSL escalable O&M tariff indexed yearly (15.21.0).** New optional `tariff.om_indexation`
  (the escalable O&M part in LKR/kWh, and a yearly index weighted on CCPI and LKR/USD or a fixed
  rate), plus an optional `escalable_om_lkr_per_kwh` on an energy-tariff BESS premium. Without
  them every scenario is byte-identical. The Blue Whale scenarios take it on the owner's answer of
  2026-11-07 (audit residual L-9, #1353 comment 6705449182), on the PUCSL 2026 methodology's basis
  (s.3.1 item 2) with placeholder weights (input B35): 3.21%/yr. Wind project IRR 12.41% ->
  13.13%; solar + BESS NPV USD -4.52M -> -4.44M; year-1 DSCR unchanged. Detail in the compiled
  fragment.
- **Opex split by currency (15.20.0).** New optional `opex.currency_split` (a USD share, given
  directly or weighted from components, USD and LKR escalation, and an optional LKR depreciation
  path for the USD share). Without it every scenario is byte-identical. The Blue Whale projects
  take it on the owner's rule and decision of 2026-11-02 (#1353 comment 6702129557): wind O&M
  70% USD / 30% LKR; BESS O&M at USD 1.80/kWh-yr of DC installed (a vendor LTSA benchmark),
  converted to LKR at the wind project's value date (owner, 2026-11-07).
  Both projects also set `Financing_Terms.construction_periods: 1` to match input B30 (the engine had
  defaulted to 2; owner, 2026-11-07). Wind project IRR 10.81% -> 12.41%, NPV USD +69k -> +1.34M;
  solar + BESS NPV USD -5.00M -> -4.52M. Most of the move is the construction period.
  Detail in the compiled fragment. 15.20.0 also carries #1452's release record (`P2-F3-01`,
  merged as `cd283c5d` without a version move; its equity figures are PROVISIONAL pending
  #1564) and the corrected `1398-debt-service-shortfall-carried` fragment. HOLDs that
  survive this release: #1110's Board and lender circulation hold; the F-5 covenant bar (no
  quarterly CFADS or intra-year DSCR figure supports a lender representation); and the
  `v15.6.1` release hold.
- **Blue Whale: the turbine's shadow on the PV, input B33 (15.19.0).** The rotor and tower
  shadow is computed per PV table and the hourly PV is derated before BESS dispatch. The
  electrical-mismatch treatment is the optical floor. The loss is 0.13% of the solar + BESS
  array's energy, and no size changes. Solar + BESS project NPV USD -4.99M -> -5.00M; hybrid
  project IRR 8.73% (unchanged to 2 dp). Detail in the compiled fragment.
- **Blue Whale solar + BESS: the owner's 5 MW / 20 MWh battery (15.18.0).** The sizing ranks on
  the after-tax project NPV and the project commits the owner's 5 MW / 20 MWh with 151 tables at
  5.0 MW AC (#1353 comment 6563070978). The value-based size stays 1 MW / 4 MWh; the choice
  costs USD 1.25M at P50. Solar + BESS project NPV USD -4.03M -> -4.99M. The TMY README now names
  PVGIS-ERA5. Detail in the compiled fragment.
- **Blue Whale capex blend, solar resource and re-sizing (15.17.0).** Wind and BESS capex become
  blends of China FOB pricing and internal anchors on the owner's decision (#1353 comment
  6556975196); the published figures are blends that include private inputs, and those inputs
  can be recovered exactly from them (owner accepted, #1353 comment 6702419885). Wind 936.84 USD/kW
  (was 1,300); BESS 140.74 USD/kWh (was 135.00). The solar + BESS project re-sizes to 3.5 MW AC
  with 1 MW / 4 MWh. Wind project IRR 7.80% -> 10.81%. Detail in the compiled fragment.
- **Blue Whale wind resource from met mast 617725 (15.16.0).** The Kalpitiya met-mast record is
  long-term corrected against NASA POWER / MERRA-2 (2015-2025) by sector-wise MCP and
  transferred 26.7 km to the turbine (owner direction). Net CF 37.43% -> 48.76% (31.15 ->
  40.57 GWh; P90 33.73 GWh at 1 year). Wind project IRR 4.09% -> 7.80%; hybrid 4.26% -> 6.90%.
  Not lender-grade: the met-mast HOLD stands. Detail in the compiled fragment.
- **Blue Whale split into a wind project and a solar + BESS project (15.15.0).** Owner decision:
  the 9.5 MW turbine is a separate project built first. The solar + BESS project is sized by
  PR 3's seeded Monte Carlo under the PUCSL 2026 rules (4 h BESS, PV-only charging, discharge
  17:30-21:30 only) and both readings of the 10 MW standardised-PPA limit: reading A chooses
  6.0032 MWp, 5.0 MW AC and 4.5 MW / 18 MWh (committed); reading B 7.16632 MWp, 6.0 MW AC and
  5.5 MW / 22 MWh. The turbine's contiguous-location cumulative risk is flagged as an open legal
  question. The hybrid scenario is kept as the superseded combined view; its KPIs do not move.
  New scenarios: wind project IRR 4.09%; solar + BESS project NPV USD -4.77M with no project
  IRR. Detail in the compiled fragment.
- **Blue Whale solar + BESS sizing (15.14.0).** With the turbine fixed, a seeded Monte Carlo
  (seed 20261101, 40 sizes x 256 LHS trials, through `evaluate_with_overrides`) sizes the unit
  on cited prices: OPIS module prices, a Huawei SUN2000-330KTL-H1 inverter matched to the
  string, IRENA-derived PV BoP, and the public NSO 250 BESS figures. Chosen on the P50 project
  NPV among sizes that export the full 4 h priority window: DC/AC 1.1 (5.51544 MWp) with
  5 MW / 24 MWh. New `solar_resource/pv_bess_sizing.py`, its Hydra CLI and configs; Blue Whale v0.6.
  Project IRR 3.58% -> 4.26%, mostly from the cited capex replacing placeholders. No other
  scenario moves. Detail in the compiled fragment.
- **Blue Whale solar + BESS unit (15.13.0).** The solar and BESS become one unit (owner):
  5 MW AC of JinkoSolar Tiger Neo 3.0 670 W (6.0032 MWp) with a 5 MW x 6 h (30 MWh) BESS
  charged only from that PV and dispatched hourly over the PVGIS TMY, 17:30-21:30 at the
  PUCSL priority rate and 05:30-07:30 at the other rate. New
  `analytics/gis/pv_array_layout.py` (strings, row pitch, land, fit on the placeholder lot)
  and `solar_resource/pv_bess_dispatch.py` (hourly PV pinned to `compute_solar_aep`, the
  dispatcher, the engine mapping). The array and BESS fit the placeholder lot. Blue Whale
  project IRR 3.15% -> 3.58%, mostly from the BESS capex placeholder scaled to 30 MWh. No
  other scenario moves. Detail in the compiled fragment.
- **Blue Whale turbine, placeholder site, coastal placement and shadow flicker (15.12.0).**
  The wind becomes one Envision EN-206/10.5 de-rated to 9.5 MW at 130 m (owner), with a net
  CF of 37.43% (31.15 GWh) derived from the confidential OEM curve over the DutchBay ERA5
  basis; only derived figures are published. The lot is a flagged placeholder square on the
  OpenStreetMap coastline and the turbine sits at the CZ&CRMP 2024-2029 60 m coastal setback.
  New `analytics/gis/shadow_flicker.py` screens the tip-height setback and shadow flicker.
  Blue Whale project IRR 2.77% -> 3.15%. No other scenario moves. Detail in the compiled
  fragment.
- **Tariff and BESS capacity-charge research applied to four scenarios (15.11.0).** The
  solar + 4 h BESS case moves to the PUCSL 2026 feed-in tariff (50.10 LKR/kWh, 15 years;
  the CEB 2025 45.80 / 10-year scheme is superseded and kept as a sensitivity). Three BESS
  capacity charges move to 1,752,500 LKR/MW/month, the NSO 250 MW bid-clearing level. Blue
  Whale takes the blended 2026 FiT (24.76) and NSO as offtaker. Project IRR: solar + BESS
  6.61% -> 10.04%, standalone BESS -1.29% -> -6.27%, DutchBay hybrid + BESS 1.77% -> 0.16%
  (now below the plain hybrid), Blue Whale 4.59% -> 2.77%. The canonical lender case is
  unchanged. The solar + BESS 10.04% books no cost for the PV energy that charges the
  battery; netted at the other-period rate (20.72) it is 0.82%, and the case's eligibility
  for the < 10 MW FiT is unresolved. Window hours, cycle count, the PPA term for small
  plants and awarded capacity charges have no official figure and stay assumptions. Detail
  in the compiled fragment.
- **The lender case refinances its balloon instead of sweeping it (15.8.0).** Owner
  decision 1A on #1396 (audit P3-COV-03): the USD 28.63m scheduled-maturity balloon,
  of which cash sweep left USD 9.80m unpaid, is refinanced on the assumed YAML terms
  `constraints.refinancing` (3 years, +2% over the average debt rate; no term sheet).
  The refinanced tranche covers only 0.28-0.34x against the 1.30 floor
  (`debt_result.refinance.coverage_breach` is true), so equity funds a shortfall of
  about USD 24.8m; by the owner's F-5 boundary call that coverage supports no covenant,
  lender or IC representation until #1395 and real refinance terms land. Canon re-baseline: equity IRR -9.99% -> -30.54%, equity NPV -$93.09M
  -> -$95.64M; project IRR, NPV, `min_dscr`, LLCR, PLCR and CFADS are unchanged. With
  the full levy stack paid, equity NPV falls but equity IRR rises slightly, so that
  directional test now asserts NPV. This re-baselines the committed canonical KPI
  vector; it does not change the Board/lender circulation HOLD.

### Fixed
- Make the legacy bootstrap use the canonical environment resolver and validator, recognizing the configured shared runtime while refusing invalid selections and dependency or import-path drift (#2115).

- Correct the pre-merge netCDF handover context and add an adopted-runtime CAMP successor with live delivery pointers, unresolved gates and preserved authority boundaries (#2114).

Removed the duplicate `pull_request` trigger from `.github/workflows/whale-policy-qualification.yml` while preserving scheduled (`schedule`) and manual (`workflow_dispatch`) execution (#1353).

- **Changelog fragment boundaries (#1603).** Compilation retains internal blank lines and
  separates fragment bodies from one another and from earlier entries. The 111 entries
  compiled by #1602 have their source paragraph boundaries restored; wording, category order
  and released content are unchanged. No financial behavior, VERSION or HOLD change.

Run pandapower short-circuit, reactive, and harmonic screens in fresh processes
using the vendor's Python auxiliary and Ybus helpers, avoiding the remaining
Numba compilation paths. Preserve screening calculations, provenance and advisory
contracts; report worker failures explicitly without accepting fallback results.

- **Grid Study CI now records how a run was classified, and names why evidence is missing (#1323).**
  - The `Classify changed paths` step writes a labelled block to its log and to its job summary.
    The block records the event `pull_request.base.sha`, its merge base with the head, the head
    itself, `code_changed` and the Grid Study classifier result. The log already showed the base
    and the result; the merge base and the labelled block are new. Through the API only the log
    can be read, so it carries the block too.
  - The classification semantics are unchanged. The workflow comment records that GitHub
    refreshes the payload base on every push, and that the result depends on it. An older base
    usually widens the diff and turns Grid Study on, but it can turn it off: when the head
    reverts a grid change `main` made, or when the head's own diff is empty.
  - `Validate complete Grid Study evidence` replaces its two bare `test -s` checks with named
    failures. A missing paired receipt now says whether its test was skipped (with the skip
    reason, for example andes not importable), absent, passed without writing the file, or left
    an empty or irregular file.
  - `tests/lint/test_grid_ci_policy.py` runs both steps as the runner does (`bash -e` on the
    step's own script, with the test interpreter's `python`) in throwaway workspaces. The
    classify step runs against widening, narrowing, unmerged and empty-diff bases, and against
    a classifier crash. The evidence step runs against a missing JUnit file, a failed grid test,
    and skipped, absent, unwritten, empty and complete receipts.

- **Dependabot stops proposing the unmergeable `mpmath` bump** — its `.github/dependabot.yml`
  ignore rule now blocks minor bumps as well as majors. `sympy 1.14.0` requires
  `mpmath<1.4,>=1.1.0`, and `1.3.0` to `1.4.1` reads as semver-minor. Nothing filtered the
  proposal, because before this change `mpmath` carried no ignore entry at all -- not a
  major-only one -- so Dependabot's unconstrained default proposed it: the numerics group
  carried it in #1325 next to the `numpy-typing-compat` bump, and the group died at the install
  step with 0 tests run. #1325's logs name only the `numpy-typing-compat` conflict, which is the
  one `pip` reported before it stopped; that the `mpmath` bump is unmergeable follows from
  `sympy`'s published cap, not from those logs.
  Patch bumps within `1.3.x` stay welcome. Lift in lockstep with a `sympy` release that
  raises the ceiling.

- **Dependabot stops regenerating the unmergeable `numpy-typing-compat` bump** — its
  `.github/dependabot.yml` ignore rule now blocks minor and patch bumps as well as majors.
  The package carries its target numpy range in the patch segment (`20260602.2.4` requires
  `numpy<2.5`, `20260602.2.5` requires `numpy>=2.5rc1`), so with the datestamp unchanged the
  bump read as semver-patch and the major-only rule let it through three times
  (PRs #1249, #1301 and #1325). numpy is held at 2.4.6 by pandapower, so no bump of this
  package is resolvable until that ceiling lifts (issue #1169).

- **`llvmlite` 0.50.0 lands with the `numba` bump that allows it** — `numba 0.67.0` requires
  `llvmlite<0.50,>=0.49.0dev0`, so the standalone bump proposed in #1326 was an unconditional
  `ResolutionImpossible` at `pip install` (every shard died in under 45s with 0 tests run).
  `numba 0.68.0` requires `llvmlite<0.51,>=0.50.0dev0` and `numpy<2.6,>=1.22`, which this lock's
  `numpy 2.4.6` satisfies, so the two move together. Every other pinned consumer of `numba` states
  a lower bound only, or is extra-gated (`pandapower[performance]` wants `numba~=0.66`); cp312
  manylinux wheels exist for both releases. Suppressing the bump with a `dependabot.yml` ignore
  rule was considered and rejected: the ceiling is liftable today, so holding `llvmlite` back
  would have hidden a resolvable upgrade.

- Raise the Hydra runtime and reproducibility-lock floor to 1.3.7, which fixes
  CVE-2026-106439, CVE-2026-106441 and CVE-2026-106442; explicitly exclude the affected
  1.4.0.dev0-dev9 prereleases; and add a dependency-policy regression guard (#1339).

Batch handover history and whole-tree rename/copy detection so startup resolution remains fail-closed while avoiding repeated Git traversal per record.

- **The dashboard's removed-API guard now proves it read the dashboard** —
  `tests/integration/test_dashboard_smoke.py` asserted only that no removed API name appeared in
  its subject, which an empty or unrelated file satisfies exactly as well as a clean dashboard, so
  the guard stayed green whether or not it was reading anything. It now asserts the subject is
  non-empty and carries the dashboard's engine contract before scanning, with negative controls for
  a blank subject, a foreign subject and each individually missing marker. A missing file already
  raised from `read_text`; the empty and wrong-file cases are the ones that slipped through. No
  existing assertion was removed. (#1353 A-2.)

- **The sensitivity dashboard stops passing `use_container_width`** — both call sites in
  `analytics/dashboard/streamlit_app.py` now pass `width="stretch"`, the replacement Streamlit's
  own deprecation notice prescribes. The pinned `1.66.1` still accepts the old parameter, so
  nothing was broken, but it warned on every render and its announced removal date, 2025-12-31,
  had already passed; a later minor release may drop it outright. (#1353 P-8, with the reason
  corrected under D-9 before this fragment compiled.)
- **The dashboard's removed-API guard now covers that name, and has a negative control** —
  `tests/integration/test_dashboard_smoke.py` reads the dashboard text against one tuple of dead
  names, which `use_container_width` now joins, and a second test demonstrates the guard failing
  on source that carries a dead name. Before this, nothing distinguished a clean dashboard from a
  guard that read nothing. (#1353 P-9.)
- **The 22 October handover record states the real check population for #1372's head** — its
  receipts row read "20 checks success, 2 skipped", which accounts for 22 of the 23 runs
  `96cf5bb1` carried and omits a `Verification receipts (VERIFY-01)` failure that was re-run green
  before the merge. Corrected against the check runs, with the amendment noted in the record.
  (#1353 D-6.)

- **Governance (`Rules to follow.md`)**: corrected the rule IDs that the summary attached to the wrong meanings (`CLI-02`/`CLI-03`/`R1`–`R4`, `GOV-01`, `FIN-01`/`FIN-02`/`DOC-02`, `VAL-02`, `TEST-02`/`TEST-05`, the `RECRUIT-01` module summaries) and the category count (41, not 19); added a §3.0 index of every rule's exact CSV category and title; stated the checkout-local `.venv` fallback that `THREAD-01` and `ENV-01` permit on CI and container hosts; and relabelled host-local directives as guidance rather than rules. The `TRAIN-01`, `MERGE-01` and `CLEANUP-01` summaries now follow the current CSV rows (after #1542 and #1563), and their headings and the `DATA-01` heading carry the exact CSV titles; the manifest practice filed under `DATA-01` is labelled repository practice, and the "quiet window" is no longer attributed to `ENV-01`. `tests/lint/test_rules_to_follow_index.py` pins the index, the counts and every titled heading to the CSV, rejects a parenthesised `**`ID` (Title)**` heading, and has negative controls. The same rule-ID corrections are applied to §4.1 of the Blue Whale ingress record. No model, finance or KPI behaviour changes.

- **The reproducibility lock closes again after the `joblib 1.6.0` bump** — `requirements.txt`
  now pins `cloudpickle==3.1.2`. `joblib 1.5.3` vendored its own copy of cloudpickle; `1.6.0`,
  merged in #1359, declares `cloudpickle>=3.0` as an unconditional requirement instead, so the
  lock resolved to 313 distributions while declaring 311, and the extra one installed at
  whatever version the index served that day. With the pin, the resolver's install set is one
  larger than the declared set rather than two, the only unpinned entry being `pip` itself,
  which is the control `main` showed before #1359. cloudpickle declares no requirements of its
  own, so nothing further enters the graph. The `Security Scan` gate was not blind to it:
  `make security` runs `pip-audit -r requirements.txt` with no `--no-deps`, which resolves the
  file and audits the transitive set as well — measured on `e6194e90`, that set is 310 packages
  and includes cloudpickle 3.1.2. What the pin restores is reproducibility, not audit coverage.
  Raised as condition C-1 on #1359's review and discharged here rather than by holding that
  bump.

- Raise `black` from `26.5.1` to `26.10.1`, `brotli` from `1.2.0` to `1.2.1`,
  `filelock` from `3.32.3` to `4.2.1`, and `setuptools` from `84.0.0` to `84.1.0`
  in the reproducibility lock. These fixed versions clear seven advisory records from the
  mandatory `pip-audit` gate without adding an allowlist exception; no model, scenario, KPI,
  release, or HOLD behavior changes.

- Make the balloon `refinance` treatment honest before any scenario relies on it (#1396,
  P3-COV-03). Its tenor and rate premium now come only from
  `constraints.refinancing.refinance_tenor_years` and `refinance_rate_premium`: the engine's
  silent 3-year / +2% fallback is removed, and a scenario that selects `refinance` without
  both terms is refused at v14 pre-flight, naming the missing path. A refinance tenor that
  would run past the modelled timeline is refused instead of being compressed into the final
  period. `debt_result["refinance"]` now publishes the tranche: its terms and their basis
  (`assumption_no_term_sheet`), the interest/principal split of each payment, and a coverage
  test against the scenario's DSCR covenant. The three statements treat the interest inside
  refinance payments as interest rather than debt retirement, so the debt tie-out holds
  under refinance. No committed scenario selects `refinance`, so the canonical KPI vector is
  unchanged; switching the lender case onto it is a separate, owner-held re-baseline.

- Size the senior facility, and report DSCR, LLCR and PLCR, on CFADS bearing the levered
  tax the SPV actually pays (#1397, audit P2-F4-01). The pipeline built its sizing rows
  with `interest_expense=0`, so `plan_debt` sculpted against — and coverage was published
  from — CFADS carrying tax computed with no interest deduction. On the lender case the
  pre-change schedule carried LKR 36.76bn of interest over its 20 operating rows, deducted
  nowhere in that pass (the corrected, larger schedule carries LKR 39.38bn). It is worth
  USD 16.44M of coverage CFADS: the sizer saw USD 175.55M before and sees USD 191.99M now,
  both pre-fee. Sizing now runs as a fixed point: each pass feeds the
  previous schedule's interest back into the tax calculation and re-sizes, until the CFADS
  series settles to within USD 0.01 (the lender case converges in 7 passes); a schedule
  that has not settled within 25 passes is refused rather than published.
- **The interest is the only input that changed.** The sizing rows still carry no senior
  credit-support fee, exactly as before, so a scenario with `tax.interest_deductibility`
  off is byte-identical to the pre-change engine — every KPI to the last digit, pinned by
  a committed test. Sizing on pre-fee rows does overstate debt capacity, because the fee
  is senior to debt service, but that is architecture pointer RS-A8's finding and fixing
  it here would make the KPI delta below impossible to attribute.
- The project pass keeps its unlevered tax basis. A DSCR is a cash-coverage ratio with no
  WACC in it, so there is nothing for the interest shield to double count against; project
  NPV and IRR are discounted at an after-tax WACC that already carries the shield inside
  the cost of debt, and taking the deduction again there would double count it. Every
  annual row now publishes both bases: `cfads_usd` (unlevered, what the project pass
  discounts) and `cfads_coverage_usd` (levered, what the facility was sized and covenanted
  on).
- Canon re-baseline on `dutchbay_lendercase_2025Q4`: solved facility $59.59M → $63.37M
  (nine 0.0025 gearing steps), structural balloon $31.55M → $28.63M (fraction 0.458 →
  0.391), equity IRR -7.85% → -9.99%, project NPV -$91.81M → -$91.57M, prudential rate
  11.2858% → 11.1772%, prudential NPV -$96.44M → -$96.23M, project IRR -0.1166% →
  -0.1421%, total CFADS $166.08M → $165.69M, total equity distributed $44.49M → $32.64M
  and equity MOIC 0.4109 → 0.3124. Project IRR and total CFADS move **down**, and through
  the senior fee rather than the tax: a larger facility costs a larger credit-support fee,
  and the project rows bear it. The equity figures fall for the same reason compounded by
  the larger debt service the extra leverage carries. The headline `total_cfads_usd` stays on the project basis;
  emitting the coverage total as a KPI of its own would change the KPI contract and is not
  done here.
- Other committed scenarios move too, all through coverage rather than tax, because none
  of them declares a credit-support fee: Mullikulam equity IRR -18.59% → -19.20% with LLCR
  1.3109 → 1.3197, the 5 US-cent case equity IRR -15.62% → -16.18%, the two capex
  sensitivities LLCR 1.290 → 1.381 and 1.365 → 1.397, and the eight NSO250 LTL variants
  LLCR ≈1.873 → ≈1.898. In the NSO250 bid-implied variants `avg_dscr` reads 1.407 → 1.989
  on an unchanged facility: every sculpted period stays pinned at 1.30 and the whole move
  is the final amortising period, where the residual service is small enough that more
  CFADS multiplies the ratio (2.15 → 6.81).
- Known consequence, owner decision 2026-10-27, tracked as its own work item (#1353,
  issuecomment-6433557550): the headline `min_dscr` falls from 1.30 to 1.2196.
  `min_dscr_period` stays pinned at the 1.30 sculpt target; what reads low is the
  conservative annual `dscr_by_year` fold in operating year 1, which also carries the
  orphaned bridge service. The gearing solver `_solve_gearing_for_dscr` targets the
  per-period floor and does not bind that fold, so the nine steps the extra capacity buys
  all clear the floor while year 1 sits below it. The steps alone are not the whole
  account: the dip needs the senior credit-support fee too. At the pre-change facility
  with the fee the fold reads 1.30, and at the new larger facility with the guarantee and
  PRI rates zeroed it reads 1.30 again — only the larger facility together with the larger
  fee it costs drops it. That is the RS-A8 pre-fee/post-fee seam: the solve sculpts on
  pre-fee coverage CFADS while the year-1 fold nets the fee out of the cash and divides by
  that year's service plus the orphaned bridge period's. The owner's decision was to correct the
  CFADS basis and report the year-1 figure honestly rather than hold 1.30 by constraining
  the solver. The gap is pre-existing: `tests/finance/test_senior_fees.py` already recorded
  year 1 reading ~1.288 for the same reason.
- `analytics.optimization_v14` no longer dies mid-sweep on a candidate it cannot score.
  The KPI surface drops `equity_irr` when the waterfall ran and no rate solves the equity
  cashflows (#1436's deliberate `None`, distinct from "not computed"), and the optimizer
  read it with `kpis[key]`, so one such candidate raised `KeyError` and took the whole
  optimization with it. A deeply geared point whose every operating year is covenant-locked
  is exactly that candidate, and the levered-tax basis brings more of them into reach — the
  solar assessment report's gearing sweep to 0.75 hit one. An unscorable candidate now reads
  `nan` and is marked infeasible, which is the vocabulary the bounded search and the
  infeasibility diagnostics already speak; a warning names the KPI and the parameter value,
  so a mistyped `objective_key` surfaces rather than disappearing into "no feasible optimum".
  No substituted 0.0: a 0.0 equity IRR reads as break-even (#782).

- **`P2-F3-01` — the equity waterfall carries a debt-service shortfall instead of clamping
  it to zero.** `finance/equity_distribution_v14_hydra.py` used to compute cash after debt
  service as `max(0, CFADS - debt service - interest WHT)`, so a year whose CFADS could
  not meet scheduled service cost equity nothing and the gap disappeared. The gap is now
  funded in a fixed, disclosed order: a DSRA draw up to the reserve balance, then cash the
  SPV already holds for the sponsor (lockup-trapped cash, then retained holdback or
  un-swept cash), then a sponsor cure booked as a negative equity cash flow in that year,
  the same cash-call treatment a balloon shortfall already received. Each annual row now
  publishes `debt_service_shortfall_usd`, `dsra_draw_usd`, `spv_cash_applied_usd` and
  `sponsor_cure_usd`, and `cf_after_debt_usd` is published signed. The equity summary
  totals each source and counts `debt_service_shortfall_years`, and the KPI surface
  carries `equity_debt_service_shortfall_years` and `equity_sponsor_cure_usd`. A warning
  names each shortfall year. Project IRR, project NPV, CFADS and DSCR are upstream of the
  waterfall and do not move. The canonical lender case has no shortfall year and is
  byte-identical. As merged (measured at `cd283c5d` against its parent `efe219d0`), 16
  other committed scenarios with a DSCR<1 year report lower equity returns. The largest
  are `dutchbay_pessimistic_2025Q4` (equity IRR -7.56% to undefined) and
  `edge_extreme_stress` (-12.77% to undefined): their equity never receives a positive
  distribution once the shortfalls are cured, so no rate solves their cash flows. The
  others: the Blue Whale hybrid (6.38% to 6.05%), wind (9.06% to 8.63%) and solar + BESS
  (-3.58% to -8.32%) screening cases, `ceb_solar_bess_nightpeak_10mw` (9.79% to 9.29%),
  `ceb_bess_10mw_capacity_charge` (-10.52% to -12.41%), `dutchbay_basecase_2025Q4` (-2.90%
  to -3.14%) and the eight NSO250 long-term-loan variants (0.1 to 0.4 points lower). In 11
  of the 16 the only shortfall year is year 1, where the debt side folds in the service of
  a synthetic half-year bridge period that the equity rows receive no CFADS for; that
  asymmetry predates this change and is tracked on #1564. The `F-5` bar and #1110's `HOLD`
  are untouched.

- **`P3-COV-05` part A — dead payment-support config is refused, and the reserve and
  guarantee bases are stated.** `Financing_Terms.reserves.receivables_guarantee_months` was
  declared in 16 committed scenarios and two reproduction copies, usually as nine months of
  "CEB payment risk", but nothing in the engine read it. The v14 pre-flight
  (`analytics/schema_guard.py`, step 1g) now refuses the key wherever it appears under
  `Financing_Terms`, naming its path (`FRAMEWORK-02`: no silent dead config), the key is
  removed from every committed scenario, and `scripts/ci/validate.py` no longer lists it as
  an allowed reserve. `debt_result.funding` now records `dsra_at_close_basis`
  (`none_built_from_operating_cash` unless `Financing_Terms.dsra.fund_at_close` is on) and a
  `payment_support` block stating that `use_revenue_guarantee` only loads a fee into the
  cost of debt and that no payment-support cash flow is modelled. The lender report's
  Sources & Uses page states a zero DSRA at close and the absence of payment support instead
  of omitting the row, and `docs/MODULE_REFERENCE.md` records both bases. No financial
  formula or KPI changes: a KPI oracle over the 29 committed scenarios that run, compared as
  `float.hex()`, is identical before and after; the other eight fail pre-flight at both trees
  for reasons that predate this change. Part B (funding form, target months and any
  receivables support) waits on authenticated term-sheet terms (#920). The `F-5` bar and
  #1110's `HOLD` are untouched.

- Disclose that D4's full reconciliation zero is an arithmetic identity rather
  than independent component validation. Add direct controls for defensive input
  refusals and an explicit refusal audit. D4 remains noncanonical, default-off,
  and without finance or KPI authority; the Board/lender HOLD remains unchanged.

- **Factual corrections to uncompiled changelog fragments and to two config comments, made
  before the next compile publishes them** (#1405). Each correction was checked against the
  repository itself, or against the Actions record of the runs it describes, rather than against
  the wording being corrected; the two PyPI constraint readings these entries already carried --
  sympy 1.14.0's `mpmath<1.4` cap and numpy-typing-compat's patch-segment numpy ranges -- are
  carried forward unchanged and were not re-read from PyPI. In `.github/dependabot.yml`: the
  `mpmath` entry claimed #1325 reported "two install conflicts rather than one", but #1325's
  logs name only the `numpy-typing-compat` conflict -- `pip` reported that one and stopped -- so
  one conflict was observed, and `mpmath`'s unmergeability rests on `sympy`'s published cap
  instead; the `numpy-typing-compat` entry credited #986/#988 with adding the major-only rule,
  which #990 added (commit `f6075686`) after that post-mortem; the same entry's "well under a
  minute" was left unattributed, and measurement shows no step-versus-job contrast to draw: the
  `Install dependencies` step took 11-24s in every shard of all three runs while the shard jobs
  took 24-40s on #1249 and #1325 and 56-77s on #1301, and the minutes belong to the Test Suite
  workflow run (1m46s, 1m55s, 3m09s). Those come from runs 38119252017, 35810200835 and
  36659705032, each read at its own pull request's head commit. The entry now carries the
  measured figures and those run ids instead, which is not the correction #1405's D1338-02 asked
  for -- its "the install steps, not whole jobs" framing is itself unsupported. And the `numpy`
  entry's lift instruction now cross-references `numpy-typing-compat`, which must move in the
  same step because its patch segment carries the `numpy` range it requires. In the `Makefile`,
  the comment above `lint` called `black --check` advisory and "non-blocking by design"; CI runs
  it with no `|| true` in the `Code Quality Checks` job and the `Test Summary` gate blocks the
  merge on that job, so it is mandatory, and the 210-file style-drift backlog that made it
  advisory was cleared by the repo-wide reformat. Three pending fragments were corrected in
  place and so carry no separate entry of their own: the `mpmath` fragment repeated the
  "major-only default" claim although `mpmath` had no ignore entry at all before #1343; the
  environment-probe fragment did not declare that the correction can turn a previously passing
  environment into a failing one, that this is intended, and that the remedy is to recreate the
  environment; and the `SECDEP-01` fragment lumped the environment channel in with `make -i` and
  a command-line override, where the `SECDEP-01` row distinguishes it -- an environment-selected
  vulnerability service changes what an audit finds rather than its arguments or exit status, so
  the argument pinning, dry-run comparison and forced-fail sentinels are blind to it by
  construction, while the direct suppression channel through the environment is closed. No
  runtime, financial formula, scenario, model input or KPI change.

- Stage the invalid-byte handover record with `git update-index` instead of writing it
  into the worktree, so
  `test_handover_resolver_rejects_control_character_filenames` builds on Darwin —
  which rejects a non-UTF-8 filename with `EILSEQ` — as well as on Linux. The
  resolver is still proven to reject the invalid-byte name itself; no test is skipped
  or weakened, and no model, scenario, KPI, release or HOLD behaviour changes.

- Report an undefined equity IRR as undefined rather than 0.0 (#1436). When no discount
  rate solves the equity cashflows, the waterfall already returned `None`, but the KPI
  surface kept the metrics layer's 0.0 sentinel, so the worst cases (for example a 6-year
  balloon refinance on the lender case) read as break-even. `kpis.equity_irr` is now
  `None` in that case; the report shows "undefined" in the KPI table and says so in the
  verdict; the cost-of-equity sweep carries `None`; and the capex Monte Carlo refuses
  rather than take a percentile over it. On the API, `KpiCard.value` and the values of
  `CaseResult.kpis` may now be `null` for such a KPI (an absent key still means "not
  computed"). That retypes two response fields, so the public contract version moves from
  1.2 to **2.0** (MAJOR, per the policy in `app/api/responses.py`; owner decision), still
  served under `/v1`. Defined equity IRRs, and the canonical KPI vector,
  are unchanged.
- Known consequence, tracked separately on #1353: the Monte Carlo aggregator excludes a
  trial with any missing metric from every metric, so a trial with an undefined equity IRR
  now leaves the DSCR, IRR and NPV distributions too. That drops the worst draws and moves
  the minimum and P10 DSCR optimistically (a measured three-trial example: 1.05 to 1.31).
  Before this change the same trial was kept, at a false 0% equity IRR.

- **Release record for #1452 (`P2-F3-01`).** It merged on 2026-11-06 as `cd283c5d`, moved
  equity KPIs in 16 committed scenarios, and left `VERSION` at 15.18.0, so `DOC-02` was
  not met at merge. From `cd283c5d` until this release, main reported 15.18.0 while
  computing equity KPIs that 15.18.0 (`cc4d1b59`) does not reproduce: identify any
  artefact from that window by commit SHA, not by version. The
  `1398-debt-service-shortfall-carried` fragment was corrected to the as-merged figures
  before this compile. The owner signed off the merged vector as PROVISIONAL on
  2026-11-07T14:07:21Z: these equity figures are the model's current output, but no report
  quotes them as final until #1564 (year-1 bridge-period service charged to equity with no
  matching CFADS) is resolved. Retrospective review records: #1452 issuecomment-6705659480
  (domain) and issuecomment-6707928571 (assurance).

- **#1457: a tornado survives an undefined KPI at a driver point.**
  `analytics/sensitivity/engine.py` raised `KeyError` when the swept metric was missing
  from an evaluation, which is how the KPI surface reports an equity IRR with no solving
  rate (#1436). One such point ended the whole tornado and failed the web `/analysis`
  job; the 22.8% assessed lender case with its balloon refinanced (#1396 part B) has no
  equity IRR at the base or at 17 of 21 driver points. The sweep now records a point
  whose metric arrives undefined (`None`, missing or non-finite) as `nan`, never 0.0,
  and logs the metric, the driver case and the value it took, as the optimiser already
  did (#782). Each affected tornado lists its `metadata['undefined_cases']`; the suite
  carries `undefined_base`, `undefined_points` and `undefined_drivers`, and
  `flat_metric` judges only the defined bars. A metric undefined at every evaluation
  (the signature of a mistyped key) raises `ValueError` in strict mode. Over JSON the
  undefined values travel as `null`, and the lender report's tornado shows them as
  absent. The disclosure sees only the absent-key path: a 0.0 the KPI surface
  substitutes upstream (`analytics/core/metrics.py:494` for an unsolvable project IRR,
  `:466` for an equity IRR with no equity-distribution result) is recorded as defined,
  so `undefined_points: 0` does not show that every point solved. A sweep whose metric
  is defined everywhere is unchanged, and no KPI or canon figure moves.

Correct Monte Carlo complete-case selection bias: retain aligned nullable trial rows and
compute each KPI from its own defined observations, with explicit per-metric coverage.
Undefined equity IRR no longer discards the same trial's valid DSCR or project returns.
Keep all-undefined metrics visible, disclose conditional export denominators and degraded
CLI coverage, and refuse incomplete joint capital-risk reports rather than fabricating or
silently selecting observations. This can lower previously optimistic reported tails;
trial evaluation, finance mathematics and the lender/IC toy-fallback ceiling are unchanged.
The solar assessment report's Monte Carlo summary now uses every trial with a defined
project IRR (all 1,000 at its default seed, where 999 were previously dropped) and states
equity IRR's coverage beside its statistics.

- **The Sprint 21 evaluation of the owner's platform plan is corrected after its domain review.**
  #1296 merged `docs/SPRINT_21_BOOTSTRAP/` without its review pair; the post-merge domain review
  (#1371) returned REJECT with seven blocking findings, each now an issue (#1477 to #1483). Four
  statements in the #1296 entry of `CHANGELOG.md` are corrected here. The repository sizes debt by
  solving gearing on the real schedule, in an opt-in mode that 20 of 38 top-level scenarios use at
  15.10.0; `size_debt_with_dual_dscr`, against which the debt-capacity check was run, only fills
  lender-pack metadata. The plan bases debt capacity "on the NPV of CFADS" without saying how, so
  only its literal reading sizes at 1.00x coverage and oversizes a sculpted facility by the target
  DSCR factor. At least 19 of the 38 plan items touch open hold-blocking audit findings, not 11; the
  analysis's audit map is now marked non-exhaustive and lists the rest in its section 7.1. The
  corrected counts are 16 items implemented, 10 partly, 11 gaps and 1 premise that does not apply.
  The analysis also now records the existing 6-month reserve sweep in the equity waterfall, classes
  dolphin B3 as `R3`, makes the executive summary agree with the recorded decisions, and withdraws
  the 26 September handover's trap about `finance/period_grid_v14.py`, which has been on `main`
  since #1231 merged on 27 September 2026, two days before #1296. The roadmap's P0.2 citation of the
  audit map is qualified. Documentation only: no runtime, financial formula, scenario, model input
  or KPI change. The post-merge assurance review of #1296 also returned REJECT; its one blocking
  finding is the same handover trap. Both review records and a reconciliation record are now under
  `docs/PLATFORM_PLAN_*`.

- Report an unresolved project IRR as undefined rather than 0.0 (#1494). When no rate in
  `finance/irr.py`'s search range solves the project cashflows, `calculate_scenario_kpis`
  logged "Project IRR undefined" and then let its stable-surface default write
  `project_irr = irr = 0.0`, which reads as a genuine break-even. `kpis.project_irr` and
  the `irr` alias are now `None` in that case, and the new `kpis.project_irr_status` says
  which statement the value makes: `computed`, `undefined`, or `not_computed` (no CFADS or
  capex to solve with, where the 0.0 placeholder is unchanged). `ScenarioResult.project_irr`
  is retyped to `float | None`. The pipeline's log lines print "undefined" instead of
  raising; the report verdict says the project IRR is undefined; the cost-of-equity sweep
  carries `None`; and the capex Monte Carlo and the capex-for-IRR-floor solver refuse with
  a message naming the capex, where they used to take 0.0 or raise a bare `KeyError`. On
  the API, `POST /v1/run-pipeline` gains `kpis.project_irr_status` and both it and
  `CaseResult.kpis` carry such an IRR as `null`; the public contract version moves from
  2.0 to **2.1** (MINOR, additive). The numeric KPI surface from `evaluate_with_overrides`
  still drops a `None` KPI, so an undefined project IRR is absent there, as an undefined
  equity IRR already was. The equity-waterfall 0.0 sentinel is unchanged.
  - KPI change, one committed scenario: `blue_whale_solar_bess_lot5b_2026` reported
    `project_irr = 0.0`; it now reports it as undefined (`None`). Its CFADS turn negative
    after the 15-year priority term, so its project NPV changes sign twice. At 15.22.0
    (scenario v0.7) the two roots are near -25.0% and -0.5%, and the solver resolves no
    single rate. Its CFADS sum (USD 8.01M) is below its capex (USD 8.29M), so its NPV is
    negative at every non-negative rate. Every other committed scenario's full result is
    unchanged apart from the new status key. Model version 15.23.0.
- Stop `approx_project_irr` returning no answer for a large project with a single root
  (#1494). Its `tol` is an absolute NPV tolerance of 1e-6 USD. On a large project the NPV is
  steep enough near the root that 50 bisection halvings pin the rate to about 1e-15 while
  |NPV| stays above 1e-6 USD, so the solver returned `None`. One example is the lender case
  with capex at USD 400m, whose true IRR is about -7.7% and which used to read 0.0. The
  solver now accepts the midpoint once the sign-change bracket is narrower than 1e-10 in
  rate. That check runs only after `max_iter` is exhausted, so every rate the solver
  already found is byte-identical. A bracket still wider than 1e-10 when `max_iter` runs
  out still returns `None` (FIN-10); at the default `max_iter` of 50 every bracket in the
  search range narrows below that, so this applies only to a caller that passes a small
  `max_iter`.
  Cashflows whose NPV changes sign more than once (CFADS that turn negative late in life)
  still return `None`, and are now reported as undefined.
- The steward skill's `TRAIN-01` KPI block now expects the 42-key lender vector: it adds
  `project_irr_status` to the label set, accepts a `None` `project_irr` and `irr` only when
  that status is `undefined`, and its receipt is `42 <sha256>`.
  `tests/lint/test_train_policy.py` checks the schema on the real lender case and refuses a
  schema without the new label.

Advance the existing Tornado lock pin from 6.5.9 to 6.6 for #1496. Upstream
identifies 6.6 as the fix for GHSA-pcg2-g6cj-q92c (folded-header parsing CPU
complexity), GHSA-pw9p-v7r6-gx4p (RedirectHandler open redirect), and
GHSA-r4j5-9xpp-3985 (chunked-body event-loop blocking and excessive memory).
No abstract dependency, policy constraint, advisory suppression, application
source, or financial assumption changes.

- After maturity the debt engine now carries the balloon as the debt it is (#1503,
  #1504). Under `cash_sweep` and `bullet` it accrues interest at the facility's blended
  rate (`avg_debt_rate`) until it is repaid, as the refinance already did; a sweep whose
  cash cannot pay the interest capitalises it into `balloon_residual`. `debt_outstanding`
  now follows the balloon actually outstanding instead of staying at the structural
  balloon to the horizon, and the senior credit-support fee is charged on that balance,
  so it stops once the balloon is repaid. `debt_result` gains `balloon_interest`, the
  per-period interest inside `balloon_resolution`, which the three-statement builder now
  books as interest for every treatment. On the canonical lender case only the fee
  moves (USD 15.11M to 13.14M): equity IRR -30.54% to -26.44%, project IRR -0.142% to
  -0.060%, project NPV USD -91.57M to -91.40M, PLCR 1.324 to 1.328; min DSCR, LLCR and
  the facility do not move. Cash-swept cases that clear their balloon lose equity
  (sinohydro_lean -5.68% to -6.26%, kalpitiya -5.47% to -6.07%, eia_prudent -8.64% to
  -8.89%); those whose sweep never clears keep their equity IRR and report a larger
  unpaid balance. None of these figures supports a lender, IC, covenant or Board
  representation while the F-5 and #1110 holds stand.

- The levered tax pass now deducts the interest paid on the balloon after maturity
  (#1505). It deducted only scheduled interest (`interest_usd`), so the interest inside
  `balloon_resolution` (the refinanced tranche's, a sweep's or a bullet's) reduced no
  taxable income, although the three-statement P&L books it as an expense. The basis is
  a new scenario input, `tax.balloon_interest_tax_basis`: `paid` (the owner's decision
  and the default when the key is absent: deducted in the year it is settled in cash,
  so interest a sweep capitalises counts in the later year that pays it), `accrued`
  (deducted as it accrues) or `none` (the treatment before). `tax.interest_deductibility:
  false` still switches every interest deduction off. `debt_result` gains
  `balloon_interest_paid`, the per-period interest settled inside `balloon_resolution`
  (capitalised interest first), and each enriched row gains `balloon_interest_accrued_usd`
  and `balloon_interest_paid_usd`. The non-resident interest WHT gross-up now also charges
  the balloon interest paid (off in every committed scenario). The deduction reaches the
  sizing pass and the equity pass. The levered-CFADS sizing loop's iteration ceiling rises
  from 25 to 200, because a sweep's tax saving is swept again as interest paid, so that
  correction shrinks only by the marginal tax rate per pass (17 passes on the base case
  at 30%, about 90 at a 90% stress rate). On the canonical lender case equity IRR moves -26.44%
  to -23.01%, LLCR 1.2875 to 1.2905 and PLCR 1.3283 to 1.3342; project IRR, NPV, CFADS,
  min DSCR and the facility do not move. Cash-swept cases that clear their balloon gain a
  little equity (sinohydro_lean -6.26% to -6.06%, kalpitiya -6.07% to -5.87%,
  eia_prudent -8.89% to -8.81%) and those that never clear retire more of it. None of
  these figures supports a lender, IC, covenant or Board representation while the F-5
  and #1110 holds stand.

- Debt sizing no longer deep-copies the whole scenario for every trial gearing (#1514).
  Since #1451 sized debt as a fixed point, each pipeline run makes several sizing passes,
  and each pass's gearing scan copied the scenario about 130 times to change one number.
  That copy was about 70% of a lender-case run and tripled the full CI test run on
  2026-10-27. `_solve_gearing_for_dscr` and `_resize_for_amortization` now copy only the
  top-level mapping and the `Financing_Terms` section for each trial. A lender-case run
  takes 0.142 s instead of 0.437 s. No computed value changes: full results on every
  committed scenario that runs are byte-identical, and
  `tests/finance/test_gearing_trial_config_copy.py` pins each solve against the
  deep-copy recipe.

- The levered-tax debt-sizing fixed point now warm-starts each pass's gearing scan at
  the previous pass's answer (#1514 follow-up, after #1516). Each pass used to rescan
  about 130 trial gearings from `debt_ratio` down, although the answer moves by at most
  a few steps between passes. A lender-case run takes 0.041 s instead of 0.142 s, which
  is faster than before #1451 (0.061 s). The scan visits the same grid of gearings, so
  it returns the same value whenever min DSCR is non-increasing in gearing. That holds
  on every solve checked: 14,588 warm-started solves across every committed scenario,
  the report sensitivity runs and the MC and wizard tests were re-run cold, with no
  difference. Full results on every committed scenario are byte-identical, and
  `tests/finance/test_gearing_warm_start.py` re-checks each warm-started solve of the
  lender case against the cold scan.

- **The merge-train and merge checks now catch what #1515's reviewers showed they missed.** The
  steward skill's `TRAIN-01` blocks and its single pull-request merge check (`#1529`):
  - **Each train commit is checked against its car in full.** The pre-landing check now compares
    each train commit's message body and author with the car's recorded merge message and author.
    The author is the car pull request's author, as a squash merge would record it. The check
    also confirms that each car's reviewed head is still `refs/pull/<pr>/head`, and that the
    recorded `main` is `origin/main`.
  - **The pre-landing check runs twice.** It runs once before the train is opened ready, so a
    mis-built train never spends a full-suite run, and again just before landing.
  - **If `main` moves, the train is rebuilt, never refreshed with a merge commit.**
  - **The landing check is anchored to `main`.** It now confirms that the landed SHA equals the freshly fetched
    `origin/main` tip, that the landing has no merge commit, and that every landed author matches.
  - **The build is a fail-closed block.** It reads the same car records.
  - **A new KPI block compares the 41-KPI lender vector** at the train head with the vector at
    the KPI car's reviewed head, or at `main`. A test runs its schema check on the real strict
    lender case, so a KPI added to or removed from the pipeline fails a test before it fails a
    train. The train is landed with its expected head pinned.
  - **The single pull-request merge check fails closed.** It opens with `set -euo pipefail`,
    prints an `OK` line, and confirms that the merge equals the freshly fetched `origin/main` tip with the stated parent
    count.
- The focused tests execute all five blocks, with faithful positive controls and hostile cases
  for incorrect car identity, metadata, history, preimages, counts, evaluator failure and scratch
  ownership. Specific deletion and old-mode mutants demonstrate that dropping the old diff
  columns loses protection. This is not an exhaustive mutation or full-suite claim.
- Both sides of each diff retain old/new modes and blob IDs, status and path bytes. Named
  environment inputs carry quoted paths and recorded message/author blob IDs. Failed KPI
  evaluation or malformed output cannot satisfy the comparator. Scratch worktrees are retained
  for owner inspection on success and failure; concealed index state and special files refuse
  the check. Object checks disable local replacement refs, grafts and the local commit-graph
  file, whose cached parents Git would otherwise trust. They drop inherited Git settings such as
  `GIT_CONFIG_PARAMETERS` and `GIT_DIR` first, and refuse a Git too old to honour
  `GIT_CONFIG_COUNT`. Specific destination-mode and
  issued-message tampering controls cover the later review findings. Standalone Bash conditionals
  explicitly exit on refusal, including on the governed Mac Bash where `set -e` alone did not stop
  them.

- **SCMC and PGF pointer records match the private corpus as merged.** Both pointer READMEs now
  say the pinned private commit is on the private repository's `main` after
  `arunakulat/DutchBay_RAG#41` landed by merge commit, instead of naming its deleted branch, and
  the SCMC work record no longer lists that merge as open. The pinned commit is unchanged. Docs
  only; no model input, output or KPI changes.

- Blue Whale status note: the reason given for the project NPV move at 15.20.0 (docs only, no KPI
  moves; #1571). `docs/blue_whale/STATUS.md` said one construction period lifts the project NPV
  "mainly through lower interest during construction". Project NPV and IRR are unlevered and
  carry no interest during construction, so the note now gives the two real parts: the CFADS start
  one period sooner (wind +1,176,115 at an unchanged rate) and the build-up WACC falls because the
  sculpted debt funds more of the capex (wind +136,869). Lower interest during construction
  explains the debt and equity moves. The same note's sentence on the internal turbine prices no
  longer says their handling notes allow no trace here: since #1540 the capex config cites one
  such package by its handling-note identifier, within the owner's decision of 1 Nov 2026
  (#1353 comment 6705572435). No figure, config value or generated output changes.

- Blue Whale solar + BESS dispatch and layout hygiene (#1578, lane residual L-3; #1531 assurance A-3 to A-5). No KPI moves, and every committed scenario and Blue Whale output is unchanged.
  - `solar_resource/pv_bess_dispatch.py`: the round-trip-efficiency guard now runs before the charge-efficiency guard. With a round-trip efficiency above 1 the charge-efficiency range is empty, so the old order always gave the charge-efficiency message and the round-trip guard could never fire. Each refusal guard in the BESS, dispatch-window and tariff configs, and in the dispatcher's inputs, now has a negative-control test (A-3).
  - `TariffConfig.rate()` was never called, and `summarise()` repeated its priority-term rule inline. Both now read one rule, `TariffConfig.rate_name()`, and a test pins that they agree year by year (A-4).
  - `analytics/gis/pv_array_layout.py`: `layout_feature_collection()` takes a required keyword `note` instead of writing a Blue Whale note itself. The Blue Whale runner passes the same text, so the layout GeoJSON is unchanged, and a test pins that the library carries no site wording (A-5).

- Enforce the existing lender/IC run-mode prohibition on toy Monte Carlo trial
  fallback, including an explicit `monte_carlo.allow_toy_fallback: true` override.
  Malformed mode declarations fail before trials. Screening, developer and
  undeclared modes retain their fallback setting; healthy seeded financial
  metrics are unchanged. This closes only the mode-ceiling slice of #962;
  undeclared production configs still need explicit fail-closed configuration,
  and the direct engine does not certify the lender-report sample floor.

- The audit review image bootstrap (`.devcontainer/bootstrap_audit_review.sh`) no
  longer makes an editable install of the checkout. Since #1377 the environment
  contract sees that install and refuses it, so "build and boot audit review image"
  failed on every pull request that touched the dependency inputs. The checkout is
  imported from `PYTHONPATH`, which every sandbox entry point already sets. The
  job's path classifier now also runs it for changes to `dutchbay_environment.py`,
  `scripts/development_environment.sh` and `config/development_environment.json`,
  the files `check_venv.sh` executes. No runtime, financial formula, scenario, or
  KPI change.

- **Blue Whale sizing summaries carry their as-run model version again.** The 2026-11-02 renumbering
  of the Blue Whale stack (#1530 to #1541) relabelled `spec.model_version` in
  `docs/blue_whale/pv_bess_sizing_summary.json`, `solar_bess_project_sizing_summary.json` and
  `solar_bess_fixed_bess_sizing_summary.json` from the as-run 15.15.0 to 15.17.0. As a result,
  `pv_bess_sizing_summary.json`'s own `spec.result_sha256` no longer verified. The three files are
  restored, byte for byte, to the bytes their runs wrote. No figure changes, and no KPI moves.

- Blue Whale stack audit cleanup: resolve cross-platform GeoJSON precision matching, provenance, CLI hygiene, and documentation drift.
  - `scripts/run_blue_whale_wind_siting_v14.py` and `tests/wind/test_blue_whale_wind_siting.py`: compare committed and generated site GeoJSON trees with `abs_tol=1e-9` via `_json_matches` so cross-platform BLAS/SVD float differences ($2.38 \times 10^{-12}$ in `west_edge_bearing_deg` on macOS Apple Silicon) do not break `site_geojson_matches_committed`, while rejecting any $\ge 10^{-9}$ coordinate or property drift.
  - `scripts/run_blue_whale_capex_solar_resource_v14.py`: set `@hydra.main(version_base="1.3")`,
    disable logging pollution on stdout, replace bare `assert isinstance` with explicit `TypeError`,
    and attach `model_version`, `schema`, `config`, and `scenario` metadata to output JSON summaries (`MRM-02`, `CLI-01`, `CLI-03`).
  - `docs/blue_whale/capex_blend_summary.json` and `docs/blue_whale/solar_resource_summary.json`:
    update with required `MRM-02` schema and model version metadata (`15.18.0`), verified in `tests/solar/test_blue_whale_site_inputs.py`.
  - `docs/blue_whale/met_mast_transfer_summary.json` and `docs/blue_whale/met_mast_wind_rose_130m.csv`:
    refresh stale `model_version` (`15.16.0` -> `15.18.0`) so `tests/wind/test_met_mast_transfer.py::test_rerun_reproduces_the_committed_summary` passes when re-run against the private mast, NASA POWER, and confidential curve inputs.
  - `analytics/gis/pv_array_layout.py` and `solar_resource/pv_bess_dispatch.py`: replace runtime `assert`
    statements with explicit exceptions (`ValueError`).
  - `docs/blue_whale/INPUTS_REQUIRED.md`: update stale hybrid tariff blend figure in item F03 to `24.97218`.
  - `tests/finance/test_blue_whale_scenario_kpis.py`: update docstring regression pin reference to `(v0.8, model 15.18.0)`.
  - `solar_resource/pv_bess_dispatch.py`: update docstring to reflect that `#1472` (`analytics.storage_dispatch`) is on `main`.
  - `docs/blue_whale/STATUS.md`: add historical reference banners to PR 3 and PR 4 sections clarifying they are intermediate design iterations superseded by PR 5–PR 7.

- Blue Whale capex disclosure wording (docs only, no KPI moves). The 15.17.0 statements that no
  raw private figure is published, or that a reader "may be able to back out" a private input,
  understated what the published capex blend discloses: the private commercial inputs that
  enter it can be recovered exactly from the published figures. The owner accepted that
  disclosure as published on 7 Nov 2026 (#1353 comment 6702419885), and the wording is corrected
  in the 15.17.0 fragment and `CHANGELOG.md` entry, item 5 of
  `NSO250MW-OFFERS-HANDLING-2026-09-04` (parent manifest pin refreshed), the Blue Whale status and
  methods notes, and the three Blue Whale scenario comments. No figure, config value or
  generated output changes.

- Raise the `certifi` pin in the reproducibility lock from `2026.7.22` to `2026.10.19`, which
  fixes PYSEC-2026-4320 (GHSA-6q48-6c7w-9gw2) and clears it from the `pip-audit` leg of the
  `Security Scan` gate. No abstract dependency changes: `pyproject.toml` does not constrain
  `certifi`, and nothing else in the lock caps it.
- Allowlist the eight advisories against `pillow==12.3.0` in `PIP_AUDIT_IGNORES`, the variable the
  `Makefile` reserves for a genuinely capped CVE, so the gate stops failing every pull request on
  a finding none of them can fix. The eight are fixed only in `pillow 13.0.0`; every `streamlit`
  release up to `1.66.0` required `pillow<13`; and PyPI has no `pillow` release between `12.3.0`
  and `13.0.0`. The entries carried their reason in the `Makefile`, to come out the moment
  `streamlit` lifted the cap. **The cap lifted the same day, and the entries are already gone** —
  `streamlit 1.66.1`, published 2026-10-21T17:02:55Z, raised it to `pillow<14,>=9.2.0`, so the
  `pillow 13.0.0` bump and the removal of all eight entries land in this same release. See the
  `pillow`/`streamlit`/`virtualenv` entry below.
- Each of the eight needs attacker-chosen TIFF, GIF, PPM/PGM or EPS input, or a third-party PDF
  appended to through `Image.save(..., format="PDF", append=True)`, and no untrusted-input path in
  this repository reaches them. No module here imports PIL, and both `pdfplumber.open` calls read
  PDFs this repository generated itself; `contextily` does decode fetched basemap tiles through
  `PIL.Image.open`, which sniffs format from the response bytes, so that path depends on the tile
  service rather than on the tile type. The allowlist recorded a capped finding, not an accepted
  exposure.

- **CI coverage gate (`test-suite.yml`)**: install the `[solar]` (`pvlib`) optional extra alongside `[wind,gis]` in the `test`, `coverage`, and `lint` jobs so `pvlib`-gated tests under `tests/solar/` and `tests/gis/` execute in the sharded test suite instead of skipping while `solar_resource` and `analytics/gis` remain in the 95% coverage denominator.

- The environment probe behind `./check_venv.sh` now reads the project's install record from
  the selected environment only. A git-ignored `dutchbay_epc_model.egg-info` in the checkout
  root sits first on the probe's `sys.path` and carries no `direct_url.json`, so it hid an
  editable install and the probe reported `"editable_project_install": false` with PASS
  (#1376). The environment may live inside the checkout (the portable `.venv`), so only
  paths under the checkout and outside `sys.prefix` are skipped.
- **This correction can turn an environment that used to pass into one that fails, and that is
  the intended effect.** The old probe read the hidden `egg-info` and reported
  `"editable_project_install": false` with PASS even where the selected environment really
  carried an editable install; the corrected probe sees that install and the check fails on it.
  A PASS that depended on the probe looking at the wrong thing was never evidence. The remedy
  is to recreate the environment rather than to suppress the finding: the `SessionStart` hook no
  longer runs `pip install -e`, so a fresh environment is clean, and the hook removes an
  editable install left by an earlier version of itself.
- The Claude Code cloud SessionStart hook no longer runs `pip install -e`. It installs the
  dependencies of the selected extras, imports the checkout through `PYTHONPATH` as the
  shared environment does, and removes an editable install left by an earlier version of
  the hook. The owner's shared environment was never affected.

- **The handover resolver no longer fails closed on a Git older than 2.45.0.** The batched
  lineage timestamp guard added in #1358 accepted a zero UTC offset only when Git spelled it
  `Z`. Git writes `iso-strict` that way from 2.45.0 onwards and writes `+00:00` in every older
  release (upstream `69e2bee1`, released 2024-04-29), so on an older host the resolver rejected
  Git's own correct output and reported `malformed batched lineage ISO timestamp` before
  printing any record. Two tracked handover records are introduced by commits carrying `+00:00`,
  both squashed through the GitHub merge button, which stamps UTC; one such record was enough to
  make `AGENTS.md` "Session continuity" unavailable on that host.
  - `scripts/list_session_handover_records.py` now accepts a zero offset written `Z` **or**
    `+00:00`. This removes no control: the same function already requires the parsed instant to
    equal the `%ct` epoch, so a spelling that disagreed with the instant still fails closed, and
    ordering cannot change. `-00:00` stays rejected, because RFC 3339 reads it as an instant
    whose local offset is unknown and Git never emits it for UTC.
  - The resolver suite pinned the old assumption rather than testing it: its injected-header
    cases asserted `+00:00` was malformed, while its synthetic repositories committed every
    fixture at `+00:00` and asserted success — compatible only on Git 2.45.0 or newer. Both
    spellings are now pinned through injected headers, so the behaviour holds whichever Git is
    installed, and the `-00:00` rejection is kept with its reason recorded.
  - No repository control declares a Git version. CI runs `ubuntu-latest`, whose Git moves, and
    the guard's version dependency was never stated; `docs/ISSUE_1342_IMPLEMENTATION_RECORD.md`
    describes the control as admitting "the exact Git `%cI` form", which is what it now does.

The cloud SessionStart hook now writes a path-only `dutchbay-checkout.pth` into the
selected environment's `site-packages`, naming the active checkout, so the project
imports from any working directory rather than only from the repository root.

Before this, the hook's `PYTHONPATH` export was written to `CLAUDE_ENV_FILE`, which
only the harness sets. The manual invocation documented in `CLAUDE.md` sets no env
file, and a hook is a subprocess that cannot export into the shell that started it,
so a hand-run hook left `import analytics` working only from the checkout root. That
was a regression against the earlier hook, which had made the project importable
everywhere as a side effect of the `pip install -e` that #1376 correctly removed.

The `.pth` is not an installation and does not reinstate one: it writes no
`dist-info`, no `direct_url.json` and no checkout `egg-info`, so the environment
contract still reports `editable_project_install` false and `project_install_url`
null. `dutchbay_environment.py` collects a `.pth` into `foreign_checkout_paths` only
when the path names a *different* checkout, so naming the active one is what the
contract permits. The file holds one path on one line and is written on every
session start -- including a warm start, where the matching manifest stamp skips the
dependency install -- and rewritten rather than appended, so it cannot accumulate
entries and a moved checkout self-corrects.

One consequence is worth stating plainly: a virtual environment that one checkout's
hook has stamped is now refused for any *other* checkout. `validate_environment`
raises on a non-empty `foreign_checkout_paths`, so a second checkout pointed at the
first's `.venv` — through `DUTCHBAY_VENV`, say — now fails the contract with
`path-contaminated by another DutchBay checkout` where it previously passed. That is
the contract working as intended, because the `.pth` really would make the second
checkout import the first's code. The hook itself never shares an environment: it
selects `$REPO/.venv` only and rewrites the `.pth` on every start, so any checkout
that runs the hook corrects the file to name itself.

- **`hydra-core` 1.3.7 → 1.3.8, clearing GHSA-wf6j-7hvr-gr93 (#1460).** The advisory affects
  1.3.6–1.3.7 and the 1.4.0.dev9, dev10, rc1 and rc2 prereleases, so the locked 1.3.7 was
  vulnerable: `pip-audit` over the previous `requirements.txt` reports this one finding in both
  `make security` modes. The lock line, the `pyproject.toml` security floor set by #1339 and its
  guard test now all reject every affected version. 1.3.8 keeps `omegaconf<2.4,>=2.2` and
  `antlr4-python3-runtime==4.9.*`, so no other lock line moves, and this repository does not call
  `hydra.utils.instantiate()`.

- **Reproducibility lock (`requirements.txt`, `Makefile`)**: add `solar` to `LOCK_EXTRAS` and regenerate the lock on Python 3.12 under `constraints.txt`, which pins `pvlib==0.16.1` and `h5py==3.16.0` (pvlib's one dependency not already pinned) and brings both into the `pip-audit` gate. Since #1548 the test, coverage and lint jobs install `[solar]`, so every CI run had resolved pvlib fresh from PyPI, unaudited. No other pin moved. `tests/lint/test_extra_pin_consistency.py` drops `solar` from the declared not-locked extras, so the `pvlib>=0.11` spec is now checked against the lock. KPI-neutral: no model input, code path or output changes.

- **Blue Whale v15.18.0 ingress record no longer reads `MERGE-01` as suspended.**
  `docs/blue_whale/BLUE_WHALE_POST_MERGE_AUDIT_INGRESS_v15_18_0.md` gains a dated 2026-11-07
  addendum recording the owner's confirmation that the Checkpoint 9 suspension is lifted, with
  its sources on #1353. The three statements of the suspension stay as 2026-11-06 receipts and
  each points to the addendum. Docs only; no model input, output or KPI changes.

- **Correction to the `msgpack` 1.2.1 → 1.2.3 entry for CVE-2026-114613.** That entry says the
  advisory "made the required Security Scan (`pip-audit` over `requirements.txt`) fail on every
  pull request". It did not fail on every pull request, and the Actions record shows what did
  happen. GHSA-j586-36cw-2gc2, the GitHub advisory for this CVE, was published at
  2026-10-27T15:04:07Z, and no `Test Suite` run was triggered until 16:12:38Z. From then until
  the bump merged at 17:12:18Z, six `Security Scan` jobs audited a lock that still pinned
  `msgpack==1.2.1`, and each failed on this one finding and nothing else (jobs 122310675904,
  122324234865, 122327153022, 122328811503, 122336111143 and 122337221943); the three in that
  window that audited the bumped lock passed. A pull request that did not run in that window did
  not fail: #1446 at `146966a3` and #1450 at `2dc0d3c2` both pin `msgpack==1.2.1`, and on
  2026-10-28 both still showed the green `Security Scan` they recorded before the GitHub advisory
  was published, because nothing had re-run them. A `Security Scan` result describes the lock as
  it stood when that run executed, not the lock as it stands now. No runtime, financial formula,
  scenario, model input or KPI change.

- **`msgpack` 1.2.1 → 1.2.3 in the lock, clearing CVE-2026-114613.** The new advisory made the
  required Security Scan (`pip-audit` over `requirements.txt`) fail on every pull request. `msgpack`
  is transitive only (`CacheControl` requires `>=0.5.2,<2.0.0`, `blosc2` unbounded), it is not
  frozen in `constraints.txt` or pinned in `pyproject.toml`, and this repository does not import it
  directly, so only the lock line moves.

- Raise `pillow` in the reproducibility lock from `12.3.0` to `13.0.0` and `streamlit` from
  `1.62.0` to `1.66.1`, and **remove all eight `--ignore-vuln` entries** from
  `PIP_AUDIT_IGNORES`. The eight advisories accepted in #1369 are now fixed rather than
  suppressed: `streamlit 1.66.1` (published 2026-10-21T17:02:55Z, twelve minutes after #1369
  merged) raises its cap from `pillow<13` to `pillow<14,>=9.2.0`, which was the only constraint
  holding `pillow` at `12.3.0`. PyPI reports no advisory against either target version. The two
  bumps move together because neither resolves without the other.
- Raise `virtualenv` from `21.7.13` to `21.14.12`, clearing five advisories published against
  the pinned version during 2026-10-21 (CVE-2026-113722, -113725, -113726, -113732 and -113776,
  shell-quoting defects in the generated `activate` scripts for bash, zsh and fish, fixed across
  `21.14.2` through `21.14.9`). Only `pre-commit` requires `virtualenv`, with no upper bound, so
  nothing caps it.
- The `pip-audit` leg of the `Security Scan` gate now reports `No known vulnerabilities found`
  with the allowlist **empty**, so the gate is clean on merit and not by exception. No abstract
  dependency changes: `pyproject.toml` does not mention `pillow` or `virtualenv`, and bounds
  `streamlit` only by a `>=1.40` floor on the optional `dashboard` extra, which `1.66.1`
  satisfies.

- **Two blind spots in the dependency audit, both measured before being fixed.** First,
  `make security` audited 310 of the lock's 312 pins. `pip-audit -r requirements.txt` resolves
  the file in a temporary virtual environment, but `VirtualEnv.post_setup` runs
  `pip install --upgrade pip wheel setuptools` in that environment before the resolve, landing
  `packaging` and `wheel` at exactly the versions this lock pins; pip then reports neither as
  to-install and pip-audit audited neither. `packaging==26.3` and `wheel==0.48.0` were
  unaudited lock pins, and the omission was version-coincidental — it would appear and
  disappear as upstream moved, announced by nothing. `security` now also runs
  `pip-audit --no-deps --disable-pip -r requirements.txt`, pip-audit's pre-resolved path,
  which audits all 312 in under a second; both passes share one `PIP_AUDIT_IGNORES`, so a
  suppression cannot hold in one mode and not the other. A new `audit-declared` target offers
  that pass alone as a fast local pre-flight. `audit` is deliberately left as the single
  unflagged resolve-mode command, because that is the canonical spelling of the effective
  suppression set that #1386's proposed `SECDEP-01` fence reads through `make -n audit`.
  Resolve mode is kept, not replaced: it is the only pass that sees a package the lock does
  not pin, which is how `cloudpickle` was audited before #1387 pinned it. Still out of scope
  in both passes and now stated rather than implied: `pip` itself, which the lock deliberately
  leaves unpinned; tracked as a residual on #1353.
- **Second, nothing reported `main`'s own audit state between Mondays.** `Security Scan` runs
  on `pull_request` and on `test-suite.yml`'s weekly Monday schedule, never on a push to
  `main`. The last scheduled run before 2026-10-25 was Monday 2026-10-19 (run 39226566738,
  `8c4d0761`, success); seven advisories landed against the unchanged lock on 2026-10-23/24
  and the next run was not due until Monday 2026-10-26. Because the gate audits the whole lock
  rather than the diff, the only signal was every open pull request reddening at once, arriving
  as though it were somebody's change. A new `Security Audit` workflow runs the same
  `make security` daily, on pushes to `main` and on manual dispatch. It is bandit plus
  pip-audit with no project install, so it costs a couple of minutes rather than the ~63 of
  the sharded suite whose own `push: main` trigger was dropped as duplication, and it is
  deliberately not triggered on `pull_request`, where `Security Scan` already gates every
  change. `tests/lint/test_security_gate_coverage.py` pins both remedies — both passes, the
  shared allowlist, the untouched `audit` alias, the daily cadence, and the equality between
  what `main` audits and what the merge gate audits — with a negative control for every
  assertion in its two text guards, plus two hermetic pip-audit oracles proving the flags
  select the pre-resolved path and that the venv prologue is still the reason resolve mode
  skipped those pins. Both guards also reject the shapes that honour what is written and
  neuter what runs, each found by an independent review lane probing the guard rather than
  the delivery: an `if:` or a `continue-on-error` on the `make security` job or step, which
  would silence the daily cadence or let a red audit report success on `main`; a `paths:`
  filter on the push trigger, which leaves `main` in `branches` and silences the run anyway;
  and, in the `Makefile`, a suppression or a `|| true` appended to one audit pass alone,
  which no `make -n` expansion can detect because the expansion only agrees with the source.
  Both `security` audit lines are therefore pinned by equality to their canonical spelling,
  and both conditional checks fail closed on any value that is not provably harmless, rather
  than enumerating the bad literals — `continue-on-error: ${{ github.event_name ==
  'schedule' }}` would otherwise have neutered the daily run alone. No runtime, financial
  formula, scenario or KPI change.

- **Steward skill: merge conditions across multiple review chains, and a Grid Study prediction
  that matches CI after a push.** This answers the residuals both review lanes accepted on
  #1295, and the skill side of the Grid Study `base.sha` finding from #1231's review (#1323).
  #1322's review records say which of those residuals remain partly open.
  - The Merging section now:
    - takes the union of every review chain's conditions and `HOLD`s, with one veto in any
      chain blocking. `HOLD`s and carried gates come from each chain's latest reconciliation
      and from any later record in that chain;
    - attributes a record to the session that posted it rather than to a login or a role. A
      reviewer's record stays the reviewer's when a coordinator posts it. Attribution only
      limits what can clear a condition: a veto, `HOLD` or condition in a record nobody can
      attribute still blocks;
    - says who may withdraw a condition (the party whose finding it is, or the owner) and who
      may discharge it (that party, or a reviewer other than whoever made the fix). Nobody
      discharges a condition on their own fix;
    - says how an owner decision counts: on record, relayed first-hand, and naming each
      condition or lane it waives. "Merge on CI green" waives nothing;
    - defines a required disposition as one from each reviewer role `RECRUIT-01` module 1
      requires for the risk class. **This changes merge practice.** A pull request whose
      required review lane has not run now gets a stated blocker instead of a merge, unless the
      owner has waived the lane on record. Handovers, code and dependency bumps are `R2` under
      module 1, and some have merged with that review declared `not run`;
    - requires the merged head to equal the rebound head, names the module 3 proofs each kind of
      later push needs, and re-verifies at merge every disposition the merge relies on: the
      comment unedited, its transcribed record matching its digest and its durable record, and
      its identity named. **This also changes practice:** a disposition that states no content
      digest, or whose durable record cannot be read, no longer supports a merge until it is
      reissued;
    - extends the restricted-material check to the title and the whole message, defaults to
      treating uncertain text as restricted, and keeps a review condition from overriding it;
    - excludes merge commits from the `R18` subject check.
  - The Grid Study prediction now diffs against the pull request's own `base.sha`, as the
    workflow does, and refuses to run unless the checkout is at the pull request's head. Before
    a push that merges `main` in, an older base usually over-predicts but can under-predict. The
    `Classify changed paths` job remains the authority.
  - The cloud sandbox failure count in `CLAUDE.md` is now "up to five, timing-dependent", and
    the skill cites it there instead of repeating it.

- Interactive `scripts/venv_up.sh` activation now honors an optional
  `DUTCHBAY_VENV_LOCK` absolute path and fails before provisioning or activation when
  the resolved environment differs. Unconfigured developer and CI hosts retain the
  portable config-first fallback. No runtime, financial formula, scenario, or KPI
  change.

- **Balloon interest paid after maturity is deducted for tax (15.10.0).** #1505: the
  levered tax pass deducted scheduled interest only, so the interest on the balloon after
  maturity (the refinanced tranche's, a sweep's or a bullet's) reduced no taxable income,
  although the three-statement P&L books it. The basis is a new scenario input,
  `tax.balloon_interest_tax_basis`: `paid` (owner decision, #1526 issuecomment-6553550944,
  and the default when absent: deducted in the year it is settled in cash, capitalised
  interest when a later sweep pays it), `accrued` or `none` (the earlier treatment).
  `tax.interest_deductibility: false` still switches every interest deduction off.
  `debt_result` gains `balloon_interest_paid`, the enriched rows gain
  `balloon_interest_accrued_usd` and `balloon_interest_paid_usd`, and the non-resident
  interest WHT gross-up now also charges the balloon interest paid (off in every committed
  scenario). The deduction reaches both the sizing pass and the equity pass; the sizing
  loop's iteration ceiling rises from 25 to 200. Canon re-baseline: equity IRR -26.44% ->
  -23.01%, equity NPV -$95.53M -> -$95.27M, LLCR 1.2875 -> 1.2905, PLCR 1.3283 -> 1.3342;
  project IRR, NPV, CFADS, min DSCR and the facility are unchanged. LLCR and PLCR are now
  pinned at full precision in `tests/_canon.py`. This re-baselines the committed
  canonical KPI vector; it does not change the Board/lender circulation HOLD, and none of
  these figures supports a lender, IC or covenant representation while the F-5 and #1110
  holds stand.
- **The balloon after maturity accrues interest, and the senior fee follows the balance
  actually outstanding (15.9.0).** #1503 and #1504: under `cash_sweep` and `bullet` the
  unpaid balloon accrues interest at the facility's blended rate (`avg_debt_rate`) until
  it is repaid, as the refinance already did; a sweep whose cash cannot pay the interest
  capitalises it into `balloon_residual` (owner decision, #1510 issuecomment-6542861144).
  `debt_outstanding` and the senior credit-support fee now follow the balloon actually
  outstanding instead of the structural balloon to the horizon, and `debt_result` gains
  `balloon_interest`, which the three-statement builder books as interest for every
  treatment. Canon re-baseline: equity IRR -30.54% -> -26.44%, project IRR -0.142% ->
  -0.060%, project NPV -$91.57M -> -$91.40M, PLCR 1.324 -> 1.328, total senior fee
  $15.11M -> $13.14M; min DSCR, LLCR and the facility are unchanged. This re-baselines
  the committed canonical KPI vector; it does not change the Board/lender circulation
  HOLD, and none of these figures supports a lender, IC or covenant representation
  while the F-5 and #1110 holds stand.
- **Debt is sized, and coverage reported, on levered-tax CFADS (15.7.0).** `plan_debt`
  was handed rows built with `interest_expense=0`, so the facility was sculpted against —
  and DSCR, LLCR and PLCR published from — CFADS carrying tax computed with no interest
  deduction (LKR 36.76bn of interest deducted nowhere on the lender case, worth USD
  16.44M of coverage CFADS: the sizer saw $175.55M before and sees $191.99M now). Sizing now runs as a fixed point over the levered-tax CFADS
  series and refuses a schedule it has not settled. The interest is the only input that
  changed: the senior credit-support fee still enters only the reporting rebuild, so a
  scenario with interest deductibility off is byte-identical to the previous engine. The
  project pass keeps its unlevered basis against the after-tax WACC; rows publish both
  `cfads_usd` and `cfads_coverage_usd`. Canon re-baseline: facility $59.59M -> $63.37M,
  balloon $31.55M -> $28.63M, equity IRR -7.85% -> -9.99%, project NPV -$91.81M ->
  -$91.57M, project IRR -0.1166% -> -0.1421%, total CFADS $166.08M -> $165.69M (both
  down, through the larger facility's credit-support fee), total equity distributed
  $44.49M -> $32.64M and equity MOIC 0.4109 -> 0.3124. Headline `min_dscr` 1.30 ->
  1.2196 — the conservative annual fold in operating year 1, which needs both the larger
  facility and the fee it costs (zero the fee at the same facility and it reads 1.30);
  `min_dscr_period` stays at the 1.30 sculpt target. Owner decision 2026-10-27: correct
  the basis and report year 1 honestly rather than constrain the gearing solver. Mullikulam, the 5 US-cent case, the
  two capex sensitivities and the eight NSO250 LTL variants re-baseline on coverage as
  well. This re-baselines the committed canonical KPI vector; it does not change the
  Board/lender circulation HOLD.
- **`optimization_v14` survives a candidate it cannot score.** The KPI surface drops
  `equity_irr` where the equity waterfall ran and no rate solves its cashflows (#1436),
  and the sweep read it with `kpis[key]`, so one deeply geared, fully covenant-locked
  candidate raised `KeyError` and killed the whole optimization. Such a point now reads
  `nan`, is marked infeasible, and logs which KPI and which parameter value — never a
  substituted 0.0, which would read as break-even (#782).

### Added
- Add unified default-off opt-in `emit_bankability_pack` emitter (`app/reports/bankability_pack_emit.py`) sealing all seven 2026 bankability surfaces (`facility_inputs`, `seasonal_sculpting`, `fx_hedging_schedule`, `pillar_two_globe`, `mrm_pma_register`, `bankability_readiness`, `benchmark_qualification`) behind `HOLD_UNION`, `F5_NON_RELIANCE_NOTICE`, and locked `False` release flags with zero KPI or finance-math changes (#2659).

Added opt-in feasibility annexure dispatcher and sealed bundle emitter (`app/reports/feasibility_annexures_emit.py`, default-off `emit_feasibility_annexures` pipeline switch) covering 14 Bucket 2 modules, and formally retired 6 deprecated Bucket 5 legacy shims in `docs/MODULE_COVERAGE_MAP.md` (#2541).

Document the mandatory DOG issue-to-PR delivery method, canonical root
procedure, shared skill discovery and structural checks.

- Added default-off, KPI-neutral multi-currency FX hedging and cross-currency swap cost schedule (`config/fx/hedging_schedule_defaults.yaml`, `analytics.fx.hedging_schedule`, lazily re-exported from `analytics.fx`) with `FacilityInputSpec` bridging (#2652). No existing scenario output, IRR, DSCR, NPV, or covenant logic changes.

Added config-first DBPL-02 geospatial visual plate emitter (`analytics/gis/visual_emitter.py` and `config/gis/visual_emitter_defaults.yaml`) emitting four deterministic RGB PNG plates (`2,007 × 1,122 px`, 300 DPI), a fail-closed `VIS-01` candidate `Catalogue` JSON (`admitted-gis-catalogue.json`), and a `MANIFEST.sha256` seal (#2541).

- Add config-first two-tier `ScenarioGovernanceProfile` loader (`analytics/governance_profile.py`) separating project-specific default holds (`config/qualification/project_gates/dutchbay_kalpitiya.yaml`, default via `config/qualification/governance_default.yaml`) from generic global platform screening gates (`config/qualification/project_gates/global_scenario_default.yaml` and `global_tier_b_gates.yaml`), and wire optional `governance_profile` support into `analytics/bankability_readiness.py` without touching `analytics/run_identity.py` or `config/qualification/external_bankability_gates.yaml` (#2662).

- Added default-off, KPI-neutral `Financing_Terms.facilities` multi-facility schedule input schema (`finance.debt.facility_inputs`, re-exported via `finance.debt_v14`) and pre-flight validation in `analytics.schema_guard` (#2295 slice 3). No existing scenario output, IRR, DSCR, NPV, or covenant logic changes.

- The run questionnaire asks for the loan and power purchase terms of any scenario (#1629): the two signed documents and every term behind them, each with the scenario's present value and what it rests on. An answer replaces the value on the run's copy of the scenario. An answer the results would not read is refused, and a term that Monte Carlo or the two-way grid tests over a fixed range needs its new range. A scenario file cannot claim an answer or a document. Every report now lists the terms, marks each one without a stated source as a placeholder, and says what the results use for the terms they do not read. No scenario's results change. The Blue Whale wind scenario declares its downside case, debt reserve form and the status of every term. Site coordinates are no longer written into a scenario that runs no ERA5 study, because pre-flight then refused the run.

- Added 2026 MRM alignment with Fed SR 26-2 / PRA SS1/23 risk tiering, tamper-evident PMA override register (`config/qualification/mrm_pma_defaults.yaml`, `analytics.mrm_pma_register`), optional `pma_register` integration in `analytics.bankability_readiness`, and automated challenger-model gate (`evaluate_challenger_gate` / `verify_challenger_gate_receipt`) in `analytics.benchmark_qualification` (#2654). No finance math or KPI changes.

Added `scripts/qualification_replay.py` and `config/qualification/replay_manifest.yaml`: a manifest-driven clean-room replay that runs named test suites on a fresh detached worktree of one commit, checks coverage floors and that the worktree bytes are unchanged, and writes a JSON receipt outside the repository. It refuses test-set drift between the manifest and the commit. First suites: the #2403 ANN-B and runtime verifiers, and STEWARD recovery.

Added read-only contract-projection and yield-certificate serving endpoints with config-first `LocalizationSpec` metadata (`app/api/localization.py`, `app/api/jobs_router.py`, `config/serving/localization_defaults.yaml`), an import-safe Contract Projection Viewer in `analytics/dashboard/streamlit_app.py`, the public-domain benchmark qualification harness (`analytics/benchmark_qualification.py`, `conf/benchmarks/public_reference_benchmarks.yaml`), and the fail-closed `BankabilityReadinessSummary` aggregator (`analytics/bankability_readiness.py`, `config/qualification/external_bankability_gates.yaml`) (#2635).

- Added default-off, KPI-neutral OECD BEPS Pillar Two (15% GloBE / QDMTT) top-up tax overlay (`config/finance/pillar_two_defaults.yaml`, `finance.pillar_two_globe`) with sealed `TaxScheduleResult` bridging (#2653). No existing scenario output, tax, IRR, DSCR, NPV, or covenant logic changes.

- Added default-off, KPI-neutral semi-annual and quarterly debt-sculpting engine with seasonal CFADS weighting (`config/finance/seasonal_sculpting_defaults.yaml`, `finance.debt.seasonal_sculpting`, re-exported via `finance.debt_v14`) (#2651). No existing scenario output, IRR, DSCR, NPV, or covenant logic changes.

Add delivery-first ANN/WHALE/GEO routing from recorded obligations and live PR observations.

Add an offline STEWARD pilot for independently pinned comment censuses, recoverable lane-separated registry generations, and closed projections of exact delivery-router observations into local role inboxes.

Add a bounded, rebuildable STEWARD FTS5 evidence index with exact-version retrieval and separate lane snapshots.

- Add the Tier-A platform qualification reconciliation pack: a manifest and rendered dossier under `docs/governance/` that sort #1158-#1162, #2295 and twelve deal-level items into engine controls, open external gates and open deal gates, with file digests bound to one commit, and a verifier (`python -m scripts.tier_a_qualification_pack`) that the `fastlane` job runs against full history. It records 20 discrepancies without changing them, cuts no release and lifts no hold (#2663).

- The run questionnaire asks for the three bank quotations behind the trade-finance assessment (#2060): confirming bank, letter of credit terms and procurement security. A supplied quotation's terms drive the assessment. "Not available" or an unanswered question uses the synthetic quote, labelled as a placeholder in every results section of the report and on the workbook's Control, Comparison, Bank quotations and MC summary sheets. Beside a supplied quotation the back-to-back option is not run, because no quotation covers its charges, and the funded credit's loan is marked synthetic. An expired, incomplete or hash-mismatched quotation is refused. `analytics/evidence_document.py` holds the shared rules for later questions. The trade-finance evidence guard no longer reports `bankable` from declared flags (#2679). No canonical KPI changes.

- The loan's upfront fee can now be paid in cash at financial close (#1629). Set
  `Financing_Terms.fees.upfront_paid_from` to `equity` or `capex_line`, or answer the question
  in the run questionnaire. It is off by default, and no committed result changes. A fee that
  the capital cost already holds is refused, so it is never counted twice.

- Added config-first module role registry (`config/module_roles.yaml`) and strict frozen Pydantic contracts (`app/reports/module_ledger.py`) defining `PipelineStage`, `ModuleExecutionStatus` (including `degraded`), `OptionalExtraMode` (`none`, `required`, `casper_fallback`, `conditional`), `ExcelRepresentationKind`, `ModuleRoleSpec`, `ModuleRoleRegistry`, `ModuleExecutionRecord`, `ModuleExecutionLedger`, `build_module_execution_ledger`, and duplicate-key-strict `load_module_role_registry` (W1-1), converted `app/reports/__init__.py` to PEP 562 lazy attribute loading to preserve cold-import isolation, updated `docs/MODULE_COVERAGE_MAP.md`, and added completeness and negative-control tests in `tests/app/test_module_ledger.py`. The registry declares required extras per wind execution path, jobs backend, and base and PDF report paths for the API, wizard, and renderer. The ledger checks path-qualified skips and accepts only integer summary counts.

- Add `analytics.dfi_workbook` foundation package (`CellRef`, `CellRegistry`, `DFI_WORKBOOK_F5_CAVEAT`, `DfiWorkbookMetadata`, `WorkbookInputItem`, `ModuleLedgerEntry`, `build_dfi_workbook_foundation`) to emit macro-free `.xlsx`, ZIP-byte-reproducible workbooks with `Control_Provenance` (including un-suppressible F-5 non-reliance notice and Option B formula-boundary disclosure), coordinate-registered literal-safe `Inputs`, and `Module_Ledger` with exact `=COUNTIF(...)`/`=SUM(...)` status rollup formulas. Accepted literal text, including Excel error-token spellings, retains text cell types in the control, input, and module-ledger sheets while rollup formulas remain executable. Text exceeding the supported cell capacity, invalid Unicode, and ambiguous empty scalar strings are refused before emission instead of being silently shortened or converted to blank cells.
- Refuse XML 1.0-illegal text and numeric sources outside the documented Excel input domain before writing a destination. Supported numbers are exact integers within +/-999999999999999, finite zero, and floats within the documented input range whose value survives 15-significant-digit representation. Preserve unsupported sources externally and supply a textual reference that satisfies the workbook's literal-text rules.
- Validate every section of a numeric format against the supported non-temporal grammar, including quoted and escaped literals, colors, and conditions. Revalidate all input, metadata, and ledger fields at emission for both mappings and typed records, including copied models. Serialized XML and readback with openpyxl and Calamine verify accepted values and cell types.
- The F-5 non-reliance notice in `Control_Provenance!A1` must equal `DFI_WORKBOOK_F5_CAVEAT` exactly; any prefix or suffix is refused. Scenario wording goes in the new literal-safe `scenario_note` field, which has its own row. The formula-boundary note now states that `Inputs` values are literals and that the `Module_Ledger` rollups are the only formulas.
- Partial W3-1 delivery: this is the workbook foundation only. Strict validation of ledger entries against `ModuleExecutionRecord` moves to #1827 (after #1813); display-format fidelity for inputs is tracked in #1828. Complete financial formulas and workbook qualification are not part of W3-1. F-5, #1110 and v15.6.1 remain on HOLD.

- Added config-first `#2295` lender-term help text, synthetic non-bankable examples, and non-authoritative evidence-tier selectors (`config/serving/wizard_lender_fields.yaml`, `app/web/wizard_lender_metadata.py`) wired into the HTMX web wizard (`GET /wizard`, `POST /wizard/run`, `_results.html.j2`) (#2295 slice 5, #788). No finance calculation or KPI changes.

Add deterministic, provenance-bound non-canonical operational energy and explicit loss-attribution results with exact matched-boundary reconciliation and unavailable-not-zero semantics.

Add an exact, provenance-bound EYA-to-actual operational reconciliation bridge with
explicit unavailable gap categories and a structurally inert, default-off finance proposal.

- **`F-03` — the v14 pre-flight gate refuses an unsupported `cashflow.resolution` or
  `cashflow.within_year_profile`.** Both A3 period fields are now registered in the v14 field
  specs, so the schema surface lists them, and `validate_config_for_v14` refuses a bad value
  before evaluation begins, naming the config path and the accepted values
  (`FRAMEWORK-02`). The rules are not restated anywhere: the gate delegates verbatim to the
  resolvers that own them — `finance.period_grid_v14.resolve_period_grid`,
  `require_engine_support` and `finance.subannual_rows_v14.resolve_within_year_profile` — the
  `_validate_run_mode` / `_validate_taxes_indirect` pattern, so pre-flight and call time
  cannot drift. The resolvers were already strict; what was missing was anything consulting
  them before a run, which is why a typo'd resolution reached evaluation before it was
  refused. The grid is resolved first so the profile can be measured against it, which
  catches the cross-field mistake most likely to reach a real config: a four-weight profile
  with no declared resolution is now refused rather than quietly ignored under the default
  annual grid -- recorded under Changed, since that is where an operator holding such a file
  will look. An unusable grid suppresses the profile error, so one mistake yields one
  message instead of a second, misleading one about length. The registered specs deliberately
  carry no validator — a flat predicate can express neither field, since the accepted
  resolution set lives in the resolver and a profile's required length depends on the sibling
  key, and a partial copy would be a second authority to drift from — and a control fails if
  one is added. Both fields stay opt-in: with neither declared the config resolves to the
  annual grid and an even split, which is what every committed scenario does, so no committed
  behaviour moves. Evidenced by a KPI oracle over 14 Dutch Bay scenarios and 393 float KPIs
  compared as `float.hex()`, identical before and after. The engine-support half is proved
  with a synthetic describable-but-unbuildable resolution, because
  `SUPPORTED_RESOLUTIONS` and `ENGINE_SUPPORTED_RESOLUTIONS` are the same set today and no
  real value can exercise it. No financial formula, scenario, model input or KPI change; the
  `F-5` bar and #1110's `HOLD` are untouched.

Add a within-year event calendar (`cashflow.event_calendar`, #1395 part b): on a sub-annual grid, BESS augmentation capex, tax cash and the bridge period's debt service can be placed on declared sub-periods, so a discrete payment shows as a discrete dip rather than being spread by the profile. An undeclared tax or augmentation payment takes an illustrative default date (tax in the year's last period, augmentation in its first), flagged as an assumption in `EventCalendar.assumed` and in a warning, because the real dates are not yet evidenced (#920). Placed and re-derived CFADS lines still reconcile to the annual engine within 1 ULP. Every committed scenario is annual, so no KPI moves, and F-5 still applies to any quarterly figure.

- Add a default-off, standalone chronological BESS instruction-feasibility ledger
  with immutable required inputs, the shared YAML sizing and SOC contracts,
  source/destination energy custody, explicit conversion/outage/curtailment
  accounting and binding power/SOC/shared-POC limits. Unmet requests and final-SOC
  mismatch remain visible. The authored conservative gross-flow convention and
  allocation policy are disclosed. No optimization, dispatch right, merchant
  value, network-study acceptance or cashflow/KPI apply path is introduced.

- **`TRAIN-01`: reviewed pull requests can share one full-suite run as a merge train.** This is a
  new canonical rule in `go_with_the_flow_rules_v3_0_clean.csv`, on the project owner's decision of
  2026-10-31 ("Trains now"). The merge coordinator may land two or three reviewed draft pull
  requests together. The cars must be path-disjoint, none may be stacked on another, and at most
  one may change a KPI. The train branch starts at `main` and carries one commit per car, each with
  that car's own message. It is opened ready for review, so the full suite runs once on the union.
  It lands by rebase-merge, so each car stays its own revertable commit on `main`.
- **A car's binding carries onto the train only through three proofs.** `RECRUIT-01` module 3
  gains §8. It applies §7's three proofs (blob identity, bidirectional import isolation and the
  complete diff) between the car's reviewed head and the train head. §8 also adds a landing check:
  every landed commit's tree and message must equal its train commit's, in order, on top of the
  recorded `main`. Before landing, each train commit must be exactly its car's reviewed diff (the
  same paths, modes and blobs, under a subject ending with that car's number), so a train with two
  cars' messages swapped, or a stray file in one car's commit, cannot land. The steward skill's
  check commands fail closed on their own: each starts with `set -euo pipefail` and passes only by
  printing an `OK` line. Its guard runs them with plain `bash -c`.
- **What a train does not prove is stated.** The intermediate commits between cars on `main` were
  never run by the full suite on their own.
- **Routing.** `DELIVERY-01` names a train of dolphin-sized cars as compliant, and `AGENTS.md` and
  the steward skill route to the new rule. `tests/lint/test_train_policy.py` pins every control,
  with a negative control for each. No workflow or ruleset changes: the main ruleset already
  allows rebase merges.

Add `solar_resource.turbine_shading`, a location-agnostic estimate of the plane-of-array irradiance that wind-turbine towers and rotors take from co-located PV, read from the scenario's `turbine:` and `resource.solar` blocks, and add `turbine_shading_pct` to the solar loss taxonomy (#1518). It reports an optical floor and moves no KPI.

- Add the `docs/source_materials/scmc_ananda_coe_2026/` corpus area: a public record of the SCMC and STEAM Hub work with a SHA-256 register of its artifacts, and routing for STEAM, SCMC and Planet Green Force work through this repository. Add `docs/source_materials/planet_green_force_2026/` as a pointer. Private material is held in `arunakulat/DutchBay_RAG` and linked for sanitised use. KPI-neutral.

- **Agent session routing note.** `docs/governance/agent_session_routing.md` sends a
  session on any agent host to the rules and files that govern it, restates none of
  them, and grants no merge, review, lease or approval authority. `AGENTS.md` points
  non-Codex sessions at it, and `tests/lint/test_agent_session_routing.py` checks that
  every rule ID, path and quoted section it cites still exists. It replaces draft #1498
  and adds no ruleset row.

- **Blue Whale hybrid skeleton** — `scenarios/blue_whale_hybrid_lot5b_2026.yaml` (1 x 10 MW
  wind, 5 MWp PV, 10 MW / 40 MWh BESS on Lot 5B, Kalpitiya) on screening placeholders, fully
  LKR funded (100% LKR debt, FX held flat), with `docs/blue_whale/STATUS.md` and the owner
  inputs register `docs/blue_whale/INPUTS_REQUIRED.md`. No existing scenario or engine
  behaviour changes.

Added a source-grounded capability and assurance roadmap that reconciles the live PR queue, finance and evidence gaps, and conditional platform expansion without changing model behaviour or release authority.

- **Governance (`CLEANUP-01` & `Rules to follow.md`)**: Added `CLEANUP-01` to `go_with_the_flow_rules_v3_0_clean.csv` requiring post-merge tasklist and GitHub Issue / `#1353` closure receipts, synchronization of `main`, removal and pruning of merged worktrees and branches (`git worktree remove`, `git worktree prune`, `git branch -d`, `git push origin --delete`), and cleanup of non-protected virtual environments while strictly preserving the protected persistent Python 3.12 environment at `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv`; echoed `CLEANUP-01` across `AGENTS.md`, `CLAUDE.md`, `.claude/skills/steward/SKILL.md`, `docs/governance/agent_session_routing.md`, `docs/governance/recruit_01/02_writer_lease_and_recovery.md`, `Rules to follow.md`, `docs/blue_whale/BLUE_WHALE_POST_MERGE_AUDIT_INGRESS_v15_18_0.md`, and `tests/lint/test_gwtf_canonical_source.py`.

Track the Codex project defaults in `.codex/config.toml` (no approval prompts, full-access sandbox, medium verbosity, concise reasoning summaries) and pin their values and exact bytes, so a change to local Codex agent permissions arrives as a reviewed diff.

- **Persistent finance, Python, and renewable-production comparison** — preserve the
  5 October 2026 analyst briefing in the public knowledge base, with source links,
  specialist-program boundaries, reproducibility limitations, and the active Board/lender
  reliance `HOLD` stated explicitly.

- **Merge-coordination handover for #1231 and #1295** (`docs/SESSION_HANDOVER_2026-10-06_MERGE_COORDINATION.md`).
  It is a scoped successor to the 2026-10-05 release handover, which remains the startup record.
  - It records what landed and where each review record lives.
  - It records seven open items with owners and gates. Among them: the #1231 PR body's remaining
    C3-A-01 errors; two errors in the `d3157e0d` squash message; C3-D-01's widening of F-5; F-03;
    the Grid Study gate's dependence on `base.sha`; and the steward-skill residuals.
  - No model, KPI, rule or release changes, and no `HOLD` is lifted.

- **Merge-coordination handover for #1322 and #1324**
  (`docs/SESSION_HANDOVER_2026-10-07_MERGE_COORDINATION.md`). It is a scoped successor to the
  2026-10-06 merge-coordination record. The 2026-10-05 release handover remains the startup record.
  - It records what landed, the three merge-practice changes now in the steward skill, and every
    review record with its comment ID and SHA-256. It also says where the durable review records
    are kept.
  - It closes the 10-06 record's item 6 (the Grid Study `base.sha` dependence, through #1323 and
    #1324) and item 7 (the steward-skill residuals, through #1322). It carries the rest forward,
    and adds two follow-up dolphins with their gates: steward-skill residuals and Grid Study test
    hardening.
  - No model, KPI, rule or release changes, and no `HOLD` is lifted.

- **Merge-coordination handover for 2026-10-07 to 2026-10-11**
  (`docs/SESSION_HANDOVER_2026-10-11_MERGE_COORDINATION.md`). It is a scoped successor to the
  2026-10-07 merge-coordination record. The 2026-10-05 release handover remains the startup record.
  - It records what landed in the window (#1341, #1337, #1328, #1336, #1329, #1338, #1348 and
    #1343), the pull requests closed unmerged (#1340, #1325 and #1344), and the coordinator's
    practice changes: re-run the audit on the exact head before a dependency merge, and treat the
    squash message as part of the review subject.
  - It mirrors every review record the coordinator recruited in the window, #1327's record, and
    both cycles of #1337, with comment ID, disposition, SHA-256 and durable location.
  - It carries the earlier open items, applies the corrections #1337's cycle-2 reviews asked
    for, and adds new ones: environment resync, a security-gate audit-coverage dolphin, a Hydra
    documentation refresh, #1339's record nits, the legacy wind runner, the Dependabot
    configuration follow-ups, and the open Dependabot pull requests (the owner's open #1326
    decision, and #1345 and #1346, which need two review lanes or an owner waiver).
  - No model, KPI, rule or release changes, and no `HOLD` is lifted.

- Add a frozen, provenance-bound post-COD operational evidence contract with closed dataset,
  purpose, role, unit, timezone-treatment, observation-status and interval-basis vocabularies;
  OpenOA-aligned dataset, role and cadence minima; explicit UTC coverage; one-product completeness;
  portable named-zone/DST policy declarations; provenance-bound derived-estimate lineage with
  mutually disjoint artifact roles; hostile validation guards; and hard fences against canonical
  finance or reliance use (#1331).

- Add deterministic, provenance-bound operational CSV normalization and QA receipts with exact
  source, upstream-lineage, method and derived-artifact digests; complete mapped/excluded column
  accounting; explicit row-exclusion receipts; strict canonical units; UTC/DST treatment using
  caller-supplied, hash-bound TZif bytes; normalized-asset group universes; population-exact
  calendar/fixed cadence, coverage, duplicate, gap, drift, ordering and finite value checks; and
  explicit complete-bucket exact-energy-sum or bounded half-even average-power aggregation on a UTC
  elapsed-time basis. Caller-supplied TZif containers and provenance text are revalidated with
  bounded parsing before standard-library use, including RFC 9636 indicator relationships,
  month-end leap semantics, start-truncated v4 corrections and expiration records. Malformed parser
  inputs, Python-incompatible offsets and datetime-range failures are closed, and four-digit UTC
  years are host-independent. Results reconcile retained sources, methods, specs, canonical bytes
  and receipts at construction, including deterministic source replay that rejects substituted
  normalized measurements. The layer performs no silent sorting, imputation, unit conversion or
  resampling and remains hard-fenced from AEP, finance and reliance outputs (#1332).

- **`REVIEW-01`: review comes before the full suite, and the lane count follows the risk** — a
  new canonical rule in `go_with_the_flow_rules_v3_0_clean.csv`, on the project owner's decision
  of 2026-10-25. A writer opens the pull request as a draft, freezes the head and posts one
  `Evidence pack` comment; the review lanes bind to that draft head; only then is it marked ready
  for review, so the full sharded suite runs once. A subject change after review still restarts
  both reviews (`RECRUIT-01` module 3 §6), and `MERGE-01`'s green is unchanged.
- **One review lane for three bounded low-risk classes** — `RECRUIT-01` module 1 gains §3.1:
  presentation-only code, test-only guard tightening, and record corrections are `R1_ROUTINE`
  and take one lane. Dependency bumps, CI and merge gates, governance, contracts, schemas,
  oracle-defining tests, security, data ingestion, finance and KPI behaviour and
  writer-authorizing handovers stay `R2` or higher; a mixed change takes its highest class, and
  when unsure the class is `R2`. `AGENTS.md`, the steward skill and `RECRUIT-01`'s own lane
  statement route to it, and `tests/lint/test_review_first_policy.py` pins every control with a
  negative control per control.
- **`test-suite.yml` defers the full suite on draft pull requests** — the `pull_request`
  trigger adds `ready_for_review`. While a pull request is a draft, the classify step reports no
  code and no grid change, so the six test shards, the Coverage Gate and Grid Study skip their
  work, and the summary job reports as `Test Summary (draft: full suite deferred)` while still
  gating lint and Security Scan. The required `Test Summary` check therefore appears on a head
  only after a non-draft run has completed the full suite there. Marking the pull request ready
  for review runs it once. `tests/lint/test_grid_ci_policy.py` executes the classify step for a
  draft and a non-draft event, and `tests/lint/test_review_first_policy.py` pins the trigger, the
  summary job's name and the draft summary.

- **Bind both committed security gates to their declarative execution context.**
  `tests/lint/test_security_gate_coverage.py` now parses the main-branch audit and
  pull-request test workflows, requires exactly one `make security` step in each,
  and fails if workflow or job defaults, unexpected workflow/job/step environment,
  a job container, a runner other than `ubuntu-latest`, a job `needs`, or a step
  shell or working-directory override can skip, relocate, or interpose the
  unchanged command. A `needs` on a job that never runs skips the gate, and GitHub
  reports that as skipped rather than failed, which on the daily main audit would
  pass in silence. Each workflow has its own hostile controls, so the pull-request
  gate's guard is observed firing as well as the daily audit's. The existing
  fail-closed `if` and `continue-on-error` checks now share that helper.
  `SECDEP-01` names those two workflow runs as the authoritative gate receipts and
  keeps its limits for arbitrary local Make callers, an externally selected
  vulnerability service, runner-host state and a preceding step writing GitHub
  runtime environment files. Carries forward the change first proposed in #1446.
  No dependency, runtime, financial formula, model input, scenario, KPI, release,
  or HOLD changes.

- **`SECDEP-01` gate integrity — the security gate cannot be neutered from inside the
  repository.** Closes the limit the declaration half stated: that the rule bound what is
  suppressed but not that the gate runs. The governed recipes are now exact — `audit` is
  canonical resolve-mode `pip-audit` and nothing else, `security` is exact Bandit followed by
  the resolve-mode and declared-pin passes — and the live `make -n` oracles compare each
  target's complete emitted command sequence, preambles and extra commands included, against
  that canonical sequence rather than filtering for lines that look like an audit. `.ONESHELL`,
  `SHELL` and `.SHELLFLAGS` overrides are rejected, as is any state that discards a governed
  exit status: `.IGNORE` with or without targets, an assignment to any Make flag variable
  (`MAKEFLAGS`, `GNUMAKEFLAGS`, `MFLAGS`), or a `-` recipe prefix. Those leave every command,
  argument and dry-run byte unchanged, so no other control can see them. Runtime sentinels prove
  the Bandit invocation and both `pip-audit` invocations reach the expected binaries with exact
  arguments, and — the core control here — the same sentinels forced to fail prove each of the
  three invocations failing in turn makes the target exit nonzero. A guard that can only succeed
  cannot tell a gate that passed from a gate whose failure was discarded, which is how the five
  earlier escapes went unseen. Each hostile form is executed before it is rejected, so the
  bypass is observed rather than assumed. The source scan catches the spellings it enumerates
  and the forced-fail sentinels catch the class form-independently, including a computed
  special-target name the scan misses, which is why both are kept. No expectation in the fence
  assumes the allowlist is empty: every expected command, sentinel receipt and declared set is
  read from the subject under test, so the first declared suppression does not red the guard
  that exists to govern it. Stated limit: this binds the committed file under a clean
  invocation, which is all a Makefile can promise about itself; a caller's `make -i` and a
  command-line `PIP_AUDIT_IGNORES` override both win over any in-file guard, and closing that
  class means pinning the invocation on the CI surface. The environment is a third channel of
  the same kind, stated here as the `SECDEP-01` row states it rather than lumped in with those
  two: `pip-audit` takes its vulnerability service and index URLs from the environment, and an
  environment-selected service changes what an audit **finds** rather than its arguments or its
  exit status, so argument pinning, dry-run comparison and the forced-fail sentinels are blind
  to it by construction. The direct suppression channel through the environment is nonetheless
  closed: the sentinel runs clear every `PIP_AUDIT_` variable and `pip-audit` publishes no
  environment default for `--ignore-vuln`. What a hostile vulnerability service would do to a
  real audit is not something this file can guard. No runtime, financial formula, scenario or
  KPI change.

- **`SECDEP-01` — a suppressed advisory declares what would lift it.** A new canonical GWTF
  rule row plus its fence, `tests/lint/test_pip_audit_allowlist.py`. The Makefile permits one
  literal `PIP_AUDIT_IGNORES :=` assignment: computed assignment names, includes, `eval`, Make
  expansion, later assignments and appends fail closed. Only exact `--ignore-vuln` spellings
  are accepted; pip-audit option abbreviations and every other token are rejected. The
  abbreviation grammar is read from pip-audit's own parser rather than from an option
  spelling, because argparse resolves any unambiguous prefix: `--ig` and `--ign` suppress
  exactly as `--ignore-v` does while containing no literal `ignore` text. Literal ignore
  options outside that assignment, including direct recipe flags, also fail. Live
  `make -n audit` and `make -n security` oracles read every emitted command rather than the
  ones that look like an audit, and require each command on its own to carry exactly the
  declared set or nothing — the mandatory target passes the allowlist to two audit passes, so
  pooling their tokens would make one correct declaration look like two suppressions. Every
  entry must declare a valid exact package pin, a valid named
  cap requirement, the release that would lift it and a defensible reason; a malformed
  declaration or one left behind after its entry now fails the build. `RELEASING.md` step 2
  re-checks each cap against the index before `make lock`, so a lifted cap changes dependency
  input before regeneration. The empty live allowlist is backed by a populated positive
  control, hostile effective-Make and pip-audit parser oracles, the observed security-only
  recipe suppression, and control-loss, displacement and reordering negatives. Scoped to
  suppressed advisories only — `dependabot.yml` ignores and `constraints.txt` pins remain
  tracked separately. Each abbreviation is proven effective, against pip-audit's parser and
  against a live recipe, before the fence is asked to reject it, and one declaration carried
  by both audit passes is a positive control, so neither guard passes only because the live
  allowlist is empty. Stated limit: the rule binds what is suppressed, not that the gate runs;
  whether the governed recipes really invoke the audits, and whether a failing audit really
  fails the target, is a separate property delivered on its own. No runtime, financial
  formula, scenario or KPI change.

- Add `docs/SESSION_HANDOVER_2026-10-22_AUDIT_GATE_CLEARED_ON_MERIT.md`, the `PERSIST-01`
  successor record for the session that merged #1368, #1369 and #1372. It records the handover
  resolver's git-version dependency and its fix, both halves of the audit-gate work and why the
  same gate needed two changes twelve hours apart, the receipts taken on each merged head, and the
  live queue it hands on (P-1, P-5, P-7, P-8 and the five stale Dependabot pull requests).

Require a tracker-linked work item and open-PR sweep before development, with a PR intake receipt checked at the merge gate.

- Record the v15.6.1 release receipts, completed fragment/branch cleanup, surviving Board/lender reliance HOLD, and clean-thread startup checklist in the successor session handover.

### Security
Remediate CVE-2026-134019 without suppression by removing PyTables from the lock and retaining PyWake 2.6.19, with a temporary dependency ceiling below 2.6.20 in the abstract wind extra and resolver constraints. PyWake 2.6.20 introduces pandas HDF5 extras that reinstall vulnerable PyTables even after its direct pin is removed. Preserve independently required HDF5, NetCDF, xarray and GIS dependencies; guard the safe lock and abstract bounds against reintroduction. Enforce an all-extras resolver closure check in hosted Security Scan, with fail-closed hostile-report regression tests.

## v15.6.1 - 2026-10-04

### Fixed
- Fetch complete Git history in the release workflow so the base/candidate physical
  receipt can archive its pinned historical commit before artifact publication.

## v15.6.0 - 2026-10-03

### Added
- Require enabled utility/site QSTS modes to present an externally pinned evidence
  manifest that binds the feeder graph, generation profile, operator-instruction schedule,
  export cap, timestep, and referenced payload hashes. Execute accepted packages from an
  immutable private snapshot, propagate a typed non-bankable run receipt, and route
  generated QSTS reports only through the `synthetic_process_provenance` namespace with the
  exact warning `based on synthetic data - non-bankable - only for process provenance
  purposes`.
Added a fail-closed 56-row pre-execution architecture examination plan and deterministic HOLD-blocking ledger for issue #1110.
- Add a digest-pinned, portless GitHub Codespaces environment for sequential,
  private P02/P03 independent audit review while preserving the #1110 release
  HOLD and requiring separate additive semantic-review decisions.
- Add a lender-fillable F5-02 transaction-evidence YAML, protected internal decision and private-ingress manifest templates, and a fail-closed private-return validator with complete evidence-metadata/byte binding, real date and frozen current ISO-4217 controls, cross-worktree path isolation, environment-only private paths, exact Hydra arguments, and minimal redacted receipts. The #1110 QA/re-ingress checklist keeps F5-02 separate from F5-01 and retains the Board/lender release HOLD.
- Add a fail-closed, clean-room P01 audit-checkpoint materializer, exact recovery
  descriptor, private-evidence boundary, adversarial controls and hash-bound implementer
  self-check. Structural recovery can pass, but P01 remains pending independent review,
  issue #1110 remains OPEN and Board/lender circulation remains on HOLD.
- Add a deterministic, fail-closed 111-row P02 current-state overlay that preserves the exact audited findings register, positively binds only five evidenced current-main implementation deliveries, keeps F5-02 separately external-evidence-blocked, records the accepted unsigned v15.4.0 exception without claiming a signature, and leaves P02, issue #1110 and Board/lender release on HOLD pending independent review.
- Add a byte-frozen OPEN issue #1110 source snapshot, immutable 23-row
  remediation/release plan, deterministic JSON/CSV ledger, fail-closed validation and
  adversarial controls. All source checkboxes and generated gates remain pending,
  unreviewed, completion-hash-free, closure-disabled and Board/lender HOLD-blocking.
- Pin the agreement between the two analytic gross-AEP integrators. WIND-3 recorded that
  `analytics.wind.aep_tornado.gross_aep_farm_gwh` (the production path) and
  `wind_resource.bankable_aep.gross_aep_weibull` (no production caller) "were verified to
  agree to < 0.1%", but nothing executed the comparison — and the second integrator's whole
  value is being an independently written oracle for the first, which an unchecked oracle is
  not. `tests/analytics/test_gross_aep_integrator_parity.py` now pins the agreement at 0.05%
  across every curve in the store and a sweep of the plausible site resource range. Also
  states in both modules which one the lender path actually calls, so a reviewer looking for
  the live gross-AEP maths is not sent to the module whose name implies it.
Present governed synthetic QSTS counterfactuals with an un-suppressible non-site-evidence warning, complete eligibility flags, manifest identity, and limitations while canonical finance remains blocked.
- Add Dolphin #923-B1: a deterministic, manifest-bound synthetic OpenDSS feeder and
  8,760-hour generation-profile generator, exposed through the governed Hydra entry
  point under `scripts/`, for software-wiring tests while the real CEB feeder is
  unavailable. Every file is explicitly generated, non-observed,
  non-site-representative, non-bankable, noncanonical, and zero-weight for issue or
  finding closure. The seeded hourly chronology is calibrated only to a hashed
  ERA5-derived summary, is machine-labelled `synthetic_era5_summary_calibrated`, and is
  not represented as actual 2021 ERA5 data. Its controlled user-authorisation addendum is
  hash-bound in the manifest. This slice does not run finance, change canon, prove
  convergence, publish lender results, or close #923.
- Verify an enabled path-backed Issue #923 synthetic feeder package at the QSTS runtime
  boundary against an externally pinned manifest SHA-256, bind the exact packaged
  `feeder/Master.dss`, and propagate the verified digest without enabling finance,
  claiming convergence, upgrading evidence grade, or closing Issue #923.
- **`wind_resource/mcp.py` now has a production consumer, inside the governed synthetic lane
  (#961)** — measure-correlate-predict has been implemented but unwired since it was written,
  because DutchBay has no on-site mast to correlate against. A new
  `wind_resource/synthetic_mcp_measurement.py` supplies a deterministically generated one, so
  the MCP path is exercised, typed and tested before the blocked real-evidence chain
  (#1075 → #1076 → #1078) lands. The generated series is not a measurement and carries a
  config-declared planted bias rather than any discovered site property. Output is a
  `SyntheticMCPMeasurementRecord`, which is finance-ineligible by contract: it cannot be
  relabelled canonical, cannot shed the mandatory synthetic warning, shares no field name
  with the canonical wind interface, and is refused by `require_canonical_wind_measurement`.
Added `finance.period_grid_v14`, the single resolver for cashflow resolution and the first slice of
optional sub-annual cashflow (Sprint 20, dolphin A1). The engine is annual by construction —
`build_annual_cfads` / `build_annual_rows` produce one row per operating year — so an annual series
cannot show an intra-year DSCR trough, while lender convention is at least quarterly debt service.
This module lands the period arithmetic that a sub-annual layer needs, one dolphin ahead of the
sub-annual operating rows (A2) that will consume it, so the aggregation contract can be pinned before
any cashflow depends on it.
The new `cashflow.resolution` key accepts `annual` (the default) or `quarterly`, resolving to a
frozen `PeriodGrid` carrying the canonical name and its periods-per-year. Resolution and engine
support are deliberately two separate seams: `resolve_period_grid` validates that a resolution is
*describable*, while `require_engine_support` asserts it is *buildable*. The dangerous failure mode
here is not a crash but a scenario labelled with a resolution it silently does not receive — a config
that lies. `quarterly` sat behind that gate in A1 alone; it ships buildable here, because A2 widened
`ENGINE_SUPPORTED_RESOLUTIONS` in the same change. That is the two-seam split working as designed:
opening the gate required no change to how a resolution name is validated or normalised. The claim is
about that seam only — the resolver body itself *is* touched here, to call the shared container guard
described next. (An earlier revision said the resolver "was not touched in either dolphin", which the
same paragraph then contradicted.) An unrecognised, blank or non-string value fails loud rather than
falling back to annual; so does a `cashflow` node that is present but is not a `dict`, which would
otherwise be read as an absent key and demoted to the annual grid. That guard walks the config with
`get_nested` itself rather than re-implementing the walk, because its first version did
re-implement it and drifted: it matched keys exactly where the read matches case-insensitively, and
accepted any `Mapping` where the read requires a `dict`. Each gap reinstated the silent demotion the
guard exists to stop, and the second was the worse one — a non-`dict` mapping such as
`omegaconf.DictConfig`, carrying a well-formed value, resolved to annual with nothing about the
config looking wrong. The resolver never mutates the caller's config, and `PeriodGrid` enforces its own
documented `periods_per_year >= 1` invariant rather than relying on the resolver being its only
caller.
Aggregation back to the annual axis is split by variable kind, because getting it wrong is a silent
value error rather than a crash: `aggregate_flows_to_annual` sums quantities measured over a period
(revenue, opex, CFADS, debt service) and `aggregate_balances_to_annual` takes the period-end value of
quantities measured at an instant (debt outstanding, reserve balances). There is deliberately no
generic `aggregate` — the caller must say which kind it holds. A series whose length is not a whole
number of operating years is rejected outright, since truncating or zero-padding a ragged tail would
misattribute or drop cash.
The module docstring names the three index spaces now in the model and the sanctioned two-hop
alignment chain between them. The operating sub-period space subdivides operating years *only* — it
carries no construction periods, no bridge and no padding — so aligning a sub-period to a debt period
goes through the operating row and then `annual_row_debt_period_map`, never directly onto a debt
series. The section is written against the debt layer as it stands: there is now exactly one DSCR
index space, `dscr_periods` is the canonical labelled surface, and `raw_dscr_series` is a deprecated
alias new code must not use. An earlier revision of this text described a live collision between a
compacted and a positional series, which `finance.debt_v14` has since unified; it is corrected here
rather than shipped, because a docstring the next dolphin is told to follow is the one artefact in
this change that future work obeys.
The change is inert on every committed path: no scenario sets `cashflow.resolution` (pinned by a test
that reads the scenarios rather than asserting the claim), so every run resolves to the annual grid,
under which each helper is an identity or an order-preserving regrouping. The identity claim is
asserted on the float objects themselves wherever a helper returns its input unchanged, and on equal
values where a regrouping rebuilds the list. Outside this lane nothing imports the module —
`finance.subannual_rows_v14`, which ships alongside it here, does — and the canonical lender KPI
vector is unchanged. It confers no grade, release, lender or Board authority.
Added `finance.subannual_rows_v14`, which allocates the annual cashflow rows onto the sub-annual
operating grid A1 introduced (Sprint 20, dolphin A2). `cashflow.resolution: quarterly` now builds
rows rather than being refused: A2 widened `ENGINE_SUPPORTED_RESOLUTIONS` exactly as A1's two-seam
split anticipated, with no change to how a resolution name is validated or normalised. (The resolver
body is touched, to call the shared container guard; an earlier revision of this line claimed it "was
not touched in either dolphin", which was wrong.) An optional
`cashflow.within_year_profile` shapes the split; absent, it is an even one. The same weight contract
now governs `build_subannual_rows(profile=...)`, the programmatic entry point A3 will call: it
previously checked only length, so weights summing to 2 produced a negative closing quarter whose
parts still re-aggregated exactly to the annual figure — a corruption no reconciliation test could
see.
These rows are the annual engine's output **allocated**, not an independent sub-annual computation,
and the module docstring says so rather than leaving a reader to assume otherwise. Degradation, opex
escalation and FX are annual series in the engine, so every sub-period of a year inherits that
year's single rate; tax, depreciation and the loss carry-forward are computed annually and then
spread, which A4 will formalise; and `bess_augmentation_capex_lkr` is a discrete event that spreads
like any other flow, so its within-year dip is smoothed and therefore understated. What the
allocation does buy is a shaped within-year series that A3 can lay quarterly debt service onto to
expose an intra-year DSCR trough the annual series structurally cannot show.
Every one of the engine's 33 row keys is classified as either a FLOW (allocated across the year) or
YEAR-LEVEL (a rate, flag or year-end stock, carried unchanged), and a key in neither set raises
rather than being guessed at. Silently dropping an unclassified key loses cash and silently
allocating one would divide a rate; both yield plausible, wrong numbers, which is the single failure
this module's output could not reveal. A companion test reads the live lendercase's row keys and
asserts the two sets partition them, so the classification cannot quietly fall behind the engine.
Reconciliation is **exact under the default even profile** — 540 of 540 allocated flow-years on the
committed lendercase — and **within one unit in the last place** for an arbitrary profile (510 of
540 exact, 30 at one ULP, never worse, on a 0.35/0.15/0.15/0.35 seasonal split). The first draft
claimed exactness unconditionally; the firewall test disproved it on its first run against the live
scenario, where year-2 CFADS straddles a rounding boundary that no closing residual reaches and an
attempted correction merely oscillates between the two neighbouring floats. The contract was
narrowed to what is true rather than the test loosened to fit the claim, the bound is asserted as an
ULP count rather than a relative tolerance that could absorb a genuine allocation bug, and the
straddle case is pinned as a regression.
`finance.period_grid_v14.aggregate_flows_to_annual` now sums with `math.fsum` instead of the builtin
`sum`, so the aggregate does not depend on summation order. Order-independence is what `fsum` buys —
a property A3 can rely on — not the 1-ULP bound itself, which holds either way. Under the annual grid
each chunk holds one value and the result is unchanged.
**Correction.** This paragraph previously read "with the builtin `sum` the even-profile result is
still exact on all 540 cells and the seasonal result moves only from 510/30 to 509/31, never worse".
The 509/31 figure is **false on the runtime this repository pins** and is withdrawn. Measured on
Python 3.12.3 with the pinned dependency set, the seasonal distribution is 510/30 under both `fsum`
and the builtin, and the even profile is 540/540 under both — the distribution does not move at all.
The 509/31 shift is a Python 3.11 measurement, and `requirements.txt` cannot be installed on 3.11
(`scipy==1.18.1` requires `>=3.12`), so it was never the project's dependency set. CPython 3.12's
builtin `sum` uses compensated summation for floats, which is why. The paragraph's load-bearing
conclusion is unaffected and in fact holds more strongly than the withdrawn figure suggested.
The change is inert on every committed path: no scenario sets `cashflow.resolution`, so nothing
builds sub-annual rows, and the canonical lender KPI vector is unchanged. It confers no grade,
release, lender or Board authority.
- **Agentic-delivery practice evidence ingressed** — `docs/AGENTIC_DELIVERY_PRACTICE.md`
  opens a second corpus strand covering how the model is *produced* (not what it models),
  with a graded source register, a critical evaluation, and an explicit adopted/rejected
  split. First source: a practitioner retrospective on one month of unmetered agentic
  coding (`AGP-SRC-001`, tier `practitioner testimony`).
- **`tests/finance/test_canon_vector_is_computed.py`** — states directly, for the first
  time, that the canonical lender KPI vector must be *computed* rather than *returned*:
  three economic drivers are perturbed through the canonical gateway and every value KPI
  must move materially. A pipeline short-circuited to emit the pinned canon passes the
  value oracle and fails this guard (verified by negative control). Asserts
  responsiveness only — never a magnitude or direction — so it is KPI-neutral and must
  not be re-baselined when the canon moves.
- **Pull-request template now collects verification receipts** rather than self-attested
  checkboxes: the command and its result for each check, with an explicit place to
  declare a check that was *not* run.
- Add strict, frozen, transport-neutral Dolphin 3B assessment-scope and evaluation-request v1
  contracts. The request binds one exact `ProjectCase` revision to explicit assessment intent, a
  hash-identified authored v14 scenario, a declared validation receipt, closed subject/technology
  authorities, all authored-domain dispositions, and a complete typed compatibility policy. Exact
  identifiers, jurisdiction/currency codes, units, SemVer tokens, and bounded human text do not
  normalize input. Cross-request subject, technology, authority-source, retained-domain,
  price-basis, unit/selector, and non-overlapping cost-line axes fail closed. Authored technology
  capabilities distinguish wind-turbine, solar-PV, generic-generation, and storage routes; solar DC
  MWdc/MWp binds only to authored solar-resource DC capacity and never to an AC/MW or turbine
  selector. Every assertion for one generation or storage asset must preserve that asset's single
  electrical/capacity basis across all redundant values. ProjectCase material cannot bypass
  compatibility through a base-retention label, and one semantic authority route cannot have
  multiple owners. The resolved-config digest rejects
  non-finite values, non-JSON-native types or subclasses, shared/cyclic containers, and
  bounded-resource violations with canonical JSON-pointer errors before delegating to the public v14
  run-manifest hash. D3B-local exact identifier and SemVer aliases isolate its fresh-emitting,
  immutable schema metadata from mutable dependency metadata; declaration-ordered errors keep the
  public contract deterministic across process state and hash seeds. This slice
  does not execute the engine, assemble a report package, infer an achieved grade, grant
  review/release authority, or lift any `HOLD`.
- **P03 primary-source control remains fail-closed and review-pending** — adds a
  deterministic population-exact plan for all 42 claim rows and all 74 retained source
  objects, a Hydra-only retained-source verifier, and a path-free implementer self-check.
  The preflight verifies 50,938,825 retained bytes plus the two separately governed
  artifact routes, but explicitly records zero independent semantic reviews, zero
  publication-rights reviews, `completion_authorized=false`, and release `HOLD`.
  Evidence status, analyst-judgment boundaries, CSV/JSON parity, manifest population,
  traversal/collision/symlink controls, and stale-code receipt laundering are covered by
  adversarial tests. P03 remains pending until a genuinely independent reviewer supplies
  a hash-bound decision; this change does not authorize source republication or Board/lender
  circulation.
Claude Code now has a repository entry point. `CLAUDE.md` routes Claude sessions to the canonical ruleset and `AGENTS.md`. It states what differs in a cloud session: the checkout-local `.venv` fallback that `THREAD-01` and `ENV-01` permit on container hosts, how to provision it when the session-start hook did not run, the released native-reservation protocol, and the history and tag fetch the handover resolver and the audit overlay test need. It also points to the rules and formats that govern the repository: how to load the GWTF ruleset, the three framework principles by rule ID (`FRAMEWORK-01` to `FRAMEWORK-03`), and where the receipts, changelog, handover, review, corpus and DBPL formats are defined. `.claude/skills/steward/SKILL.md` records this repository's pull-request conventions for sessions that watch, fix or merge a pull request. It covers base currency, what green means under `MERGE-01`, Grid Study classification, `VERIFY-01` receipts, changelog fragments, corpus manifests and squash-merge verification. Both files cite the ruleset rather than restating it, and neither adds or changes a rule.
- **Dolphin 3B-1 governed v14 execution seam** — adds a held, preflighted transition from one exact
  `ProjectCase` and `EvaluationRequest` to exactly one call of the public
  `analytics.evaluation_v14.evaluate_with_overrides()` gateway. The seam binds authored source
  bytes, digests, jurisdiction and technology authority, cutoff and valuation facts, ProjectCase
  material values, exact numeric projections and result origins before handing D3C an owned,
  recursively immutable full-result snapshot. The production scenario-authority catalogue remains
  intentionally empty, so this change authorizes no committed production scenario.
- Adds the downstream D3C implementation acceptance ledger: D3C-0 assembly authority first, all
  twenty report sections in SSOT order, all six reconciliation families, every D2 register,
  explicit unperformed human roles, a partial-engine-manifest bridge, and static field/unit/precision
  mappings. D3C may consume one accepted result but may not rerun finance or recompute KPIs.
- This engineering seam changes no finance mathematics or canonical KPI baseline. `VERSION` remains
  `15.4.0`; achieved grade remains `ungraded`; package release and Board/lender circulation remain
  `HOLD`; issue `#1110` and all professional, lender, Board, release and deployment authorities are
  unchanged.
- **D3C next-thread handover** — add the executable successor bootstrap, freshly reconciled
  D3B-1/D3C-0 state, writer retraining and review boundary, held package-assembly acceptance scope,
  explicit deferrals and safe worktree-retirement instructions.
- Add the strict, code-owned Dolphin 3C-0 assembly-authority contract for exact report/run identity,
  upstream digests, runtime facts, D2 packs, governed result-byte artifacts, actor/source provenance
  and held non-reliance distribution controls, with pre-normalization wire checks, one pack per
  technology axis, taxonomy/supersession guards and exact held-scope circulation. The production
  graph also enforces downstream evidence-cutoff parity, acyclic source lineage, exact
  disclosure-to-artifact provenance, bounded/duplicate-free pack defaults, pre-normalization
  canonical values, governed D3B scope reciprocity, exact source/pack axes, non-package result
  artifacts, bounded compatible versions and one closed held-distribution profile whose
  internal-engineering audience/use intent IDs and statements are code-owned. The production
  catalogue remains empty, package assembly and finance execution remain excluded, and no grade,
  release or `HOLD` state changes.
Added a strict, immutable, explicitly non-authoritative D3C-1a projection for one accepted
`D3BExecutionSuccess`. Before mapping any scalar, the pure adapter independently revalidates the
bounded frozen D3B origin graph, exact duplicated result surfaces, evaluated-config digest,
manifest, warning/FX coherence and ordered numeric projection receipts. It preserves exact
binary64 identity, uses route-specific zero policy, reconciles balloon percentage to the explicit
IDC-inclusive principal basis, assigns every inspected result path one reviewed disposition, and
uses checksum-guarded import-safe taxonomy and engine identities without runtime filesystem I/O.
Origin ingress is deterministic and bounded before mapping allocation; valid empty DSCR, exact
bounded Unicode-scalar warning/FX-reason text, and numeric-receipt source surfaces retain the D3B
contract's projectable distinctions and limits. JSON-escapable controls remain exact; surrogate
code points are refused before facade construction instead of failing later during serialization.
Revision and manifest-seed integer bounds are preserved in validation and serialization schemas
and are rechecked during serialization, including after an unsafe Pydantic copy. It emits only
static twenty-section route candidates plus unresolved dependencies; it does not assemble D2
records, rerun finance, infer report completeness, or confer grade, release, lender, Board or
publication authority.
Add a strict D3C-1b context binder that reciprocally verifies one exact ProjectCase, evaluation
request, accepted D3B success, D3C-1a projection, code-selected D3C-0 authority and three governed
artifact byte payloads before emitting only unresolved, ungraded and held candidate D2 records.
Retain the bounded accepted-success content-identity witness so authenticated Python/JSON
re-ingress reselects the code-owned authority, rehashes fresh artifact bytes, reconciles the exact
request origin, and reproduces the projection and directed FX derivations. Preserve complete
MissingValue and cost/conversion context, and make the historical analytics facades lazy so
importing the contract performs no evaluation, finance or taxonomy file I/O. No production
authority or HOLD is added or lifted.
- Add the Dolphin 3D independent disposition record: REJECTED by both reviewers, 25 findings of which 6 are blocking and 9 high. Two genuinely separate reviewers were dispatched in parallel, each bound to an exact SHA, neither the charter's author, which is the first D3-family disposition whose independence is structural rather than self-declared. The domain reviewer found that grade-specific materiality is unrepresentable in the proposed design although the normative contract requires it where necessary, that the charter's central "profiles may only narrow" safety claim is vacuous on the five requirement axes its profile vocabulary cannot express, and that de-materialisation removes a section from the blocker set as well as the aggregation domain because the blocker stem gates on a material claim. The assurance reviewer found that the charter's central factual premise is false, since the evidence and review axes are grade-agnostic where the aggregation rule is grade-relative, that lender grade remains self-awardable because the inherited authority guard performs no independence test and admits the model owner, and that the charter's own central mechanism is unobservable inside its own increment and could ship green having never been demonstrated. The coordinator re-verified three claims rather than accepting them, and all held, the sharpest being that the grade enums are string-based so a native minimum returns decision_grade and the fail-closed sentinel sorts above every real grade. Two live defects in merged code were surfaced in passing: a package with zero material sections validates today because the materiality field is read by no validator, and the mis-ordered enums are wrong for any consumer calling min, max or sorted. The record is deliberately kept separate from any charter edit, because the Dolphin 3C disposition lapsed on arrival when its own pull request edited the object it was disposing.
The DBPL base template now emits a mandatory **document-control block** — control table plus a
revision history with a `Status / Reason for issue` field and a four-eyes
Prepared/Checked/Reviewed/Approved chain, following the Outer Dowsing and Arup convention. Draft
versus final is that status field, never a watermark. Sections can be marked `landscape: True` to
render on a **Lazard** A4 landscape page where a portrait column cannot carry the table width.
Output is produced at **PDF/UA-1** and now reports `Tagged: yes`, correcting the DBPL's own former
defect. GWTF `DBPL-01` gains the stylesheet pointer and records each contested decision.
Added `app/reports/dbpl/fonts.py` and bundled the DBPL house superfamily — Source Serif 4 (body),
Source Sans 3 (tables and furniture) and Source Code Pro (identifiers), all SIL OFL and all
verified tabular by default, which is what aligns a column of DSCRs without decimal tabs.
Resolution is bundled → system → web (opt-in) → metric-compatible fallback, and the tier that
answered is surfaced: WeasyPrint renders happily with a substituted face, so a successful render
is no evidence the house font was used.
Added the DutchBay Presentation Layer (`app/reports/dbpl/`) and GWTF rule **DBPL-01**. DBPL now
names a print contract, not a look: any PDF described as a DutchBay Presentation Layer / dbpl
document must be produced through `render_dbpl_pdf`, which requires the complete `[report]` extra
(weasyprint, reportlab, geopandas, contextily) plus the DBPL font stack, applies the house style,
and surfaces font provenance. The style tokens were measured from
`DUTCHBAY_ANALYST_GENERATED_SYNTHETIC_LENDER_TERM_SHEET_2026-08-18.pdf`, not invented. The image
now installs `fonts-liberation` so the house families resolve natively. Documented in
`docs/dbpl_styleguide.md` and `AGENTS.md`.
Documented post-deploy verification in `docs/deploy/DEPLOY.md`: how to confirm a running
instance's extras, pins and importability without `flyctl` access, when `--deep` matters (any
change to the image or its system libraries — WeasyPrint imports as metadata but fails at the
first PDF request if pango/cairo are dropped from the runtime stage), and the exit codes that
make it a CI gate. Amended the Limitations section, which previously left "what a running
instance contains" unverifiable, and added the honest boundary that the check reports what the
instance says about itself and is not a substitute for the `docker-build` workflow.
- Ingress the Dolphin 3B assessment and v14-binding execution charter verbatim from the D3B worktree, restoring the cross-reference the Dolphin 3C charter previously had to leave unlinked. Its pinned ruleset SHA, framework expansions, delegation target and stated import direction were each verified against this repository.
- Add the Dolphin 3B-0 independent review record, binding a NO BLOCKER disposition to the exact reviewed commit. It replaces a review chain that existed only in the authoring session's context and left no durable artefact. 89 probes were independently executed rather than taken on trust: the resolved-config digest guard refuses all 28 probed coercion, subclass, aliasing, non-finite and resource-bound attacks with deterministic RFC 6901 paths and passes negative controls in both directions; error ordering and the digest are identical across five PYTHONHASHSEED values; all five identifier grammars reject the Python trailing-newline anchor trap and homoglyph substitution; and the solar DC capacity binding is implemented as a stricter biconditional than the charter claims. Two non-blocking observations are recorded, one cosmetic __all__ ordering drift that no enabled ruff rule catches and one downstream control-code-point caveat for emitters. Two charter gates remain declared not executed, the Draft 2020-12 dual-mode agreement and the second independent reviewer the owner's reviewer-depth policy requires for complex scripts, and three reviewer probe errors are recorded rather than dropped.
- Execute the cross-runtime ECMAScript gate the Dolphin 3B-0 review record had declared not run, against Node v25.2.1: all six lexical patterns compile in ECMAScript and 44 of 44 matrix cases agree with Python, so the absolute-end anchor is portable. The predicted divergence is real but sits in maxLength code-point counting rather than in the pattern layer, lives in a downstream JavaScript validator rather than in this contract, and fails closed by rejecting a valid value instead of admitting an invalid one.
- Add the Dolphin 3B-0 second-pass review record, the second reviewer the owner's reviewer-depth policy requires for a complex script, reviewing the merged contract against the ingested D0, D1, D2 and D3A corpus rather than against the D3B charter alone. Disposition ACCEPTED. D3B-0 does not repeat any of the confirmed D3A defect classes: versioned models carry no default schema_id or contract_version, the contract holds zero float or Decimal material fields so the binary-float precision class is unreachable by construction, capacity bases are typed with a solar DC biconditional stricter than the charter claims, storage carries all three routes, the scope requires exactly one site jurisdiction, and the validation receipt names itself a declaration rather than asserting assurance. One medium finding, D3B-2P-01: neither material assessment date is closed. The valuation date is protected only incidentally by a second copy inside the price-basis assertion, so moving both copies together accepts any date, and the evidence cutoff has no second copy and is unconstrained across the whole representable range, which reproduces the D3A-DOM-03 failure shape one layer up and currently belongs to no dolphin because D3B-1 reconciles capacity, AEP, turbine, cost and FX but never dates. It is latent because nothing consumes the scope yet, and it should be assigned to D3B-1 before that slice is implemented. The record also corrects two errors in the first-pass review, which had declared the cross-runtime ECMAScript gate and the Draft 2020-12 dual-mode gate not executed when the implementer's own suite already covered both, including a real node subprocess using the code-point-correct length idiom; the first record is left unedited under the D2 convention that review records are immutable dated receipts corrected through successors.
- Add the Dolphin 3C result-facade contracts disposition record and mark the charter accepted, unblocking D3C's remaining scope, which the charter gated on acceptance of these contracts. The disposition is ACCEPTED subject to four required amendments, produced by separate domain and assurance passes with every load-bearing charter claim independently executed against the repository rather than read. Three amendments bind before implementation: nothing currently requires precision to be declared, since the Dolphin 2 CanonicalValue leaves it optional and the control list only checks that a declared precision does not exceed the reviewed rule, so the canonical project IRR can be carried with a unit and no precision while satisfying every listed control and defeating the charter's central per-field precision thesis; the engine-less sections are asserted once as a count and never enumerated, which contradicts the charter's own hazard forbidding inferred section binding, and the always-applicable citation understates the normative contract by naming two sections where it marks five; and the independent oracle must be captured with return_full_result=True rather than reusing the existing expected_kpis fixtures, which are flat scenario-to-KPI vectors sitting downstream of the normalize_kpi_dict loss the charter's own hazard identifies, so an oracle built on them would certify the very loss the design exists to prevent. A fourth amendment is deferred to its own dolphin: the gateway's KPI drop emits logger.debug while its docstring claims it logs warnings, making the drop less observable than its own documentation. The record also preserves two reviewer errors that the probes corrected, and states plainly that one agent applying two lenses is weaker than the two independent reviewers the three-role separation requires.
- Add the Dolphin 3C result-facade charter: the proposed design for typed per-section result and disposition contracts carrying v14 outputs into the Dolphin 2 package, for independent domain and assurance review before implementation. It covers the outbound half of DBAY-FRC-001 12.3(2); the inbound `ProjectCase`-to-gateway binding is Dolphin 3B.
- Add the Dolphin 3D grade, materiality and release policy charter, giving DBAY-FRC-001 section 12.3 item 3 an owner for the first time. That item was orphaned by a naming collision: the Dolphin 2 charter deferred both item 2 and item 3 to the same "Dolphin 3" label, the Dolphin 3 programme then chartered only item 2 as 3A, 3B and 3C, and every one of those three explicitly excludes grade inference, so item 3 sat inside Dolphin 3 work by assignment and outside every Dolphin 3 charter by exclusion. The charter records that history so it cannot recur, and takes the 3D lettering rather than a new integer because renumbering would break the existing Dolphin 4 reference to item 4 and invite a second collision. The charter designs no policy: D1 section 7 already fixes the four grades, the aggregation rule as a minimum across applicable material sections that is never an average, and eight report-level blockers, while section 12.1 item 8 forbids the producing process, CI, model owner or evidence score from self-clearing a hold, review or release. What is missing is the typed contract and evaluator that make the existing policy machine-enforceable, plus the materiality determination the Dolphin 2 charter lists as an open semantic hole. Because Dolphin 2's SectionRecord already carries every input the rule consumes, the increment is blocked on nothing and runs in full parallel with the orchestration family rather than queueing behind it. The central risk is recorded as the half-policy hazard: Dolphin 2 removed a partial grade policy as actively unsafe and hard-pinned the package to ungraded pending a typed grade-policy receipt, so this increment ships whole or not at all. Ten fail-closed hazards and their negative controls are specified, including target copied into achieved, averaging, a computed proposal mistaken for an achievement, self-clearing, self-awarded lender grade which D1 prohibits absolutely, blocker summarization, empty-set vacuity, and ungraded treated as a fifth grade.
The tender gap dossier now renders its PDF through the DutchBay Presentation Layer (GWTF
DBPL-01). `as_dbpl_document()` projects the register into the DBPL document model — one section
per gap, each a field/value table under a caveat band, which is the house shape and also the
shape of a gap. The derived-register warning now appears in the running banner on every page
rather than only on the cover.
- Extend the governed environment health contract to compare every pin in
  `requirements.txt` against what the selected environment actually has installed.
  The contract previously asserted only that the seven distributions named in
  `config/development_environment.json` were present, so a drifted environment still
  reported `Environment validation PASS`: of the lock's 311 pins only nine carried a
  version assertion anywhere under `tests/`, leaving the rest to drift unseen.
  A version disagreement is now fatal for any locked distribution and names the
  remedy (`./setup_venv.sh`); a locked distribution that is merely absent stays fatal
  only for the required set and is otherwise recorded in the receipt, because which
  optional extras a host must carry is owned by the guards at the point of use.
Added the debt period taxonomy to `finance.debt_v14.plan_debt`'s public result, which previously
omitted it: `_resolve_construction_periods` returns 2 for the lender case while
`debt_result.get("construction_periods")` returned `None` — the key was absent and the value reached
callers only under the different name `construction_years` — the bridge index was reachable only as
`cfads_bridge_debt_period`, and the first operating period had no published name at all. Nothing was
underivable — `annual_row_debt_period_map` was already public, so the boundary could be recovered as
`min(entry["debt_period"] for entry in map)` — but recovering it required knowing the engine's
internal synthetic-bridge convention and open-coding it at every call site, with no agreed name and
nothing holding the derivations in step, so a consumer holding a `debt_result` could not simply read
which debt periods are operating. The result now carries `construction_periods: int`,
`bridge_debt_period: int | None` and `first_operating_period: int` unconditionally, on every config
path, with an explicit `None` where a bridge does not exist rather than a plausible substitute. The
count is read from the value the engine already resolved through the shared resolver inside
`apply_debt_layer` rather than re-derived with a second default — the divergent defaults were the
cause of the omission — and is read after the balloon treatment, so an `amortize` resize is
reflected. `first_operating_period` takes the row-to-period map as its definitional source and falls
back to the timeline layout only where no operating row exists. The `plan_debt` docstring now states
the index space of every published series and warns that the compacted `dscr_series` and the
positional `raw_dscr_series` are in incompatible spaces while `annual_row_debt_period_map` indexes
the raw one, so `debt_result["dscr_series"][debt_period]` reads a different period than intended;
that collision is documented and pinned by a test, deliberately not fixed here. The change is purely
additive: the three keys are appended after every pre-existing key, so the existing 40-key mapping
survives untouched as a prefix, verified byte-identical across all 21 evaluable committed scenarios
with the canonical lender KPI vector unchanged. It confers no grade, release, lender or Board
authority.
- Add the normative Global Feasibility Report Contract v1 and its primary-source design ledger,
  separating run posture, completeness, evidence, independent assurance and release authority
  while preserving the existing 20-section taxonomy as the single source of section identity.
- Add the strict, frozen DBAY-FRC-001 v1 feasibility-report package contract, typed registries,
  discriminated capability dispositions, exact 20-section SSOT parity and fail-closed contract
  controls. Independent domain and assurance vetoes drove durable negative controls for
  sentinel-only grades, exact authority/review subjects, reciprocal graph integrity, supported and
  assured pack structure, source/evidence scope, N/A, reconciliation, human responsibility and
  public-disclosure boundaries. Second-pass veto controls add lifecycle snapshot chronology, exact
  performed-role authority, producer-independent pack assurance, exact-pack evidence, six-family
  reconciliation totality, typed governed-jurisdiction resolution and truthful single-axis
  jurisdiction/technology packs. Third-pass veto controls add an honest typed unsupported-
  jurisdiction disposition, responsibility/validation/artifact/review/assurance snapshot
  chronology, and exact release-to-distribution-control binding. Independent final exact-tree
  domain and assurance review accepted the bounded Dolphin 2 contract. The additive contract
  changes no calculation, grade aggregation, delivery adapter, audit gate or release `HOLD`.
- Add the founding-dolphin ingress brief and governance errata, salvaging 109 binding constraints and 39 traps that a RECRUIT-01 recruited pod extracted by freshly ingressing D0, D1 and the D3 family from source. Three of six workers were cut off by an account session limit, so the record declares what is missing rather than implying coverage: D2 was never freshly ingressed and both D3D dispositions failed, leaving that charter undisposed. It records three governance defects found by independent reviewers against this programme's own records. The Dolphin 3C contracts disposition lapsed on arrival, because the pull request carrying it also edited the charter it was disposing, so the disposition names the parent state and not the merged head, which RECRUIT-01 says is not a disposition; the four required amendments were never applied either, so Dolphin 3C currently has neither a live disposition nor its amendments. The RECRUIT-01 base fast-forward carve-out that operator memory asserts is current is not in the ruleset at this SHA, so the unqualified rule governs and no disposition may cross a base fast-forward. And four amendment flags stand against the Dolphin 3D charter, which claims to design no policy but in places strengthens beyond the normative text, most materially by generalising a lender-grade-specific self-award prohibition into a universal human-decision gate that collapses two of the seven orthogonal truths the normative contract keeps separate.
- Add `docs/Framework_Compliance_Review_2026-09-20.md`, the compliance review of the 20 September
  2026 work against GWTF, CASPER, CESSPIT and CCCDIR. It records per framework what the rule
  requires, what was followed and what was not, and it clears both merged pull requests
  (#1272 and #1273) and four of the five open drafts.
- The review's substantive finding is that four tracked files contradict the canonical ruleset on
  what the frameworks mean. `go_with_the_flow_rules_v3_0_clean.csv` rows `FRAMEWORK-01/02/03` are
  canonical and test-pinned; `.github/SPRINT_WORKFLOW_CHECKLIST.md`, `docs/AUDIT_CASHFLOW_V14_FINAL.md`,
  `docs/SPRINT_16_REORGANIZATION_COMPLETE.md` and a `Full Dolphin Rules` file in the DutchBay_RAG
  repository each give different expansions. The last of those states a CASPER expansion that
  appears nowhere in the canonical source. Recorded here; the reconciliation is its own change.
- Also recorded: `DOC-02` states its enforcement as a CI check verifying VERSION and CHANGELOG for
  pull requests touching `analytics/` or `finance/`, and no such check exists.
- Documentation only. No code, configuration or scenario input is touched, and no KPI is reachable
  from this change.
- Add `tests/lint/test_framework_expansions_match_csv.py`, a guard binding every tracked file's
  spelling of CASPER, CESSPIT and CCCDIR to `go_with_the_flow_rules_v3_0_clean.csv`. Nothing
  guarded this direction before: `tests/lint/test_gwtf_canonical_source.py` checks the ruleset's
  own cells cell by cell, but a derived file could define the three acronyms however it liked and
  stay green. That is how the sprint workflow checklist filed two of them as sub-items of the
  third from December 2025 until #1283, and how five live-guidance files each carried a different
  invented triple until #1286.
- Two fences, because neither alone suffices. A regression guard over the exact strings #1283 and
  #1286 removed catches a copy-paste return. A general guard reads any phrase that follows one of
  the acronyms and whose word-initials SPELL it as a definition, and fails when the ruleset does
  not contain it -- which catches expansions nobody has seen yet. Keying on the initials is what
  makes the general fence safe to run repository-wide: the hundreds of inline compliance notes
  (`CASPER-guarded`, `CESSPIT - fail loud`) are usages, not definitions, and none of them spells
  the acronym out.
- The guard found two files the manual sweep behind #1283 and #1286 had missed, each carrying a
  further invented triple: `docs/INTERNAL_HARDENING_AUDIT_20251219.md` and
  `analytics/sensitivity/REORGANIZATION.md`. Both are dated records, so both join the thirteen
  audits, retrospectives and sprint completion reports the guard exempts by explicit path rather
  than by glob -- correcting a dated receipt would falsify it, and a new file cannot drift into
  the exemption without someone adding it. `changelog.d/` and `CHANGELOG.md` are exempt for a
  different reason: an entry recording that an expansion was removed has to name it.
- The regression guard matches an acronym and a retired expansion on the same LINE, not anywhere
  in the same file. Every occurrence #1283 and #1286 removed had them on one line, while a
  document that REPORTS the defect tabulates the filename in one column and the wrong wording in
  another. Checked against the compliance review on open PR #1285: five pairs match somewhere in
  that document and none on a shared line, so whole-file matching would have failed the write-up
  that corrects the problem. Both directions ship with controls that observe them firing and not
  firing. Tests only -- no production code, configuration or KPI is touched.
- **Gated canon-movers register** — `docs/STANDARDS_WATCH.md` gains a hard-items section
  giving every gated KPI-moving change an owner, a gate and a **calendar review date**
  (2026-11-30), populated from a sweep of the open issue queue rather than from memory.
  `DELIVERY-01` governs how *big* an increment is; nothing governed how *hard* it is, and
  all five gated items were condition-gated with no calendar review — the state in which a
  live deferral quietly stops being asked about. The gates themselves are unchanged and
  remain correct; only the review dates are new. KPI-neutral.
- **n-sampling for generation** recorded in `docs/AGENTIC_DELIVERY_PRACTICE.md` §5.5 as an
  available technique rather than a rule, with its preconditions (declared scalar objective,
  explicit seed, whole sample set retained) and a hard boundary: never on finance logic,
  where correctness is not a scalar and "best of *k*" selects the most plausible-looking
  implementation.
- Add the Global Feasibility Report Master Template v1: a controlled, prose-first authoring
  architecture for all 20 canonical feasibility sections, with explicit evidence, grade,
  jurisdiction, review, release, reconciliation, accessibility and DBPL writing controls.
- **The image gate now proves WeasyPrint takes the HarfBuzz-Subset path, inside the image.**
  `docker-build` renders a PDF in the built image and fails unless
  `scripts/check_image_harfbuzz_subset.py` finds the HarfBuzz path live. This is the gap
  [#1266](https://github.com/arunakulat/dutchbay-epc-model/pull/1266) deferred rather than loaded
  onto a one-package change.
- What the gate proved before: that `libharfbuzz-subset0` **resolves and installs** on bookworm.
  That is a fact about the build host's package index, not about the runtime stage. It did not
  prove the loader finds the library **at run time** -- from a different stage, under the non-root
  account, with the venv's interpreter -- and nothing else could, because WeasyPrint 70.0 `dlopen`s
  the library with `allow_fail=True`. Absent, it does not fail: it warns once, subsets every face
  with fontTools on its own deprecated path, and keeps emitting valid PDFs. `/health` renders no
  PDF, so the boot check could not see it either.
- Four checks, each with its own receipt: `weasyprint.text.ffi.harfbuzz_subset` is not `None`;
  a subset symbol called through that handle returns a live object (the handle binds the ABI, not
  merely a file that opened); `hb_version_atleast(4, 1, 0)`, the other half of the gate in
  `Font.subset`; and a real `write_pdf()` that reaches `Font.subset` with glyphs and logs neither
  the fontTools fallback nor an `Unable to subset` failure. The first three say the path is
  **available**; the fourth says it was **taken**.
- The fourth check counts `Font.subset` calls as well as reading the log. `Font.subset` returns
  early on an empty glyph set, so a render that embedded no font would log no warning and let a
  warnings-only check pass while proving nothing. Both halves were exercised against WeasyPrint
  70.0 on a host with and without `libharfbuzz-subset0`: the check passes only with the library
  present, fails on check 1 without it, and its fourth check fires on a forced fallback.
- The script is piped into the image over stdin rather than executed from it, so the gate does not
  depend on `.dockerignore` continuing to ship `scripts/` into the runtime layer.
- **The Kalpitiya 60 MW Envision wind package is now recorded** —
  `docs/source_materials/kalpitiya_60mw_2026/`. A proposal and energy yield study for a 63.0 MW
  wind farm, and the turbine performance document behind it, both received 20 September 2026 and
  dated 7 September. It is the first wind material in the source corpora; everything else under
  `docs/source_materials/` is the NSO 250 MW BESS programme.
- **The record is manifest-only, and the documents are not here.** They are held in the private
  repository `arunakulat/DutchBay_RAG`. One is marked Confidential on every page of a Released
  controlled document; the other carries an express bar on reproduction without written
  permission. No authorization instrument is held for either, this repository is public, and a
  push to it cannot be taken back. Route already set twice in this corpus, for the 21 August
  checklist dossier and the 3 September commercial offers.
- **Handling is stated once**, at `KALPITIYA60MW-WIND-HANDLING-2026-09-21` in the package
  manifest header, and cited — never restated — by the two READMEs and the deduplication receipt.
  Unlike the offers manifest, this one recites no figure from either document. What the filenames
  alone still disclose is written down rather than glossed over.
- **The 20 September re-supply carried zero new payload.** Two PDFs, both byte-identical to copies
  already held. The receipt records it, and records that the as-supplied filename is the only
  place a version token exists for the proposal — the document itself carries no number and no
  revision. This issuer has already supplied substantively revised documents under an unchanged
  version and date, so a hash is the only identifier that holds.
- **Recorded is not accepted.** Nothing here has entered a scenario, a model input, a baseline or
  a report, and it should not until the issuer answers in writing which power curve produced the
  energy yield appendix and what the wind data provenance and uncertainty basis are.
- **Two declarations, both forced by the guard rather than trusted.** The package manifest is
  registered in `NESTED_EXTERNAL` — its subject is held elsewhere, so its recorded paths are never
  resolved against this tree — and its handling anchor in `HANDLING_ANCHORS` with the three files
  that cite it. Since #1289 neither is optional: forgetting the first fails
  `test_every_nested_manifest_is_classified`, forgetting the second fails
  `test_every_handling_note_in_the_tree_is_registered`. Both were removed in turn and observed to
  fail before this landed.
- Add `MERGE-01` to the canonical GWTF ruleset: merging a pull request is standing-authorized once every required check is green on the exact current head, with no per-PR go-ahead, and `AGENTS.md` updated to match.
Add the hash-pinned 2025 met-mast 617725 evidence package: aggregate QC and wind-resource
statistics, evaluation, visual summary, manifests, reproducibility register and fail-closed
corpus guards. The confidential interval series remains only in private DutchBay_RAG; annual,
project-site, P50/P75/P90 and lender use remain HOLD.
Ingressed the three controlling NSO documents for tender `TR/REP&PM/ICB/2026/001/C` that the
21 August dossier evaluation recorded as still required: **Addendum No. 01** (7 Aug 2026),
**Annex A Functional & Performance Requirement**, and the **76-item clarification register**
(21 Aug 2026). Added the sources, their extracts and a full ingress evaluation, and refreshed the
package README, the OEM compliance-evidence register and the corpus index.
The clarification register is an image-only scan with no text layer: the governed MarkItDown pass
returned an empty document and tesseract scrambled its two-column Q&A table, so all 15 content
pages were read as page images to produce the verified transcript that is now the only searchable
record of the register. The unreliable tesseract output is retained beside it, marked do-not-cite.
The evaluation **corrects three findings** in the 21 August review. Annex A A.05.17(i) *requires*
the BESS to support both grid-following and grid-forming modes with online switching, so the
instruction to delete the supplier's dual-mode language is withdrawn — acting on it would have
deleted evidence of compliance with a mandatory clause. Annex A A.05.23(d) makes the SCR 1/3/5/10
sweep the *alternative* to submitting both PSS(R)E and PSCAD models, so it leaves the bid-stage
critical path and becomes a post-award obligation due within one month of ESA execution with the
Performance Security forfeitable. The closing date is 4 September 2026, not 2 September, and the
clarification window closed on 25 August.
It also records that the RTE guarantee is materially worse than the previously recorded zero
headroom — a measurement-error tolerance was requested and refused, auxiliary and HVAC load is
confirmed inside the RTE basis, and standby-regulation and ancillary-service energy are both
counted in it with no annual reconciliation — and that there is no aggregate cap on liquidated
damages while the capacity charge can be reduced to LKR 0 in a month missing 97 % availability,
outside that cap.
- **Advisory issue of the NSO 250 MW gap register** —
  `docs/source_materials/nso_bess_250mw_2026/registers/render_advisory_issue_2026-08-27.py` renders
  a second, bidder-neutral issue of the same register for release to a bidder other than the one it
  was raised for. It imports the register unchanged and applies exactly three changes: the raising
  label becomes the advisory group; two statements true only of the original recipient are
  de-attributed (gap A6's "the bidder asked ... at clarification 64", and the closure pathway's
  "the bidder holds both models"); and an *Issue and reliance* section is added. The two documents
  are rendered from one source and cannot drift. The script **fails loudly** if either de-attributed
  passage moves, rather than silently emitting a document that misattributes a clarification
  question — a guard that has already fired in anger. The rendered issue is committed beside the
  internal dossier.
- **Session archive** — `reviews/NSO250MW_Session_Archive_2026-08-29.md` records the state at close,
  the findings that matter before the 4 September deadline, the recorded publication reversal, and
  three stated limitations: two OCR extract gaps, five sandbox-only watchdog test failures that CI
  cannot warn about, and the fact that **neither corpus manifest is covered by a test** — a stale or
  incomplete manifest passes CI silently, and two such defects were found and repaired by hand.
  Corpus manifest: 108 -> 111 entries, all verifying.
Ingressed the 21 August 2026 the bidder / Envision supplier evidence dossier for NSO tender
`TR/REP&PM/ICB/2026/001/C` (72 files, 58 unique). Added the package evaluation, a manifest-only
source-package record with its handling classification, and refreshed the OEM compliance-evidence
register. The dossier establishes that the 250 MW / 1000 MWh programme is procured from
10 MW / 40 MWh AC-capacity projects, and surfaces a three-way grid-forming contradiction, a
silently superseding design calculation that lands year-15 RTE exactly on the 85 % floor, and a
45 degrees C cell cycle-life finding that challenges the no-augmentation declaration. Source
binaries are held outside the repository.
- **The NSO evidence corpus now has a test** — `tests/lint/test_nso_corpus_manifest_integrity.py`.
  Manifest defects have reached `main` in two classes because nothing covered either corpus
  manifest: an **incomplete** manifest across five commits from `637aad3` to `782c958`, closed at
  #1211, and one **impossible** entry introduced by #1226 and fixed by #1234. This repository's own
  session archive had recorded the gap twice without closing it.
- **It runs the gate in both directions, which `sha256sum -c` does not.** `-c` walks the *recorded*
  entries and checks each is present and hashes as recorded; it is structurally blind to a file
  that is tracked in git but absent from the manifest. At `782c958` the corpus held **119 recorded
  / 130 tracked / 11 unrecorded** and `sha256sum -c` returned `119/119 OK`, exit 0 — a green check
  on a corpus missing eleven files. The guard adds the tracked→recorded direction, the
  nested-manifest parent pin whose staleness reported `FAILED` on a *present* file twice on one
  branch, and a completeness check so a new nested manifest cannot sit unclassified and unchecked.
- **It is wired into `fastlane`, not the sharded suite.** `test-suite.yml` skips its pytest shard
  for PRs whose diff is only `*.md`, `changelog.d/` and `docs/` — and two of the six defective
  commits carried nothing else. A guard that skips on exactly the changes it exists to catch is not
  a guard, so it runs in the one lane that runs unconditionally on every PR. It costs about two
  seconds, roughly half of that pytest collection, and needs the `[dev]` install and git.
- **Every guard is proved against its own defect.** Each failure mode was reproduced in the working
  tree and confirmed to fail the corresponding assertion, then reverted — including the parent-pin
  guard, which caught a scripted revert that silently undid part of this change while it was being
  written.
- **The clause-6 guard caught itself, on its first CI run.** Its search terms were originally
  hard-coded, which made the test file a second copy of the clause in a public repository — the
  exact thing it forbids. It passed locally only because the file was still untracked and `git
  grep` could not see it. The terms are now **read out of the manifest at run time**, so no copy
  exists to drift, and a liveness assertion requires each derived span to match its own source:
  a malformed search term fails loudly instead of matching nothing and passing.
Added `scripts/analysis/extract_oem_dynamic_models.py`, which reads OEM dynamic-model deliverables
without running PSCAD or PSS(R)E, and used it to close two findings that had been carried as
UNVERIFIED.
PSCAD and PSS(R)E are commercial, Windows-only, licensed tools, and PSCAD additionally needs an
Intel Fortran compiler to build the supplied `.obj`/`.lib` interface objects, so the models cannot
be executed in this repository's CI. They can still be read: a `.dyr` is ASCII and a `.pscx` is
XML. The extractor parses both and reports compiled `.dll`/`.obj`/`.lib` artifacts as metadata
only, stating explicitly that the control law in them is not recoverable.
Two register findings move off UNVERIFIED as a result:
- **B2, protection envelope — verified, and wider than recorded.** The delivered `.dyr` sets
  47.5 Hz / 1800 s and 46.9 Hz / 0.04 s under-frequency, and 51.5 Hz / 1800 s and 52.1 Hz / 0.04 s
  over-frequency. The PSS(R)E UDM manual confirms these CONs are trip thresholds, and the ENPCS2520
  specification states the same behaviour in words, including separation from the grid within 0.2 s
  inside the 47-47.5 Hz band where Annex A A.05.04 requires continuous operation. The specification
  also states the parameters are adjustable to the local grid code, so this is a settings defect
  with a vendor-stated remedy rather than a hardware limit.
- **B3, reactive capability — checked and cleared.** The concern rested on the 10 MW figure of
  +/-3.29 Mvar. The 11 MW design calculation states +/-3.62 Mvar, which exceeds the +/-3.3 Mvar
  implied at a declared 11 MW. The finding is withdrawn and retained as a closed item.
One new CRITICAL finding is added. **A6**: the ENPCS2520 specification states 110 % overload for
10 minutes at 45 degrees C, 110 % continuous only at 40 degrees C, and 120 % for 1 minute at
35 degrees C, against Annex A A.05.02(a)'s requirement of 110 % continuous and 120 % for at least
two minutes. Unlike the frequency settings, no adjustability note attaches — these are thermal
ratings. Clarification 64 requested exactly this relief and was refused.
The register now carries 22 gaps and **no finding marked UNVERIFIED**: every item is anchored to a
primary source held in the corpus.
Ingressed the OEM supply tranche received 27 August 2026 for NSO tender
`TR/REP&PM/ICB/2026/001/C`: **50 unique files** from 53 uploaded in the tranche, after de-duplication.
De-duplication by SHA-256 did real work. Six uploads were byte-identical repeats within the tranche
(the ENPCS 2520 specification, the electrical primary diagram and the Standards Compliance List were
each supplied twice). One file, the 11 MW / 44 MWh design calculation, is byte-identical to a copy
already committed and was not re-committed. Twenty-one files match hashes recorded in the
21 August dossier manifest — material previously held by manifest only is now actually in hand,
including the **superseding 5 August 10 MW / 40 MWh design calculation**, whose hash `5c619a2c…`
matches exactly what the 21 August evaluation recorded for a document it could identify but never
held.
Extraction followed GWTF R26. Thirty-seven files carried complete text layers and went through
governed MarkItDown 0.1.7; one certificate cover page was image-only and went through the OCR
branch; one file was a 39-byte plain-text note carried verbatim. One extract initially came back
empty and was re-run rather than accepted — it was a timeout artifact, not an image-only source.
Committed: 25 Envision-authored product, commercial and compliance documents plus the superseding
design calculation, with extracts. Withheld by manifest: 14 certification-body certificates and test
reports (certification-body and IECEE CB scheme copyright, per the 21 August policy) and 11 compiled
model binaries (publish never). One non-Envision third-party file is held separately with its
handling question recorded rather than resolved.
**No analysis or evaluation has been performed.** The gap register and the corpus reviews are
untouched, and this tranche has not been assessed against the tender.
- **Draft Envision proposal build chain** — `docs/source_materials/nso_bess_250mw_2026/proposal/`
  now holds the generator, the Word renderer and the v0.1-v0.3 drafts, committed on the project
  owner's explicit instruction. Committing it **closed a defect**: `make_docx.js` consumed a
  `proposal.json` that nothing produced, so the Word issue had no reproducible source and the two
  formats could drift silently. The generator now exports that document model itself, deliberately
  **without** the PDF render-provenance lines, which describe how the PDF was rasterised and would
  read in a Word file as claims about a document they do not describe. Verified against the
  delivered v0.3: 474 text runs, 82 red gap-fill runs, **zero differing runs — exact text match**.
  The directory README records the red-text convention (black = sourced, red = drafted gap-fill and
  not a representation about the offered product) and the `make_docx.js` spread-order bug that once
  produced 1 red run instead of 83, presenting every drafted gap-fill as sourced.
Added the NSO 250 MW gap register and the tender evidence gap dossier it renders. This is the
first caller of `app/reports/tender_gap_dossier_emit.py`, which until now had none — the emitter
was vendor-neutral machinery with no register to instantiate it, so the corpus findings lived only
as prose.
The register carries 21 gaps (5 critical, 6 high, 7 medium, 2 low, 1 informational) against the
controlling documents, and renders through the DutchBay Presentation Layer to a 25-page PDF written
to be sent to Envision as-is: each gap states the controlling clause, what the bid pack contains,
why that does not close it, the question to put to the OEM, and the objective closure test.
It supersedes parts of the 31 July detailed gap statement and the 21 August checklist evaluation:
the instruction to delete the supplier's dual-mode grid-forming language is withdrawn (Annex A
A.05.17(i) requires it), the SCR sweep moves off the bid-stage critical path (A.05.23(d) makes it
the alternative to submitting both models), and the recorded 20 % monthly liquidated-damages cap is
corrected — clarification 54 establishes no aggregate cap over the term and puts availability
deductions outside the monthly cap, so the capacity charge can fall to LKR 0.
Closure pathways are researched and referenced, covering grid-forming stability at SCR 1.0, the
UL 9540A sixth-edition test route, the 45 degrees C thermal case that governs both the cycle-life
and round-trip-efficiency exposures, and the clarification-62 product-family equivalence route for
uncertified standards. One null result is stated rather than papered over: no published equivalence
mapping between IEEE 2800-2022 or UL 1741-SB and EN 50549-2 or G99 was found, so that argument must
be constructed clause by clause.
Two findings are marked UNVERIFIED and state their basis in their own text — the `.dyr` protection
envelope (B2) and the reactive capability at a declared 11 MW (B3). Both are checks to run against
the delivered artifacts, not established facts.
The bidding entity is named in the dossier on the project owner's direction of 27 August 2026,
consistent with the corpus index and the 30 July gap review, which already name it.
- **Gap A7, CRITICAL, critical path** — the OEM availability guarantee stops at year 2 of a
  15-year obligation. The Envision Product Warranty Policy V1.0 sets a *single* two-year period
  across every listed item (battery pack, BMS, HVAC, rack protection, fire detection and
  suppression, cables, combiner panel, PCS, step-up transformer, RMU, electrical cabinets and
  EMS/SCADA), with the client bearing removal and re-installation and liability capped at the
  product price. The LTSA Solution matrix does offer Availability, RTE and Usable-capacity
  guarantees — but only Full Scope carries availability to year 15. Under the default
  `warranty 0-2` + `3-15` split, availability is marked `-`, which the sheet's own legend
  defines as *not included*, while RTE and usable capacity continue. So availability lapses at
  year 2 and the Project Company carries gap A4's uncapped, unfloored 97 % exposure alone for
  thirteen further years. Full Scope carries no price, no guarantee level, no term, no response
  times and no signature; its BESS tab is labelled `100225-Draft` and the workbook's other tab
  is a **wind turbine** service catalogue. This is the direct answer to gap A4's second
  question, and it does not close it. The register now carries **23 gaps** (CRITICAL 7, HIGH 5,
  MEDIUM 7, LOW 2, INFORMATIONAL 2), five of them on the critical path: A1, A2, A5, A6, A7.
- **NSO 250 MW BESS — LTL consolidated case scenarios** — six v14 scenario configs for
  tender TR/REP&PM/ICB/2026/001/C (250 MW / 1,000 MWh standalone BESS, BOO, 15-year term)
  under the owner premise of 6 September 2026 that Ceylex Engineering and Lakdhanavi are
  one LTL Holdings entity holding 24 of the 25 awarded projects. A 2x3 matrix: the
  264 MW / 1,056 MWh 24-project portfolio and the 11 MW / 44 MWh single-substation unit,
  each at upside / base / stress capex (USD 78 / 95 / 125 per kWh all-in). Revenue is a
  flat, unindexed capacity charge of LKR 1,752,500/MW/month — the capacity-weighted
  average of the 24 LTL-controlled winning bids — with no energy payment, per Volume I
  cl. 2.8. Each config carries a seeded 5,000-trial Monte Carlo block over capex, opex,
  bid-window FX spot, availability factor and the LKR credit spread.
- **Base-case portfolio Monte Carlo (5,000 trials, LHS, seed 42)** — project NPV is
  negative in every trial (mean -USD 45.6M, best -USD 21.9M) because project IRR
  (mean 4.95%) sits far below the 12.68% build-up WACC. The fold-corrected annual
  covenant DSCR holds at 0.868 across the whole sample, breaching the 1.30 covenant in
  100% of trials, while the per-period sculpt floor stays pinned at 1.30 — the known
  #806 year-1 bridge/interest-only fold, not a new divergence.
Added `app/ops/extras.py` — an optional-extra availability probe that reads declared pins from
the installed distribution's own metadata, so a running instance can report which extras it
actually has without shell or deploy access to the machine. Distinguishes `installed` (metadata)
from `importable` (opt-in deep probe), because a package can be installed yet fail to import — a
WeasyPrint missing pango/cairo is the case that matters. Degrades on every runtime failure rather
than raising, since a health probe that can crash is worse than none.
- **A platform development plan supplied by the project owner is now recorded** —
  `docs/source_materials/platform_strategy_2026/`, a new corpus area for owner-supplied strategy
  proposals. The plan proposes rebuilding this repository over five phases and twenty weeks as a
  multi-technology, multi-jurisdiction web platform. It is held in full, verbatim as received,
  as plain text so that it is never edited to fit this repository's style rules. Handling is
  stated once, at `PLATFORM-PLAN-HANDLING-2026-09-26` in the area manifest, and cited by the area
  README and the Sprint 21 bootstrap README.
- **The handling anchor is registered in the corpus guard**, the first to live in an area's
  parent manifest rather than a nested package manifest. Before registration
  `test_every_handling_note_in_the_tree_is_registered` failed on the new area; with a registered
  citation removed, `test_handling_notes_are_stated_once` failed; both pass once declared.
- **The plan is evaluated, not adopted** — `docs/SPRINT_21_BOOTSTRAP/`. Of 38 line items, 14 are
  already implemented and 11 partly. Nine technical corrections are recorded, the most
  consequential being that the plan's debt-capacity formula sizes at 1.00x coverage and oversizes
  debt by the target DSCR factor, checked against `finance/debt_v14.py`. Eleven items touch
  audit findings that block Board and lender release under #1110. The recommendation is to take
  the plan's goals into Sprint 21 as finding-mapped dolphins alongside Sprint 20 Lane A.
- **The owner decided four of the seven decisions the evaluation raised**, on 26 September 2026:
  that finding-led direction (D1); known clients now with multi-tenant as the planned extension
  (D2); keeping the plan text public, now the recorded publication authority in the handling
  note (D4); and review under the repository's rules (D5). D3, D6 and D7 remain open.
- **A scoped successor handover record**, `docs/SESSION_HANDOVER_2026-09-26_PLATFORM_PLAN.md`,
  carries the open items. It leaves H08 and the startup pointer unchanged.
- No finance code, configuration, scenario, KPI or `VERSION` changes. Not independently reviewed:
  the `RECRUIT-01` domain and assurance review is pending.
- Add the immutable, transport-neutral `ProjectCase` v1 input contract with a truthful
  single-site boundary; declared jurisdiction and technology bindings; typed shared or
  dedicated electrical topology and storage charging sources; AC/DC and usable/nameplate
  capacity bases; a schema-visible 72-digit/36-decimal numeric domain with
  ambient-context-independent ingress and arithmetic; exact bounded-completion validation for
  partially missing generation, storage, cost, and FX equations; exact allocation closure; and
  allocation-derived source/assumption/missing-input provenance for numeric, price-basis, and
  currency-conversion propositions. Anchored plain-ASCII strings are the sole JSON representation
  for material Decimals and counts; normalized Python-native Decimal and integer inputs emit those
  same deterministic strings. Every cost line that consumes a missing currency-conversion rate
  constrains one shared positive quote-grid variable, including exact half-even reporting targets
  and missing-report domain bounds, and the schedule requires one common witness. A cost/FX chain
  with an underdetermined native amount and missing reporting amount fails closed instead of relying
  on sampled or independent per-line witnesses. Dedicated electrical arrangements reject a
  grid-interconnection or electrical-collection facility used or materially connected to multiple
  technology assets while preserving shared non-electrical facilities and distinct one-user
  electrical paths; the untyped `connected_to` relationship is not part of the v1 link vocabulary.
  Stable identifiers are now exact, non-normalizing 1-160 character ASCII tokens whose runtime and
  Draft 2020-12 grammars share an absolute-end assertion. Jurisdiction and technology contract-pack
  versions use a D3A-local portable ASCII SemVer grammar without leading-zero core or numeric
  prerelease components, leaving the inherited Dolphin 2 vocabulary unchanged. Resolved
  Runtime semantic validation now admits `MW`, `MWac`, `MWdc`, `MWp`, or `MVA` for
  `electrical_collection` capacity, while `grid_interconnection` remains limited to `MW`, `MWac`,
  or `MVA` and non-electrical shared-infrastructure roles retain their deliberately open unit
  boundary. The generated Draft 2020-12 schema is structural and does not encode this role/unit
  conditional; schema-only acceptance is therefore insufficient and a future web/API adapter must
  invoke `ProjectCase` domain validation.
`GET /health/readiness` now also reports the CASPER availability of the optional extras the
deployed image installs (`[api,jobs,report]`) and the runtime identity, so a deployed instance
can be verified without shell or deploy access. `?deep=true` additionally import-checks each
package, catching the installed-but-unimportable case — WeasyPrint present while pango/cairo
are missing from the image. Purely additive: `ready` keeps its original meaning as the AND of
the environment checks only, and a probe failure degrades to an explicit `extras_error` rather
than a 5xx.
- Add GWTF `RECRUIT-01` (Recruitment & Review), codifying the delegation and review policy previously carried only in the D3B execution charter: recruit every delegated worker to a written capability profile; keep exactly one sole-writer coordinator; forbid implementation self-approval; hold the domain and assurance reviewers strictly read-only until the tree is frozen and require each to bind its disposition to an exact candidate commit/tree/base SHA; scale reviewer depth with risk (two independent reviewers for code, contracts and finance/KPI-touching work, one for documentation); mandate the writer-lease state machine (`READ_ONLY` -> SHA-bound lease -> preflight -> one bounded allowlisted patch -> diff and focused verification -> verified durable checkpoint -> `WAIT_FOR_REVIEW`, with any interruption or drift revoking continuity and requiring a fresh lease); and fix the worker ingress order, in which every prior assistant, handover or memory statement is a claim to verify rather than an authority. The ruleset is now 74 active v3.0 rules; the CSV diff is append-only (+1/-0) and no executable code or test pinned the previous count or digest.
- `docs/dutchbay-epc-model-brief.md`: a dated orientation brief for the repository — what the
  model is, how the tree is laid out, how it is run and tested, the GWTF conventions a
  contributor has to follow, what was in flight on 2026-09-21, and the standing maintenance
  chores with the cadence the project owner set.
- The brief is explicitly a snapshot rather than normative text: every count carries the command
  that produced it, and the header states that `go_with_the_flow_rules_v3_0_clean.csv` and
  `AGENTS.md` win wherever the brief disagrees. Its filename sits outside every handover family
  `scripts/list_session_handover_records.py` recognises, so it cannot enter the `PERSIST-01`
  chain.
- It records two traps that are silent when hit: the remote container clones shallow, so the
  handover resolver fails closed until `git fetch --unshallow` has run, and the repository
  ruleset rejects a merge once the branch is behind `main`, so batches serialize one CI cycle
  at a time.
- Financial impact: none. Documentation only; no engine, scenario, configuration or test
  behaviour is touched.
Recorded the #1141 audit-control erratum closure, current open-item state and
the low-disk boundary for the next governed worktree.
Add session handover successor 8 after protected P03 delivery, preserving the OPEN/HOLD
boundary and correcting the next-step order: P04/P05 execution remains dependency-blocked
until genuinely independent P01/P02/P03 decisions are hash-bound.
- **Session handover for 2026-08-23/24** — `docs/SESSION_HANDOVER_2026-08-24.md`, the PERSIST-01
  durable record for the governance/corpus session that added `VERIFY-01`, amended `TEST-01`,
  and opened the agentic-delivery corpus strand. Records the unchanged canon, the new
  `PR Receipts` gate a successor will hit immediately, the formatter and worktree traps this
  session paid for, and the four open issues. `AGENTS.md` now points at it.
Document the verified post-merge worktree, branch, issue and operational-hold cleanup state for the #1110 programme.
- Add a fail-closed next-session bootstrap and final post-cleanup PERSIST-01 handover.
- Record the protected #1191 delivery, the post-merge synchronization state and the corrected `AGENTS.md` bootstrap pointer in a PERSIST-01 successor.
- Record the local governed session in a PERSIST-01 successor: the Dolphin 3B-0 recovery from an uncommitted worktree to a green pull request with full gate receipts, the loss of its independent review chain declared rather than omitted, the five-condition Dolphin 3A worktree and branch retirement, the MERGE-01 scope finding on the two behind-and-red dependabot pull requests, and the blocked external memory write that leaves a withdrawn merge freeze pinned in the operator's global memory.
- Record the remote-session close-out in a PERSIST-01 successor: six protected merges, the MERGE-01 standing authorization, the Dolphin 3B/3C naming reconciliation, the D3B execution charter ingress and its verification receipts, and an executable bootstrap for resuming in the governed local environment.
Added `app/reports/tender_gap_dossier_emit.py` and its template — a vendor-neutral presentation
surface that renders a tender evidence gap register as a query pack a bidder can send to an OEM.
Follows the #884 grid-screening idiom: frozen dataclasses, a pure builder, a standalone Jinja2
template, un-suppressible caveats, and surfaced provenance (per-source SHA-256 and extraction
route) plus a verification-discipline statement. The module hard-codes no tender, OEM, bidder or
finding — the register is supplied by the caller and the bidder is referred to by the neutral
role label "Bidder", so one pack serves any bidding entity. Malformed registers fail loud.
- **`VERIFY-01` (GWTF rule 72, new *Verification* category)** — a claimed check without a
  receipt is not a check. Verification claims carry the command and its result; a check that
  was **not** run is declared as `not run — <reason>` rather than left silent. The rule
  generalises `TEST-03`/`TEST-04`/`TEST-05` and the audit reproduction registers and carries
  an explicit yield clause: where it appears to conflict with any of them, the *specific*
  rule wins, keeping `TEST-05` undiluted.
- **`PR Receipts` CI check** — `.github/workflows/pr-receipts.yml` +
  `scripts/ci/check_pr_receipts.py` fail a pull request whose receipts table is absent,
  empty, or carries a silent Result cell; a declared `not run — <reason>` passes and bot
  authors are exempt. The pull-request body is passed through the environment, never
  interpolated into `run:`, and that is pinned by test. Promoting the job to a *required*
  status check is a repository-ruleset setting and remains an owner decision.
Added `scripts/verify_deployment.py` — verifies a running deployment from outside using only its
public health surface, so confirming what an instance actually has installed no longer requires
`flyctl` access to the machine. Checks liveness and contract version, that runtime-critical
config is present, and that every optional extra the image installs is present, satisfies its
declared pin and (with `--deep`) actually imports. Exits non-zero on failure so it works as a
post-deploy CI gate, and emits `--json` for machine consumption.

### Changed
- Pair both CAPEX-case financial-KPI fixtures with tariff and operating-cost responsiveness guards plus a frozen-output negative control.
- Pair the Kalpitiya 5 US-cent pinned financial oracle with economic-driver responsiveness and frozen-output negative controls.
- Pair the lender-case financial-KPI fixture with a tariff responsiveness guard and a frozen-output negative control, so pinned values cannot pass by being returned without computation.
- Pair the Mullikulam financial-KPI fixture with tariff and operating-cost responsiveness guards plus frozen and non-finite output negative controls.
- **`markitdown` 0.1.6 → 0.1.7 and `pymupdf` 1.28.0 → 1.28.2 — ingestion surface re-cleared;
  `magika` held, upstream-blocked** (#1167) — both are frozen by name in `constraints.txt` as
  document-ingestion reproducibility surfaces held "until a dedicated upgrade dolphin revalidates
  conversion, extraction, rendering, hooks, audit, and the suite", so this is a migration dolphin
  rather than the bot chore #1064 proposed. As with #1168, the freeze turned out to be enforced in
  **three** places — `constraints.txt`, `requirements.txt`, and hardcoded `version()` assertions in
  `tests/integration/test_ingestion_tooling.py` — and the third fired first, catching the install
  before the pins were updated. `pyproject.toml`'s ranges (`markitdown[pdf]>=0.1.6,<0.2`,
  `pymupdf>=1.28,<1.29`) already admit both targets and are unchanged. Re-clearance exercised the
  three surfaces the freeze names on one generated PDF: conversion through `MarkItDown().convert()`,
  extraction through `pdfplumber.extract_text()`, and rendering through `pymupdf.get_pixmap()`.
  **`magika` stays at 0.6.3**: every published markitdown release, 0.1.2 through the current latest
  0.1.7, pins `magika~=0.6.1`, so magika 1.x cannot enter the lock at any markitdown version — the
  half of #1064 that was never mergeable. It is now blocked at source by a Dependabot ceiling rule.
- **`hiredis` 3.4.0 → 3.4.1 — the jobs surface re-cleared, not just re-pinned** (#1168) —
  `hiredis` is frozen by name in `constraints.txt` as part of the report/jobs closure
  "cleared together under Python 3.12", so lifting it is a migration dolphin rather than a
  bot chore. The freeze is enforced in **three** places, not the two the issue anticipated:
  `constraints.txt`, `requirements.txt`, and a hardcoded `version("hiredis") == "3.4.0"`
  assertion in `tests/integration/test_report_jobs_tooling.py` — which is what caught the
  install before the pins were updated. All three now agree. Re-clearance exercised the
  surface the freeze names rather than asserting it: the async job store, worker, backend
  gate and analysis router all pass against a live Redis, and a real round-trip confirms
  `_HiredisParser` is the parser actually serving the connection, so the accelerated C path
  is genuinely in use rather than silently falling back to pure Python. `redis==5.3.1` still
  satisfies arq's `redis[hiredis]<6,>=4.2.0` ceiling and the pinned transitive closure does
  not move — the resolver plan is `hiredis-3.4.1` alone.
- **The corpus manifest guard now covers every corpus area, not one hard-coded path** —
  `tests/lint/test_nso_corpus_manifest_integrity.py`. Every path in it named
  `docs/source_materials/nso_bess_250mw_2026`, so the *next* corpus area would have landed
  covered by nothing at all: the exact condition that let manifest defects reach `main` six
  times, reproduced one directory across. A **corpus area** is now derived from the tree —
  any immediate child of `docs/source_materials` holding tracked files — and both directions
  of the gate, the parent pins and the classification completeness check run per area.
- **An area with no manifest is a finding, not a skip.** Discovery reads `git ls-files`, so an
  area with no `MANIFEST.sha256` has nothing to disagree with and every other check would pass
  it in silence. `test_every_corpus_area_has_a_parent_manifest` fails on it by name and says
  how to write one. What stays **declared** is the one thing that must not be inferred: whether
  a nested manifest's subject lives in this repository or outside it.
- **Each guard now ships the negative control that proves it fires**, per `VERIFY-01` clause 5.
  The checks are helpers returning what they found; each has a paired `test_negative_control_*`
  that builds a small valid corpus in a throwaway git repository, asserts the helper reports
  nothing, introduces exactly one defect, and asserts the same helper the live tests call
  reports it. `test_every_guard_has_a_negative_control` fails if a guard is ever added without
  one, if a control no guard claims is left behind, or if the mapping names something that no
  longer exists. No count is stated here on purpose: the first draft of this entry claimed six
  controls for eight guards and three guards had none, so `GUARD_CONTROLS` is the mapping and
  the test is the count. A guard whose two halves fail independently carries one control per
  half.
- **The declaration tables are now forced complete, not trusted.** Nested-manifest
  classification was already forced; the single-source handling note and the restricted-clause
  check were keyed by hand-maintained tables that nothing checked, so a new corpus area's
  manifests were gated in both directions while its handling note was gated by nothing, silently.
  Both tables are now checked against the tree: a `HANDLING NOTE` or a verbatim quotation block
  that no entry claims fails by name. Two independent reviewers found this gap; one built the
  next corpus area with its anchor unregistered, stripped every citation and added a sixth
  restated copy of the handling statement, and the suite stayed green.
- **A restricted clause could reach a public CI log through a failing assertion.** `addopts`
  carries `--showlocals`, which prints every frame local on a failing stack into GitHub Actions,
  and this repository's logs are public. The module reasoned about that for the span search and
  stopped one function short: a reviewer forced the assertion and measured three of four clause
  lines printed, against a docstring claiming the text never left. The parse now returns its
  defects from a frame that has been popped before anything raises, failures name line numbers
  and never quote the line, and the clause guards drop their own frames. Verified with a
  synthetic sentinel: zero occurrences in a forced failure.
- **The module keeps its `nso` filename deliberately.** Four things name it: the `fastlane` job
  invokes it by literal path, `AGENTS.md` cites it by path, the offers manifest cites it by
  filename — so a rename would also mean editing a nested manifest and refreshing the parent pin
  in the same commit — and two `RECRUIT-01` review records discuss it by path. Those two records
  are **both REJECT** and both bind only to the superseded `3e4b79f`; they are bindings to break,
  not endorsement. An earlier draft of this entry called them "accepted", which was false.
- **A second corpus area would have switched off the first area's clause guard, silently.**
  The restricted-clause registry was keyed by the quotation heading — a section number and a
  clause name that every offers manifest carries, which is boilerplate and not an identifier.
  A second area quoting its own clause 6 under the same heading evicted the first entry, and
  the tree scan meant to catch an unregistered quotation was keyed the same way and collapsed
  with it, so the two cancelled out and alphabetical order decided which area kept its guard.
  Both are now keyed by `(heading, manifest)`, the pair that is actually unique, and the check
  reports every occurrence rather than one per identifier. The guard this would have dropped is
  the one that already caught a confidentiality leak into a public Actions log.
- **Discovery could be defeated by not being a directory.** An area is the first path segment
  below `docs/source_materials`, so a tracked entry with no segment beneath it belonged to no
  area and was checked, and reported, by nothing. Three shapes land that way and all three are
  plausible in an evidence corpus: a loose file at the root, an area held as a **symlink**, and
  an area vendored as a **submodule** — the last two being the obvious shapes for material held
  elsewhere, which is what this corpus is for. `_loose_entries` now names all three and
  distinguishes them by index mode.
- **The clause guard's search half had never been observed to fire.** Its control covered
  reading the spans out of the manifest and said nothing about whether the search then finds a
  copy; narrowing its pathspec to the manifest alone left it unable to detect a duplicate
  anywhere while every test in the module stayed green. The search is now a separate helper
  with its own control that plants a span in two tracked files and requires both to come back.
  Its `git grep` also passes `-z`, so a path with a space or a non-ASCII character is returned
  unquoted instead of C-escaped, which would have made the home-path comparison fail to match.
- **`AGENTS.md` session continuity is resolver-only** — the gateway no longer contains a
  concrete record token, glob, illustration, or duplicate Markdown interpretation. It tells
  the reader to execute the resolver and follow the first record's own declaration. A simple
  structural test prevents either supported family prefix from returning to that section.
  Hostile temporary-repository tests prove that
  correcting an older record does not outrank a newer successor and that shallow history,
  backdated descendants, incomparable histories, ambiguous latest timestamps, repeated
  family entries, and any matching path difference across HEAD, index and worktree stop
  resolution, including ignored files. File lineage is dated when it first enters a
  supported handover family, while later renames within that family retain the entry date.
  Git path inventories, followed-commit metadata and per-commit changes use NUL framing;
  unsafe near-family names fail before history interpretation.
  The display-safe suffix grammar is explicit, and the model product owner must optimize
  and review the resolver before runtime exceeds 60 seconds or the corpus reaches 100 records.
- **Web sessions now provision FULLY and automatically** — `.claude/settings.json` gains an
  `env` block setting `DUTCHBAY_EXTRAS=dev,feasibility,jobs,solar,pareto`, which the harness
  injects before the SessionStart hook runs, so grid, micro-siting, redis, solar and pareto
  are present with no flag to remember and `redis-server` starts on :6379.
  The hook's own fallback is now the **same full set** rather than a bare `dev`: relying on
  the env alone would leave a silently under-provisioned session if injection ever failed,
  and that fails LATE (a missing import halfway through a run) instead of loudly at start.
  `DUTCHBAY_EXTRAS=dev` still selects the fast tests-and-linters path explicitly. All three
  paths verified — env-supplied, fallback, and explicit-fast.
  Cost of the full default is roughly a gigabyte (JAX/numba/openmdao via TopFarm) and a few
  minutes at session start, paid deliberately: this repo's work needs grid, micro-siting and
  the job path far more often than a fast start, and a half-provisioned environment is the
  more expensive failure. CI is unaffected — the hook is remote-session-only.
Removed the post-merge `push: main` duplication from the Test Suite and docker-build workflows,
and reduced the full-suite backstop from nightly to weekly. The ruleset enforces
`strict_required_status_checks_policy`, so a PR validates a tree byte-identical to the one that
lands and the post-merge re-run tested nothing new. Post-merge health on main is still covered by
`CI - v14 fastlane` and `Regression Smoke` (~5 minutes combined, against ~63 for the full suite).
All three required checks — `Test Summary`, `fastlane`, `smoke` — still run on every PR.
Rebuilt the DBPL stylesheet against the benchmark study. Table rules now follow **Vignelli over
Tufte** — a graded 2 pt / 1 pt / 0.5 pt hierarchy with type hanging from the rule above — and row
shading follows **Urban over Tufte**, adopted deliberately because row-tracking across a wide
covenant table matters more than data-ink ratio. Table note blocks follow the **ADB** order
verbatim (abbreviations → notes → footnotes → sources, 9 pt, immediately below the table), with
superscript lowercase footnote indicators and the ADB **Key Symbols** set so "not available" and
"zero" can never render identically. Adds a **Lazard landscape** page for tables portrait cannot
carry — a page size, not a second design. Measure is capped at 66 characters for prose only.
- Resolve all five Dolphin 3C result-facade design questions against DBAY-FRC-001, the Dolphin 2 validator and the v14 gateway, and record the evidence in the charter; four were mis-posed, and the research surfaced a new hazard — the gateway's default path silently discards non-numeric KPIs before any facade can observe them.
- **F2/F3 DSCR contract:** `plan_debt.dscr_series` now spans the full debt
  timeline; `dscr_periods` associates each period with its operating year and
  folded per-year covenant coverage. The raw alias and compact ScenarioResult
  series remain compatible. Missing or invalid published labels fail loudly.
  Headline DSCR preserves both the operating-period minimum and the per-year
  fold. Covenant breach years/counts and status can change; the CEB capacity-charge
  case now reports FAIL after recognizing its year-one folded breach. Model
  version 15.5.0 records this public-contract and covenant-reporting change.
  No canon rebaseline, release, or existing HOLD is authorized by this change.
- **New session handover record for 2026-08-20** — `docs/SESSION_HANDOVER_2026-08-20.md`
  succeeds the 2026-08-17/18 record. It corrects the stale "66 active rules" count to 70,
  points bootstrap at `AGENTS.md` rather than restating it, and records the container
  environment receipt (`selection_source: portable_fallback`) against the new shared-venv
  contract.
- Replace the blanket "NO LICENSE IS GRANTED" proprietary licence with a proprietary licence carrying an explicit **evaluation and audit grant**. The previous text barred "evaluation use" on a public repository, which made the independent verification that DOC-03 (lender-DD-grade documentation) and VERIFY-01 (evidence over assertion) both depend on a breach of the licence's own terms. The Software stays proprietary and all commercial rights are reserved: production use, redistribution, derivative works, and competing products still require a separate written licence. What is now permitted is reading, running, testing, locally modifying for evaluation, and — critically — publishing findings, including criticism, since an evaluation grant that forbids stating what was found cannot serve an audit purpose. Also declares the licence in `pyproject.toml` so packaging metadata and repository scanners stop reporting it as unknown, and drops a hardcoded, already-stale version number from the README licence section in favour of the `VERSION` single source of truth.
- Advance the governed MarkItDown ingestion toolchain to 0.1.8 and keep its
  executable version contract aligned with the pinned runtime.
Reconciled `R18` and `R21` with the convention `main` actually follows, and retracted a false
enforcement claim in `REFACTOR-03`. Remediates audit pointer `RS-F4`, which names both rows as
enforcement-drift.
`R18` now sanctions the eleven-type Conventional Commits set (as enumerated by commitlint
`config-conventional`), records `deploy` as unsanctioned, makes scope *expected* with an explicit
carve-out for cross-cutting changes and `REFACTOR-03` Dolphin Strategy commits, and restates its
test-status clause as a `VERIFY-01` receipt.
**No cell this rule touches carries a frozen figure.** `R18` drifted because it pinned one example
commit; a pinned percentage decays identically. Two review rounds were needed to get this right: the
first draft froze five fresh measurements into normative text, one of them overstated ~15x and
self-contradicting; the second removed three of four and left a stale commit count in the description.
Conformance is **computed** by `tests/lint/test_commit_message_conformance.py`, measured against
`origin/main` rather than the current branch, so its verdict describes shared history and not whichever
branch a runner stands on. Its binding to `R18`'s type list is a set comparison in both directions —
substring presence bound nothing, since `ci` matches inside "explicit" — and that binding runs
everywhere including CI, because it reads the CSV rather than git history. Only the measurement itself
needs full history and skips without it.
**No scope floor is gated.** An earlier draft asserted one, which was a category error: `R18` makes
scope *expected*, not required, and explicitly sanctions unscoped commits. That floor was also authored
at exactly the observed value, 170/200 with zero headroom, and would have failed on the next sanctioned
unscoped commit — on a check that `R21` makes mandatory before every push.
`R21` step (5) now requires the narrowest meaningful check before each commit and the full suite before
pushing. No test-count figure is pinned; the one first drafted had been lifted from a stale workflow
comment and was wrong by ~1.7x.
`REFACTOR-03` enforcement claimed a pre-commit hook that warns on `refactor:` commits touching more than
one file. No such hook exists or ever did. Left unamended, the CSV would have asserted both that this
repository has no commit-message linter and that it has one.
Rule count unchanged at 74; no row added, removed or reordered. 19 negative controls, each verified to
fire from its own assertion.
- Amend GWTF `RECRUIT-01` with a **base fast-forward carve-out**. As originally written the rule was categorical — acceptance never transfers to another commit, tree or base — which meant that in a repository requiring up-to-date branches, merging any pull request invalidated every disposition on every other open pull request. That was demonstrated on F-6: a change confined to `analytics/grid/` screening code, with no import path in either direction to the debt engine, lapsed two independent dispositions and cost two reviewer round-trips. The carve-out permits a disposition to be carried across a base fast-forward **only** on three mandatory, recorded proofs: blob-hash identity for every reviewed file (an empty `git diff` is explicitly not sufficient), bidirectional import isolation between the delta's modules and the reviewed modules, and the complete reviewed-to-updated diff shown in full. Absent or failing any of the three, the disposition lapses and a fresh SHA-bound disposition is required. A reviewer's or coordinator's judgement that a delta "cannot matter" is never a substitute for the proof. The carve-out covers a base fast-forward only; any change to the candidate's own tree still requires fresh review with no exception. Ruleset stays at 74 active v3.0 rules; the CSV diff is a single amended row.
- Refactor GWTF `RECRUIT-01` into a repository-wide pointer for every relevant future task and four canonical operational modules covering capability/risk classification, writer leases and recovery, independent exact-object review/attestation, and capacity-aware staged delegation/ingress; pin the global scope and module controls through the repository gateway and focused policy tests.
- **`TEST-01` gains an independent-oracle clause** — a pin proves only that a number has not
  changed, never that it is still being *derived*, so a pinned-constant oracle must be paired
  with a responsiveness guard, and finance-material code must answer to an oracle that did
  not originate in the same change that introduced it (a pre-existing test, an external
  benchmark, a closed-form check, an independent implementation, or a property/invariant). A
  change whose only evidence is tests written alongside it is unverified, however green. The
  clause is echoed in `AGENTS.md` under "Financial-model changes" and both surfaces are
  pinned by `tests/lint/test_gwtf_canonical_source.py` so they cannot separate silently.
Bound ordinary full-suite Monte Carlo model evaluations to 200 and route larger scale/performance tests through an explicit, separately labelled stochastic qualification target. This changes test-harness execution only; production Monte Carlo defaults and financial outputs are unchanged.
Separate report/API transport contracts from live supplemental-sensitivity and PDF-backend qualification tests, preserving one ordinary live finance-to-report HTTP path while preventing response-only tests from rerunning the full report compute stack.
Upgrade the governed typed-surface pair to pandas-stubs 2.3.3.260113 and requests 2.34.2 after resolver, mypy, security, and regression validation.
- **`VERIFY-01` is safe to promote to a required status check, and honest about what it
  proves** — two changes ahead of the #1139 ruleset decision. (1) The job name
  `Verification receipts (VERIFY-01)` is now pinned by
  `tests/lint/test_pr_receipts_policy.py`. A branch ruleset matches a required check by the
  job's rendered name, stored as a plain string; nothing asserted that string, so renaming
  the job would have made the required check stop reporting and blocked **every** merge to
  `main` until an admin edited the ruleset — silent at review time, discovered in
  production. The pin also asserts the workflow name (`PR Receipts`) is *not* that string,
  since requiring the workflow name matches nothing and enforces nothing, silently.
  (2) The gate's real limit is now stated where contributors meet it — the rule text, the
  workflow header and the PR template all record that it checks whether a Result cell
  **says** something, not whether it is **true**. A table of plausible but stale numbers
  passes; green means "nothing was left silent", never "the checks were verified". This is
  not a hypothetical: #1128 passed the gate carrying two figures measured before its own
  merge. Disclosure is what the gate buys, and silence is the failure that cannot be caught
  downstream.
- **`VERIFY-01` fails closed — PR Receipts is a required status check** (#1139) — the rule
  text, the workflow header and `docs/AGENTIC_DELIVERY_PRACTICE.md` §5.6 all previously
  recorded the promotion as an outstanding owner decision, and all three now record that it
  is done: a pull request without receipts cannot merge to `main`. `VERIFY-01` therefore has
  the same fail-closed character as `TEST-05` rather than being enforced by a visible failing
  check plus review. The ruleset matches the job's rendered name, pinned by
  `tests/lint/test_pr_receipts_policy.py`, so a rename cannot silently stop the check
  reporting and block every merge. Bot authors are exempted inside the checker rather than by
  a job-level condition, so the job still reports and dependency bumps are unaffected. The
  limit is unchanged and still stated: the gate checks that a Result cell *says* something,
  never that it is *true*.
- **Changelog fragments can be folded in deterministic batches.**
  ``scripts/compile_changelog.py --batch-size=N`` consumes a sorted suffix so
  repeated batches produce the same entry order as a single full compilation;
  invalid and ambiguous option combinations now fail loudly.
- **F2/F3 debt and covenant contract (15.5.0).** `plan_debt.dscr_series` is
  positional and `dscr_periods` publishes explicit operating-year labels and per-year
  folded coverage. Covenant breach years use those labels and folded coverage;
  malformed labels fail loudly. Headline `min_dscr` retains both the operating-period
  minimum and `dscr_by_year` fold. This changes covenant reporting and the public
  series shape; it does not authorize a canon rebaseline or a release. The deprecated
  raw alias and compact `ScenarioResult.dscr_series` remain compatible.

### Fixed
- Bind path-backed synthetic QSTS generation and export-cap inputs to the same
  manifest-verified package identity used at runtime. Reject substituted config or caller
  overrides before solving or accounting while retaining the synthetic, noncanonical,
  finance-disabled evidence boundary.
- Stop two ordinary-suite controls for `scripts/prove_1110_candidate_codespace.sh` from
  racing on the machine-global `/tmp/dutchbay-1110-candidate-codespace.lock`. One test
  reaches `mkdir -- "$CREATE_LOCK"` and legitimately holds the lock while the other
  asserts it is absent, so under `-n auto` the observer failed for a reason unrelated to
  the code under test. Both now drive a copy of the control bound to a per-test lock,
  keeping every behavioural assertion exact and removing the shared path from the suite.
- Replace the #1110 Codespaces sandbox's failing create-time SSH Feature with a
  repository-owned, digest-pinned Docker build that installs the required SSH
  transport from Debian-only sources, attests its package/configuration
  identity and runtime-generated host public keys, enforces the effective SSH
  policy, starts transport before the Codespaces post-create lifecycle, and
  distinguishes inherited base-image Feature metadata from an empty
  repository-configured Feature surface. Create the disposable environment
  without eager SSH status, enforce a monotonic five-minute transport watchdog,
  and carry its immutable name into the private-ingress control.
- Restore the governed #1110 Codespaces SSH transport through the digest-locked
  official Dev Container SSH feature, retain the repository-owned serialized
  hardening/recovery control, distinguish hosted emulation from real-Codespaces
  provenance, and surface an exact-SHA, authenticated, attested real-Codespaces
  candidate lifecycle as a reviewer-controlled pre-merge prerequisite.
Recorded an additive audit-pack erratum for stale fixed GWTF rule-count
instructions while preserving the dated control record and architecture pointer.
- **Dependabot ignore rules now cover transitive-consumer ceilings, not just declared majors** —
  four weekly PRs (#1064, #1066, #1067, #1068/#1166) were opened, went red, and sat for a week
  because each crossed a ceiling declared by a package *other* than the one being bumped. The
  existing rules were major-only, and three of the four breaches were **minor** bumps, so nothing
  could have caught them. Now encoded, each with the specifier that sets it: `magika` capped
  `~=0.6.1` by markitdown (every release 0.1.2–0.1.7), `openmdao` capped `==3.39.*` by topfarm,
  `numpy` capped `<2.5` by pandapower — the existing major-only numpy rule is extended to minors —
  `websockets` capped `<17` and `starlette` capped `<2`, both by streamlit. Blocking level is set
  per specifier rather than uniformly: `magika`, `openmdao` and `numpy` break at minor, while
  `websockets` and `starlette` remain free to take minors inside their ceilings. Verified against
  all four historical bumps plus six controls — every real breach blocked, every safe bump still
  permitted. Also corrects the `pandapower` rationale, which still described the retired
  `==3.3.0` / `scipy==1.17.1` state; the lock carries 3.5.4 against scipy 1.18.1, and it is
  pandapower's `numpy<2.5` that blocks #1169.
Upgrade scipy-stubs from 1.18.0.1 to 1.18.1.0 and read the named KS-test
`pvalue` field in both Weibull diagnostics. This preserves the existing SciPy
1.18.1 calls and numerical outputs while keeping the strict mypy gate compatible
with the new stubs. No runtime dependency, financial formula or scenario changes.
- **DBPL tables survive page breaks under PDF/UA** — WeasyPrint's PDF/UA tag builder raised
  `ValueError: Table wrapper without a table` whenever a captioned table straddled a page boundary
  (a caption-only wrapper fragment was left on the previous page with no rows), so any DBPL document
  with a page-spanning table failed to render — and the print core fails loud, so there was no
  fallback. Every table (document control, revision history and each section table) is now wrapped in
  a `.dbpl-keep` block with `break-inside: avoid`, which WeasyPrint honours on that real block box
  where it ignores the same rule on the anonymous table-wrapper box, moving the table and its caption
  to the next page as a unit. A table taller than a page still splits normally, which the tag builder
  handles correctly. Regression-guarded in `tests/app/test_dbpl.py` and documented in
  `docs/dbpl_styleguide.md`.
- Check downloaded shard coverage files against the workflow-level `TOTAL_SHARDS`
  before combining them. Missing or unexpected counts and invalid shard configuration
  fail without reporting a misleading coverage percentage. Complete inputs still enforce
  the existing 95% floor. The literal shard matrix is checked against `TOTAL_SHARDS`.
  Test Summary distinguishes a gate that did not reach the floor from a floor/reporting
  failure. A cancelled test matrix is reported by the earlier Test gate; successful tests
  with missing artifacts reach the coverage diagnosis. File presence alone does not prove
  test completion, so the existing test-result gate remains necessary.
  Policy tests execute the actual workflow scripts, including incomplete inputs, complete
  coverage above/below 95%, and summary failures; deliberate workflow mutations must fail.
- Derive the NSO 250 MW LTL scenario capex from a sourced equipment price instead of an
  assumed all-in figure. The generator previously hard-coded USD 78/95/125 per kWh and
  inverted the stack to produce the "equipment USD 63.50/kWh CIF" its own file headers
  quoted as provenance, and claimed the base supported "roughly a 15% equity return" when
  the same derivation puts USD 95/kWh at about 9.7%. Equipment is now the input, taken from
  the OEM offers held in the private corpus and restated onto the contracted-capacity
  denominator the scenarios use. Adds a fourth `bidimplied` variant carrying the capex the
  winning bids can support, so the bid-implied ceiling sits alongside the quoted prices.
- Stop deducting SSCL from NSO 250 MW scenario revenue. ESA Volume III Article 5(o) adds
  "any applicable Value Added Tax or similar Sales Taxes" to payments, and the Section 4
  bid form quotes the Capacity Charge Rate excluding VAT with SSCL as a separate line on
  top, so the levy is recovered from the offtaker rather than borne by the project.
- State the NSO 250 MW import-levy position explicitly with a `taxes_indirect` block. The
  block was absent, which `finance.import_levies` treats as every line zero — silently the
  most favourable tax corner available. Bonded Warehousing relief is now asserted on three
  variants and withheld on `stress`, matching RFP Clarifications cl. 8/13/47/48, under
  which the relief is real but conditional and the bidder's own responsibility to obtain.
- Erratum, recorded rather than rewritten: the squashed commit `4affe66c` (#1241) asserts "Both
  RECRUIT-01 reviewers returned ACCEPT WITH AMENDMENTS on a4257a0, with no blocking defect" and
  "Verified by both reviewers independently", but #1241 carries **zero** reviews on GitHub and no
  reviewer payload among its two comments, and its own pull-request body states that the change
  did not receive independent RECRUIT-01 review because the attempts terminated early. The merge
  itself was authorised — the project owner waived review on #1241 explicitly — so what is wrong
  is the durable record, not the delivery. History on a protected branch is not rewritten to
  correct it; this entry is the correction. Nothing in the tree, no engine, scenario,
  configuration, test or KPI is touched by this change.
- Range-validate the four KPI-moving AEP-summary config knobs at config consumption
  (`resource.uncertainty.p50_haircut_pct`, `correlation`, `life_years` and the
  `resource.power_curve` air-density pair), so each fails loud instead of being applied
  out of band, silently clamped, or silently skipped. A negative `p50_haircut_pct`
  previously inflated the bankable P50 by 12.2%, an out-of-range `correlation` was clamped
  to rho=1.0 while the summary echoed the raw value into provenance, and a half-declared
  density pair skipped the IEC 61400-12-1 correction for a +4.33% headline move. The
  summary's reported `uncertainty` block is now by construction the values the maths used.
  Every committed scenario regenerates unchanged.
- Correct the AEP headline figure named in the wind drift-detection docstrings. Both
  VALIDATE-mode checkers (`wind_resource/weibull_fit.py`, `wind_resource/arco_assessment.py`)
  described 483.6 GWh as "the auditable headline" and the Monte-Carlo AEP note called
  402.6 GWh "the canonical"; both were retired by the ERA5 re-baseline, and the committed
  headline is the bankable net P50 464.3 GWh. Calibrating an acceptable drift against a
  superseded baseline inverts the purpose of the modules that detect drift. Also adds the
  missing `synthetic_mcp_measurement.py` row to `docs/MODULE_REFERENCE.md`, the only one of
  the 17 `wind_resource/` modules that was undocumented, with a guard so a module can no
  longer go undescribed unnoticed. Docs-only; no behaviour change.
- Rewrite `wind_resource/README.md`, which had described the package as it stood in
  December 2025: four of its seventeen modules listed as `(TODO)` after nine months of
  production use, a "Quick Start (Planned)" section, and a "Key Validated Results" table
  presenting the retired 15 x EN-171/6.5 case (318.1 GWh P50 / 286.3 P75) as the lender base
  case with its monthly profile and revenue projections. The committed case is 15 x IEA-10MW
  at 464.3 GWh bankable P50. The replacement points rather than repeats: it maps the lender
  path against the diagnostic path and the validate-only side branches, gives the real CLI
  and extras, and cites the one authoritative location for every number instead of copying
  any of them.
- **Typed QSTS feeder provenance and canonical-finance refusal (#923-A).** An existing
  `feeder_model_path` is no longer treated as proof of a real feeder. Every enabled
  path-backed QSTS declares `input_kind` as a utility/site model, synthetic placeholder, or
  test fixture; the shared `CurtailmentShareResult` carries generated/observed/site and
  canonical-finance eligibility flags. Synthetic/test feeders may execute advisory solver
  diagnostics, but the finance seam fails loudly if one is presented for canonical KPI
  movement. The committed lender case remains default-off and its canon is unchanged.
- **`BANKABLE_MIN_CONCURRENT` no longer claims bankability at a third of the required
  campaign (#961)** — the ~4-month (2880-sample) constant was named for bankability while
  its own docstring conceded that a bankable campaign needs at least 12 months, so the name
  overclaimed against MEASNET v3.1 / IEC 61400-15-1:2025 by a factor of three. It is now
  `LENDER_DISCLOSURE_MIN_CONCURRENT` — the floor below which an estimate must not be shown
  to a lender at all — with the deprecated name kept as an alias. The real standard is now
  a named constant, `IEC_BANKABLE_MIN_CONCURRENT = 8760`. `MCPResult` gained
  `campaign_adequacy` and `concurrent_shortfall_to_iec_bankable`, so a campaign that clears
  the disclosure floor but falls short of the standards says so on the result and in
  `as_dict()` instead of passing silently. Gate behaviour is unchanged.
- **Retracted a fabricated met-mast provenance claim from the lender-facing scenario set
  (#961)** — ten tracked files asserted
  `data_confidence: "Medium (5-year ERA5 validated against 1-year met mast)"`, describing a
  one-year on-site measurement campaign that has never existed, and
  `docs/WIND_AEP_CHAIN_OF_CUSTODY.md` quoted that string back as corroborating evidence in a
  lender-DD register. All ten now record the true screening-grade / pre-measurement basis: no
  on-site met mast or IEC-accepted LiDAR/SoDAR, and the MCP long-term correction present in
  `wind_resource/mcp.py` but unwired. The register's red flag R5 is corrected — it had cited
  "no MCP module" as evidence, which was false in the opposite direction — and regraded
  Medium to High to match the `high` severity `config/report_defaults.yaml` already assigns
  the same Resource risk. No numeric value changed anywhere; the canonical KPIs are unmoved.
Corrected two false statements about `math.fsum` that landed with A1/A2 in #1231, and pinned the
summation contract they were describing.
`changelog.d/a2-subannual-operating-rows.added.md` claimed that replacing `math.fsum` with the
builtin `sum` in `finance.period_grid_v14.aggregate_flows_to_annual` moves the seasonal
reconciliation distribution from 510/30 to 509/31. That figure is false on the runtime this
repository pins. Measured on Python 3.12.3 with the pinned dependency set, the distribution is
510/30 under both, and the even profile is 540/540 under both: it does not move at all. CPython 3.12
uses compensated summation for floats in the builtin, which is the cause. The 509/31 shift is a
Python 3.11 measurement, and `requirements.txt` cannot be installed on 3.11 at all, because
`scipy==1.18.1` requires `>=3.12`.
The same function's inline comment asserted two things that are also false: that A2's allocator
computes each year's closing residual against `aggregate_flows_to_annual`, and that a left-to-right
sum made the two disagree by one ULP on the live lendercase. The allocator does not call that
function; `finance.subannual_rows_v14.allocate_flow` sums its own parts with `math.fsum` directly.
Both sentences are withdrawn in place rather than deleted, and the surviving claim -- that `fsum` is
exactly rounded, so the aggregate does not depend on summation order -- is the one the code actually
earns.
A consequence of the first correction is that the `math.fsum` call was pinned by no test on the
runtime CI uses: reverting it to the builtin leaves all 1440 tests in `tests/finance` passing. Two
contract tests now pin the promise rather than the call. One asserts the aggregate equals the
correctly rounded sum of each year, computed independently with `fractions.Fraction`, and the other
asserts that every permutation of a year's periods aggregates to a bit-identical float. Both fail
when the implementation is replaced by a naive accumulation loop and neither fails when it is
replaced by the 3.12 builtin, which is stated in the tests themselves as the limitation it is.
No financial behaviour changes: no committed scenario sets `cashflow.resolution`, the annual engine
is untouched, and the canonical lender KPI vector is unchanged. Confers no grade, release, audit,
lender or Board authority.
- Stop changelog fragments smuggling markdown headings into `CHANGELOG.md`, and reject them at
  the boundary rather than repairing them. `fold` splices every non-blank fragment line into
  `[Unreleased]` verbatim, so a heading in a fragment became a heading in the compiled changelog.
  Eight pending fragments carried eleven of them: four `# Added`, one `### Added`, and three pairs
  of `## Fixed` plus `## Financial impact` in the `python312-*` fragments. All eleven are removed;
  the `Financial impact` prose is kept as a bullet, and the category headings are dropped outright
  because the filename already carries the category.
- The damage was structural, not cosmetic. Compiling `main` put four `# Added` headings at the
  same level as the document's own `# Changelog` title, and the first `## Fixed` ended the
  `[Unreleased]` window at line 1258 as far as `_section_end` was concerned — so the ~110 lines of
  fragment content after it, including three more `## Fixed` and three `## Financial impact`
  headings, fell outside the block that every later compile inserts into. It also produced a
  duplicate `### Added` subsection. After this change the window runs to the real `## v15.4.0`
  boundary and holds exactly three subsections in Keep-a-Changelog order, with no duplicates.
- `validate_body` in `scripts/compile_changelog.py` now refuses any fragment whose body contains a
  heading, at every depth from `#` to `######`, and `_collect` calls it, so a fold fails loudly
  instead of corrupting the file. `changelog.d/README.md` states the rule it already implied.
- Nothing else about fragment bodies is constrained. Flush-left prose paragraphs and two-space
  continuation lines stay legal, because 841 continuation lines and 350 prose lines across the
  pending corpus already use them; only headings are rejected.
- Each control was observed to fail before being relied on. Reinstating a single `## Fixed` reds
  `tests/lint/test_compile_changelog.py` and makes `compile_changelog.py --dry-run` refuse to run;
  the negative control covers all six heading depths; a wiring control proves `_collect` itself
  raises rather than only the validator in isolation; and the repo-wide scan asserts it saw a
  non-zero number of fragments, so an empty or mis-globbed `changelog.d` cannot pass vacuously.
- Financial impact: none. This changes developer changelog tooling and its fragment prose only;
  financial logic, scenario inputs, and canonical KPI calculations are untouched.
- **`Test Summary` no longer blames the wrong gate for a superseded run** — the
  required check hardcoded a failure cause per job, so a `lint` job *cancelled* by a
  newer push reported itself as `mypy gate failed`. A cause is now attributed only
  when the result is actually `failure`; `cancelled`/`skipped` say so and name the
  usual reason. Which results block the merge is unchanged.
- **An agent worktree no longer dirties the tree or trips a governance test** — when a
  Claude Code subagent runs with worktree isolation the harness leaves a full nested
  checkout under `.claude/worktrees/` and registers it in `git worktree list`. Two
  consequences, both fixed here. (1) `.claude/` is a tracked directory
  (`hooks/session-start.sh`, `settings.json`), so the untracked scaffolding appeared in
  every `git status` and invited someone to commit a second checkout into the repository;
  it is now ignored by an **anchored**, directory-only rule that cannot repeat the
  unanchored `lib/` rule which silently swallowed committed files until #1040 — verified
  by re-listing all 1,249 tracked files against `git check-ignore` and confirming none is
  matched. (2) `tests/lint/test_irr_location_v14.py` walks the tree with `rglob` rather
  than `git ls-files`, so `.gitignore` does not reach it: the worktree's copy of
  `finance/irr.py` was reported as an out-of-home **R7 violation**, a false architectural
  alarm for any maintainer running a subagent. `.claude` joins `SKIP_DIR_NAMES`. The guard
  was re-proved against a planted `npv` in `analytics/`, so it is fixed, not silenced.
Fixed two environment-sensitive failures in `tests/lint/test_cloud_audit_review_sandbox.py`. Neither
was a defect in the code under test: the create wrapper's transport watchdog and the sandbox identity
controls both behave correctly.
The watchdog test probed the hung child with `os.kill(pid, 0)`, which **succeeds for a zombie** —
a PID stays in the process table until its parent reaps it. The wrapper does escalate SIGTERM to
SIGKILL correctly, but where PID 1 does not reap orphans promptly (the common container case) the
correctly-killed child lingers as `Z`/defunct and the probe read it as alive. The probe now reads the
process state from `/proc`, treating a killed-but-unreaped process as dead, and falls back to the
signal probe where `/proc` is unavailable. Verified the test still fails when the SIGKILL escalation
is removed from the script, so the control keeps its teeth.
The sshd policy test shelled out to `ssh-keygen` as an independent oracle corroborating the
repository's own rejection of a malformed host key. That binary ships in the sandbox image but is not
guaranteed on the machine running the lint suite, where its absence raised `FileNotFoundError`
instead of returning non-zero. The cross-check is now guarded on availability; the repository-owned
validation is asserted unconditionally as before.
- **Corpus manifest verifies again** — `docs/source_materials/nso_bess_250mw_2026/MANIFEST.sha256`
  recorded `registers/__pycache__/build_ltl_comparative_recommendation_2026-09-03.cpython-312.pyc`,
  added by #1226. `__pycache__/` is gitignored, so that file has never been in the tree and never
  can be, and `sha256sum -c` has been failing on `main` ever since with `138 OK, 1 FAILED`, exit 1.
  The single entry is removed; the manifest verifies at `138/138 OK`, exit 0. Deletion is the only
  correct remedy: the cached source is a register held deliberately in the private corpus because
  it carries price tables as source literals, a `.pyc` retains those literals in `co_consts`, and a
  `.pyc` hash is not reproducible from its source anyway, so the entry was permanently
  unsatisfiable. Nothing leaked — the file was gitignored and never committed to any branch.
- **What a manifest gate would actually need** — **no test covers either corpus manifest**, so
  defects here reach `main` in silence. A `sha256sum -c` gate alone is **not** sufficient, and an
  earlier draft of this entry wrongly said it was: `-c` checks *recorded → present and matching*
  and is structurally blind to *tracked → unrecorded*. Demonstrated on this repository's own
  history — at `782c958` the manifest omitted **11 tracked files** and `sha256sum -c` still
  returned `119/119 OK`, exit 0. A useful gate therefore needs **two** checks: `sha256sum -c` for
  recorded entries, and a set comparison of tracked corpus files against recorded paths. The
  existing audit-pack manifest tests are a working precedent for both.
- Close the complete internally visible compatibility-assertion graph directly in the public,
  versioned `V14BindingPolicy` root. Standalone policies now refuse contradictory technology
  ownership, one-to-one technology and jurisdiction binding identities, capacity basis/key/kind,
  jurisdiction subject/domain admissibility, route completeness and cost/price identity before they
  can be masked by a containing `EvaluationRequest`. Child failures, including duplicate-ID key
  collisions, are validated in a canonical category/identity/outcome order; invalid-child errors
  expose a bounded stable input token rather than caller-ordered raw input or context, and raw
  ordering consumes only fresh exact-string-keyed payloads, never the caller's rejected dictionary
  or model state. Hash-colliding non-exact dictionary keys receive bounded constant-input errors
  before the child adapter or ordering path can invoke caller equality or hashing. Identity-only
  trusted-model checks never dispatch to Python collection-subclass methods, class equality or
  instance-resolved model serialization. Non-exact collections, accepted model subclasses and
  exact model instances with non-field state receive bounded constant-input errors; clean exact
  instances are revalidated and serialized through their trusted class-owned serializer. Successful
  authored-order serialization is unchanged. D3B v1 explicitly fails closed when multiple physical
  assets reuse one technology binding; supporting that valid D3A topology requires a later
  allocation design. Strict Python child ingress now refuses every non-built-in mapping or other
  untrusted raw shape before discriminated-union delegation, so caller `get`, inherited
  `get`/`__getitem__`, iteration and representation hooks cannot affect refusal. Sanitized exact
  dictionaries and trusted-model field payloads must declare an exact built-in-string `kind` from
  the eight closed tags before delegation; missing, non-exact and unknown tags receive one bounded
  constant-input discriminator error with fallback diagnostic ordering.
- Correct normalize_kpi_dict's docstring, which claimed it "logs warnings for skipped entries" while the code emitted logger.debug, and pin the corrected behaviour with controls that were each observed to fail. Raising the log level was rejected on evidence rather than preference: the function sits on the return_full_result=False default path of evaluate_with_overrides, which the Monte Carlo engine, five sensitivity modules, the tornado builder and two optimizers call per iteration, and the drop set is type-structural and data-invariant, so a warning per dropped entry would emit the same constants thousands of times per run. Note that analytics.evaluate_scenario exports a different function of the same name, and that is the one analytics.core.parameter_solvers imports; it does not reach this code, so neither the flood argument nor anything else documented here applies to it. The docstring now states the actual drop predicate (float() raising TypeError or ValueError, with other exception classes propagating), that the drop is DEBUG-only and therefore silent in ordinary operation, that a dropped entry is absent rather than defaulted or zero-filled, that a bool is coerced rather than dropped so a boolean KPI such as wacc_is_real arrives downstream as a finite 0.0, and that return_full_result=True is a remedy on evaluate_with_overrides only, since evaluate_scenario_from_dict and evaluate_with_casper_tail_risk have no such parameter. The divergence from analytics.casper.casper_payload is stated as what it is rather than as bool-only: that normalizer admits a key only when isinstance(v, (int, float)) and not isinstance(v, bool), so the two also disagree on every value float() accepts that is neither int nor float. A scenario whose name is numeric is the reachable case, arriving here as the phantom KPI scenario_name=2030.0 and absent from the CASPER payload; the disagreement runs one way only, so the risk is a phantom KPI rather than a lost one. No scenario in scenarios/ currently has a numeric name, so the path is reachable by configuration rather than presently instantiated.
- What the controls establish, stated at the strength they actually hold. The emitted level, the caught exception tuple, the caller boundary and CASPER's admission rule are derived from source by AST; CASPER's rule is additionally compared against the docstring's own restatement of it, as trees rather than as text, so prose and source must agree rather than merely coexist. A sentence mentioning a warning is admitted only when a rejection marker sits within three tokens of the warn token and no emission verb appears. These pin the code's behaviour and reject every phrasing that three rounds of independent review produced, but they do not pin the polarity of a prose claim in general, and one known residue survives: a double negative such as "operators are not left without a warning" satisfies the proximity rule while asserting the opposite of the truth. Twenty-five mutants drawn from the three rounds are run against them, of which two survive by design -- that double negative, and an unrelated comprehension added to CASPER, which the controls now correctly ignore rather than failing on with a misleading diagnosis. Review remains the backstop; these controls narrow what review must catch and do not replace it.
- Addresses D3C-ASR-02 from the Dolphin 3C contracts disposition; the disposition record itself is unchanged, since a merged pull request carries no finding-closure authority.
Fixed a silent wiring gap in the DBPL: the `@font-face` rules loaded the bundled Source
superfamily while `DBPL_FONT_STACKS` still named Liberation, so every document embedded Times New
Roman and Arial — and the provenance reported "substituted: none", because it verified that fonts
had been *provisioned* rather than that the stylesheet had *asked* for them. The stacks are now
derived from the same declaration the `@font-face` rules come from, and `render_dbpl_pdf`
inspects the finished PDF to confirm which families were actually embedded. That check is
tri-state: `None` (unverifiable) is a different claim from `False` (a fallback happened).
Fixed a silent content loss in DBPL-rendered documents. The v2 template reads `row.cells` /
`row.group`, but the gap-dossier adapter still emitted bare lists, so every table row rendered as
nothing — the regenerated dossier kept all 38 gap headings while losing roughly 85% of its body
text, which made the output look complete. The adapter now emits the v2 shape, and the template
raises on a malformed row instead of dropping it.
- Correct `app.ops.extras.PackageStatus.declared_spec`'s field docstring, which still said the
  specifier comes "verbatim from metadata". That stopped being true when the pins began to be read
  from the governing `pyproject.toml` first and metadata only as the fallback: the module docstring
  and `declared_extras` were both updated then, and this one field description was not. It is the
  field that carries a declared pin inside the module rewritten to fix a provenance bug, so a stale
  provenance claim on it is worth more than its size. The docstring now names both possible sources
  and points at `ExtraStatus.spec_source`, which is where the answer actually lives. It also spells
  out what "verbatim" costs a caller: the two sources render one pin as two different strings
  (`>=70,<71` from `pyproject.toml`, `<71,>=70` once metadata has round-tripped it), so testing this
  field against a literal needs a `SpecifierSet`, not a string compare. The stale `<70,>=69` example
  is replaced by both real forms rather than by one of them, since naming a single form would have
  reintroduced the same provenance mismatch the change exists to remove. No behaviour change -- this
  is the prose catching up with the code.
Split Python dependency automation into capability-sized Dolphins and hold known-unresolvable cachebox, Redis, and protobuf majors without suppressing security updates.
- **`.envrc` no longer activates a retired environment** — it sourced
  `~/.venvs/dutchbay-epc-model-venv311/bin/activate`, a path that does not exist on any
  host and a `.venv311` name THREAD-01 and R21 prohibit, so `direnv` either failed or
  bound a `cd` to an ungoverned Python 3.11 tree. It now resolves, validates, and
  activates through `scripts/development_environment.sh` — the same config-first contract
  `check_venv.sh` and `scripts/venv_up.sh` use — and deliberately does **not** provision:
  entering a directory must never create a checkout-local `.venv` in place of the
  persistent `DUTCHBAY_VENV` environment. A lint guard keeps it on the contract.
- `app.ops.extras.declared_extras` now reads declared pins from whichever artifact governs
  the code that is actually *executing* -- the `pyproject.toml` beside the package when there
  is one, and the installed distribution's recorded metadata otherwise -- instead of metadata
  alone. `app/` is deliberately not a packaged directory, so the print core always loads from
  a checkout, and ENV-01 puts the active checkout first on `PYTHONPATH` so `analytics` and
  `finance` do too; one non-editable install in the shared governed venv was therefore serving
  eighteen worktrees at differing commits, reporting pins that described whichever checkout
  last built it. Observed on 2026-09-14: a build declaring `weasyprint<70,>=69` outlived
  #1256's `>=70,<71` bump, so reconciling the venv to the pinned 70.0 produced nine
  `DbplDependencyError` failures in `tests/app/test_dbpl.py` -- the guard rejecting the exact
  version the lock requires -- and a venv built by `./setup_venv.sh` alone, which installs no
  project distribution at all, made the `[report]` extra declare nothing and failed every DBPL
  PDF outright. Both are fixed without installing anything, so no build byproduct lands in a
  checkout and no single install has to be correct for every worktree. `ExtraStatus` gains a
  `spec_source` field (`pyproject` / `metadata` / `none`), surfaced on `/health/readiness`, so
  the provenance of a pin is recorded rather than inferred. Deployed behaviour is unchanged:
  in the image the editable install's source and `/app/pyproject.toml` are the same tree. CI
  never saw either failure, because it installs with `pip install -e`, whose metadata is
  rebuilt at every install. No runtime, financial formula, scenario or KPI change.
- Re-file the framework-compliance sections of five live-guidance files onto the rules the
  canonical ruleset actually defines. `go_with_the_flow_rules_v3_0_clean.csv` carries CASPER,
  CESSPIT and CCCDIR as three peer rows -- `FRAMEWORK-01`, `FRAMEWORK-02`, `FRAMEWORK-03` -- and
  every one of these files restated them differently. `analytics/contracts/README.md` and
  `finance/FINANCE_REORGANIZATION.md` carried the same invented triple verbatim: CESSPIT as
  "Comprehensive Error Handling", CASPER as "Contract-First Design", CCCDIR as "Clear, Complete,
  Consistent Documentation". `docs/policy/discount_rate_policy.md` gave CCCDIR as "Configuration in
  Config DIRectory"; `docs/FX_FLAG_TRACKING_GUIDELINES.md` gave CESSPIT as "Evidence-based tracking
  (not config-based)", which inverts a rule whose whole content is that config is explicit; and
  `docs/DEBT_NAMING_CONVENTIONS_v14.md` gave CCCDIR as "Comprehensive documentation standards".
- The contracts README is the sharpest case, because it is the package README for `contracts_v14`,
  the module `FRAMEWORK-03` governs, so it sits exactly where a reader verifying CCCDIR compliance
  looks. Its bullets were accurate; they were filed under the wrong rules. They are re-filed rather
  than rewritten: Pydantic validation and error messages under `FRAMEWORK-01`, schema strictness
  and frozen models under `FRAMEWORK-02`, and the single canonical definition plus the import
  guards under `FRAMEWORK-03`. `finance/FINANCE_REORGANIZATION.md` gets the same treatment.
- Correct one claim about the import guards while re-filing it. An earlier draft of this change
  said a LibCST test bans every import from `analytics.evaluation_v14` except
  `evaluate_with_overrides()`. It does not: `tests/lint/test_contracts_gateway_imports.py` fails a
  module-level import of a PRIVATE, underscore-prefixed name from that module, and the module
  boundary itself is guarded separately by `tests/lint/test_no_direct_finance_pipeline_imports.py`.
  The README now names both guards and says what each one checks.
- Thirteen further tracked files carry divergent expansions inside dated audits, retrospectives and
  sprint completion records -- `docs/AUDIT_CASHFLOW_V14_FINAL.md`,
  `docs/SPRINT_16_REORGANIZATION_COMPLETE.md`, `docs/archive/` and `legacy/sprint_snapshots/` among
  them. Those are receipts of what was believed on a date and are deliberately left as written;
  correcting them would falsify the record. Documentation only -- no code, config or KPI is touched.
Fixed a false pin in the grid-screening report's dependency provenance. `GRID_EXTRA_PINS` was a
hand-kept copy of pyproject that had drifted — it read `pandapower ==3.3.0` while the project
declared `>=3.5,<4` and the environment ran 3.5.4 — so the report surfaced a version the study
was never built against. The pins are now read from the installed distribution's own metadata,
with the static table demoted to a fallback for uninstalled source checkouts and held to the
declared value by a drift-guard test. The test that rendered the pin was itself asserting
`==3.3.0`, locking in the drift, and now asserts against the resolved pin set.
- Stop `app/reports/grid_screening_emit.py` describing its `[grid]` pin provenance as metadata. It
  resolves through `app.ops.extras.declared_extras`, which #1263 changed to read the governing
  `pyproject.toml` first and the installed distribution's metadata only behind it -- and metadata
  is specifically *not* authoritative any more, because it describes whichever tree last built it
  rather than the tree executing. Four claims in this module said otherwise: the fallback constant
  called metadata "AUTHORITATIVE", `_grid_extra_pins`'s summary said it "prefer[s] the installed
  distribution's own recorded metadata", its CASPER note said an uninstalled source tree "has no
  metadata to read" (it has the pyproject that answers), and `GRID_EXTRA_PINS` said it resolved
  "from metadata (authoritative)". Verified live: `probe_extra("grid").spec_source` is `pyproject`.
- The same staleness had spread to the controls' own names. `..._are_read_from_distribution_metadata`
  and `..._fallback_matches_declared_metadata` assert against `declared_extras`, which no longer
  means metadata; `..._degrade_to_the_fallback_without_metadata` documents an uninstalled checkout
  as the degradation trigger, which stopped being one. Renamed to say what they check. Their skip
  reason -- "project not installed as distribution metadata" -- named a condition that can no longer
  arise in a checkout, so it is now "no `[grid]` extra in pyproject or in distribution metadata".
- Correct the rationale for comparing specifier clause *sets* rather than strings. It said "metadata
  normalises their order", which is true only of the path that now answers second; pyproject returns
  its own text verbatim. The set comparison is still right, and now for the stated reason: the same
  pin reads `>=70,<71` from pyproject and `<71,>=70` from metadata, so a string compare would pass
  or fail on which artifact answered.
- Fix a citation that pointed nowhere. The fallback constant credited
  `test_grid_extra_pins_match_declared_metadata` with holding it to the declared value. No such name
  has ever existed -- the control is real but spelled differently -- so a reader following the
  reference to check the claim found nothing. Added a control that derives both sides (citations by
  scanning the module's source, definitions from pytest-collectable module functions and `Test*`
  class methods) and fails when a cited name is only nested, belongs to a non-collected class, or is
  misspelled.
- Add typed source and resolution-status provenance to the grid report and render it structurally.
  A complete declaration records `pyproject` or `metadata`; a genuinely absent declaration is
  labelled `static_fallback`. Resolution exceptions, malformed requirements, duplicate normalized
  names and partial dependency sets now fail loudly instead of appearing as resolved provenance.
- Read the declarations and their source through one atomic `ExtraDeclarations` observation, so a
  source-tree change between two lookups cannot relabel one artifact's dependency values as the
  other's. An explicit empty `[grid]` declaration is rejected as partial rather than treated as an
  absent declaration. PEP 508 extras, markers and direct URLs are rejected rather than stripped
  from the lender-facing representation. Production parsing now uses the declared runtime
  `packaging.Requirement` implementation, so valid PEP 508 whitespace is normalized and accepted
  rather than falsely classified as malformed.
- Preserve complete PEP 508 markers from pyproject. Installed metadata now removes only a marker
  whose entire expression is one `extra == ...` association; conjunctive, repeated, disjunctive and
  nested selectors remain complete on the declaration and therefore fail the strict lender
  resolver instead of being simplified. Unsupported `extra` operators produce a retained
  resolution diagnostic. A present-but-falsy non-table `project.optional-dependencies` value is
  malformed, never equivalent to an absent declaration. A present `project.name` is likewise
  type-checked and validated as a distribution name before comparison; invalid identity blocks a
  trusted metadata fallback, while a valid different project remains ordinary absence. The atomic
  observation is deeply immutable and distinguishes a missing or foreign pyproject from
  present-but-malformed/unreadable input. Health probes retain their degrade behavior, while the
  lender-facing resolver fails loudly on that diagnostic.
- Strengthen the fallback drift oracle: it parses the governing `pyproject.toml` directly with TOML
  and PEP 508 tooling, rejects duplicates and malformed declarations, and compares the complete
  bidirectional normalized name/specifier mapping. A hostile declaration-only dependency is a
  negative control. This is provenance-only and changes no finance or project KPI.
- Disable pandapower's numba JIT at both `runpp` call sites (`analytics/grid/reactive_screen.py`, `analytics/grid/harmonics.py`). pandapower defaults to `numba=True`, which JIT-compiles Newton-Raphson matrix generation through numba to llvmlite; inside a full pytest run that LLVM JIT intermittently took the entire process down with a native fatal, observed in `tests/app/test_grid_screening_emit.py` once ~212 extension modules were co-resident (the file passes standalone). A native abort produces no pytest failure output and would intermittently red-light unrelated pull requests. The JIT is a pure acceleration of matrix generation, not a different algorithm: `numba=True` versus `numba=False` was verified **bit-identical** on `vm_pu`, `va_degree` and `p_from_mw` (max|diff| = 0.0), and pandapower ships the supported pure-numpy path (`pandapower/pf/no_numba.py`) that the flag selects. These are screening-sized networks where JIT compilation costs more than it saves, so the change is both safer and faster. KPI-neutral by construction — no finance, cashflow, debt or scenario code is touched.
- `docs/deploy/DEPLOY.md` listed the image's WeasyPrint runtime libraries and omitted
  `libharfbuzz-subset0`, which the runtime stage has installed since
  [#1266](https://github.com/arunakulat/dutchbay-epc-model/pull/1266). It is now documented.
- It is called out in its own paragraph rather than appended to the existing list, because
  appending it would have made the surrounding sentence false. That sentence says dropping one of
  those libraries leaves the package importable but failing "at the first PDF request", which is
  true of pango/cairo and not of this one: WeasyPrint `dlopen`s it with `allow_fail=True`, so
  dropping it fails nothing and silently moves every render onto the deprecated fontTools subsetter.
  The paragraph says so, and says which gate catches it, since neither `verify_deployment.py
  --deep` nor `/health` can.
- Add `libharfbuzz-subset0` to the image's WeasyPrint runtime library set. WeasyPrint 70.0 dlopens
  it by name at import with `allow_fail=True`; without it the import emits a `DeprecationWarning`
  that the library "will be required by future versions", and every subsequent render falls back to
  fontTools and logs, once per font face:
      Using fontTools instead of HarfBuzz-Subset for font "Source Serif 4". This will be
      unsupported in future versions of WeasyPrint. Please install HarfBuzz-Subset >= 4.1.0
      with your package manager.
  Six of those on a small DBPL page, none with the library present. The Dockerfile comment calls its
  list "the exact bookworm set", so the omission was a claim as well as a gap.
- Nothing is broken today and this is not a security fix. fontTools is a hard WeasyPrint dependency,
  so the fallback is always available; output without the library is a valid, correctly tagged
  PDF/UA-1 document. It is taken now because the warning is a deprecation notice, and the version
  that removes the fallback would otherwise land as a surprise on whoever runs the next bump, on the
  lender-facing PDF path.
- **The deliverable does not change; the container bytes do.** Rendered pages, extracted text,
  structure, tagging, page geometry and `pdf/ua-1` marking are identical either way. What differs is
  the embedded font programs: fontTools passes through tables HarfBuzz drops -- `BASE` on the
  variable house faces, `FFTM` on DejaVu -- and produced a larger program in every face measured
  (four faces, +44 to +88 bytes each). **Glyph coverage never differs.** Both subsetters are driven
  by the same shaped GID set, and outlined-glyph counts and cmap codepoint counts matched exactly in
  every face, both ways: this change cannot drop a glyph from a lender document. The direction of
  the size effect is consistent, but its magnitude depends on which faces and glyphs a document
  uses, so no figure is quoted here as if it were a property of the change.
- No byte-level receipt is published, because the fontTools path is not byte-stable: three renders
  of one fixed document on one host gave two distinct hashes and two distinct sizes on that path
  while the HarfBuzz path gave one. An earlier draft of this fragment quoted a single pair of byte
  counts as a receipt; they do not reproduce, and a figure a reviewer cannot re-run is not a receipt.
- Retracted from an earlier draft: the assertion that "the byte-identical-output expectation for
  DBPL PDFs does not survive this commit". There is no such expectation and there never was. DBPL
  output is already not byte-reproducible run to run, with or without this change -- four renders of
  one document through `app.reports.dbpl.print_core.render_dbpl_pdf` gave four distinct hashes and
  three distinct sizes, because fontTools restamps `head.modified` with wall-clock time when it
  instantiates the variable house fonts, and that runs on both paths. Nothing in the tree asserts a
  PDF hash, size or byte-identity; the only byte assertions on a PDF are `pdf[:5] == b"%PDF-"`.
- The CI image build proves that `libharfbuzz-subset0` **resolves and installs** on bookworm
  (`6.0.0+dfsg-3`) -- the `RUN` line changed, so its layer cache key changed and the install genuinely
  re-executed. It does not prove WeasyPrint can use it: `/health` renders no PDF. The library is
  nonetheless reachable there rather than inert, because WeasyPrint gates the HarfBuzz path on
  `hb_version_atleast(4, 1, 0)` and bookworm's 6.0.0 clears it. Asserting the HarfBuzz path inside
  the built image is a real gap in the image gate, but it predates this change and belongs in its
  own commit rather than loaded onto a one-package change.
ANDES ride-through studies now prepare missing or stale generated model code serially
before applying disturbances. Valid generated calls are reused incrementally, while an
incomplete importable cache falls back to serial full regeneration. This avoids
constructor-time multiprocessing pools while preserving the advisory study and finance
boundaries. Lifecycle controls exercise cold, warm, stale, incomplete, broken and
process-contained threaded loads; the finance-neutrality control retains and recomputes a
real pre-study KPI baseline.
Make jobs, PDF renderer and lender-risk-table dependency error tests deterministic
by controlling test-local import/dependency seams. Exercise both jobs dependencies
and WeasyPrint package/native loader failures, assert actionable errors and causes,
and retain memory, PDF and DataFrame success controls. No runtime or financial
behavior changes.
Restore the committed base-case FX integration test and replace two retired-field
mock oracles with responsive live-rate checks. Compare baseline, three sensitivity
coefficients and sweep variance shares with canonical gateway evaluations and
independent scalar statistics. Preserve the spread sweep's full-hedge reference;
mean fit R-squared and mixed-regime variance shares are not a stochastic risk
decomposition. Production calculations and scenario assumptions are unchanged.
Canonical periodic IRR now detects finite cashflow coefficient normalization that
would overflow NumPy's companion matrix and fail its finite-matrix check, routing
directly through the existing numerical-failure fallback. Subnormal inputs,
caller bounds, residual validation, successful polynomial root selection and
bisection semantics are preserved. The property-test introduction now describes
the existing residual validation accurately. Unrelated reciprocal-overflow
warnings remain outside this narrowly scoped repair.
Avoid eager division for undefined legacy V12 research DSCR rows. Masked NumPy
division preserves the strict debt-service threshold and NaN values; historical
model assumptions and canonical finance are unchanged.
Explicitly exclude the Hypothesis database from pytest collection and bind the
class-scoped FX calibration fixture to its class, resolving both compatibility
warnings while preserving test collection, qualification controls and fixture values.
Wind power-curve sourcing tests now skip only when an optional package is absent.
Unexpected imports, loading errors and failed curve assertions fail normally.
Executable regression probes preserve valid controls and detect assertion-to-skip masking.
List windpowerlib turbines through its public unfiltered API with explicit missing-value
and dtype handling. Preserve the filtered table's outer-merge ordering, duplicate-key
contributions, labels, values, dtypes and malformed-flag errors without pandas downcasting
warnings. Turbine curves, physics and manufacturer filtering remain unchanged.
The executive workbook explicitly aligns an entirely missing ratio or covenant
Value column with a populated floating-point peer before concatenation, avoiding
the pandas concat deprecation warning while retaining row order, dtypes and missing
values, including undefined breach-year disclosures. Temporal missing sentinels
retain their existing dtype and representation. Financial calculations are unchanged.
- Raise the locked `jupyter_server` pin from 2.20.0 to 2.21.0, closing CVE-2026-86049. `pip-audit`
  reports the advisory against the pinned lock, so it failed `make security` on `main` and on every
  open pull request at once, independently of what any branch changed: `PIP_AUDIT_IGNORES` is empty
  by policy, which makes any advisory against a pinned version a hard gate failure rather than a
  warning. The gate is restored here, not suppressed.
- The bump moves nothing else. `jupyter_server` 2.21.0 declares requirements byte-identical to
  2.20.0 — the same 43 specifiers, with `Requires-Python >=3.10` unchanged — so no transitive pin
  moves and every existing lock line still satisfies it. The package is transitive: it appears in no
  `pyproject.toml` extra, no application module imports it, and it reaches the tree through the
  JupyterLab stack, whose only relevant declaration is `jupyterlab==4.6.3` requiring
  `jupyter-server<3,>=2.19.0`. That range admits 2.21.0, so the notebook stack resolves unchanged.
- Each half of the claim was observed, not assumed. `pip-audit` against the pre-bump pin reproduces
  `jupyter-server 2.20.0 CVE-2026-86049` with `2.21.0` named as the fix; the same audit on 2.21.0
  reports no vulnerability; and a full audit of the edited lock reports none either, so this one
  line is sufficient to return the gate to green rather than merely clearing one row of several.
- KPI-neutral. This moves a locked notebook/development dependency only; financial logic, scenario
  inputs, and canonical KPI calculations are untouched.
- **`docs/MODULE_REFERENCE.md` no longer cites one machine's filesystem** — the two
  "Files referenced/read" provenance lines listed every path as
  `/Users/<user>/Downloads/dutchbay-epc-model/...`, an absolute path from the machine the
  document was generated on. Anyone else reading it was pointed at a directory that does
  not exist for them, and the paths silently went stale the moment that clone moved.
  Now repo-relative, which is what the rest of the document already uses.
- **`docs/MODULE_REFERENCE.md` pointed at the wrong path for the local CI
  orchestrator** — it listed `go_with_the_flow_ci.py` among the `scripts/ci/`
  guards and gave its path as `scripts/ci/go_with_the_flow_ci.py`. The file is
  and has always been at `scripts/go_with_the_flow_ci.py`; nothing was ever
  committed under `scripts/ci/` by that name. Corrected in both places. The
  module's description was verified against the file and is unchanged.
- **`n`-sampling framing corrected in `docs/AGENTIC_DELIVERY_PRACTICE.md` §5.5** — the section
  described the technique as sampling the *same* task *k* times, which is how the retrospective
  frames it. Following that claim back to its own primary source shows the reported unlock was
  ***k* genuinely different attempts**, not ***k* retries of one*; iterating on a single
  candidate is the strategy recorded as having *failed*. Diversity sampling searches the
  solution space, repeat sampling buys more tickets on one point in it. Preconditions now
  require materially different candidates, and a new "what it does not promise" paragraph
  records that the source experiment discarded the great majority of its output and had not
  produced a usable artifact. The finance-logic boundary is unchanged.
- **Secondary sources registered** — `AGP-SRC-002` (the 100-designs experiment, provenance for
  the correction) and `AGP-SRC-003` (the prior instalment, which carries the fabricated-progress
  finding as logged numbers: 88% → 60% → 92% → 70%). The §1 row claiming the sibling post was
  "not retrieved" is retired, having stopped being true when it was followed.
- **Corpus manifest repaired** — `MANIFEST.sha256` recorded a `registers/__pycache__/*.pyc`
  bytecode file, added by #1226. `__pycache__/` is gitignored, so the file was never in the tree
  and never can be: `sha256sum -c` failed on `main` with `138 OK, 1 FAILED`, exit 1. Removed; the
  manifest verifies at `138/138 OK`, exit 0. It reached `main` unnoticed because **no test covers
  either corpus manifest** — a stale, incomplete or impossible entry passes CI silently. It is one of
  two classes of manifest defect that have reached `main`: an incomplete manifest across five commits
  from `637aad3` to `782c958`, closed at #1211, and this impossible entry, introduced by #1226.
- **The coupling behind it** — the parent manifest pins the SHA-256 of the nested
  `NSO250MW_Commercial_Offers_2026-09-03.MANIFEST.sha256`, so an edit to the nested file
  invalidates the parent unless the same commit refreshes it. One committed tree on this branch
  failed that way, and it failed in the worse manner: `FAILED` on a *present* file, which in an
  evidence corpus is the signal reserved for content having been altered, rather than the absent
  file the base defect described. It is the direct argument for the test above, and it is now
  written up as a pre-commit checklist in `AGENTS.md`.
- **Envision commercial offers silently revised, 4 September 2026** — both budgetary offers were
  supplied again carrying the **same version and date** as the 3 September copies ("Version: 01",
  "Date of Submission: August 31, 2026"), but their text **differs substantively**. Verified by
  extracting both pairs with governed MarkItDown 0.1.7 and confirming each finding by direct
  string search across all four documents, not by reading a diff.
  - the **10 MW offer's BESS warranty was cut from 5 years to 2 years**, while the 11 MW offer's
    stayed at 5 years. The edit did not reach the 10 MW executive summary, which still promises
    "5 years' BESS Warranty", so that document is now internally inconsistent;
  - the scope note *"PCS and AC equipment are not included in supply scope"* was **removed from
    both** offers, resolving a contradiction against their own price tables, which charge
    separately for "PCS & MV Transformers";
  - **both headline prices are unchanged**, so on the 10 MW offer the price held while the
    warranty was reduced;
  - this repeats a pattern already on the record for this OEM, whose 5 August design calculation
    silently revised the 29 July one while both were labelled V1.0.
- **Handling of that finding, now stated once** — the offer documents are not in this public
  repository and never have been; both sets of hashes are recorded and the comparison establishing
  the revisions is pinned by SHA-256, so the analysis cannot be revised without trace. Neither
  issue automatically supersedes the other. Everything else about how the package is handled —
  what this repository does and does not disclose about the offers, on whose decision, and why
  that route was chosen — is stated in exactly one place: the header of
  `docs/source_materials/nso_bess_250mw_2026/source_packages/NSO250MW_Commercial_Offers_2026-09-03.MANIFEST.sha256`,
  under the identifier `NSO250MW-OFFERS-HANDLING-2026-09-04`. It had been written out in five
  places and the five copies disagreed with each other; one of the three blocking findings of the
  RECRUIT-01 review of this change was that disagreement. The READMEs and this fragment now cite the
  identifier instead of restating it.
- **A withdrawal, itself withdrawn: Addendum 01 exists, is held, and governs the delivery
  timeline.** On 2026-09-06 the NSO 250 MW scenario headers withdrew their own citation of a
  two-month SCOD extension in "Addendum 01", on the stated ground that no such addendum was held
  in the corpus. That was wrong, and the way it was wrong is the useful part. Addendum 01 of
  07-Aug-2026 and the RFP Clarifications of 21-Aug-2026 are both held in **this repository**, at
  `docs/source_materials/nso_bess_250mw_2026/rfp/` — ingressed by #1180 on **27 August 2026**, ten
  days before the withdrawal, and present in the very base tree the withdrawal was reviewed
  against.
  **Two things this is not.** It is not "we searched the wrong repository". The private corpus
  *also* carried the governing schedule, tabulated in full in an evaluation dated **three days
  before** the withdrawal, and the public repository had carried a complete Addendum ingress
  review since 27 August. Both corpora already discussed the document. The failure was never
  grepping for "Addendum 01" by name in either of them before declaring it unheld.
  And it is not "the error survived a double veto", which flatters the review. That veto was of a
  *different* defect — an enhanced capital allowance. The Addendum withdrawal was **introduced by
  the remediation of that veto** and then **affirmatively certified**: the assurance record graded
  it "correct, and the replacement is honest… Good practice". Being certified is a worse failure
  than being missed, and both reviewers said so on re-review.
  Addendum 01 item 01 revises RFP Volume I clause 1.4 **in full**. The governing schedule is
  Letter of Award 06-Nov-2026, acceptance 13-Nov-2026, ESA signing 14-Dec-2026, Financial Closure
  15-Mar-2027 (three months from signing) and COD 16-Aug-2027 (eight months from signing).
  Financial close to COD is **five months**, not the four the headers asserted from a schedule
  that never governed. The decisive check is the closing date: Volume I says 14-Aug-2026,
  Addendum 01 says 04-Sep-2026, and the bids were opened on **04-Sep-2026**.
  Clarification 47 states that "the Scheduled Commercial Operation Date (SCOD) has been extended
  by two (2) months" — a second document, but **not** a second source, since it derives its
  authority from the Addendum it points to. Nor is its "two months" the same measure as the
  102-day absolute move from 06-May to 16-Aug-2027. Two months is the ESA-relative milestone, and
  it is verbatim in both documents — Volume I clause 1.4 says "Within 06 months from the date of
  signing of ESA", the Addendum says "Within 08 months". The absolute 102 days, measured
  consistently at the COD end, is 39 days the whole ESA chain moved when signing went from 06-Nov
  to 14-Dec-2026, plus 61 days of extension, plus a 2-day roll because eight months from signing
  falls on Saturday 14-Aug-2027 and the tabulated date is Monday the 16th. They reconcile; they
  are not one number.
  **No KPI moves.** `Financing_Terms.construction_years` stays 1 — 154 days is 0.42 years and
  rounds to the same integer as the 0.33 the superseded schedule implied — and `cod_year` stays
  2027, because 16-Aug-2027 is still 2027. The oracle at
  `tests/integration/test_nso250_ltl_scenarios.py` passes unchanged, which is what says the
  correction is documentary rather than economic. The headers now carry the governing dates and
  record the superseded ones as superseded.
  Two further claims are corrected. The clarifications were labelled UNVERIFIABLE; they are held
  and every clause cited is now verified verbatim — item 13 leaves import SSCL to "the prevailing
  laws and regulations in effect at the time of importation", item 47 places responsibility for
  the bonded facility on the bidder, and item 48 restricts the facility to "imported equipment
  that forms part of the BESS facility" with transmission-line materials and external
  interconnection works "not eligible". The clause 48 carve-out, still deliberately unmodelled,
  is now quoted from the transcript rather than cited at second hand.
  The finding that prompted this was raised as a defect in the *other* direction: a register in
  the private corpus asserts these documents are "held in the public corpus", and that assertion
  was queued for correction as false provenance. Checking it showed the register was right and
  the scenarios were wrong.
- **The NSO 250MW BESS scenarios were relieving a levy the bonded scheme does not reach and
  running a delivery timeline the RFP does not state.** Two sourced corrections, plus the guard
  that should have existed before either was claimed.
  `relief.bonded_scheme: true` zeroes CID, PAL **and** SSCL as one line in
  `finance/import_levies.py`. The bonded warehousing scheme — Customs Ordinance, Gazette
  Extraordinary 2083/33 of 10-Aug-2018, amended from 15-Oct-2025 by Gazette Extraordinary
  2458/38 — relieves Customs Import Duty, PAL, CESS and VAT on approved capital goods during
  construction. It does not reach SSCL: only raw materials imported for processing and re-export
  are exempt, and capital goods pay. The flag is now `false` on every variant and relief is
  expressed on the lines the scheme actually covers, so the 2.5% import SSCL stands where it
  always should have — USD 59,773 on the unit case, previously nothing. The gazette *citations*
  are corpus-verified (the ESA names both verbatim); their *content*, and the SSCL rule itself,
  are external to this repository and are now marked as such in the headers rather than asserted
  in the same register as the held documents.
  `cod_year` was 2028 and `Financing_Terms.construction_years` was absent, which
  `finance/debt_v14.py` silently defaults to **2** — and
  `finance/equity_distribution_v14_hydra.py` turns into two zero years at the head of the equity
  return vector. RFP Volume I clause 1.4 states ESA signing 06-Nov-2026, Financial Closure
  06-Jan-2027 and COD 06-May-2027 — **superseded; see the correction fragment beside this one,
  which is part of the same release.** Addendum 01 item 01 revises that clause in full and gives
  ESA signing 14-Dec-2026, Financial Closure 15-Mar-2027 and COD 16-Aug-2027, five months rather
  than four. The key is now explicit, and the header states 1 as a **conservative rounding** of
  0.42 years rather than a figure read off the schedule — 0 would zero IDC, which is wrong for a four-month build on drawn debt, while 1
  overstates it by about eight months. The choice is worth roughly 2pp of project IRR. The
  headers also cited an "Addendum 01" two-month SCOD extension, and elsewhere "Addendum 01 item
  13" as live authority. **Both withdrawals were wrong and are themselves withdrawn in the
  correction fragment beside this one.** Addendum 01 is held, in this repository, ingressed by
  #1180 on 2026-08-27 and present in the base tree this change was reviewed against. Both original
  citations were correct.
  **An enhanced capital allowance was proposed with these corrections and withdrawn under
  review.** Switching it on at a multiple of 2.0 assumed each site's depreciable base sits inside
  the Second Schedule's USD 250,000–3,000,000 band. It does not. On the plant-only share of the
  levy-inclusive depreciable base — the narrowest reading the claim itself invoked — the cheapest
  variant is USD 3.17m against a USD 3.00m ceiling and the others run 1.80×–1.99× over, while per
  portfolio the same measure runs **25.4× to 47.8×** over. `project.boi_approved` is false in the same files, and nothing in `finance/`
  reads that key, so the contradiction failed silent. The Second Schedule is not held in this
  repository or its corpus, making the citation circular. Two independent `RECRUIT-01` reviewers
  vetoed it on the same ground and it is out — the allowance would have supplied about 64% of the
  headline improvement, on an entitlement not established.
  `tests/integration/test_nso250_ltl_scenarios.py` and
  `tests/fixtures/finance/nso250_ltl_expected_kpis.json` close the gap both reviewers named:
  these eight scenarios had **no test coverage at all**, so every KPI claim about them rested on
  author self-report. The oracle pins a seven-KPI vector per scenario, the unit/portfolio scaling
  identity, and two negative controls — that the allowance stays off and that bonded relief is
  never re-encoded through the flag that would zero SSCL with it. Both controls were observed to
  fire before being relied on.
  KPI effect against the previous head, direction positive: `bidimplied` project IRR 8.02% to
  9.00% and equity IRR 5.60% to 6.72%; `base` 1.75% to 1.80%; `upside` 1.82% to 1.88%; `stress`
  0.68% to 0.76%. `min_dscr_period` is unmoved at 1.300 — the sculpt floor still binds. Distinct
  from it, `min_dscr` (the #790/#806 fold-corrected annual covenant minimum) sits at 0.867–0.869
  throughout, before and after; that is pre-existing and is now pinned so the distinction cannot
  be lost. The three OEM-priced variants stay at a negative equity IRR, which is the finding
  rather than a defect: the awarded capacity charges do not support those equipment prices.
  **One thing "positive" does not mean.** The direction of every KPI move here is positive, and
  that is a statement about the delta and not about viability. Read against the Sri Lankan cost of
  equity of 18.00% that LTL's own IPO advisers apply to every Sri Lankan valuation in the group
  (NDB IB / CT CLSA, 31 July 2024, s.8.1.4 — a 12.00% risk-free rate plus a 6.00% power-sector
  risk premium), `bidimplied` returns 6.72% against an 18.00% hurdle, a shortfall of 11.3pp — and
  `bidimplied` is the best case in the family, explicitly a bid-implied ceiling rather than a cost
  estimate. The other three are negative. **No variant in this family clears.** Lifting
  `wacc.cost_of_equity` from 0.15 to the sourced 0.18 is a separate change and is deliberately not
  made here; it was verified to move none of the seven pinned KPIs, so it is orthogonal to this
  one rather than merely deferred.
- Make `tests/lint/test_extra_pin_consistency.py` say why it cannot run, instead of dying with a
  bare `KeyError`. Its extras-driven control is parametrized from `[project.optional-dependencies]`
  at *collection* time, so a pyproject missing that section did not fail one control -- it raised
  `KeyError: 'optional-dependencies'` as a collection error that took all twenty-one controls with
  it, naming neither the file it read nor what it expected to find there. A missing `[project]`
  table behaved the same way. Both now raise an `AssertionError` naming the path, the absent key and
  the consequence.
- Close the quieter half of the same hole: a section that exists but declares nothing. That
  parametrizes zero cases, which pytest reports as "got empty parameter set" and scores as a SKIP,
  so the control went *green-adjacent* rather than red -- the exact silent-pass failure mode the
  rest of this file exists to catch. It is now refused explicitly.
- Give `test_every_dbpl_package_is_locked_and_within_its_declared_pin` the same treatment: a
  pyproject without a `[report]` extra raised `KeyError: 'report'` mid-body rather than saying that
  DBPL-01's stack is declared nowhere.
- Exercise all three refusals. The parsing was split from the file read (`_extras_from`) so the
  failure paths can be driven with synthetic TOML, because a guard whose failure path is never run
  is a guard nobody has seen work; a fourth control asserts the live `pyproject.toml` still passes
  the same gate, so the refusals cannot pass by rejecting everything. Twenty-one controls become
  twenty-five. No production code is touched and no existing control changed behaviour.
Governed setup now installs the configured git pre-commit hooks, activating GOV-02's local
`no-commit-to-branch` defence and the formatting, lint, import-order and file checks.
Hooks live in `.git/hooks`, which git does not track, so a fresh clone has none
until installation; this repository was found on 2026-09-13 without a pre-commit hook.
The configured set does not include mypy even though R10 names it. This change does not
claim to close that mismatch; issue #1270 owns its governed resolution, while `make type`
and CI remain mandatory. `./setup_venv.sh` (and therefore `make setup`) installs the
configured set, `make hooks` safely handles an external environment path containing spaces,
and `DUTCHBAY_SKIP_HOOKS=1` explicitly opts out. Setup now fails closed if mandatory hook
installation fails. `tests/lint/test_precommit_hook_installation.py` pins those behaviours
and carries hostile negative controls; behavioral reachability remains tracked in #1262.
- **Python 3.12 made an enforced local prerequisite** — active bootstrap and environment
  checks now reject Python 3.11 and unqualified later minor releases, stale setup examples
  use `python3.12`, and `.python-version` anchors version-aware developer tooling. A separate
  evidence-backed Python 3.13 assessment records the conditions for a future dual-version
  compatibility phase without changing the qualified baseline.
- Added a governed Python 3.12 document-ingestion extra with MarkItDown PDF
  conversion, pdfplumber extraction, and PyMuPDF inspection/rendering; added the
  pre-commit runner to the declared development toolchain.
- Made the lock recipe preserve its controlled header and pinned the cleared
  ingestion and hook versions so a clean environment reconstructs the same tools.
- Financial impact: none. This changes environment and document-ingestion tooling only; financial
  logic, scenario inputs, and canonical KPI calculations are unchanged.
- Added the retained report and async-job extras to the governed Python 3.12 lock,
  including WeasyPrint 69.0 (raised to 70.0 in this same release for PYSEC-2026-3940,
  so 70.0 is the version that ships), arq 0.28.0, Redis/hiredis, and the Brotli/Zopfli
  compression backends.
- Closed the deployment audit gap in which production report/job dependencies were
  installed outside the reproducibility lock and therefore outside `pip-audit`.
- Financial impact: none. This changes report rendering, worker provisioning, and dependency governance
  only; financial logic, scenario inputs, and canonical KPI calculations are unchanged.
- Migrated active GWTF developer and PDF-ingestion rules from the retired Python
  3.11 environment to the governed, reconstructable Python 3.12 `.venv`.
- Removed the legacy venv name from the active bootstrap and aligned Docker
  documentation with the deployed Python 3.12 image and governed dependency lock.
- Financial impact: none. This changes developer governance, bootstrap discovery, ingestion provenance,
  and deployment documentation only; financial logic and canonical inputs are unchanged.
- **The session-start hook no longer grows `PATH` by one entry per resume** — the hook
  appends to `CLAUDE_ENV_FILE`, which every shell re-sources, so its unconditional
  `export PATH="$VENV/bin:$PATH"` accumulated a duplicate on each session start. A live
  session was observed carrying **18 copies** of `.venv/bin` (32 entries, 15 unique).
  First match wins, so the duplicates were harmless — but unbounded, and the hook is
  documented in `CHANGELOG.md` as "idempotent via a manifest-hash stamp", which guards the
  *install* and never guarded this export. The emitted line is now a `case` guard that
  prepends only when absent. Covered by two tests that source the real emitted line in a
  shell: one asserts five sourcings yield exactly one entry, the other is the negative
  control — it asserts the guard still **prepends when absent** (a guard collapsed to a
  no-op would look equally idempotent while silently breaking the venv resolution the
  export exists to provide) and that the unguarded form it replaced genuinely accumulates.
- `./setup_venv.sh` now reconciles an already-provisioned environment against
  `requirements.txt` instead of only validating it. GWTF R21 step (2) is "create or
  reconcile", but the existing-environment branch installed nothing and the health
  contract checks that the governed distributions are *present*, not that they match
  the lock -- so a pin raised on `main` survived indefinitely in a shared local
  environment while the script still reported `Environment ready` and exited 0.
  Observed on 2026-09-14: weasyprint stayed at 69.0 for a day after #1256 raised it to
  70.0 for PYSEC-2026-3940, failing
  `tests/integration/test_report_jobs_tooling.py::test_governed_report_jobs_versions_are_installed`
  in every local worktree and leaving the advisory open locally; `scipy-stubs` and
  `websocket-client` had drifted too, silently, because no test asserts their versions.
  CI was never affected -- it installs fresh from the lock. No runtime, financial
  formula, scenario or KPI change.
- Stop `.github/SPRINT_WORKFLOW_CHECKLIST.md` defining CASPER, CESSPIT and CCCDIR in terms the
  canonical ruleset does not contain. Its "CCCDIR Framework Checklist" filed the three as a
  five-part `C1`-`C5` structure with CASPER at `C2` and CESSPIT at `C3`, inverting the sibling
  relationship: `go_with_the_flow_rules_v3_0_clean.csv` carries them as three peer rows,
  `FRAMEWORK-01`, `FRAMEWORK-02` and `FRAMEWORK-03`, in category "Framework Principles". The
  expansions were wrong too -- CASPER as "Clean Architecture" against the CSV's "Clear API
  Surfaces with Predictable Error Responses", CESSPIT as "Core-Easy-Simple" against "Config
  Explicit, Schema Strict, Pre-flight Integrity Tests" -- and `C4` "LIBsct" and `C5` "CDIR" appear
  nowhere in the ruleset at all. An audit run off this file checks properties that do not exist and
  reports a clean result against them, which is what happened during the PR #1274 review. The
  section now summarises the three `FRAMEWORK-0x` rows by rule id and says to read the CSV for the
  full statement; the PR-template, pre-merge and scorecard blocks that echoed `C1`-`C5` follow it.
- Stop the same file contradicting `FRAMEWORK-02` on fallbacks. Its `ARCH-01` block asked for
  "Fallback logic defined if config sections missing" and its `VAL-01` block for "Fallback behavior
  documented for `strict=False`", where the CSV's CESSPIT row requires no silent defaults or
  fallbacks for FX, tax or debt terms and no `strict=False` bypass in production code. Both lines
  now state the rule the CSV actually carries.
- Declare the file derived. It now names `go_with_the_flow_rules_v3_0_clean.csv` as canonical and
  says the CSV wins where the two disagree, matching how `AGENTS.md` describes itself as "a concise
  Codex gateway, not a replacement copy". Note for a follow-up: `FRAMEWORK-01`'s enforcement cell
  in the CSV cites `analytics/gis/netcdf_utils.py` as its guard example, and no such file exists in
  the tree, so this checklist cites `analytics/sensitivity/global_sa.py::_require_salib` instead.
  Documentation only -- no code, config or KPI is touched.
- **Stale test-count claims removed from CI comments and docs.** The `test:` job comment
  in `.github/workflows/test-suite.yml` described a "~3,600-test tree" against a measured
  8,448 (CI, `28f5ee31`) / 8,420 (local collection) — understating it by ~2.3x. The figure
  was an active source of error, not a cosmetic one: it was copied verbatim into a draft
  `R21` amendment and shipped into a pull request, where review caught it as a material
  finding. Three sibling claims of the same class are corrected together — `~3,500-test
  suite` in `ci_v14_fastlane.yml`, `2,683 tests` in `docs/ARCHITECTURE.md`, and `~88 tests
  collected` in `tests/integration/README.md` (measured 219). Rather than re-pin figures
  that would drift again, each site now describes the tree qualitatively and, where useful,
  names the command that measures it. Nothing derives a count: shard balancing is by
  duration sum, and `TOTAL_SHARDS` is a literal pinned by
  `tests/lint/test_coverage_gate_policy.py`. Comment- and prose-only; both workflow files
  parse to identical trees before and after.
- **Steward skill honours merge-boundary conditions set by review.** The Merging section of
  `.claude/skills/steward/SKILL.md` no longer tells a merging session to squash with the
  pull-request title alone. A session now first collects every condition that review records and
  reconciled dispositions put on the merge itself. It reads these from the pull-request body,
  comments, review threads and cited records, and counts only the owner, the coordinator and the
  recruited reviewers. Conditions carried forward from earlier cycles count, and so do the
  requirements that no veto is outstanding and that each required disposition is bound to the
  exact head. The session honours these conditions over the default, and does not merge if one
  cannot be met or its record cannot be read.
  - The merge message quotes every `HOLD` that survives the merge. A `HOLD` that cites withheld or
    restricted material is stated abstractly instead, with the record's URL and SHA-256, because
    `main`'s history cannot be redacted.
  - Verification now runs against the returned merge SHA. It checks the tree, the first parent
    recorded before merging and, for a two-parent merge commit, the second parent, and it fails
    closed on any mismatch.
  - The cycle-3 assurance review of #1231 found (C3-A-10) that the previous default, followed
    literally, would have broken that pull request's F-09 condition. F-09 requires one of two
    routes: a squash message that names the A1 restore and references #1225 and #1232, or a merge
    commit.
- Raise the `[report]` extra's WeasyPrint pin from 69.0 to 70.0, closing PYSEC-2026-3940, and add the
  CESSPIT pre-flight controls that make a half-applied pin bump fail fast rather than at render time
  or deep in a slow shard. The advisory is a `url_fetcher` bypass: `write_pdf(xmp_metadata=[url])` and
  `write_pdf(stylesheets=[url])` built a fresh default `URLFetcher()` instead of the document's, so a
  restrictive fetcher was silently ignored, giving arbitrary local file read and a transitive SSRF
  through the `@import`/`url()` graph. Only the URL form of `stylesheets=` was ever fetcher-mediated;
  a bare path went to `open()` in both versions. Reproduced against the pinned 69.0 on both channels
  and confirmed fixed on 70.0, alongside a control showing the same sheet loaded via
  `<link rel=stylesheet>` was correctly blocked on both — so the difference is the patched channel,
  not a misconfigured fetcher. This repository was not exposed: no `url_fetcher` is configured
  anywhere, so there is no restriction to bypass; `xmp_metadata` is never passed; and the single
  `stylesheets=` call site in `app/reports/dbpl/print_core.py` passes already-constructed `CSS`
  objects, which skips the vulnerable branch. The bump was taken because the advisory is real and the
  fix is cheap, not because an exploit path was found — though it is not discretionary either: the
  pre-bump lock fails `make security` outright, so this restores a mandatory CI gate.
- The pin lives in **five** places, and the count was wrong twice before it was right. Three are the
  dependency files — `requirements.txt`, `constraints.txt` and the `pyproject.toml` `[report]` extra —
  which must move together because the third is executable: it is baked into distribution metadata
  that `app.ops.extras.probe_extra` reads back as `declared_spec`, so leaving it behind would not be a
  paperwork mismatch but a `DbplDependencyError` from `require_dbpl_stack()` on every DBPL PDF, per
  DBPL-01. The fourth is a string literal in an integration guard,
  `tests/integration/test_report_jobs_tooling.py`, which broke CI on this change's first push. The
  fifth is prose in `docs/MODULE_REFERENCE.md`, a lender/DFI due-diligence surface that is kept in
  sync with `pyproject` — its `[jobs]` and `[grid]` entries match exactly — so `[report]` alone was
  left contradicting. All five are updated here.
- Operational note for anyone pulling this: re-run `pip install -e '.[report]'`. An editable install
  does not refresh `METADATA` when `pyproject.toml` changes, so refreshing only the lock leaves stale
  metadata and `require_dbpl_stack()` raises on every DBPL PDF until the reinstall. CI is unaffected —
  every workflow installs the lock and then the editable extras, which regenerates it.
- Rendering is equivalent, not identical, and the difference is a fix. Across the DBPL call surface
  the two versions agree on `%PDF-1.7`, PDF/UA marking, `/StructTreeRoot`, `/Lang`, page count,
  MediaBoxes portrait and landscape, the structure-tree tag sequence and the embedded font subsets.
  They necessarily differ in `/Producer` and the XMP packet, because WeasyPrint stamps its own version
  into both — an earlier draft of this note claimed "identical output" off an equal byte *count*,
  which holds only because "69.0" and "70.0" are the same length. The one layout difference found is a
  line-breaking bug fix in 70.0: 69.0 subtracted an offset twice against an already-sliced
  `log_attrs`, so it stopped hyphenating a line early. Page and line counts were unchanged across
  every configuration tested.
- `weasyprint` 70.0 declares requirements byte-identical to 69.0, so no transitive pin moves and every
  existing lock line still satisfies it.
- The controls, and what they do not reach. `tests/lint/test_extra_pin_consistency.py` asserts that
  constraints never contradict the lock — ceilings such as `pandas<3` included, not only `==` pins —
  that every declared extra specifier is satisfied by the locked version, that the complete DBPL stack
  is locked and within its pin, and that no integration guard asserts a version the lock contradicts.
  Parsing goes through `packaging` and PEP 503 normalisation, and a line it cannot parse is a hard
  failure: a first version matched only `^name==version$`, and three independent reviewers defeated it
  with an environment marker, an extras group, a `--hash=` suffix, spaces around `==`, a `-r` include,
  and a name respelling — each hiding a real disagreement while every control passed. Integration
  literals are read with `ast` rather than a regex, so a comment mentioning an old version no longer
  turns the suite red and a stale assert followed by a correct one no longer hides behind it. Two
  extras, `[pareto]` and `[solar]`, check nothing because their packages are deliberately absent from
  the lock; that gap is now declared in the control and fails in both directions rather than
  presenting as two passing checks. The prose declaration in `docs/MODULE_REFERENCE.md` is outside any
  automated check and stays a review responsibility.
- Each control was observed to fail before being relied on. Reverting `requirements.txt` alone fails
  four controls, `constraints.txt` alone one, the `pyproject` extra alone two, and the integration
  literal alone one; nineteen further mutants drawn from three independent reviews are each killed,
  and two guard-the-guard controls reject a parser or scanner that has gone blind.

### Security
- Update the pinned JupyterLab, PyJWT, Tornado, urllib3, and virtualenv releases to
  remediate the dependency advisories detected by the mandatory security gate, with
  the python-discovery pin advanced to satisfy virtualenv's runtime constraint.

## v15.4.0 - 2026-08-18

### Added
- **`feasibility` extra — the reproduce kit installs in one line** — `pip install -e
  ".[dev,feasibility]"` now provides everything `feasibility_reproduce/run_all.sh` needs,
  replacing the hand-typed dependency list in `HOWTO.md` §0. Composes `wind`,
  `micrositing`, `gis` and `report`, and adds `mistune` (Markdown→HTML for the PDF
  builders) and `SALib` (the global-sensitivity step, which otherwise only arrived via
  `[dev]`).
- **`[grid]` is deliberately excluded from `feasibility`, resolving a real lock conflict** —
  pandapower's scipy pin is incompatible with the pinned lock on *every* supported
  interpreter: `pandapower==3.3.0` requires `scipy~=1.15`, and 3.5.4 requires `scipy<1.17`
  on Python 3.11 and `scipy~=1.18` on 3.12, while `requirements.txt` pins `scipy==1.17.1`
  and `[dev]`'s `scipy-stubs` requires `scipy>=1.17.1`. Installing grid alongside dev
  silently downgraded scipy off the lock **and** broke the mypy gate's stubs. The grid
  screen is advisory and KPI-neutral, so `run_all.sh` step 7 now skips it with a pointer to
  an isolated `.venv-grid` rather than corrupting the environment that produces the
  committed numbers. Verified in a clean venv: `requirements.txt` + `.[dev,feasibility]`
  holds scipy at 1.17.1 with every kit dependency present. The canonical KPIs are
  unaffected either way — the canon reproduces byte-identically under scipy 1.16.3 and
  1.17.1 (#1040).
- **Kit helper scripts committed — `run_all.sh` is closer to genuinely one-shot** — steps
  2, 4, 5 and 10 called `feasibility_reproduce/lib/*.py` files that were never committed
  (the unanchored `.gitignore` `lib/` rule swallowed them until #1040). Added `mc_run.py`
  (wraps the canonical MC CLI, distils the committed summary shape, and REFUSES to emit a
  summary when `toy_fallback_count > 0` so fabricated trial KPIs can never be presented as
  evidence), `wind_provenance.py` (fresh bankable AEP + AEP tornado, both pure functions of
  the committed scenario) and `run_global_sa.py` (drives Morris/Sobol/PAWN through
  `scripts/run_global_sensitivity.py`, with a `--quick` smoke mode explicitly marked
  not-evidence-grade), alongside the two PDF builders from #1040.
- **Micro-siting stays skipped, loudly, rather than fabricated** — `optimize_layout()` needs
  a site boundary polygon and baseline turbine coordinates, and neither is committed
  anywhere in the tree; the pinned `cache/expected/layout_optimized.json` came from geometry
  that was never checked in. `wind_provenance.py` reports exactly that instead of inventing
  a boundary, which would yield an authoritative-looking uplift that is not the project's.
  Micro-siting is KPI-neutral, so the finance canon does not depend on it.
- **SessionStart hook for Claude Code on the web** — `.claude/hooks/session-start.sh`
  provisions `.venv` with the pinned lock plus the `[dev]` gate toolchain so a remote
  session can run tests and linters immediately, and puts `.venv/bin` on `PATH` via
  `CLAUDE_ENV_FILE`. Remote-only (local sessions keep `make setup`), idempotent via a
  manifest-hash stamp, and it creates a real venv because a system-interpreter install hits
  Debian's patched-setuptools `install_layout` failure on the lock's legacy sdists
  (`antlr4-python3-runtime`, `odfpy`). The heavy `[feasibility]` extra is opt-in behind
  `DUTCHBAY_INSTALL_FEASIBILITY=1` so it is not paid for on every session start.
- **D6a→D6b end-to-end through the REAL grid solvers (#923)** — the self-curtailment wiring
  was covered from both ends but never joined through the real solvers:
  `test_self_curtailment_enablement_readiness.py` drives the production chain into finance
  but substitutes a `_RecordingStubDss` for `_require_opendss`, while
  `test_curtailment_qsts_dynamics.py` runs the real solver and stops at the
  `CurtailmentShareResult` without reaching the cashflow. Nothing asserted that the real
  solve moves the finance KPIs the way the stubbed chain claims — if the stub drifted from
  `opendssdirect`'s actual behaviour, every existing test would still have passed.
  `tests/grid/test_qsts_finance_real_solver_e2e.py` closes that gap with no monkeypatch on
  the solver seam.
- **The real solver agrees with the stub, and that agreement is now pinned** — driven on the
  same demo physics the stubbed suite uses (4 h at 120 MW against a 100 MW cap = 80 MWh shed
  on 1,000 MWh gross), the real OpenDSS solve returns **exactly the 8.0 %** self-curtailment
  the stubbed suite pins as `DEMO_SELF_CURTAILMENT_DECIMAL`. Divergence between the two now
  fails a test instead of passing silently.
- **Covered end-to-end**: the composed `curtailment_pct` equals the demo self share; every
  headline KPI (projIRR, eqIRR, CFADS, NPV, max debt) moves down and correctly signed; the
  committed canon is untouched when only `finance_wiring.enabled` is off (proving the QSTS
  block alone is inert, which is why the flag can sit unflipped); and deemed-paid
  (grid-instructed) curtailment is revenue-neutral through the real chain, as the CEB SPPA
  requires.
- **andes is exercised and proven NOT to reach finance** — it ships in the lock alongside
  opendssdirect since the 3.12 migration, so the ride-through study is run here. Unlike the
  QSTS path it has no finance seam (grep-confirmed: no `ride_through` import under
  `finance/`), and the test states that intentionally so a future wiring of ride-through
  into finance has to break this test first.
- DEMO evidence only: the feeder is a synthetic 3-bus radial with no site physics. The
  deltas quantify the WIRING, never DutchBay curtailment — #923 stays user-gated on a real
  feeder model, a `kpi_oracle` before/after diff and explicit sign-off.
- **Micro-siting runs again — on an explicitly SYNTHETIC derived geometry** —
  `feasibility_reproduce/run_all.sh` step 2 could only skip, because
  `optimize_layout()` needs a site boundary polygon and baseline turbine coordinates and
  neither was ever committed (the pinned `cache/expected/layout_optimized.json` came from
  geometry that never entered the repo). `cache/micrositing_synthetic_site.yaml` now
  declares a geometry DERIVED from committed scenario parameters — array centroid
  (`era5.latitude/longitude`), turbine count, `layout.turbine_spacing_avg_m` and
  `layout_orientation` — projected into the declared UTM zone (44N → EPSG:32644) by
  `lib/synthetic_site.py`. The turbine itself is built from the **committed** OEM power
  curve (`wind_resource/config/power_curves.yaml`), so real turbine physics drives a
  fabricated layout rather than invented numbers on both sides.
- **The boundary radius is a reasoned choice, not a default** — 15 turbines at 650 m span
  9,100 m, so a 2 km radius (4 km chord) fits only ~7 of them and 5 km leaves just 900 m of
  headroom. 6 km is committed; the builder REFUSES any radius that cannot contain the array
  and names the shortfall.
- **Provenance is enforced, not merely documented** — `build_synthetic_site()` rejects any
  config whose `provenance` is not `synthetic_derived`, so a real site block can never be
  laundered through the synthetic builder. The emitted artefact is
  `layout_optimized_synthetic.json` carrying `provenance`, `not_site_representative`, the
  site-config and scenario paths and the EPSG (MRM-02) — and it deliberately does NOT
  overwrite the committed `cache/expected/layout_optimized.json`. The uplift quantifies the
  OPTIMISER WIRING, never DutchBay's siting headroom.
- **Non-convergence is surfaced, not swallowed (FIN-01)** — SLSQP reports its exit status
  only on stdout and `LayoutOptimizationResult` carries no status field, so the runner
  captures it: at the committed 200-iteration cap the run hits the limit, and both the
  console line (`WARN` + an explicit note) and the artefact (`"converged": false`) say so.
  The reported uplift is the best point reached, never presented as an optimum.
- Derivation is covered by `tests/wind/test_synthetic_site_geometry.py` (22 tests): UTM
  projection, spacing/turbine-count fidelity, the 3.0 D → 594 m cross-check against the
  committed layout, boundary containment, determinism (MRM-01), and every CESSPIT guard
  including the too-small-boundary and malformed-UTM-zone cases.

### Changed
- **Python 3.12 is now the baseline — this unblocks #923** — `requires-python` moves to
  `>=3.12` and the lock is regenerated on 3.12 with `scipy==1.18.0` / `scipy-stubs==1.18.0.1`.
  The driver is the D6b self-curtailment finance wiring: the moment
  `grid.qsts.finance_wiring.enabled` is flipped, `cashflow_v14_params` stops short-circuiting
  and pandapower becomes a **runtime dependency of the canonical path**. On 3.11 that was
  impossible to satisfy — `pandapower==3.3.0` requires `scipy~=1.15` and 3.5.4 requires
  `scipy<1.17` there, while the lock pinned `scipy==1.17.1` and `[dev]`'s `scipy-stubs`
  required `>=1.17.1`, so installing grid alongside the gate toolchain silently downgraded
  scipy off the lock **and** broke mypy's stubs. On 3.12 pandapower 3.5.x wants `scipy~=1.18`
  and all three resolve together cleanly.
- **`[grid]` is now IN the lock and composed into `[feasibility]`** — `pandapower` moves off
  the exact `==3.3.0` pin to an abstract `>=3.5,<4` floor (pyproject is the abstract source;
  the lock carries the exact pin), and `andes` / `opendssdirect` join it. `tests/grid/` goes
  from **576 passed / 19 skipped to 595 passed / 0 skipped** — every grid test now runs,
  including the andes dynamics and OpenDSS legs that had never executed in CI. The reproduce
  kit's `run_all.sh` step 7 (grid screen) no longer skips, and `[feasibility]` is once again a
  single install covering the whole kit.
- **KPI-neutral, verified** — the canon reproduces within the oracle gate under 3.12 /
  scipy 1.18. Observed drift is 1–2 ULP (`equity_irr` ~6e-16 relative, `total_cfads_usd`
  ~2e-16), roughly seven orders of magnitude inside the `pytest.approx(abs=1e-9 / rel=1e-9)`
  tolerances the canon test asserts, so **no oracle re-baseline is required**. The full suite
  passes on the regenerated lock.
- **Toolchain and CI follow the baseline** — `black`/`ruff` `target-version` to `py312`,
  `mypy` `python_version` to 3.12 (both `mypy.ini` and `[tool.mypy]`), the Dockerfile to
  `python:3.12-slim-bookworm`, `.pre-commit-config.yaml` `language_version` to `python3.12`,
  and `setup_venv.sh` + the SessionStart hook now prefer `python3.12`. The test-suite matrix
  collapses from the per-event 3.11/3.12 split (#959) to a single 3.12 leg, since 3.11 is no
  longer a supported target; the stale matrix commentary is rewritten to match, with a note on
  how to restore a second leg if a future floor/ceiling pair needs gating.
- **Still user-gated: this unblocks the #923 flag, it does not flip it.** Enabling
  `grid.qsts.finance_wiring.enabled` remains a separate, KPI-moving decision requiring a real
  feeder QSTS run, a `kpi_oracle` before/after diff and explicit sign-off (measured impact at
  8% self-curtailment: projIRR −1.01pp, eqIRR −1.64pp, min_dscr −0.0092).

### Fixed
- **F5-01 follow-through: `feasibility_reproduce/` re-baselined to the COD-aligned canon
  (#1034)** — the code correction landed in #1038, but the reproduce kit still pinned the
  superseded canon at full precision (`0.014551597740253388` / `−0.05841298678542661` /
  `1.285740985294611`, NPV −$79.27M), so any lender-facing document pulled from the kit
  reported the project ~1.6pp better on equity IRR and ~$12.5M better on NPV than the truth.
  Regenerated live at `v15.3.1`: the canon run, the 8-scenario suite (equity IRR
  −9.44%…+4.90%, every scenario NPV-negative), the 2,500-trial Monte-Carlo (equity IRR
  P10/P50/P90 −13.0/−9.1/−5.0%, NPV negative in 100% of trials, 0 toy-fallback
  substitutions), both optimizer modes (36 debt-mix candidates all negative; best −6.21%
  vs the committed −7.85%), and the study Markdown + rendered PDF. The two cache scenario
  YAMLs gain the explicit `Financing_Terms.construction_periods: 2` and the re-baselined
  `expected_results`. Wind/GIS/AEP/grid results are inputs to the finance layer, unaffected
  by an FX-timing correction, and are carried forward unchanged with that scope recorded in
  `MANIFEST.md`.
- **`.gitignore`: anchor the setuptools build-output ignores to the repo root** — the stock
  `lib/` and `lib64/` rules were unanchored, so they matched at ANY depth and silently
  swallowed `feasibility_reproduce/lib/`. That is why `run_all.sh` shipped calling helper
  scripts (`build_study_pdf.py`, `build_md_pdf.py`, `mc_run.py`, …) that were never
  committed — the "offline reproduce" kit could not actually run from a clean clone. Now
  `/lib/` and `/lib64/`, and the two PDF builders the study deliverable needs are committed.
- **`run_all.sh` / `HOWTO.md`: `mode=capex_contingency` requires `base_capex_usd`** — the
  documented command raises `ValueError` without it (`capex.usd_total` less the contingency
  line = `157206000`). `run_all.sh` also swallowed the failure via `>/dev/null 2>&1 &&`, so a
  broken step reported as a silent no-op; it now surfaces `ERR`.
- **`layout.turbine_spacing_avg_D` corrected across all 10 scenarios — stale rotor** — every
  scenario declared `3.8` "In rotor diameters (650m / 171m)", but the committed machine has
  `rotor_diameter_m: 198`, so 650 m is **3.28 D**, not 3.8. The comment carried a 171 m rotor
  from an earlier turbine model. Mullikulam (150 m rotor) was wrong in the other direction —
  650 m there is **4.33 D**. Each file is now derived from its own `rotor_diameter_m`, and the
  comment records that the field is doc-only. KPI-neutral and verified so: no code reads
  `turbine_spacing_avg_D` or `turbine_spacing_avg_m` (grep-confirmed across the tree), and the
  canon oracles are untouched. The value matters because anyone sizing a layout from the
  declared figure would space turbines ~16 % too far apart.

## v15.3.1 - 2026-08-17

### Added
- **Make the async wind path's capacity / capacity factor OPTIONAL (derive-authoritative) (#1023)**
  — on the asynchronous live-ERA5 wind job a client may now OMIT `inputs.capacity_mw` /
  `inputs.capacity_factor`. They are Optional on `WindFarmInputs` (default `None`); when omitted,
  `to_overrides()` leaves the `project.capacity_mw` / `project.capacity_factor` and
  `turbine.total_capacity_mw` keys out of the override dict, so the committed base scenario variant's
  value survives the deep-merge and the async screening seam (#997) derives + overwrites the physical
  basis from `num_turbines × turbine nameplate` and the selected `p_level`. The SYNC wizard is
  unweakened: `app/web/routes.py::_inputs_from_form` still REQUIRES both fields and rejects an
  omission with the same `pydantic.ValidationError` (`type='missing'`) shape the route already
  normalises into per-field error rows. `run_wind_job`'s `input_reconciliation` provenance note now
  tolerates a `None` submission, recording an omitted field as
  `{"submitted": null, "used": <derived>, "drift_pct": null, "superseded": false,
  "derived_only": true}` — the derived basis is still surfaced, never flagged as a supersession. The
  report assumptions register shows a `derived (screening)` placeholder for an omitted capacity /
  capacity factor instead of formatting `None`. When BOTH values are present every touched surface —
  `to_overrides()`, the reconciliation note, the assumptions rows — is byte-identical to before, and
  the canonical lender-case finance byte-oracle is unchanged (`finance/` and `analytics/` untouched;
  this is async wind-job orchestration + the wizard input surface only). New tests cover the async
  omission end-to-end (derives + succeeds through the real service seam, derived_only surfaced), the
  sync rejection of a missing / blank capacity, the `to_overrides()` byte-identity, and the report
  placeholder. Refs #974, #1023.
- **Surface the async wind path's capacity / capacity-factor supersession (#974)** — the async wind
  job already DERIVES the finance capacity (`num_turbines × turbine nameplate`) and capacity factor
  (from the selected `p_level` export) and the screening seam (#997) overwrites whatever the client
  submitted, so a mismatched submission no longer trips the CESSPIT-strict adapter drift guard. That
  overwrite was silent; `run_wind_job` now records an `input_reconciliation` note in the assessment
  provenance (submitted vs used, per-field drift percent, and a `superseded` flag past the adapter's
  0.5% tolerance) so the client is TOLD the derived physical basis superseded their advisory
  capacity / capacity factor, never left to wonder. Additive: a new key on the free-form
  `WindAssessment.provenance` dict (no contract-version change), and a no-op for a bare/legacy export
  with no derived physical keys. A new end-to-end regression test drives #974's exact case (client
  150 MW / CF 0.339 vs a 159.57 MW / P75-CF 0.228 assessment — both a capacity AND a capacity-factor
  mismatch) clean through the real service seam and asserts the surfaced supersession; unit tests cover
  the tolerance boundary and the bare-export no-op. `finance/` and `analytics/` untouched; the
  canonical lender-case byte-oracle is unchanged (this touches only the async wind-job orchestration).
  Refs #965, #974; builds on #997.
- **Async wind jobs: deterministic Weibull screening mode + genuine shear override
  (#993 / #994)** — `WindJobRequest` gains `resource_mode` (`era5` | `weibull`),
  `weibull_a` / `weibull_k`, and `shear_exponent` (CESSPIT-strict: a `weibull` job must
  carry BOTH A and k, a 422 at request time). In `weibull` mode the async job
  synthesises a deterministic, RNG-free hub-height wind series (an inverse-CDF Weibull
  quantile lattice) and feeds the SAME `WindPipeline` assessment seam — no ERA5 fetch,
  no network — so the result is identical in shape to the live path (the pipeline's MLE
  fit recovers the input A/k to ~4 significant figures). For the ERA5 path,
  `shear_exponent` now REPLACES the data-derived per-hour shear for every hour of the
  100m→hub extrapolation (`ERA5RequestConfig.shear_exponent_override`). NB: #994 as
  literally specified (`alpha_default`) only fills NaN hours and would not move AEP for a
  covered site, so the genuine per-hour override was implemented instead. All existing
  paths are byte-identical — the override defaults to `None` and `era5` mode is unchanged.
- **Async analysis jobs — redis/arq backend parity (#993 PR-B-redis)** — the async analysis
  path (`POST /v1/jobs/analysis`, MC / tornado / Morris) now runs on the durable, cross-process
  `redis` backend as well as the default in-process one, at parity with the wind-assessment job.
  A new `run_analysis_task` arq worker task (`app.jobs.worker`) runs the same `run_analysis_job`
  orchestration in a thread against the shared `RedisJobStore`, and `enqueue_analysis_job`
  produces onto the arq queue via `_enqueue_analysis_to_arq` when `DUTCHBAY_JOBS_BACKEND=redis`
  (mirroring `_enqueue_to_arq`); the previous fail-loud 501 on the redis backend is removed. The
  default `memory` backend is unchanged (byte-identical `BackgroundTasks` path). Gated on the
  optional `[jobs]` extra (arq, redis) and a live Redis, so — like the wind worker — the
  round-trip is not CI-verified; the worker import-smoke asserts the new task is registered, and
  the enqueue-to-arq dispatch is unit-tested with a faked producer. `finance/` and `analytics/`
  untouched; canonical KPIs byte-identical. With this the async analysis path (#993 PR-B) is
  complete across both backends — Monte Carlo (PR-B1), one-way tornado (PR-B2), and Morris global
  SA (PR-B3) all run either in-process (`BackgroundTasks`/`memory`) or on the durable redis/arq
  worker. Ref #788.
- **Async analysis jobs — Monte Carlo (#993 PR-B1)** — a new `POST /v1/jobs/analysis`
  runs a bounded analysis engine off the request path over the freshly-ASSESSED
  screening case, reusing the existing job lifecycle wholesale (store, `JobRecord`,
  owner isolation, the `GET /v1/jobs/{id}` status + SSE routes; Dolphin — no duplicated
  lifecycle). PR-B1 wires the canonical Monte-Carlo engine (`analysis_type='mc'`,
  200–20000 trials); `tornado` and `morris` follow. The job honours #993: it recomputes
  the active assessed case (the live capacity factor, never the stale form input) via the
  same `RunMode.SCREENING` overwrite/physical-only seam the finance path uses, then runs
  the engine on that scenario — so the risk analytics are screening-grade, never a
  bankable re-pin. Fail-loud at the request boundary (CESSPIT): the job requires
  `wind.resource_mode='weibull'` (deterministic, network-free, bounded) and a variant
  whose resolved scenario carries a list-form `monte_carlo.parameters` block
  (`lendercase`); the `redis` backend returns 501 until its arq task lands. The MC driver
  bands remain the committed lender-authored envelope; divergence from the fresh base is
  surfaced honestly in `metadata['base_outside_bounds']`, not silently re-centred.
  Additive: the public API contract bumps 1.1 → 1.2 (a new `AnalysisResult` envelope; no
  existing model changed). `finance/` and `analytics/` are untouched and the canonical
  KPIs stay byte-identical. Ref #788.
- **Async analysis jobs — tornado (#993 PR-B2)** — `POST /v1/jobs/analysis` gains
  `analysis_type='tornado'`: a bounded one-way sensitivity sweep over the freshly-ASSESSED
  screening case, reusing the same job lifecycle and screening seam as the Monte-Carlo path
  (Dolphin — no duplicated lifecycle or engine logic). Drivers come from the canonical default
  library (CAPEX, OPEX, capacity factor, tariff, corporate tax, debt tenor, plus incremental
  grid curtailment), skipping any key absent from the config so there are no flat bars. The
  sweep runs in-memory over the assessed dict, so it honours #993 (the live capacity factor,
  never the stale form input) and — unlike a path-based sweep — bypasses the frozen-bankable
  reconciliation on the fresh screening CF (#996). Fail-loud (CESSPIT): a request whose
  resolved scenario yields no drivers is rejected before the engine runs, and `metric` is
  restricted to the non-degenerate set (`project_irr`, `equity_irr`, `project_npv`). Additive:
  `tornado` is a new value carried by the existing `AnalysisResult` envelope, so there is no
  API contract bump; `finance/` and `analytics/` are untouched and the canonical KPIs stay
  byte-identical. Ref #788.
- **Async analysis jobs — Morris global sensitivity (#993 PR-B3)** — `POST /v1/jobs/analysis`
  gains `analysis_type='morris'`: a bounded Morris elementary-effects global-SA screening
  (mu_star / sigma ranking) over the freshly-ASSESSED screening case, reusing the same job
  lifecycle and screening seam as the MC and tornado paths (Dolphin). Drivers are the
  scenario's `monte_carlo.parameters`, so — like `mc` — the request boundary requires a
  non-empty list-form block (CESSPIT); `n_trajectories` is bounded 4–64. The sweep runs
  fully IN-MEMORY: the SALib problem is built from the in-memory drivers
  (`build_problem(params=...)`) and evaluated via a `raw_config` evaluator, which is the
  crucial correctness point — a path-based `run_morris(config_path)` writes the screening
  scenario to a temp file and `load_scenario_config` then trips the frozen-bankable
  `AepReconciliationError` on the fresh capacity factor (#996). The in-memory drive bypasses
  that entirely while still honouring #993 (the live CF, not the stale form input). The
  engine's native dict (per-driver mu_star/sigma, ranking, and the `flat_metric` /
  `nan_poisoned` / `masked` disclosures) is carried verbatim in the `AnalysisResult`
  envelope. SALib is a declared dependency; the real-engine test skips cleanly where it is
  absent (`importorskip`). Additive: `morris` is a new value on the existing envelope, so no
  API contract bump; `finance/` and `analytics/` are untouched and the canonical KPIs stay
  byte-identical. Ref #788.
- **Staging deployment config + Copernicus CDS endpoint (#993 PR-C, #995)** — a new
  `fly.staging.toml` provisions a separate `dutchbay-epc-model-staging` Fly app that mirrors
  the production topology (web + worker off one image, `/health` check, sin region). It keeps
  the fail-closed `DUTCHBAY_ENV="production"` auth posture — a staging app on `*.fly.dev` is a
  public surface — with JWT issuer/audience and the async job queue deliberately distinct from
  prod (`dutchbay-epc-model-staging` / `dutchbay-web-staging` / `dutchbay:wind_jobs_staging`) so
  a staging-minted token cannot be replayed against production. It also wires the Copernicus CDS
  API endpoint (#995): the non-secret `CDSAPI_URL=https://cds.climate.copernicus.eu/api` base is
  set in `[env]` of BOTH `fly.staging.toml` and the production `fly.toml` (read by
  `wind_resource/era5_retrieval.py`, which has no in-code default and is exercised by the async
  ERA5 path on both apps), while the matching `CDSAPI_KEY` stays a secret provisioned via
  `fly secrets set`. No secret value appears in either config file; the required secrets are
  documented as out-of-band runbook steps in `docs/deploy/DEPLOY.md` (now with a staging section
  and CDS entries in the env table). The `fly secrets set` runbooks — and the line printed by
  `scripts/provision_web_secrets.py` — now single-quote the credential values, because the
  pbkdf2 hash in `DUTCHBAY_API_USERS` contains `$` field separators an unquoted shell would
  expand (which would mangle the credential map so every login 401s). Deployment stays a manual
  `fly deploy -c fly.staging.toml`; CI is unchanged. Ref #788.
- **Async wind jobs surface the full screening assessment (#993)** — a `CaseResult` now
  carries an optional `wind_assessment` block exposing all three exceedance levels
  (P50/P75/P90 net AEP in GWh + net capacity factors), resource provenance and grade
  (screening — never bankable, #961), site metadata, the assessed data period, and the
  fitted wind statistics (mean wind speed, Weibull A/k). Previously the pipeline computed
  the full assessment and the job discarded all but the single billed P-level. Additive:
  the public API contract bumps 1.0 → 1.1 (a new optional field); plain finance cases
  leave it `null` and existing consumers are unaffected.
- **Readiness diagnostic for the CDS credential (#995)** — a new unversioned infra endpoint
  `GET /health/readiness` reports whether the runtime-critical Copernicus config is present —
  `CDSAPI_URL` (the non-secret endpoint) and `CDSAPI_KEY` (the secret token) — as BOOLEANS only,
  so an operator or a deploy smoke check can confirm the staging/production runtime is wired for
  live ERA5 retrieval without the route ever echoing a value. Each check is `true` iff the env
  var is set and non-blank (a whitespace-only secret reads as absent); `ready` is the AND of every
  check. The route always returns 200 — it is a diagnostic, not a gate (liveness `/health` is what
  pulls an instance) — and, like `/health`, is registered directly on the app so it sits OUTSIDE
  the `/v1` auth-gated client surface. This satisfies the #995 acceptance criterion that startup or
  health diagnostics confirm the endpoint and credential are present without exposing their values.
  Ref #788.
- **Frozen `ResourceAssessment` contract (#996 D4)** — a new, dependency-light
  `analytics/resource_contracts.py` adds a read-only `ResourceAssessment` dataclass: a
  versioned projection of a wind assessment's P50/P75/P90 net AEP + capacity factors, farm
  capacity/turbine count, report grade (`analytics.run_modes.RunMode`), and an optional
  `RunManifest` (so an instance is a self-identifying resource snapshot). Constructing one
  fails loud (CESSPIT) on two invariants: the `AEP = capacity_mw × 8760 × CF` identity for
  every P-level, and `P90 ≤ P75 ≤ P50` monotonicity of AEP and CF. A `from_assessment(...)`
  classmethod projects a `WindPipeline.run_complete_assessment` result, and the type is
  re-exported through `analytics.contracts_v14` (no import cycle — it does not subclass
  `ContractMixin`; it provides an equivalent `model_dump()`/`dict()` via `asdict`). This slice
  is purely additive and consumed nowhere yet, so the canonical KPI vector is byte-identical;
  a follow-up wires construct-and-validate into the async location-assessment path and surfaces
  the snapshot on `CaseResult`. Ref #996.
- **Validate the resource assessment on the live location-assessment path (#996 D4-wire)** — the
  async wind/analysis job's shared assessment step (`app/jobs/runner.py::default_assessment`) now
  projects its `run_complete_assessment` result into the frozen `ResourceAssessment` contract and
  carries it on `AssessmentResult`. Construction is the guard: it fails loud
  (`ResourceAssessmentError`) if the `AEP = capacity × 8760 × CF` identity (net AEP MWh→GWh,
  capacity factor percent→decimal) or the `P90 ≤ P75 ≤ P50` monotonicity is violated for the live
  assessment — the #996 "AEP validated for the active selected P-level" / monotonicity criterion,
  enforced on real pipeline output. It is lenient on ABSENCE (a bare export or partial result
  degrades to `None`, never crashing a job) and strict only on INCONSISTENCY. The downside-debt
  slice will read the assessment's P90/P50 ratio from here. Screening-grade (#961). `finance/` and
  `analytics/` untouched; canonical KPIs byte-identical. Ref #996.
- **Downside debt sizing uses the ACTIVE assessment's P90/P50 (#996 D5)** — on the async
  location-assessment path, the finance scenario is seeded from a lender-case base whose frozen
  `expected_results.net_aep_p50/p90_gwh` are unrelated to this run's assessment. A new
  `app.jobs.runner.apply_active_resource_basis` injects the freshly-assessed P50/P90 net AEP (from
  the D4-wire `ResourceAssessment`) into the assessed scenario's `expected_results`, so when the
  case binds the downside (`Financing_Terms.bind_downside`), `finance.debt_v14._resolve_downside_ratio`
  sizes the P90 gearing off the LIVE P90/P50 ratio rather than the stale committed base. Wired into
  both screening paths — `run_wind_job` and the analysis path's `_build_assessed_scenario`. Injection,
  not deletion: all other `expected_results` keys are preserved (stripping the block wholesale is the
  known regression). Byte-neutral for non-binding cases — on the screening path the only runtime reader
  of these keys is `_resolve_downside_ratio` under `bind_downside` (the bankable reconciliation is
  skipped for screening), so the canonical wind-only lender case (which does not bind downside) is
  unchanged; `test_canonical_lendercase_economics_unchanged` passes. `finance/` and `analytics/`
  untouched. Ref #996.
# changelog.d/843.added.md
- **HTMX wizard frontend (#843)** — a server-rendered multi-step wizard (`app/web/`) for the
  web service: cookie-authenticated (an httpOnly JWT reusing the existing auth), a four-step
  `WindFarmInputs` form, and a results view rendering the `CaseSurface` KPI cards, the
  sensitivity tornado and Morris/PAWN global-SA as CSS bar charts, the capital-risk headline,
  and HTML/PDF/XLSX report downloads. The UI reuses the in-process `build_case_surface` /
  `run_case_report_*` and `login_for_access_token` / `decode_token` functions (no duplicated
  finance or auth logic) and mounts on the existing FastAPI app; `htmx` is vendored, so there
  is no build toolchain. Presentation-only surface: `finance/` and `analytics/` are untouched
  and the canonical KPIs stay byte-identical. Ref #788.
# changelog.d/845.added.md
- **Deployment scaffolding (#845)** — containerize the FastAPI web surface
  (`app.api.main:app`) and the arq worker (`app.jobs.worker.WorkerSettings`) as a single
  multi-stage image, plus a Fly.io process model (public `web` + private `worker`), a
  local `docker compose` stack (web + worker + Redis), an environment template covering
  all 14 `DUTCHBAY_*` variables, an environment-driven secret-provisioning helper
  (`scripts/provision_web_secrets.py`, reusing `app.api.auth.hash_password`), a
  `docker-build` CI workflow that builds the image and polls `/health`, and a
  `docs/deploy/DEPLOY.md` runbook. Deploy-only: no change to the finance engine
  (`finance/`, `analytics/`), so the canonical KPIs stay byte-identical. Refs #788, #663.
# changelog.d/923.added.md
- **D6b enablement-readiness evidence (#923 — flag stays PARKED, canon untouched)** — the
  user-gated `grid.qsts.finance_wiring.enabled` KPI-mover is NOT enabled (its trigger, a real
  CEB feeder model at the DutchBay POC, does not exist yet); instead the readiness half is
  pinned. New `tests/finance/test_self_curtailment_enablement_readiness.py` closes the
  real-chain gate legs the #915 suite monkeypatched: flag on **without** a real feeder (the
  exact present-day state) drives the PRODUCTION QSTS→resolver→cashflow chain to an inert
  refusal and reproduces the pinned 5th-gen canon bit-for-bit end-to-end; a synthetic/demo
  feeder is refused; a real-looking feeder file without the `[grid]` extra raises the
  actionable CASPER ImportError (no silent canon). A clearly-labelled DEMO oracle pair
  (tmp synthetic 3-bus feeder + recording OpenDSS stub — NOT site physics) proves the wiring
  moves KPIs exactly as designed at an exact 8.0% self-curtailment (measured projIRR
  −1.007pp, eqIRR −1.636pp, min_dscr −0.0092, matching the #885 reference) while the
  committed scenario in the same suite stays canon, and that a deemed-paid (grid-instructed)
  schedule through the real accounting moves NOTHING (CEB SPPA). The missing-input spec —
  what the real feeder model must contain, where it plugs in, and the sign-off → canon-re-pin
  sequence — is documented in `docs/knowledge_base/grid_screening_scope.md` §7. KPI-neutral;
  committed scenarios byte-identical.
# changelog.d/958.added.md
- **Wired GWTF R24's advertised docstring-coverage lint test (#958)** — R24 claimed enforcement
  by a "lint test (`test_docstring_coverage.py`)" that existed nowhere in the tree. Added the real
  `tests/lint/test_docstring_coverage.py`: it statically measures public-API docstring coverage per
  top-level package via `ast` (never importing the target, so no optional-dependency exposure and no
  effect on the coverage denominator) and gates a per-package **ratchet floor** — api 63%, analytics
  85.5%, finance 91% — that fails on regression (the moment new public code lands without a docstring)
  and nudges the floor up once a package climbs well above it, mirroring
  `test_no_direct_finance_pipeline_imports.py`. R24's enforcement text was corrected in the same
  change to describe this ratchet floor and the correct `tests/lint/` path instead of the never-true
  "checks that all public functions have non-empty docstrings" (a strict 100% gate would fail today);
  `test_r24_text_matches_reality` pins that doc<->code reconciliation. Docs/tests only — `finance/`
  and `analytics/` logic untouched, so the canonical KPIs stay byte-identical. Ref register §4.3 DOC1.
# changelog.d/964.added.md
- **External-methodology validation for the five untested areas (#964)** — the 2026-07-12
  credibility pass left five headline methods carrying no outside citation (returns numerics,
  covenants/DSRA, tail-risk estimators, solar AEP, FX/curtailment) plus one unconfirmed
  characterisation (QMC star-discrepancy). New `tests/research/test_methodology_validation_5areas.py`
  (16 tests) re-derives each engine surface against an **independent** external reference and
  asserts equality: IRR/NPV/XIRR vs `numpy_financial` and the discounted-cashflow/NPV-root
  definitions; CVaR/ES vs the Acerbi–Tasche tail-mean AND the Rockafellar–Uryasev minimisation;
  the Wilson interval vs `scipy.stats.binomtest`; the Conover order-statistic CI vs exact
  `scipy.stats.binom` coverage; the solar exceedance z-table and P75/P90 vs `scipy.stats.norm.ppf`
  and the IEC 61724-1 / IEA-PVPS Task 13 normal-quantile + RSS closed form; the FX forward vs
  covered interest parity; the FX-VaR (`compute_fx_risk_profile` **called on a real block**) vs an
  independent (1−hedge)·hard-currency·shock reference that fails on the historical inverted-exposure
  bug; and the CEB-SPPA deemed-energy curtailment treatment (deemed-paid never
  haircuts; only self-curtailment is a real loss; seam default-off). `docs/METHODOLOGY_VALIDATION_5AREAS.md`
  records the real citations and verdicts (all five **confirmed**; fund-at-close 6-month DSRA
  corroborated as market-standard, i.e. NOT a gap) and **flags** the `analytics/sensitivity/optimizer.py`
  "Koksma–Hlawka error bounds" docstring as an overstated LHS-vs-QMC characterisation (cosmetic,
  no KPI, no pipeline caller) for a separate docstring dolphin — documented, not silently patched.
  Verification-only: no engine number changes; the frozen 5th-gen canon stays byte-identical.
- **Module reference document.** Added `docs/MODULE_REFERENCE.md`, a single per-module
  reference covering every top-level package (entry points, `analytics/` and its sub-packages,
  `finance/`, `wind_resource/`, `solar_resource/`, `app/`, `api/`, `scripts/`). For each it
  states purpose, design reasoning, a key-modules table, the academic/methodological grounding
  cited in the code, and disclosed interfaces and limitations. Includes an architecture
  overview, an aggregated academic-grounding index, and a limitations/bankability section.
  Documentation only.
- **Solar-only and hybrid+BESS lender scenarios for the cross-technology comparison (#821, #745 follow-up).**
  Added two bankable-input lender configs — `scenarios/dutchbay_solar_only_2025Q4.yaml` (150 MWac
  fixed-tilt PV, CF 0.1685 on the frozen PVGIS TMY) and `scenarios/dutchbay_hybrid_bess_2025Q4.yaml`
  (the wind+solar hybrid with a co-located 50 MW/200 MWh capacity-charge BESS whose $25M turnkey
  capex is financed, BESS-3) — on the SAME lender debt/tax/FX/WACC stack as the wind lendercase, so
  the #745 tech-comparison table now supports the full 4-way (wind / solar / hybrid / hybrid+BESS)
  set. Comparison-only: KPI-neutral, the committed 5th-gen wind canon is untouched and the wind
  column still reconciles to it byte-for-byte.
- **Coastal-appropriate wake parametrization + wake-loss sensitivity disclosure (#832, epic #827).**
  The live PyWake path (`resource.wake.model_live`) can now take a **config-driven ambient
  turbulence intensity** via `resource.wake.turbulence_intensity`, which sets the
  Bastankhah–Porté-Agel Gaussian growth rate through the shared closure
  `wind_resource.bankable_aep.gaussian_k_star` (`k* = 0.38·TI + 0.004`) — the correct lever for a
  low-roughness coastal site (NOT the Jensen "0.04" constant, which does not map onto `k*`).
  **DEFAULT-OFF / canon byte-identical:** an unset TI reproduces the engine kernel default
  `DEFAULT_TURBULENCE_INTENSITY = 0.10`, i.e. today's exact `k*` and wake loss; the frozen-config
  headline (7.28%) and the committed finance canon are untouched (projIRR/eqIRR/min_dscr unchanged).
  Supplied TI is CESSPIT-strict — a fraction in `(0, 1]` or it fails loud (no silent clamp/coerce
  that would quietly move the modelled AEP). New `wake_loss_ti_sensitivity()` recomputes array wake
  loss over a TI grid on the real layout + wind rose (`WakeTISensitivity` with a per-0.01-TI slope) —
  the honest-economics disclosure; the DutchBay single-row screening gives ≈ **−0.13 pp wake loss per
  +0.01 TI** (lower coastal TI *raises* wake loss for a dense row — layout-specific, so "coastal ⇒
  lower wake" must not be baked in blind). Documented in
  `docs/knowledge_base/02_dutch_bay_project_dossier.md` §2.1 as a **provenance-tagged assumption**
  pending mast/lidar validation; enabling a non-default coastal TI (which moves modelled AEP) stays a
  separate, **oracle-gated (`kpi_oracle.py`) and adversarially-reviewed** step — never folded in here.
- **Result-surfacing API contract (`#844`, #788 P1)** — a typed, chart-ready server-side
  contract for the wizard client (no UI; the frontend stack #843 is still a user gate).
  `POST /cases/surface` returns `CaseSurface` — lender KPI cards (each with the report's own
  display string), the sensitivity tornado, both global-SA (Morris + PAWN) charts, the #657
  capital-risk headline, and artifact download links — projected from the SAME `ReportContext`
  the PDF renders (`app/api/surface.py`, pure re-shaping, KPI-neutral by construction). Adds
  `POST /cases/report.xlsx` streaming the existing executive workbook. Supplementary charts
  degrade to `null` exactly as the report omits them (CASPER). `tests/app/test_surface_contract.py`
  pins the response shape (frozen field sets + projected values + a real .xlsx download), not a
  bare 200.
- **Live-PyWake activation from a DERIVED directional rose (KPI-moving, DEFAULT-OFF, #853.3).**
  The live wake path (`analytics.wind.aep_summary_builder._resolve_wake_loss`, gated on
  `resource.wake.model_live: true`) can now consume the DERIVED directional `wind_rose_freq` —
  the per-sector frequencies binned by the canonical `analytics.wind.wind_rose.build_wind_rose`
  from a real met-convention direction series (e.g. the #853.1 production `wd_100m`) — instead of
  a hand-typed `wind_rose_freq`. This is gated on a NEW explicit opt-in
  `resource.wake.use_derived_rose` that **DEFAULTS FALSE** (CESSPIT-strict): when unset/false the
  resolution is byte-identical to the pre-#853.3 path (an explicit `wind_rose_freq` is still
  required and consumed unchanged; the frozen `resource.losses.wake_loss_pct` headline — the
  canonical 7.28% — is untouched). When ON the rose is derived from `resource.wake.direction_deg`
  (or, failing that, `resource.wind_rose.direction_deg`), sector count from
  `resource.wake.wind_rose_sectors` (default 12); a missing/degenerate series or a redundant
  explicit `wind_rose_freq` FAILS LOUD rather than silently degrading to an omnidirectional rose.
  The `wake_source` disclosure gains a rose-provenance suffix (`pywake_live:<model>:config_freq`
  vs `pywake_live:<model>:derived:<n>sec`). Enabling it MOVES the headline wake loss (real
  sectoral frequencies vs the frozen offline value) and is therefore a separate, user-gated,
  oracle-gated (`kpi_oracle.py` before/after) step — NOT this change. Canon byte-identical with the
  flag off (`tests/finance/test_multitech_generation.py` projIRR / eqIRR / min_dscr unchanged;
  frozen 7.28% wake oracle unchanged).
- **Wind direction through the ERA5 production path + polar wind-rose plot (KPI-neutral, #853.1/#853.2).**
  `wind_resource/era5_retrieval.py::build_hub_height_series` now derives met-convention wind
  direction (`wd_10m`/`wd_100m`) from the same u/v components as the speed — reusing the exact
  formula from the legacy gridded fetcher (`(180 + degrees(arctan2(u, v))) % 360`) — so a
  directional wind rose can be built from the actual production run (not only a config-supplied
  `resource.wind_rose.direction_deg`). `run()` surfaces this rose (via the canonical
  `analytics.wind.wind_rose.build_wind_rose`, with the #826 calm-exclusion / energy-rose /
  sectorwise-Weibull enrichment) under `result["wind_rose"]`, config-first sector count
  (`download.wind_rose_sectors`, default 12). The report layer (`app/reports/wind_rose_plot.py`)
  renders that block as a `projection='polar'` plot embedded as a self-contained base64 PNG in the
  WIND resource sub-chapter, with matplotlib guarded at call-time (CASPER — degrades to the
  frequency table alone when absent). Display/derivation only — the derived rose feeds no
  wake-loss / AEP path (the KPI-moving live-PyWake activation is the separate oracle-gated #853.3);
  canon byte-identical.
# changelog.d/863.added.md
- **BESS standalone project-economics module (`finance/bess_project_economics.py`, #863)** —
  translates the real 2025 Sri Lankan BESS commercial inputs into project economics, opt-in and
  **default-off**. Extends (does not duplicate) the existing BESS layer: revenue and degradation
  reuse `finance.bess_revenue` (`resolve_bess_specs` / `bess_revenue_lkr_for_year` /
  `mdsc_soh_for_year` / augmentation), the read-only LCOS reuses `finance.bess_lcos`, IRR/NPV
  reuse `finance.irr` (R7 single source of truth), and USD→LKR reuses the config-first FX routine
  `finance.cashflow_v14_fx._fx_curve` (no hardcoded rate). Genuinely new pieces:
  (1) **landed capex** from a Huawei-LUNA2000-style CIF quote structure (equipment CIF + optional
  15-yr warranties + freight) + a Sri Lanka customs/duty layer ("extra at actual", buyer scope) +
  FX → landed USD/LKR; (2) the **CEB effective-cost curve** (`effective LKR/kWh = annual capacity
  charge ÷ degradation-adjusted annual discharge`, 400 cycles/yr, 2.5%/yr fade), which — matching
  the CEB `BESS Energy Cost` doc — **EXCLUDES charging cost** (disclosed, not hidden); (3) the
  **separate charging-cost lever** the CEB method omits (`energy_to_charge × charging_tariff ×
  1/RTE`); (4) a **standalone BESS cashflow → IRR/NPV/LCOS** (landed capex at t0, then capacity
  revenue − opex − charging − warranty draws − augmentation). Provenance cited to the real
  primary-source docs (Huawei CIF `251002 - Price Offer`, CEB `TENDER RESULTS.xlsx`, CEB
  `BESS Energy Cost`). **KPI-neutral / byte-identical:** the module is reached only through
  `compute_bess_project_economics`, gated on an explicit `bess_economics.enabled: true`, and is
  imported by nothing on the committed cashflow path — the frozen 5th-gen canon is unchanged
  (projIRR 0.014551597740253388 / eqIRR −0.05841298678542661 / min_dscr 1.285740985294611). The
  capacity-charge / degradation / charging levers are **KPI-moving when wired into a committed
  scenario**; that wiring is a separate, user-gated step (NOT this change). 50 new tests, 97.7%
  module coverage; all economics hand-checked against independent `numpy_financial`.
- **Combined frequency-droop study with an ENPPC 6-group plant controller** (`analytics/grid/hybrid/frequency_response.py`, `analytics/grid/hybrid/__init__.py`, `analytics/contracts_v14.py`, `analytics/grid/grid_interface_schema.py`, #881 D5c) — the second HYBRID-plant grid screen: where the D7 sizer (`analytics/grid/frequency_response.py`) answers the STATIC de-load COST of a droop obligation, this new module answers the COMBINED-FLEET, EVENT question. For a frequency event Δf it GENERALISES the Envision ENPPC (plant power controller) 6-group logic — config keys `ppc.groups` / per-group `freq_droop_pct` / `p_priority_order` — as a PPC AGGREGATE-FILL model (the ENPPC is a supervisory plant-level controller, not a set of independent per-turbine governors). Each group's OWN droop share is `ΔP_g = (|Δf|/f_n)/R_g · P_rated_g`; the PLANT OBLIGATION the controller must meet is their SUM. The PPC then walks `p_priority_order` and dispatches each group up to its physical HEADROOM against the running residual obligation (`take = min(headroom_g, residual)`), so a higher-priority group with spare headroom covers the shortfall a lower-priority group cannot — the priority order is LOAD-BEARING (reordering it changes the delivered split and which BESS group is SOC-limited-out). Group headroom is the maximum the PPC could dispatch it to: for up-regulation a wind group's spinning/de-load headroom = rating minus current output; for down-regulation the current output shed toward zero. A **BESS group re-uses the ONE shared D5a SOC model** (`bess_soc_state` + `split_reserves`): its up-regulation is a DISCHARGE whose energy to SUSTAIN its converter power headroom over the mandated window (`MW · sustain_s / 3600`) is requested as the DISCHARGE-direction `frequency_mwh` reserve — honouring the D5a no-double-count invariant (the same MWh is never claimed by firming AND frequency), and a group whose SOC energy cannot sustain that headroom is capped below its power rating; `soc_limited` records when the PPC actually dispatched it up to that SOC-bound cap (physical evidence, not a hypothetical). NO battery energy accounting is re-derived here. The settling frequency is estimated (quasi-steady advisory proxy) from the delivered fraction and screened against the grid-code continuous ride-through band → `band_compliant`; `response_adequate` reports whether the delivered response met the plant obligation. Two frozen advisory result types are added to `analytics.contracts_v14` (CCCDIR): `FreqResponseResult` (the plant-level study) and its per-group line item `GroupDroopContribution` (the dispatch audit trail — own droop share, headroom, delivered). NO SPURIOUS PASS: every verdict derives from PHYSICAL evidence (delivered vs obligation MW, settling frequency vs band); the response can never exceed the total fleet headroom; where a quantity is not established (a zero-command event, or the un-modelled dynamic ANDES nadir) an explicit `None` / NOT-RUN with a stated reason is returned — the ANDES dynamic frequency solve is reached ONLY through the shared D4a `run_ride_through_case` machinery at call-time and, because the D4a core does not model a frequency excursion yet, `dynamic_nadir_hz` is returned NOT-RUN (never fabricated from the closed-form estimate). CASPER: the split MATH is pure Python and imports NO grid library at module scope (the module imports cleanly WITHOUT the `[grid]` extra). CESSPIT: the new `grid.ppc` block (groups + priority order) is strict-validated (present-only, no silent defaults; up to 6 groups; positive rating + droop; a priority order naming exactly the groups once each) via a conditional rule in `validate_grid_block`, gated so it fires ONLY when a `ppc` block is declared — every scenario without the hybrid frequency study is byte-identical. Default-off / advisory-only (`bankable=False`): nothing here feeds the finance engine, so committed-scenario KPIs are byte-identical (project IRR 0.014551597740253388 / equity IRR −0.05841298678542661 / min DSCR 1.285740985294611 unchanged). Grid-free tests carry 100% coverage of the new module (the ENPPC per-group droop shares reproducing a known event, the LOAD-BEARING priority order changing the delivered split and the SOC-limited-out verdict, up/down-regulation headroom, the BESS SOC-energy limit + no-double-count-with-firming via the shared D5a model, band-compliance / adequacy / every NOT-RUN branch, and every CESSPIT raise); a `grid`-marked companion exercises the shared-D4a dynamic path live and asserts the NOT-RUN nadir discipline.
- **Grid D6a — OpenDSSDirect QSTS curtailment engine + advisory deemed-vs-self split** (`analytics/grid/curtailment_qsts.py`, `analytics/contracts_v14.py`, `analytics/grid/grid_interface_schema.py`, #882 D6a) — a quasi-static time-series (QSTS) curtailment engine that runs over a REAL feeder model, injects the hybrid plant's per-timestep generation behind ONE point-of-connection (POC) export cap, integrates the curtailed energy over the horizon, and SPLITS it the way the CEB SPPA does. (a) **Deemed-paid / grid-instructed** curtailment — an operator dispatch / upstream-feeder-limit instruction; under the CEB standardised PPA this is PAID as deemed energy, so it must NOT haircut revenue → KPI-NEUTRAL. It is an EXPLICIT INPUT — the committed `grid.qsts.grid_instructed_profile_mw` (the real utility schedule), or all-zeros when none is supplied — NOT inferred from a QSTS monitor heuristic: a bare power-flow cannot honestly derive operator instructions, and deriving deemed from an `(export − cap)` breach would DOUBLE-COUNT the same above-cap MWh as both self and deemed (a real bug caught in review). (b) **Self-curtailed** — the plant physically sheds its OWN excess above the export cap: this IS what the QSTS establishes (generation vs the cap, its real competency), a REAL energy loss, the SOLE future KPI-mover, wired to finance later by D6b (NOT here). Hybrid curtailment-sharing under one export cap with **BESS charge-from-surplus**: surplus that would be self-curtailed is instead absorbed into the shared D5a SoC model (`split_reserves` curtailment-absorption CHARGE reserve, bounded by `chargeable_mwh`), so the battery converts a would-be loss into stored energy WITHOUT creating energy from nothing (`self_curtailed = surplus − bess_absorbed ≥ 0`, `bess_absorbed ≤ chargeable headroom`). The operating SoC (`grid.qsts.bess.soc_fraction`) is STRICT — never silently defaulted to mid-window, since it caps absorption and therefore the KPI-mover (an optimistic default would understate the self-curtailment loss). Every quantity is an INTEGRAL of physical evidence (export-cap breaches of the injected generation, the committed instruction schedule, SoC headroom), NEVER a solver-convergence flag — the energy-conservation identity is a real assertion at emit (NO SPURIOUS PASS). Emits a new frozen advisory `CurtailmentShareResult` (CCCDIR: added to `contracts_v14`, `bankable=False`) carrying the deemed-vs-self split, the pre/post-BESS self-curtailment, the BESS-absorbed energy, and the shares/hours; NOT-RUN paths return `ran=False` with every energy field `None` and a `reason`. **Real feeder vs synthetic/demo — no fabricated number**: the study is gated behind `grid.qsts.enabled` (default FALSE) and REQUIRES a real `grid.qsts.feeder_model_path`; a synthetic/demo feeder is a smoke test only and REFUSES to overwrite the real loss placeholder (inert). Default-off / no-feeder / synthetic → inert `None`, not a fabricated zero-loss pass. A new present-only CESSPIT conditional (`grid.qsts` in `grid_interface_schema.validate_grid_block`) strict-validates `qsts.enabled` as a bool and requires `feeder_model_path` only when enabled — grid scenarios without a `qsts` block are byte-identical. CASPER: `opendssdirect` is guarded at call-time via `_require_opendss` (base install never imports it; the module imports cleanly grid-free). Advisory / KPI-neutral — no finance path yet, so committed-scenario KPIs are byte-identical (project IRR 0.014551597740253388 / equity IRR −0.05841298678542661 / min DSCR 1.285740985294611 unchanged). Grid-free tests carry 100% coverage of the new module (the deemed-vs-self split math, the BESS charge-from-surplus energy balance, the energy-conservation invariant's every violation branch, all gating/inert branches, the synthetic-feeder refusal, and every CESSPIT strict-input raise); a `[grid]`-marked dynamics test exercises the live OpenDSS QSTS solve over a real feeder master.
- **Advisory grid-screening report + un-suppressible SCREENING-not-bankable / EMT-gap caveat (#884, D8, epic #870).**
  Added `app/reports/grid_screening_emit.py` — the opt-in, latency-gated caller that SURFACES the
  in-house design-stage grid study (D1–D7 screens: SCR@POC / GFL-vs-GFM, reactive PQ-box Mvar
  shortfall, SCR-coupled harmonics/flicker, RMS ride-through, hybrid-POC composite SCR, combined
  frequency-droop, QSTS curtailment split) in a STANDALONE advisory HTML report. Wired into
  `run_full_pipeline_v14.py` behind `emit_grid_screen:false` (the default), exactly mirroring the
  three sibling emitters (`capital_risk`/`interaction_grid`/`tech_comparison`): the heavy screens
  run on the batch path only, never the synchronous HTTP report route (the #645 latency ledger).
  **The grid study is ADVISORY (`bankable=false`) and NEVER feeds finance** — the committed canon is
  oracle byte-identical whether or not the report runs (projIRR / eqIRR / min_dscr unchanged; nothing
  enters CFADS / IRR / DSCR). Every grid surface carries the machine-stamped, **un-suppressible**
  SCREENING / DESIGN-STAGE-ONLY caveat, the EMT-gap boundary (ANDES/pandapower are RMS/phasor only; a
  marginal SCR &lt;2–3 is stamped "EMT confirmation required", never sign-off) and the real #868
  CEB (2025/003/C) / NSO (2026/001/C) tender evidence that makes the boundary EVIDENCED, not abstract
  — none of which is removable by config. The report SURFACES provenance (the
  `surface-provenance-in-presentation-layer` directive): the resolved `[grid]` pin set
  (pandapower==3.3.0 / andes&gt;=2.0 / opendssdirect.py&gt;=0.9.4) with the CASPER
  available-vs-degraded state of each optional engine, and the verification discipline (adversarially
  reviewed, KPI-neutral / oracle byte-identical, degrades gracefully). CASPER: a missing `[grid]`
  engine or a screen-specific config gap degrades that screen to an honest "not run" state surfaced in
  the report, it does not crash. Ships `docs/knowledge_base/grid_screening_scope.md`. 100% coverage on
  the new emitter; the finance canon is byte-identical.
- **Finance loss-key wiring of ONLY the self-curtailment fraction — the sole KPI-mover of
  grid-epic #870, DEFAULT-OFF (#885, D6b).** New `finance.self_curtailment_v14` composes the
  plant's OWN physical export-cap shed (`CurtailmentShareResult.self_curtailed_pct`, the D6a
  QSTS split, after BESS recovery) into the existing first-class `curtailment_pct` loss key,
  so a real self-curtailment reduces net energy → CFADS → project/equity IRR and min DSCR.
  The **deemed-paid / grid-instructed** fraction is NEVER read — under the CEB standardised
  PPA it is paid as deemed energy and must stay KPI-neutral. The wiring is behind an explicit
  opt-in that DEFAULTS OFF (`grid.qsts.finance_wiring.enabled: true`, requiring the QSTS to be
  enabled against a real feeder); with it absent — every committed scenario — the resolver
  short-circuits to 0.0 before any grid/QSTS import and the composition returns the input
  verbatim, so the committed 5th-gen canon is byte-identical (projIRR 0.014551597740253388 /
  eqIRR -0.05841298678542661 / min_dscr 1.285740985294611 unchanged). Composition is
  multiplicative (`1-(1-config)(1-self)`), so grid_loss / config-curtailment / grid_outage do
  not double-count. A `kpi_oracle`-style before/after test drives the FULL pipeline and asserts
  a real, correctly-signed KPI move when enabled (8% self-curtailment: projIRR 1.455% → 0.448%,
  eqIRR -5.84% → -7.48%, min_dscr 1.2857 → 1.2766, CFADS -$16.3M), while a 30-35% deemed-paid
  share leaves every KPI byte-identical. Enabling this on a committed scenario is a separate,
  user-gated decision.
- **Real HVRT-swell + frequency-excursion ride-through dynamics** (`analytics/grid/ride_through.py`, `analytics/grid/hybrid/frequency_response.py`, `analytics/contracts_v14.py`, #892 D4b, follow-up to D4a #875) — the shared ANDES RMS ride-through core now PHYSICALLY MODELS the two cases that D4a returned as honest NOT-RUN (`rode_through=None`): **HVRT** (a shunt `Fault` can only DIP voltage, never SWELL it) and **frequency** (no excursion was applied). Each now applies a real disturbance and derives its verdict from PHYSICAL EVIDENCE — never from solver convergence.
  - **HVRT (over-voltage swell)** — a **FULL LOAD REJECTION**: every `PQ` load is `Toggle`d OFF mid-run so the freed real+reactive power swells the buses. (Rejecting a single load on a stiff test network only lifts the bus ~1.07 pu — below the 1.10 entry — so nothing is exercised; a full rejection is the classic HVRT stimulus and reliably drives the peak past the entry pu — empirically ~1.26 pu on ieee14.) The verdict (`hvrt_rode_through`) requires a MEASURED peak above the HVRT entry pu (else NOT-RUN — the over-voltage path was never exercised), then `rode_through=False` when the IBR tripped, the peak reached the over-voltage INSTANTANEOUS-trip edge (`ov_trip_pu`, seeded from the D0 fixture `volt_trip_pu.overvoltage` shortest-clearing setpoint), or the bus failed to settle back at/below the entry pu; `True` only when a real swell settled back with no trip.
  - **Frequency excursion** — a **generator trip** (default; a `GENROU` machine `Toggle`d off → under-frequency) or a **load step** (over-frequency). The verdict (`frequency_rode_through`) reads the measured nadir/zenith (`freq_extreme_hz` = the extreme furthest from nominal, from the machine-speed `omega` states) and requires it to leave the continuous band (else NOT-RUN), then `False` on IBR trip / reaching the instantaneous under-over-frequency trip band (`freq_trip_hz`, from the fixture shortest-clearing setpoints) / failing to settle back inside the band; `True` otherwise.
  - **Hardened IBR trip detection** (`_any_ibr_tripped`) — trip detection now draws on TWO independent lines of physical evidence: the model online flag `u` AND a CURRENT-INJECTION collapse (an IBR whose converter current went to ~0 by the final step despite being non-zero earlier — a blocked/tripped converter a `u`-only check would miss). Returns `None` (UNREADABLE → the verdict refuses to certify) when NEITHER line is legible. The frequency case reads IBR-ONLY trip evidence (excluding `GENROU`) so its intended generator-trip disturbance is not mis-read as a compliance failure.
  - **D5c dynamic nadir is now REAL** — `analytics.grid.hybrid.frequency_response._attempt_dynamic_nadir` propagates the measured `freq_extreme_hz` from the D4b frequency case (via the new `RideThroughResult.freq_extreme_hz` field) instead of the D4a NOT-RUN. The honest-None contract is PRESERVED: the nadir stays `None` on a gate-off run, a case-setup failure, an unmeasured frequency var, or (CASPER) when the `[grid]` extra is absent — NEVER fabricated from the closed-form settling estimate.
  - **NO SPURIOUS PASS** — a verdict comes only from measured physical evidence (peak/nadir vs the envelope + trip curve + trip status). A disturbance that fails to move the quantity past its entry threshold, an unreadable trip status, or a candidate case with no device to actuate stays an honest NOT-RUN; a diverged/early-terminated solve UNDER an applied disturbance is a real COLLAPSE (`rode_through=False`), not None.
  - **CASPER / KPI-neutral** — `andes` is still reached ONLY through the call-time `_require_andes` guard; the module imports cleanly without `[grid]`. Every result is ADVISORY (`bankable=False`); nothing feeds the finance engine, so committed-scenario KPIs are byte-identical (project IRR 0.014551597740253388 / equity IRR −0.05841298678542661 / min DSCR 1.285740985294611 unchanged). `RideThroughResult.freq_extreme_hz` is a new optional field defaulted `None` (byte-identical for the voltage cases and every non-frequency emitter). Grid-free tests carry 100% coverage of `ride_through.py` (the trip-table parsers, the HVRT/frequency verdicts + dynamic reducers, `freq_extreme_hz`, and every NOT-RUN branch); the `grid`-marked companion exercises the live ANDES HVRT/frequency solves and includes a FAILURE regression for each (a disturbance that must NOT ride through → `rode_through=False`).
- **Solar long-term GHI trend -> ResourceTrend workbook sheet** (`solar_resource/long_term_trend.py`, #727) — the SOLAR analogue of the wind trend (#656). Runs Mann-Kendall + Sen's-slope (Theil-Sen) on a multi-decade annual global-horizontal-irradiance (GHI) series, classifies decadal variability vs a secular dimming/brightening trend (IEC 61724-1 / IEA-PVPS Task 13), and emits the SAME JSON-safe `long_term_trend` block the wind producer does via `build_solar_resource_trend_export_block`, with an explicit short-record degrade (`{"analyzed": false}`, <10 distinct years). The multi-decade GHI series is a FROZEN input (documented source: PVGIS SARAH-3) — never fetched live here or in tests, following the #656/#469 discipline. The finance-CLI Executive Workbook consumer gains `resource_trend_df_from_solar_export` and `emit_executive_workbook_from_pipeline(..., solar_export=...)`; the workbook fills ONE "ResourceTrend" sheet (wind takes precedence on a wind+solar hybrid — DutchBay is wind-primary and has the longer record). The per-period AEP/CF are a first-order linear GHI-ratio proxy of the full-record P50 (not a pvlib re-run); this basis is stated IN the artifact (a caveated table header + a workbook "Method" row) and rounded to avoid false precision, so a lender never reads it as a precise modelled P50. A zero-variance GHI series degrades to a JSON-safe no-trend (no NaN statistics). Tidal (deterministic) and BESS (no resource series) carry no trend, per the issue. Opt-in, default-off, pvlib-free and network-free; report-only and KPI-neutral (committed scenario KPIs byte-identical).
Infeasibility diagnostics + optimization audit log (#741): when a
capital-structure / single-parameter optimizer search finds no feasible
candidate, the result now carries a structured `InfeasibilityDiagnostics`
(per-covenant which bound was violated, the required vs the closest achieved
value, the signed shortfall, and how many candidates it bound) plus a
lightweight `OptimizationAuditLog` (method, evaluations, iterations, final
status, binding constraints) via new `analytics.infeasibility_diagnostics`.
Populated ONLY on the infeasible path — a feasible solve leaves `diagnostics`
and `audit_log` at `None` and is byte-identical to before (opt-in analysis
optimizers only; never read by `run_v14_pipeline`).
- **Project-boundary polygon clip of wind/AEP rasters** (`analytics.gis.boundary_clip`, #825 — revives falsely-closed #21) — `clip_to_polygon()` masks a single-band GeoTIFF (e.g. a #20 WS150/CF/AEP export) to a project-boundary polygon via `rasterio.mask`, writing a clipped GeoTIFF + `.prov.json` sidecar + `DataLake_Manifest_All.json` entry, plus a clipped-domain stats block (cos(latitude) area-weighted mean / min / max / in-polygon cell count). Ships an **explicitly illustrative** placeholder boundary `wind_resource/config/DutchBay_ProjectArea.geojson` (NOT a surveyed boundary — replace before real use). CASPER-guarded on the `[gis]` extra. KPI-neutral: clipped rasters/stats feed QGIS/lender reporting only, not any AEP/energy/finance calc.
- **Wind-rose speed enrichment** (`analytics.wind.wind_rose.build_wind_rose`, #826) — optional co-indexed `ws_series` adds calm-exclusion (`calm_limit`, default 2.0 m/s met convention), per-sector mean speed, an energy rose (per-sector share of `fᵢ·⟨vᵢ³⟩`, normalised to 1), and a sectorwise Weibull `(A, k)` fit (`scipy weibull_min`, `floc=0`; sparse sectors report `None`). KPI-neutral: the direction-only path is byte-identical when no speeds are supplied, and this remains display/provenance only — not wired into the wake loss or AEP.
- Ingest Global Wind Atlas 250 m GeoTIFFs as an external, provenance-stamped reference
  raster layer in the GIS export/QGIS stack, clearly distinguished from the interpolated
  ERA5 "fine" grid and deliberately not wired into the AEP/KPI path (#828).
- **DEM ingest + terrain layers** (`analytics/gis/dem_ingest.py`, #829) — clip a local Copernicus GLO-30 (SRTM 1-arcsec fallback) DEM to a config bbox and derive elevation/slope/aspect/hillshade GeoTIFFs (Horn 3x3 kernel) with provenance sidecars + manifest entry, CASPER-guarded on the `[gis]` extra. Slope is physically correct by default: a geographic-CRS DEM (degree spacing — GLO-30's native grid) auto-converts pixel size to metres with latitude-aware per-axis factors, with an optional explicit `z_factor` override. Terrain input for the RIX diagnostic (#831) and slope-threshold siting mask (#833). KPI-neutral, add-only.
- **ESA WorldCover -> roughness-length (z0) raster** (`analytics.gis.landcover_roughness`, #830) — reclass an ESA WorldCover ~10 m land-cover GeoTIFF to a cited land-cover-class -> z0 (metres) lookup (WMO/Davenport-Wieringa, config-overridable) and export a provenance-stamped z0 GeoTIFF + manifest entry. KPI-neutral: not wired into any AEP/energy calc.
- **RIX / ΔRIX terrain-ruggedness envelope diagnostic** (`analytics.gis.rix`, #831) — compute the Ruggedness Index (RIX = fraction of terrain within a radius steeper than a critical slope, config default 0.3 ≈ 16.7°) from the DEM slope raster (#829), report ΔRIX = RIX(turbine) − RIX(reference/mast), and DISCLOSE when |ΔRIX| exceeds a config threshold (default 5%) — the point above which linear-flow / reanalysis (WAsP / ERA5) assumptions need a terrain correction (Mortensen, Bowen & Antoniou 2006). Config-first (critical slope, radius, threshold); NaN nodata excluded from the steep-fraction; optional provenance-stamped RIX GeoTIFF export via the #20 helpers (CASPER-guarded). KPI-neutral read-only diagnostic — not wired into any AEP/energy/finance calc.
- **Constraint/exclusion buildable-area mask** (`analytics/gis/exclusion_mask.py`, #833) —
  build a Boolean buildable-area siting mask (`True` == a turbine may be sited) from
  config-first inputs: per-class setback buffers (`shapely.buffer` around dwelling/road/
  grid point/line features by their own distances), protected-area/wetland exclusion
  polygons, and a slope-threshold mask (`slope > slope_max`) from the #829 DEM slope layer
  (array or GeoTIFF). The exclusions are unioned and the buildable mask is their complement,
  optionally clipped to a site-boundary polygon (reuses `analytics.gis.boundary_clip` when
  present, else an in-array clip). Rasterised to a Boolean GeoTIFF + `.prov.json` + a
  `DataLake_Manifest_All.json` entry via the #20 exporter helpers, CASPER-guarded on the
  `[gis]` extra (rasterio + shapely). Diagnostics record per-constraint excluded-cell
  counts and the buildable fraction. KPI-neutral, add-only, not wired into the finance
  pipeline.
- **GIS-MCDM siting-suitability surface** (`analytics.gis.mcdm_suitability`, #834) — combine the wind-resource (#828), slope (#829) and roughness-z0 (#830) criterion rasters into a `[0, 1]` siting-suitability surface via AHP-weighted Weighted Linear Combination: config-first per-criterion normalisation (benefit/cost direction + breakpoints), AHP pairwise weights with the Saaty Consistency Ratio (flagged when CR > 0.10), WLC combination, then a hard Boolean exclusion-mask (#833) veto. Exports a provenance-stamped suitability GeoTIFF + `.prov.json` + manifest entry via the #20 helpers. KPI-neutral: analytic/GIS output only; not consumed by any AEP/energy/finance calc.
- **Area -> optimized-layout micro-siting tool** (`wind_resource.layout_optimizer`, #835, Deliverable A) — a DTU TopFarm optimizer built directly on the existing PyWake wake model that takes a **boundary polygon** (+ optional **exclusion zones**), a **wind rose**, a **turbine geometry** (rotor/hub/power-Ct) and a **minimum spacing** (in rotor diameters) and **generates** an AEP-maximising candidate layout respecting the boundary, min-spacing and exclusion constraints (`XYBoundaryConstraint` inclusion/exclusion zones + `SpacingConstraint`, `EasyScipyOptimizeDriver('SLSQP')`, optional `smart_start` seeding). It reports the optimized x/y, the optimized AEP, and the AEP uplift vs a **caller-supplied baseline** (e.g. the committed T1-T15). TopFarm is a new **opt-in** `[micrositing]` extra (NOT in `[wind]` or the CI toolchain), CASPER-guarded via `_require_topfarm`; its tests skip when the extra is absent. **KPI-neutral and add-only** — a pure library tool that only *proposes* a candidate; feeding a layout into the headline (Deliverable B) is KPI-moving and explicitly out of scope here.
- **Per-technology resource & technology chapters in the HTML report** (§4/§5, #851) — the resource-assessment (§4) and technology-selection (§5) feasibility sections now render *per active generation technology*. A new OPTIONAL `technology: wind | solar | bess | shared` tag on the config-first section schema (`config/feasibility_sections.yaml` → `analytics.feasibility_sections`) marks which technology a section reads under (backward-compatible: untagged sections behave exactly as before; the tag never gates coverage). The renderer (`app/reports/report_model.py`) emits one sub-chapter per active technology, reusing the multi-tech generation discovery / the genuine-hybrid gate — wind-only carries only the wind chapter, solar-only the solar chapter, a hybrid both (alongside the existing cross-technology reconciliation); a tech's chapter is omitted when that tech is absent. Each chapter surfaces the display-only provenance already resolved elsewhere: the WIND chapter shows the #742 directional wind rose (as a sector-frequency table, no plot dependency), the self-declared terrain class, and the coarse single-cell-ERA5 caveat; the SOLAR chapter shows the #743 source-quality grade, the monofacial-financed-chain bifacial disclosure (SOLAR-9), and the effective flat soiling percent. Pure presentation — KPI-neutral, no economics touched.
- **Grid interconnection study scaffold — D0 fixture + `[grid]` extra** (#871) — lay the
  opt-in, default-off groundwork for the hosting-capacity / grid-strength study (D1+).
  Adds a redacted grid-code parameter fixture (`tests/fixtures/grid/
  envision_enpcs01_gridcode.yaml`) parsed from the Envision ENPCS01 GFL PCS dynamic model
  (rating 2750 kW; ±0.95 pf; ±0.5 pu Q; LVRT/HVRT entry + k-factors; frequency & voltage
  trip tables) with a full provenance string — REFERENCED, never executed; the proprietary
  OEM `.dyr`/`.dll`/`.pfd` binaries are not committed. Adds a `[grid]` optional-dependencies
  extra (`pandapower>=3.3,<3.4`, `andes>=2.0`, `opendssdirect.py>=0.9.4`) pinned so the
  resolver cannot silently downgrade the frozen core pins (numpy/scipy/pandas), a `grid`
  pytest marker, and a NON-BLOCKING opt-in CI lane (nightly / manual dispatch only) that is
  the sole lane installing `[grid]` — the default `test` matrix stays grid-free. A tiny
  loader test proves the fixture parses and carries its provenance. No grid libraries are
  imported yet (that is D1). KPI-neutral, add-only, default-off.
- **Grid-strength screen scaffold — SCR@POC + ANDES LVRT + advisory contract** (#872) —
  formalize the in-house grid-study PoC into `analytics.grid` (D1, on top of the D0
  fixture/extra). Adds `analytics/grid/short_circuit.py` — builds a
  `source → connection → POC` Thevenin network and computes the short-circuit ratio
  (`SCR = S_sc(POC) / S_plant`) via **pandapower IEC 60909** (both the MIN and MAX cases,
  the MIN case governing the screen), with a **closed-form Thevenin fallback** when
  pandapower is absent; and `analytics/grid/ride_through_poc.py` — one **ANDES** RMS
  low-voltage ride-through (LVRT) case parameterised from the D0 grid-code fixture. Both
  `pandapower` and `andes` are OPTIONAL `[grid]` deps guarded at call-time via
  `_require_pandapower()` / `_require_andes()` (CASPER) — never imported at module-import
  time, so the default (grid-free) install imports the package cleanly and the guards fail
  loud only when a grid entrypoint is called without the extra. Adds a frozen
  `GridStrengthResult` to `analytics.contracts_v14` (CCCDIR) that centralizes the
  IEC-60909-MIN-case rule, SCR banding (weak/marginal/strong → GFL-vs-GFM screen) and the
  bankability/EMT caveat: an in-house Python screen is always `bankable=False` (design-stage,
  not the utility-accepted PSS/E / PowerFactory study) and sets `emt_confirmation_required`
  when the SCR is weak enough that RMS screening cannot be trusted. Registers a strict,
  default-off top-level `grid` config block (`grid.study_enabled` gates the feature; no silent
  defaults — CESSPIT), validated only when a scenario declares the block. The screen is
  ADVISORY only — it never feeds the finance engine, so committed scenarios stay byte-identical
  (KPI-neutral). Default suite (grid-free) proves the CASPER guards; the pandapower/ANDES paths
  run in the opt-in `-m grid` lane with the `[grid]` extra installed.
- **Grid interconnection DATA MODEL + strict CESSPIT schema + `grid_types` + `allow_unvalidated_grid` gate** (`analytics/grid/grid_interface_schema.py`, `finance/grid/grid_types.py`, #873 D2) — EXTENDS the D1 (#872) minimal `grid:` block into the full config-first per-site interconnection contract: structured `poc.{bus_name,nominal_kv,plant_rated_mva}` + `thevenin.{short_circuit_mva_min,short_circuit_mva_max,x_r,assumption_basis}` (strict-required when a `grid` block is present) plus the descriptive `scr.*` / `gridcode.*` envelope and an opt-in per-tech `generation.technologies.<name>.grid` interface (`rated_mva`, `converter_type` GFL/GFM enum, transformer/collector impedance, `dynamic_model {family,params_ref,source}`). New `finance/grid/grid_types.py` is the single source of truth for the GFL/GFM converter-topology + `MODELLED_GRID_TECHS` frozensets and the `allow_unvalidated_grid` opt-in gate (modelled EXACTLY on `allow_unvalidated_flat_cf` in `finance/tech_types.py`): an ESTIMATED Thevenin (`assumption_basis: screening_estimate`) or an enum-only converter interface (no committed `dynamic_model`) is REFUSED at pre-flight unless the block sets `allow_unvalidated_grid: true`, so a user can never silently treat a screening estimate as bankable. Cross-field rules a flat spec cannot express (Thevenin min ≤ max — the IEC-60909 min case governs — and the two opt-in gates) are validated by `validate_grid_block`, wired into the strict `validate_config_for_v14` gatekeeper via a present-only `_validate_grid_conditionals` hook. The canonical `scenarios/dutchbay_lendercase_2025Q4.yaml` gains a DOCUMENTED grid block (Thevenin as a screening estimate + min/max range, `assumption_basis: screening_estimate` + the required opt-in, red-flag provenance note); the new `docs/GRID_INTERFACE_SCHEMA.md` documents every field. DEFAULT-OFF (`grid.study_enabled: false`), advisory-only, no heavy grid dep imported (config/schema only) — committed-scenario KPIs are byte-identical (project/equity IRR, NPV, min DSCR unchanged); grid-absent scenarios never touch the grid validation path.
- **Grid study contracts + `evaluate_grid` gateway (CCCDIR) + steady-state reactive/voltage screen** (`analytics/grid/reactive_screen.py`, `analytics/grid/evaluate_grid.py`, `analytics/contracts_v14.py`, #874 D3) — adds the reactive-capability half of the design-stage grid study on top of the D1 SCR screen (#872) and the D2 config data model (#873). Three new frozen advisory contracts join `analytics.contracts_v14` (CCCDIR — result types centralized): `ReactiveCapabilityResult` (per-resource + POC Q(P,V) capability → `mvar_required` / `mvar_available` / `mvar_shortfall` — the STATCOM/MSC sizing figure — plus `pf_at_poc` and the `inside_pq_box` verdict), `PowerFlowResult` (bus voltages pu, POC pf/voltage, `converged`) and the wrapping `GridStudyResult` that bundles `GridStrengthResult` + `ReactiveCapabilityResult` + `PowerFlowResult` under one POC. Each is `bankable=False` with provenance — never the utility-accepted PSS/E / PowerFactory study. New `analytics/grid/evaluate_grid.py` is the single CCCDIR gateway (mirroring `analytics.evaluation_v14.evaluate_with_overrides`): analytics consumers reach the grid engine ONLY here and import grid result types ONLY from `analytics.contracts_v14`; it imports neither `finance.*` nor any `analytics.pipeline_*` module. It strictly gates on `grid.study_enabled` (CESSPIT — no silent no-op) and composes the SCR screen + reactive screen into a `GridStudyResult`. New `analytics/grid/reactive_screen.py` builds an `ext_grid → POC transformer → collector bus → resources` network in **pandapower** and runs an AC load-flow (`runpp`) over a P(0→rated) × grid-voltage(code window) sweep, commanding each resource to the reactive limit from its capability curve, reading the achieved POC pf/voltage, and sizing any Mvar shortfall against the grid-code PQ box at the governing (worst) operating point; a non-converged corner is escalated as a binding failure rather than passing silently. `pandapower` is guarded at call-time via `_require_pandapower()` (CASPER) — never imported at module scope, so the default (grid-free) install imports the module cleanly. The study is DEFAULT-OFF and ADVISORY — it never feeds the finance engine, so committed-scenario KPIs are byte-identical (project/equity IRR, NPV, min DSCR unchanged). The pandapower `runpp` reactive screen + the `evaluate_grid` bundle run in the opt-in `-m grid` lane with the `[grid]` extra installed; the default suite proves the CASPER import guard and the CCCDIR import boundary statically.
- **Shared RMS ride-through dynamics core (LVRT + HVRT + frequency)** (`analytics/grid/ride_through.py`, `analytics/grid/ride_through_poc.py`, `analytics/contracts_v14.py`, #875 D4a) — generalises the D1 single-LVRT ANDES scaffold (#872) into one parameterised ride-through core that runs the three grid-code fault-ride-through cases — **LVRT** (voltage dip), **HVRT** (voltage swell) and **frequency** excursion — against a generic WECC IBR (REGCA1/REECA1/REPCA1) and reports, per case, whether the ANDES RMS positive-sequence time-domain solve rode the disturbance through. The ride-through envelope (LVRT/HVRT entry pu, k-factors, the continuous under/over-frequency band from the trip table) is parsed from the redacted D0 grid-code fixture (`tests/fixtures/grid/envision_enpcs01_gridcode.yaml`) rather than magic constants. A new frozen advisory contract `RideThroughResult` joins `analytics.contracts_v14` (CCCDIR — result types centralized): per-case pass/fail (`ran`/`converged`), the probed `target_pu`/`target_hz`, `k_factor`, min/max rode-through voltage, `n_devices`, and a dedicated `disclaimer` field carrying the "GENERIC WECC model, NOT the OEM-certified .dyr/.dll" caveat so no downstream emitter can drop it; `bankable=False` always with provenance — never the utility-accepted EMT (PSCAD/EMTP) FRT compliance study. `analytics/grid/ride_through_poc.py` becomes a thin backward-compatibility SHIM: its `run_lvrt_case` / `lvrt_enter_from_fixture` / `_require_andes` delegate to / re-export from the shared core (no behaviour change, no deletion — REFACTOR-01 Dolphin Strategy). CASPER: `andes` is guarded at call-time via `_require_andes()` — never imported at module scope, so the default (grid-free) install imports cleanly. Default-off / dynamic-study gate: the ANDES solve runs ONLY when a caller opts in with `run_dynamics=True`; with the gate off (the default) the core does pure-Python envelope parsing + case set-up and returns a NOT-RUN advisory, so the default screen stays STATIC-only and `andes` is never imported by default even in a `[grid]` environment. The study is ADVISORY — it never feeds the finance engine, so committed-scenario KPIs are byte-identical (project/equity IRR, NPV, min DSCR unchanged). The ANDES LVRT/HVRT/frequency solves run in the opt-in `-m grid` lane with the `[grid]` extra installed; the default suite proves the CASPER import guard, the envelope parsing + case-spec + gate-off assembly (100% grid-free coverage of the new core), and the `RideThroughResult` contract.
- **Wind grid-capability plug-in (topology-aware reactive PQ envelope + LVRT ride-through)** (`analytics/grid/capabilities/wind.py`, `analytics/grid/capabilities/__init__.py`, `finance/grid/grid_types.py`, #876 D4b) — the first per-technology grid-capability plug-in (new `analytics/grid/capabilities/` package). Keyed on the wind turbine converter topology (`turbine.converter_type` — `type3_dfig` | `type4_full_converter`, with aliases), it builds the reactive-capability **PQ envelope** whose SHAPE is topology-dependent: a **Type-4 full-converter** turbine gives a full ~RECTANGULAR box (±Q constant across the 0→rated active-power range), while a **Type-3 DFIG** processes only rotor-slip power so its ±Q headroom **NARROWS at partial load** (scales roughly linearly with P, flooring at a small zero-P converter reserve). The governing (worst-shortfall) point of the P-sweep sets the reported Mvar shortfall vs the grid-code `gridcode.pf_range` demand and the PQ-box verdict, emitted as the reused D3 `ReactiveCapabilityResult` (advisory, `method="wind_pq_envelope"`). LVRT ride-through is driven through the shared D4a ANDES core (`analytics.grid.ride_through.run_ride_through_case`), parameterised from the same redacted D0 grid-code fixture and gated behind `run_dynamics` (default off → honest NOT-RUN LVRT advisory, no `andes` import). New wind-turbine converter discriminators land in the shared leaf registry `finance.grid.grid_types` (`is_type3_dfig` / `is_type4_full_converter` / `is_known_wind_converter_type`, a distinct axis from the GFL/GFM control-mode enums — CCCDIR single source of truth). CASPER: the reactive PQ-envelope + config math is pure Python importing no grid library; the only optional-dep path is the LVRT dynamics, delegated to the D4a `_require_andes()` call-time guard, so the default (grid-free) install imports cleanly. PURE-ADVISORY: every sub-result is `bankable=False` and nothing feeds the finance engine, so committed-scenario KPIs are byte-identical (project/equity IRR, NPV, min DSCR unchanged) — NOT the utility-accepted bankable connection study (a true FRT study is an EMT run with the OEM `.dyr`/`.dll`; the reactive PQ box is a design-stage analytical screen, not a load-flow). Grid-free tests carry 100% coverage of the new module (all PQ-envelope math, config parsing, result assembly, the gate-off plug-in path); the ANDES-backed wind LVRT solve runs in the opt-in `-m grid` lane under `pip install -e '.[grid]'`.
- **Solar PV grid-capability plug-in (current-limited grid-following model)** (`analytics/grid/capabilities/solar.py`, `analytics/grid/capabilities/__init__.py`, #877 D4c) — the first per-technology grid-capability plug-in, answering the converter-interface capability question for a solar block: given its DC nameplate, DC:AC ratio (ILR) and grid-code reactive envelope, what fault-current and reactive (PQ) capability does the plant present at the point of connection? Solar PV is modelled as a **CURRENT-LIMITED, GRID-FOLLOWING** source — a fleet of PLL-tracked VSC inverters that ride a firmware over-current ceiling (~1.1 pu of rated current, `DEFAULT_FAULT_CURRENT_PU`) with **negligible fault infeed**. The load-bearing modelling rule: solar MUST NOT be modelled as a synchronous machine / voltage source — doing so would inject a spurious fault MVA at the POC and OVERSTATE the short-circuit ratio (SCR) the D1 screen exists to protect. `SolarFaultContribution` therefore reports the small current-limited infeed with `is_synchronous=False` so a downstream SCR aggregation credits it as ~0, not as a machine. **DC:AC clipping without double-counting the inverter loss**: the AC export rating (the reactive-capability base) is the pure geometric `dc_capacity_mw / dc_ac_ratio` cap (`ac_rating_from_dc`); the inverter efficiency + midday-clip energy loss is NOT re-applied here — it already lives in the `solar_resource.pv_producer` pvlib pipeline (`pvlib.inverter.pvwatts(...).clip(upper=ac_nameplate_w)`), and re-applying it would double-count it. The reactive/current capability is emitted as the D3 advisory `ReactiveCapabilityResult` (`method="closed_form_solar"`): a closed-form Mvar-headroom screen over the grid-code `pf_range`, reusing the D3 reactive math (`reactive_screen.pf_to_qp_ratio`) — a tighter grid-code pf demand than the inverter Q-envelope surfaces a positive Mvar shortfall (the STATCOM/MSC sizing figure). The plug-in is STANDALONE (keyed on the `finance.tech_types` classification via `is_solar_capability_tech`; a later dolphin wires dispatch) and reuses the D4a ride-through core + the D3 `ReactiveCapabilityResult` rather than modelling new dynamics. CASPER: the capability math is pure Python — no `pandapower`/`andes` import — so the default (grid-free) install covers 100% of the module. NO SPURIOUS PASS: a missing/ill-formed DC rating, ILR or grid-code pf_range raises (CESSPIT), never a defaulted pass. The screen is ADVISORY (`bankable=False`) and never feeds the finance engine, so committed-scenario KPIs are byte-identical (project IRR 0.014551597740253388 / equity IRR −0.05841298678542661 / min DSCR 1.285740985294611 unchanged). The `[grid]`-gated interop tests (real pandapower reactive load-flow + real ANDES LVRT solve seeded from a solar block's grid-code envelope) run in the opt-in `-m grid` lane with the `[grid]` extra installed.
- **BESS grid-capability plug-in (SoH-degraded reactive + manual PCS short-circuit contribution)** (`analytics/grid/capabilities/bess.py`, `analytics/grid/capabilities/__init__.py`, `analytics/grid/__init__.py`, #878 D4d) — first per-technology grid-capability plug-in in the new `analytics/grid/capabilities/` package, keyed on the `finance.tech_types` storage classification (`is_storage_type` → `bess`). For one BESS site it answers the two design-stage grid questions a storage converter frames differently from a generation resource: (1) the **PCS short-circuit contribution is a MANUAL config input** (`grid.sc_contribution_pu`, pu on the rated-MVA base) with NO silent default (CESSPIT) — the current-limited PCS fault current is NOT carried in the OEM `.dyr` per the DIgSILENT manual, so an absent/negative/non-numeric value is REJECTED rather than assumed; it is folded into the D1 SCR screen (`analytics.grid.short_circuit.screen_grid_strength`) as an addition to the POC fault level (a BESS PCS stiffens the grid → raises the SCR); and (2) the **reactive / apparent-power capability DEGRADES with state-of-health** — a `grid.soh_curve` (year → SoH fraction) scales both the converter MVA rating and the ± Mvar reactive headroom, so the year-15 reactive headroom shrinks as the battery ages (the binding end-of-life PQ-box case). The SoH-degraded reactive verdict reuses the D3 `analytics.contracts_v14.ReactiveCapabilityResult` (CCCDIR — no new result type invented) and the SCR band reuses `GridStrengthResult`. STANDALONE module with pure entry points (`bess_sc_contribution_pu`, `degrade_bess_rating`, `screen_bess_capability`, `BessDegradedRating`) — a later dolphin wires the per-tech dispatch into the `evaluate_grid` gateway. CASPER: no grid library is imported at module scope; the reused SCR screen guards `pandapower` at call-time and transparently uses its closed-form Thevenin fallback when the `[grid]` extra is absent, so the default (grid-free) install imports and runs the plug-in cleanly. Default-off / additive: nothing here feeds the finance engine, so committed-scenario KPIs are byte-identical (project/equity IRR, NPV, min DSCR unchanged). Grid-free tests carry 100% coverage of the new module (the strict `sc_contribution_pu` parser, the `soh_curve` resolver, the reactive-rating derivation, `degrade_bess_rating`, and the end-to-end closed-form screen incl. the storage-type gate); the pandapower IEC 60909 SCR path runs in the opt-in `-m grid` lane with the `[grid]` extra installed.
- **Static hybrid-POC aggregation (composite/weighted SCR + aggregate ±Q(P) envelope)** (`analytics/grid/hybrid/poc_aggregation.py`, `analytics/grid/hybrid/__init__.py`, `analytics/grid/__init__.py`, `analytics/contracts_v14.py`, #880 D5b) — the first HYBRID-plant grid screen: where the D4b/c/d per-tech plug-ins each characterise ONE resource's converter interface, this new `analytics/grid/hybrid/` package walks the RESOLVED multi-tech resource list (`grid.resources`) and sums every resource's electrical model onto ONE point-of-connection (POC) bus, producing the two metrics that only exist for the combined fleet. (a) A **composite / weighted SCR (WSCR)**: because every IBR MW behind the POC shares the same upstream fault level, the SCR each inverter effectively sees is the POC fault level ÷ the TOTAL IBR MVA behind the POC — so adding solar/BESS behind a wind POC LOWERS the effective SCR for every inverter (a per-tech SCR against a single rating is OPTIMISTIC for a hybrid). A BESS PCS additionally STIFFENS the grid (its manual `sc_contribution_pu` from D4d enters BOTH the fault-level numerator and the IBR-MVA denominator); grid-following wind/solar ride their current limit and add ≈0 to the fault level (the D4c anti-optimism rule — never credited as a synchronous machine). The composite SCR is banded (weak/marginal/strong) + GFL/GFM-recommended by the same D1 `grid_scr_band` / `grid_gfl_gfm_recommendation` helpers. (b) An **aggregate ±Q(P) reactive envelope**: the VECTOR SUM of each resource's ±Q headroom (taken from its D4b/c/d plug-in — a Type-3 DFIG's partial-load-narrowed value, a solar inverter's pf-capability value, a BESS's SoH-degraded value) MINUS the reactive absorbed by the collector network + POC transformer (`grid.collector_transformer_q_loss_mvar` absolute or `_fraction`), screened against the grid-code reactive demand at the POC → a plant-level Mvar shortfall (the STATCOM/MSC sizing figure) + PQ-box verdict — never a single-tech box. Two frozen advisory result types are added to `analytics.contracts_v14` (CCCDIR — all grid result types centralised there): `PocCapabilityEnvelope` (the plant-level bundle) and its per-resource line item `ResourceReactiveContribution` (the vector-sum audit trail). PURE STATIC screening — NO ANDES/EMT — and it REUSES the per-tech plug-ins rather than re-deriving converter models. CASPER: no grid library is imported at module scope (the reused plug-ins guard `pandapower`/`andes` at call-time; the SCR fold uses the closed-form path in the default install). CESSPIT / NO-SPURIOUS-PASS: every required input (POC voltage, source fault level, grid-code pf_range, resource rating/tech) is strict — a missing/ill-formed value RAISES rather than defaulting into a spurious PASS. Default-off / advisory-only (`bankable=False`): nothing here feeds the finance engine, so committed-scenario KPIs are byte-identical (project IRR 0.014551597740253388 / equity IRR −0.05841298678542661 / NPV −79.27M / min DSCR 1.285740985294611 unchanged). Grid-free tests carry 100% coverage of the new module (per-resource wind/solar/BESS dispatch, the composite-SCR fold + the load-bearing "adding IBR lowers the SCR" property, the reactive vector sum net of the collector/transformer path in all three loss forms, the PQ-box verdict, and every CESSPIT strict-input raise); the aggregation has NO pandapower/andes-only lines of its own (its optional-dep paths live inside the already-grid-tested D1 SCR screen).
- **Grid D7 — SCR-coupled harmonics/flicker + frequency-response headroom screen** (`analytics/grid/harmonics.py` + `analytics/grid/frequency_response.py`, #883) — the design-stage POWER-QUALITY screen at the POC, explicitly COUPLED to the D1 SCR/grid-strength result. It estimates the per-order harmonic VOLTAGE distortion (`V_h = |Zbus(h)| · I_h` from an OEM/config current-emission spectrum, referred to the plant-base fundamental impedance `1/SCR`), the total harmonic voltage distortion, and the injected current TDD, comparing each to the IEEE 519:2022 voltage limits (by POC voltage band) and the current-TDD limit INDEXED by the `Isc/IL` (= SCR) ratio; and the IEC 61400-21 short-term flicker `Pst = c · S_rated / Ssc` at the POC. Both the harmonic voltage and the flicker WORSEN as the SCR (equivalently `Ssc`) drops — the verdict DEGRADES on a weaker grid. When the `[grid]` extra is present the per-order `|Zbus(h)|` is taken from a pandapower frequency-domain bus-impedance scan (the collector-cable capacitance can RESONATE with the line reactance above the inductive `h·X1` estimate); when absent a closed-form inductive estimate is used. A light `frequency_response.py` sizes the primary-frequency-response de-load / droop headroom (MW held back) and the annual ENERGY foregone from the grid-code frequency ride-through band. Emits a new frozen `HarmonicComplianceResult` (CCCDIR: added to `contracts_v14`), with per-domain SCREENING verdicts that return an honest `None` (NOT-RUN) — never a spurious pass — when the emission spectrum / flicker coefficient is absent. These are SCR-coupled screening APPROXIMATIONS that degrade as SCR falls, NOT a standalone pass/fail: a true study is a frequency-domain PSS/E or PowerFactory harmonic scan against the utility's confidential base case with the OEM emission spectra. CASPER: pandapower is guarded at call-time (base install never imports it; closed-form fallback). Advisory / default-off / KPI-neutral — never feeds the finance engine, committed-scenario KPIs byte-identical.
- Redis/arq durable-job cutover, explicitly gated (#663). `POST /jobs` now honours a `DUTCHBAY_JOBS_BACKEND` selector: `memory` (the default) keeps the in-process `BackgroundTasks` + `InMemoryJobStore` path — byte-identical to pre-#663 — while `redis` produces the job onto the arq queue the worker consumes (`run_wind_assessment_task` on the shared queue, passing only serializable `job_id` + payload) and resolves `get_store()` to a shared `RedisJobStore`, so the API reports the status the worker writes. Redis is an EXPLICIT opt-in (the URL has a localhost default, so it never gates the cutover on its own) requiring the optional `[jobs]` extra + a live Redis; when the backend is `redis` but the extra is absent, resolution fails loud (CASPER) with an actionable install hint rather than degrading silently. Queue name + Redis DSN are single-sourced in `app/jobs/config.py` (CCCDIR — the API enqueue path and the worker agree). The Redis round-trip cannot be CI-verified without a live broker, so the default stays `memory`; the gate, the memory-path byte-identity, and the fail-loud guard are unit-tested. Lands the #788 Phase-1 durable-job path.
- Opt-in capital-structure optimizers (#740): a new `analytics.capital_structure_optimizer_v14` module with two analysis optimizers that complement the engine's single-lever gearing solve. `optimize_debt_mix` searches the debt tranche MIX (the lkr/usd/dfi split under `Financing_Terms.mix`; two free proportions on a deterministic 2-simplex lattice, USD absorbing the residual) to maximize/minimize an objective KPI (e.g. `equity_irr`, or minimize a WACC proxy) SUBJECT TO covenant constraints (`min_dscr_period`/`llcr`/`plcr` floors, a `balloon_pct` ceiling, ...). `optimize_capex_contingency` searches the capex CONTINGENCY fraction (a multiplicative uplift on a declared base capex, driving `capex.usd_total`) against the same objective/constraints. Both score every candidate through the canonical `analytics.evaluation_v14.evaluate_with_overrides` gateway (CCCDIR/ARCH-04 — no re-implemented pipeline, no redefined IRR/NPV), are deterministic (fixed grid, no stochastic sampling — MRM-01), and fail loud on an infeasible search: they return a structured `CapitalStructureOptimizationResult` with `feasible=false` + an `infeasible_reason` naming the binding covenant(s), never a bare crash or a silently-empty best. New result contracts in `analytics.contracts_v14`: `DebtTrancheMix`, `CapitalStructurePoint`, `CovenantConstraint`, `CapitalStructureOptimizationResult`. New opt-in Hydra CLI `analytics/cli/cli_capital_structure_optimize_hydra.py` (+ `conf/cli_capital_structure_optimize.yaml`). These optimizers are ANALYSIS tools invoked explicitly and are NEVER wired into `run_v14_pipeline`, so committed scenarios stay byte-identical (KPI oracle unchanged; the lender case project IRR remains `0.014551597740253388`). The rich per-candidate infeasibility diagnostics + full optimization audit log are the follow-up #741; #740 ships the optimizers plus a minimal result surface.
- **Wind-rose OUTPUT builder + coastal/terrain siting METADATA** (#742, display/provenance
  only). New `analytics.wind.wind_rose.build_wind_rose(wd_series, n_sectors=12)` bins
  met-convention wind directions (e.g. ERA5 `wd_100m`) into equal-width sectors → directional
  frequency; honestly labelled as coarse single grid-cell ERA5 reanalysis (not mast-validated).
  New `analytics.wind.siting_metadata.resolve_siting_metadata` surfaces an optional, self-declared
  `resource.siting.terrain_class` (default UNSET). Both are surfaced into the AEP-summary
  `provenance` block only via optional `resource.wind_rose` / `resource.siting` config and apply
  **NO AEP correction** — they feed no cashflow or billed quantity (KPI oracle byte-identical).
  A terrain AEP correction factor, and enabling `resource.wake.model_live` on any committed
  scenario, remain deferred to a separate user-gated (KPI-moving) change.
- **Solar resource provenance and realism (#743, all opt-in / default-off / byte-identical).**
  Three independent additions to the (validation-only) `solar_resource` producer chain, none
  of which changes any committed scenario's economics — the KPI oracle stays byte-identical
  on `dutchbay_lendercase_2025Q4.yaml` and `dutchbay_hybrid_windsolar_2025Q4.yaml`:
  - **Graded source-quality provenance** — `solar_resource.source_quality` grades the resource
    evidence behind a modelled solar P50 (measurement type, years of record, named TMY dataset)
    into a 0-1 `quality_score` + A/B/C/D grade, emitted into the `solar_resource` provenance
    block (the photovoltaic analogue of the wind `provenance.aep`). Pure METADATA: it drives no
    capacity factor and no haircut; even a grade-A config leaves the billed CF untouched. A
    scenario declaring no `resource.solar.source_quality` block records a candid default grade.
  - **SOLAR-9 bifacial-in-chain discipline guard** — `solar_resource.bifacial_guard` promotes
    the SOLAR-9 doc note to an ENFORCED validation: the OVERWRITE finance bridge
    (`solar_export_to_scenario_patch`) now refuses a bifacial rear-side uplift from entering the
    financed CF chain, keeping the committed lender pack monofacial. A no-op on every committed
    scenario (none declares bifacial); the illustrative
    `scripts/generate_solar_assessment_report.py` sets `project.capacity_factor` directly and
    bypasses this bridge, so its disclosed `cf_mono`/`cf_bifacial` side-by-side is untouched.
  - **Optional time-varying soiling profile** — an OPTIONAL `resource.solar.soiling_profile`
    block (`solar_resource.soiling_profile`; accumulation rate + wash cadence + optional clean
    floor / saturation cap) whose energy-weighted effective soiling replaces the flat static
    soiling in the producer's loss path. Opt-in like the `resource.solar.uncertainty` block
    (#604): a scenario without it is byte-identical to the flat-soiling behaviour. Applying a
    profile to move the committed solar CF is a producer-driven re-baseline (user gate, same
    class as #529 SOLAR-6/12) and is NOT applied to any committed scenario.
- Config-first grid-outage assumptions lever (#744): a new `grid_outage_pct` (resolved from `project.*` / `parameters.*` / top-level, like `curtailment_pct`) applies an INCREMENTAL grid-unavailability haircut on delivered energy in `_calculate_net_production`, after grid loss and curtailment. Default 0.0 → byte-identical (the embedded availability is already in the bankable net AEP / capacity_factor); a non-zero value is the documented grid-downtime stress/risk input above that base. Distinct from `curtailment_pct` (economic dispatch curtailment) — this is grid unavailability. The `CashflowParams.grid_outage_pct` contract carries the anti-double-count note: do NOT also declare `resource.losses.grid_availability_pct` for the same downtime (that reduces the AEP summary) or the haircut compounds. KPI oracle byte-identical across all 27 committed scenarios (none declares the lever). Turning it on for a committed scenario is a separate KPI-moving change.
- Public API contract freeze (#841, #788 P1): `app/api/responses.API_CONTRACT_VERSION` (SemVer) versions the client-facing response shape, stamped on every `CaseResult` and surfaced on `GET /health`. `tests/app/test_api_contract.py` pins the public `CaseResult` field set and behaviourally pins the public endpoint surface (auth / run-case / report / sensitivity / async jobs — each must stay routed, not 404), so a breaking change to a response model or the removal of a public endpoint fails loudly rather than silently shipping to the wizard/iOS client. Additive + display-only; KPI-neutral (oracle byte-identical).
- Run-mode toy-fallback ceiling is now wired into the debt engine (#733b). A declared lender/IC run (`run.mode` / `run_mode`, whose `analytics.run_modes` policy sets `allow_toy_capex=False`) hard-forbids the debt engine's toy CAPEX=100 and cost-free-debt fallbacks even where the config opted in — so a lender-grade run fails loud instead of silently presenting a fabricated capex or zero-interest debt. The permission is a CEILING, not a default: screening/developer (`allow_toy_capex=True`) and an undeclared mode leave the engine's opt-in semantics untouched. The pipeline resolves the mode and passes a plain `forbid_toy_fallback` bool to `plan_debt`, which stamps a reserved key onto its OWN config copy (never the caller's) so one chokepoint in `_allow_toy_capex_fallback` covers every capex-extraction and cost-free-debt site; finance does not import the analytics policy (no layer inversion). KPI-oracle byte-identical across all 27 committed scenarios; the committed lendercase (real capex + rates) is byte-identical with or without a declared lender mode.
- Lender report is stamped with its declared run-mode grade (#733c). When a scenario declares `run.mode` / `run_mode` (screening / developer / lender / ic), the report's cover metadata carries a "Run grade" line from that mode's `analytics.run_modes` policy `report_grade` — the same declaration the #733b debt-engine ceiling reads, so an artefact is labelled by the grade it was actually run at rather than the report's implicit lender framing. An undeclared mode leaves the report byte-identically ungraded (no grade line); a malformed declaration fails loud. Additive metadata only; KPI-neutral.
- Lender report: two-factor sensitivity **interaction grid** section (#739 slice-2) — a driver-A × driver-B heatmap of a KPI and its interaction (deviation from one-way additivity), surfacing the slice-1 engine primitive. Rendered render-when-present with full honesty disclosure of failed cells, declared-vs-evaluated base mismatch, and unresolved drivers (never hides a failed cell). Opt-in via the `emit_interaction_grid` flag on `run_full_pipeline_v14.py`; the two drivers and metric are config-required (`interaction_grid` block, fail-loud, no default pair imposed). Latency-gated: the N×M full-pipeline grid runs only on the batch/opt-in path — the synchronous API report route is untouched and stays byte-identical (#645), as do all committed scenarios (default-off).
- Cross-technology headline-KPI comparison section in the lender report + CLI (#745 slice-1). A side-by-side table compares the headline KPIs (project IRR, equity IRR, minimum DSCR, project NPV, total CFADS, gearing) of multiple scenario configs. This slice is the 2-way comparison of the wind lender case and the hybrid case that exist. Each compared config is run through the CANONICAL v14 pipeline (strict validation), so every column reconciles exactly to that config's own committed headline KPIs (the lender-integrity basis) rather than a non-canonical snapshot. Opt-in and latency-gated: the multiple full-pipeline runs are heavy, so the block is built out-of-band via the new `app.reports.tech_comparison_emit` caller and default-off (`emit_tech_comparison`, `tech_comparison.scenarios`) — the synchronous HTTP report route and every committed scenario stay byte-identical. Solar-only and hybrid-plus-BESS columns are deferred to a follow-up (those configs do not yet exist).
- Import-derived architecture diagram (#746): `scripts/gen_architecture_diagram.py` walks every first-party source package with `ast` and renders the package-level dependency graph to `docs/architecture_import_graph.mmd`, also spliced (rendered) into `docs/ARCHITECTURE.md`. A `--check` mode plus `tests/docs/test_architecture_diagram.py` fail if the committed diagram drifts from the live import graph, so it stays honest. The other §5a docs deliverables (public-API reference, model-user guide, worked examples, test-linked changelog) are already satisfied by existing docs (`api_contract_casper_result_v1.md`, `ANALYTICS_INTEGRATION.md`, `QUICK_START.md`, `examples/`, the `changelog.d` system) and were not duplicated (R24).
- Lender report now explains the fold-vs-period DSCR distinction (#806 part-2 item A): a footnote under the Annual DSCR profile clarifies that the headline Minimum DSCR is the fold-corrected covenant minimum (it folds the construction-to-operations interest-only bridge service into operating year 1, the basis the debt covenant is tested on) and can therefore sit below the per-period sculpted DSCR cells, which hold the sculpt floor each operating period. Prevents a reader mistaking the sub-1.30 headline for an error against the 1.30 profile cells. Display text only; KPI-neutral.
- Run-mode contract + policy module (#733 slice 1): `analytics.run_modes` declares
  the four run grades (`screening` / `developer` / `lender` / `ic`) with a frozen
  per-mode `RunModePolicy` table — lender/IC refuse toy MC fallback and toy capex
  and carry the lender-grade `min_mc_trials` floor (1000, pinned equal to
  `app.reports.capital_risk_emit.LENDER_GRADE_MIN_TRIALS` by a lazy-import test) —
  plus `resolve_run_mode` reading opt-in `run.mode` (alias `run_mode`): absent ->
  `None` (byte-identical today), present-but-malformed -> fail-loud naming the
  key, the bad value, and the valid tokens (the #683 non-string precedent;
  conflicting `run.mode` vs `run_mode` rejected, and unrecognised keys inside the
  `run` block rejected too — a typo'd `Mode:`/`mdoe:` must not silently resolve
  to no-mode). Policy booleans are permission CEILINGS, not defaults: notably
  `allow_toy_capex=True` (screening/developer) leaves the debt engine's opt-in
  default (`False`) untouched — the #733b wiring must-not-default-on warning is
  documented in-module. The `validate_config_for_v14` pre-flight now validates
  any declared mode at config time (CESSPIT, the #601 lesson). Contract only —
  nothing consumes the policies yet; wiring is #733b/#733c.
- Two-factor sensitivity interaction grid (#739 slice 1):
  `analytics.sensitivity.interaction.build_two_factor_interaction_grid` evaluates a
  KPI over the cross-product of two driver sweeps (same `ParameterRangeConfig`
  contract as the one-way tornado, via the `evaluate_with_overrides` gateway) and
  emits `contracts_v14.TwoFactorInteractionGrid`: the raw metric surface plus the
  interaction surface (deviation of each joint cell from one-way additivity — an
  all-zero surface means the drivers act independently). Fail-loud on duplicate
  drivers, on unresolvable drivers in strict mode (the default; non-strict
  discloses the flat axis via `metadata['unresolved_drivers']`), and on
  base/marginal evaluation failure — including a metric that EVALUATES to a
  non-finite value (NaN/inf), treated identically to a missing one; failed
  interior cells are NaN +
  disclosed via `metadata['n_failed_cells']`; a declared `base_value` that
  drifted from the config is disclosed as `base_mismatch`.
  Analysis-layer primitive only — report/CLI wiring is a later, latency-gated slice.
- FX silent-fallback disclosure (#785, the #736 follow-up): the fx build path now
  records every silent fallback the adversarial-review sweep found — six sites:
  present-but-malformed `fx` block coerced to defaults (both builders),
  present-but-non-mapping `fx.curve` (explicit curve silently ignored),
  flat-curve-at-spot substitution when no explicit or parametric curve resolves,
  degenerate minimal risk profile (both arms: no volumetry, zero peak debt),
  declared-but-non-positive `fx.uncertainty_pct` replaced by the 0.05 VaR-shock
  default (VaR-moving), and an unrecognised `fx.strategy` token reported as
  'blended' (label-only) — into a caller-owned collector. The pipeline publishes
  `result["fx_integration"].degraded` + `degraded_reasons` (additive keys, empty
  on a clean run) and the report renders a render-when-present "FX fallback
  notice" distinct from the #736 failure banner; a run whose integration
  ultimately FAILED renders only the failure banner (the note requires
  `succeeded`). The committed scenarios take no fallback — pipeline results and
  rendered reports byte-identical (verified by HTML hash in review).
- **Tail-risk report wired onto the driver Monte-Carlo (#715, slice 2 of #657)** — new
  `analytics.capital_risk_layer_v14.build_driver_mc_tail_report` renders the full
  `TailRiskReport` (per-metric VaR/CVaR + downside for equity/project IRR & NPV, covenant-breach
  probabilities, probability-below-hurdle) from the per-trial arrays collected by
  `run_driver_mc(collect_trials=True)`. Resolves the #657 shape gap by reshaping the per-trial
  covenant scalars (`dscr_min`/`llcr`/`plcr`) to `(n_trials, 1)` — a faithful adaptation, since
  `dscr_min` is already the per-trial minimum DSCR and LLCR/PLCR are scenario scalars. Covenant
  floors are config-first (mirrors the deterministic risk block). Additive / opt-in (needs a
  driver spec); no committed KPI changes — the DSCR-breach probability stays 0.0 on the lender
  case via the #725 noise-tolerant `prob_breach` (no fabricated breach). Covenant floors are
  config-first: `min_dscr` from `constraints.min_dscr_covenant`, and `min_{llcr,plcr}` from
  `constraints.min_{llcr,plcr}_covenant` when declared, else a NON-BINDING 1.0 coverage floor —
  it does NOT borrow the DSCR covenant for undeclared LLCR/PLCR (which would fabricate a lender
  covenant breach the scenario never declared). The pipeline's deterministic risk NOTE is
  updated to point at this now-available path. *(Reconciliation, #780: the
  `build_driver_mc_tail_report` / `run_driver_mc` ENTRY POINTS named here were retired
  unreleased — superseded by the canonical MC path,
  `build_capital_risk_report_from_mc_result` fed by `analytics.mc.engine`; the shape-bridge
  core this slice built, `_tail_report_from_trials`, is what shipped and remains.)*
- **Capital-risk NPV-distribution PNG + unified capital-risk report, canonical-MC-fed (#716, slice 3 of #657)** —
  `analytics.capital_risk_layer_v14.emit_npv_distribution_from_trials` emits the NPV-distribution
  histogram PNG (`export_helpers.ChartGenerator.plot_npv_distribution`, now with a `title` param for
  the MRM-02 scenario/version annotation) from per-trial arrays; matplotlib absence degrades
  gracefully via the CASPER `_get_plt()` guard. `build_capital_risk_report_from_trials` /
  `build_capital_risk_report_from_mc_result` assemble the three distributional surfaces — VaR/CVaR
  snapshot (slice 1), `TailRiskReport` (slice 2 / #715), NPV PNG — into the unified
  `CapitalRiskReport`, **MC-source-agnostic and fed from the canonical `MonteCarloResult.trials`**
  (the real lender MC: LHS + Iman-Conover correlation, reading `monte_carlo.parameters`) rather than
  the toy `run_driver_mc`. Covenant floors config-first; the #715/#725 no-fabricated-breach invariants
  hold on the canonical MC. Additive / opt-in; no committed KPI change. Rendering it in the lender
  report is a follow-up (#776).
- **Model-limitations block in every report (#734)** — a config-authored "Model Limitations &
  Assumptions" block (`report_defaults.yaml` → `ReportConfig.model_limitations` →
  `ReportContext` → the Methodology section) so no generated report is read without its scope
  caveats. It consolidates caveats that previously lived only as module docstrings/result-notes
  (the BESS-LCOS "dispatch is not simulated" note; the three-statement tax-shield / 100%-sweep /
  equity-balancing note) into one report-wide block, plus the deterministic-P50-vs-Monte-Carlo
  scope note. Render-when-present / additive — a config without limitations omits the section, and
  no computed KPI moves (pure presentation; the rendered report gains a caveat section by design).
- **FX-failure warning surfaced to the report (#736)** — when the pipeline's FX
  calibration/integration step fails, it was a log-only warning (`pipeline_v14_enhanced` caught the
  exception, continued reporting-only), so a stale/fallback FX assumption was invisible to a report
  reader. The run result now carries an `fx_integration` status block (`attempted` / `succeeded` /
  `warning`, surfaced unconditionally — not gated on monitoring), and `build_report_context`
  projects any `warning` into `ReportContext.fx_warning`, rendered as an explicit "FX assumption
  notice" banner in the report's Important Notice section. Render-when-present / additive: a healthy
  run (FX integration succeeds) sets no warning, so the banner is omitted and committed reports stay
  byte-identical; no computed KPI is touched.
Annual credit-support fees on outstanding senior debt (#737): `Financing_Terms.fees.guarantee_fee_pct_per_year` (DFI partial credit guarantee) + `Financing_Terms.fees.pri_premium_pct_per_year` (political risk insurance), each an annual rate on the outstanding (declining) senior balance. The fee ranks senior to debt service (reduces CFADS), applies to operating periods only, is tax-deductible (charged at the EBITDA line), and is sized **inside** the DSCR sculpt — the gearing solve re-sizes the debt so the per-period DSCR series holds the target fee-inclusively. The debt engine exposes `senior_fee_usd`/`senior_fee_rate`; the pipeline FX-translates the fee into each row's `senior_fee_lkr`; LLCR/PLCR numerators net the same fee. Committed lendercase turns both fees ON (75 bps + 100 bps) and re-baselines the canonical KPIs: projIRR 2.68%→2.03%, eqIRR −4.86%→−4.99%, NPV −$65.5M→−$70.9M, CFADS −5.5%, gearing 0.45→0.4275 (debt $71.8M→$68.2M), per-period minDSCR held at 1.30 (the conservative per-year covenant table reads year 1 at ~1.288 — the bridge-service fold — and reports it honestly). Scenarios without the keys are byte-identical.
- **Capital-risk (Monte-Carlo) report section (#776, surfacing #657 slices 1–3)** — the unified
  `CapitalRiskReport` (canonical MC: LHS + Iman-Conover correlation) now renders in the lender
  report as a `CapitalRiskBlock` on `ReportContext` + a "Capital Risk — Monte-Carlo Distribution"
  template section: the DSCR/LLCR/PLCR covenant-breach probabilities against their floors, the
  probability equity IRR is below the hurdle, per-metric VaR/CVaR for the four return metrics, and
  the NPV-distribution chart. Pure presentation (recomputes no risk number); the heavy MC runs
  out-of-band and is passed into `build_report_context` (like the tornado / global-SA blocks).
  Render-when-present / default-off — committed reports are byte-identical. The opt-in production
  caller that runs the MC and supplies the report is a follow-up (#776 slice 2).
- **Capital-risk report — opt-in production caller (#779, completing #657 / #776)** — the lender
  report already *rendered* the capital-risk (Monte-Carlo) section render-when-present, but nothing
  ran the MC and supplied a `CapitalRiskReport`, so it never appeared for a lender. New
  `app.reports.capital_risk_emit` runs the CANONICAL MC engine (LHS + Iman-Conover, reading the
  scenario's `monte_carlo.parameters`) with `monte_carlo.allow_toy_fallback` forced **false** (a
  failed trial raises rather than fabricating a toy metric) over a **bounded**, config-first trial
  count (`capital_risk_report.n_trials`, default 2000 — not the scenario's 100k), builds the report
  via `build_capital_risk_report_from_mc_result`, and renders a lender HTML report carrying the
  section. A lender-grade sample floor (`LENDER_GRADE_MIN_TRIALS` = 1000) fails loud rather than
  emitting a VaR/CVaR number off a statistically inadequate tail (CESSPIT). Wired opt-in / default-off into `run_full_pipeline_v14.py`
  (`emit_capital_risk_report: true`) — the heavy MC lives in the batch path only, never the
  synchronous HTTP report route (which passes `capital_risk=None` → section omitted → fast).
  Leaving the flag off keeps committed-scenario output byte-identical.
- **GWTF R26 — "Convert PDFs with local markitdown before parsing"** — codified the standing
  practice as GWTF rule R26 (CLI & Tooling) in `go_with_the_flow_rules_v3_0_clean.csv`: never parse
  a PDF from raw WebFetch/HTTP output (it returns unparseable binary); always convert to Markdown
  first via the local markitdown (DutchBay `.venv`), then parse. Covers deep-research source
  ingestion, document conversion, and lender-DD PDF reading. The ruleset is now 63 rules.
- **Feasibility-report section schema (#705, slice 1/5 of #616)** — config-first canonical
  20-section IC skeleton (static-audit §11 list) in `config/feasibility_sections.yaml`
  (7 groups: technical/financial/legal/E&S/grid/logistics/risk), resolved by the new
  `analytics.feasibility_sections` module (frozen pydantic `extra="forbid"` models). A
  scenario may declare per-section `complete/draft/not_applicable` coverage under
  `feasibility_sections.sections`; validated softly at all three load seams
  (enforce=false / render-when-present — committed scenarios byte-identical).
- **IC executive summary + explicit red-flag section (#706, slice 3/5 of #616)** — new
  `IcSummaryBlock`/`RedFlag` on `ReportContext` and an "Investment Committee — Red Flags"
  report section: presence-gated surfacing of covenant breaches (honoring the
  engine-published `balloon_covenant_breach` flag), negative sponsor returns, below-hurdle
  project IRR, outstanding conditions precedent (per workstream), and readiness reds.
  Pure read-only derivation over the shared `Verdict` + canonical registers — an absent
  KPI or register never fabricates a flag; render-when-present.
- **Bankability evidence-completeness score (#707, slice 4/5 of #616)** — new
  `analytics.evidence_score` module computes a config-weighted 0–100 score (+ band label)
  on top of the evidence-register coverage: each material assumption is credited its
  evidence tier's strength (`config/evidence_score.yaml`, cross-checked against the register
  taxonomy so the two can't drift), with a missing-evidence penalty floor. Surfaced as an
  `EvidenceScoreBlock` on `ReportContext` and a report section (render-when-present). Pure
  read-only derivation — recomputes no finance metric; committed scenarios byte-identical.
- **Feasibility report route + template wiring (#708, slice 5/5 of #616 — completes the epic)**
  — the conditions-precedent checklist (full line-item table) and the 20-section feasibility
  coverage (schema from #705) now render as report sections via the **existing**
  `app/reports` HTML/PDF renderer, from one `ReportContext`, served through the existing
  report route (no new dependency; WeasyPrint stays optional behind its call-time guard).
  Both are read-only projections (render-when-present) — legacy KPI-only reports and the
  committed lender reports are unchanged; oracle byte-identical.
- **Multi-tech Executive Workbook guard (#726)** — parametrized test that a real
  `run_v14_pipeline` + `emit_executive_workbook_from_pipeline` emits exactly the five
  technology-agnostic finance sheets (Summary/Cashflow/DebtService/Ratios/ScenarioSummary)
  for a hybrid (wind+solar), a solar+BESS, and a BESS scenario — locking the tech-agnostic
  behaviour against regression (#656 follow-up).
- **Changelog fragments: per-PR entries now live in `changelog.d/` and compile into `CHANGELOG.md` on demand (dev-workflow, no runtime/KPI impact).**
  Editing the shared `CHANGELOG.md [Unreleased]` block in every PR guaranteed a merge conflict between concurrent
  dolphins (→ forced rebase → a second full CI run). Each change now drops a `changelog.d/<id>.<category>.md`
  fragment (unique filename → never conflicts); `python scripts/compile_changelog.py` folds pending fragments into
  `[Unreleased]` under their Keep-a-Changelog section (newest first) and deletes them — run on demand (end of a
  batch / before a release). `--check` lists pending, `--dry-run` previews. See `changelog.d/README.md`.
- **flake8-bugbear (`B`) enabled as a mandatory ruff gate; B904 (`raise ... from`) fixed repo-wide (follow-up to #610, KPI-neutral).**
  The retired flake8 stack (#610) enforced bugbear via `select = C,E,F,W,B,B950`; ruff did not yet
  cover it. `ruff.toml` now selects `B`, restoring and strengthening that coverage as a hard gate.
  All 7 B904 sites were fixed by adding `raise ... from err` / `raise ... from None` (exception-chaining
  only — `__cause__` / `__suppress_context__`; no computed value changes) across
  `analytics/pipeline_v14_enhanced.py`, `finance/wacc_v14.py`, `run_scenario_analytics_v14.py`,
  `wind_resource/cashflow_adapter.py`, and `solar_resource/cashflow_adapter.py`. Because these edit
  KPI-bearing engine `.py`, the change was gated on an all-scenarios KPI oracle (27 scenarios,
  19 success + 8 error-path exception signatures) proven byte-identical before/after. The two other
  bugbear families surfaced by the gate are deferred with tracked follow-ups and explicit `ignore`
  entries: `B905` (zip strict=, #752) and `B008` (function-call-in-default-args, #753); each needs a
  per-site behavioural review rather than a blanket lint fix.

### Changed
- **Tighten the remaining rounded/dict canonical-KPI consumers to `tests/_canon.py` (#955, Increment B)** —
  the semantic follow-up to Increment A. The unit tests that echoed the canonical
  `dutchbay_lendercase_2025Q4` economics as *rounded* pins (`0.014552`, `-79273039.21`, `1.30`) or as
  canonical-shaped dict payloads now import the named `tests/_canon.py` constants instead of repeating a
  literal, so a re-baseline updates one file: `test_curtailment_risk.py` (`project_irr`, `project_npv`,
  `min_dscr`, `min_dscr_period`), the two `test_default_off_preserves_canonical` base-canon guards
  `test_dsra_fund_at_close.py` and `test_debt_bind_p90.py` (`project_irr`, `equity_irr`, `min_dscr`),
  `test_grid_outage.py` (`project_npv`), `test_fx_integration_coverage.py`,
  `test_sens_dscr_coverage.py` and `test_wht_on_interest_cash_cost.py` (`min_dscr_period`), and
  `test_grid_screening_report_emit.py`'s `_STUB_KPIS` byte-identity yardstick (`project_irr`,
  `equity_irr`, `min_dscr`). Every migrated site is a faithful canon echo: the named constant equals the
  literal it replaces within each assertion's own tolerance, so no asserted value changes and the
  canonical oracle passes unchanged. Deliberately left as literals: coincidental `1.30`s that are *not*
  the canon `min_dscr_period` (config `dscr_floor`, DSCR-series fixture data, the deliberately-non-canon
  `test_surface_contract.py` and `test_tech_comparison_emit.py` mock stubs whose `min_dscr` of `1.30`
  differs from the canon `1.2857`) — `1.30` is one ULP from the canonical `1.2999999999999998`, so
  migrating a coincidental literal would silently corrupt a fixture — and the *structural-target*
  `min_dscr_period == 1.30` / fee-variant `min_dscr ~= 1.286` assertions in the directional
  `test_import_levies.py` / `test_senior_fees.py` tests, which pin "the sculpt holds the 1.30 target"
  for a variant rather than the base-canon vector. `finance/` and `analytics/` untouched. Ref #1022.
- **Single source of truth for the canonical lender-case KPI vector (#955, Increment A)** — the eight
  canonical `dutchbay_lendercase_2025Q4` economics (`project_irr`, `equity_irr`, `project_npv`,
  `min_dscr`, `min_dscr_period`, `total_cfads_usd`, `project_npv_prudential`, `prudential_rate_used`)
  were echoed as bare literals across a dozen unit tests under five naming conventions, so a
  re-baseline had to hand-edit every copy or the echoes silently diverged from the oracle. The
  full-precision values now live once in `tests/_canon.py`; the oracle
  (`test_multitech_generation.py::test_canonical_lendercase_economics_unchanged`) and the
  full-precision consumers import the named constants (aliasing to their existing local names), so a
  re-baseline updates one file. Byte-identical and KPI-neutral: every migrated literal is replaced by
  a named constant equal to it — no asserted value changes, and the canonical oracle passes unchanged.
  Only exact full-precision literals were migrated; rounded pins (`0.014552`, `-79273039.21`, `1.30`)
  and canonical-shaped mock/stub payloads (e.g. `test_surface_contract.py`'s canned result, whose
  `project_npv` is deliberately not the canon) are deliberately left for the optional semantic
  Increment B. This is the unit-test byte-vector single source of truth; it is kept intentionally
  separate from the D3/D3b scenario-oracle JSON fixtures (`tests/fixtures/finance/*_expected_kpis.json`,
  #996), which pin whole-scenario `expected_results`. `finance/` and `analytics/` untouched. Ref #955.
- **Lender-case financial-KPI oracle extracted to a golden fixture (#996 D3)** — the canonical
  `scenarios/dutchbay_lendercase_2025Q4.yaml` no longer carries its own financial-KPI regression
  targets (`project_irr`, `equity_irr`, `project_npv_m_usd`, `min_dscr`, `avg_dscr`, `llcr`,
  `plcr`) inside `expected_results`, so a runtime-input scenario no longer doubles as its own
  regression oracle. Those numbers move to a test-only golden fixture
  (`tests/fixtures/finance/lendercase_expected_kpis.json`), and
  `tests/finance/test_lendercase_expected_results.py` reads them from there at the same
  tolerances. The scenario keeps exactly the values the engine and the reconciliation guard read
  at runtime — `net_aep_p50_gwh` / `net_aep_p90_gwh` (AEP reconciliation + downside-debt ratio)
  and `capacity_factor` — and a new `test_lendercase_scenario_retains_aep_inputs` locks that split
  in (moving `net_aep` would flip the downside ratio to the flat fallback and disarm the guard).
  The re-baseline provenance narrative stays in the scenario as documentation. `finance/` and
  `analytics/` untouched; the canonical KPI vector is byte-identical (verified against
  `test_multitech_generation.py::test_canonical_lendercase_economics_unchanged`). Ref #996.
- **Extend the expected_results split to the remaining production scenarios (#996 D3b)** — applies the
  D3 pattern to the four other production scenarios whose financial-KPI `expected_results` doubled as a
  smoke-test oracle: `dutchbay_capex_sinohydro_lean_2025Q4`, `dutchbay_capex_eia_prudent_2025Q4`,
  `dutchbay_lendercase_5usc_fixed_lkr`, and `mullikulam_2x50mw_mannar`. Each scenario's financial-KPI keys
  (project/equity IRR, NPV, DSCR, LLCR, PLCR — plus equity NPV/MOIC for mullikulam) move to a test-only
  golden fixture under `tests/fixtures/finance/`, and the corresponding smoke tests
  (`test_capex_cases_smoke`, `test_kalpitiya_5usc_smoke`, `test_mullikulam_mannar_smoke`) read the fixture
  at the same tolerances. Each scenario keeps only the values the engine + reconciliation guard consume at
  runtime (`net_aep_p50/p90_gwh`, `capacity_factor`); the smoke tests now assert those runtime inputs stay
  and the financial keys are gone, locking the split. With this, no production scenario doubles as its own
  regression oracle (#996). `finance/` and `analytics/` untouched; the canonical byte-identity oracle is
  unaffected (this touches only the four variant scenarios). Ref #996.
- **CI: `actions/setup-python` v6 → v7 (#982)** — bump the setup-python action pin across the
  five workflows (`ci_v14_fastlane`, `fx-tests`, `regression-smoke`, `release-run`,
  `test-suite`). CI-only; no runtime, dependency, or KPI impact.
- **DSRA watch item #2 dated check recorded (#920, still Open)** — `docs/STANDARDS_WATCH.md`
  row 2 now carries the 2026-07-11 verification: no executed/indicative lender term sheet
  exists (Downloads + repo swept; `debt_terms` evidence note unchanged at tier `assumption`),
  the CEB standardized PPA is verified **silent on DSRA** from the SPPA commercial-terms
  record (a DSRA is a lender covenant, not a PPA term), and the 6-month target is retained
  as the market-standard assumption per the repo's PF-methodology KB ("next six months of
  debt service"). Also corrects the resolver citation (`_build_funding`, not the never-existent
  `_compute_dsra`) and pins the full four-rung DSRA-months precedence + 6.0 fallback with a
  new KPI-neutral test
  (`tests/finance/test_dsra_fund_at_close.py::test_dsra_months_full_precedence_order_and_fallback`).
  Trigger stays armed — re-confirm on receipt of a term sheet. Canon byte-identical.
# changelog.d/921.changed.md
- **E402 import-order deferral closed (#921)** — the Sprint-18 E402 deferral is resolved.
  The affected `analytics/mc/*`, `analytics/sensitivity/*`, and legacy `*_v14` shim modules
  already carry a file-level `# ruff: noqa: E402` (the register's own recommended suppression,
  adopted in #610/#545 for intentional documentation-first and deprecation-shim import
  ordering); the one residual case (`scripts/run_tornado_from_cli.py`, imports that follow a
  `sys.path` repo-root bootstrap) is now suppressed the same way. `ruff check --select E402 .`
  reports 0 and `docs/LINT_WARNINGS_E402_DEFERRED.md` is marked RESOLVED. KPI-neutral; no
  imports reordered.
- **Adopt black 26.5.1 in the pre-commit pins (#957).** The `psf/black` hook in
  `.pre-commit-config.yaml` pinned `rev: "25.11.0"`, drifting from the locked/CI
  toolchain (`requirements.txt` `black==26.5.1`, `constraints.txt` `black<27`). The hook
  `rev` is now realigned to `"26.5.1"` (verified tag on `psf/black`) so `pre-commit`
  formats with the exact black the lockfile installs. Running `black .` under 26.5.1
  reformatted **zero** files — the committed tree was already 26.5.1-clean, so the
  anticipated tree-wide reformat was a no-op and no reformat revision was added to
  `.git-blame-ignore-revs`. Pure tooling-config change: `black --check .`,
  `isort --check-only .`, and `ruff check .` all pass; the pinned 5th-gen canon KPIs
  (`test_multitech_generation.py`, 16 passed) are byte-identical. The `black>=24.0`
  dev-extra floor already admits 26.5.1, so no other black reference pins an older version.
  The `ruff` pre-commit hook was likewise resynced (`v0.8.3` → `v0.14.14`, matching the
  locked toolchain; the tree already passes `ruff check .` under 0.14.14), and the
  `make lint` target's advisory `|| true` on `black`/`isort` was dropped so both are now
  **blocking** (the tree is clean, so `make lint` stays green) — closing the drift the
  advisory existed to tolerate.
- **PR test matrix now gates both supported Python versions (#959).** The `test` and
  `coverage` matrices in `.github/workflows/test-suite.yml` previously ran Python 3.12
  only on `pull_request` (3.11 ran only on push-to-main and nightly), so a 3.11-only
  regression at the supported floor was caught post-merge rather than on the PR. Both
  matrices now select the FULL `["3.11", "3.12"]` matrix on `pull_request`, so a
  3.11-only break blocks the PR before merge. Push-to-main stays 3.11-only (a
  lightweight post-merge re-validation of the floor against the merged tree; 3.12 was
  just fully validated on the PR) and nightly/dispatch stay both. The 3.11 lane reuses
  the identical `requirements.txt` + `.[wind,gis]` install path that push/nightly
  already exercise, so no dep pins change. CI-config only; canon KPIs untouched.
- **`build_lhs_plan` docstring — LHS/QMC conflation corrected (methodology
  provenance, #964 §6).** The sampler note called `scipy.stats.qmc.LatinHypercube`
  "formal LHS with Koksma-Hlawka error bounds". The Koksma-Hlawka inequality bounds
  *quasi*-Monte-Carlo error via a point set's star discrepancy — a rate that
  low-discrepancy QMC sequences (Sobol'/Halton) attain but a scrambled Latin
  Hypercube design does not generically reach; attributing it to LHS conflated the
  two. Reworded to credit LHS's real benefit — stratified variance reduction of the
  sample mean for additive/near-additive integrands (Stein 1987, *Technometrics*
  29(2):143-151) — and to note that Owen's scrambled-net variance results are a
  separate QMC construction. Docstring-only: `build_lhs_plan` has no
  pipeline/report/committed-scenario caller (only the on-demand
  `run_pareto_search(plan_kind="lhs")` tool), no test pins the wording, and the
  `LatinHypercube` sampler itself is unchanged. KPI-neutral; canon pins pass.
- **Documentation refresh (README, development guide, schema).** Rewrote `README.md` to
  drop non-standard styling, correct the architecture tree (`monte_carlo/` holds scenario
  YAMLs not engine code; generated outputs are git-ignored; `api/` vs `app/api/` explained),
  and add `Development` and `Deployment` sections that link the new development guide and the
  deploy runbook. Added `docs/DEVELOPMENT.md` (setup, quality gates, contribution workflow,
  concurrency/worktrees, CI topology, governance). Corrected `schema.md` to state it documents
  only the EPC cost-basis parameters and to point to the authoritative config-schema modules
  (`analytics/config_schema.py`, `analytics/schema_guard.py`). Documentation only; no engine
  or financial behaviour changed.
- **Marked the slow report end-to-end tests.** The five report-rendering e2e tests in
  `tests/app/test_api.py` and `tests/integration/test_lender_report_e2e.py` (which dominate
  suite wall-time, ~184s / ~38%) now carry `@pytest.mark.slow`, so `pytest -m "not slow"`
  deselects them during local iteration. The coverage-gated full suite still runs them (no
  CI lane or make target uses `-m "not slow"`), so coverage and the 95% floor are unaffected.
# changelog.d/ruff-exclusion-drift.changed.md
- **Lint-gate exclusion-drift cleanup** — `ruff.toml` carried four phantom exclusions
  (`analytics/sensitivity_visualization.py` plus three long-deleted root files) and three
  stale ones. `analytics/fx`, `api` and `constants.py` are now INSIDE the gate: the bare
  `"api"` entry had also been shadow-excluding `app/api/` (ruff matches basenames), so
  findings were sitting unseen in both trees after the repo-wide bugbear fixes. Brought
  the newly-gated code up to standard: 8× `zip(..., strict=True)` in `analytics/fx`
  (equal length is an existing invariant — `FXHistorySeries.__post_init__` enforces it —
  so `strict=True` is a no-op assertion, per the #752 convention), 5× `raise … from exc`
  in `api/` (the #758 convention), 3× `Annotated[T, Depends(...)]` route dependencies in
  `app/api/jobs_router.py` (FastAPI-recommended; runtime-identical), and the
  `analytics/fx/__init__` module docstring moved above `from __future__` so it is a real
  docstring (`__doc__` was `None`). KPI-neutral; canon pins pass.
# changelog.d/wacc-canonical-helpers.changed.md
- **WACC helpers consolidated onto the engine's canonical implementations** —
  `finance/wacc_v14.py` no longer carries private mirrors of `_as_float_or_none`,
  `_pct_to_decimal` and `get_nested`; it imports them from `finance.cashflow_v14_utils`
  (the cfb3908 "reuse the engine's exact resolution" doctrine). The mirrors had drifted:
  wacc's `_pct_to_decimal` still silently mapped impossible `>100` inputs (`150 → 1.5`,
  pre-#573 heuristic) where the canonical helper fail-louds, and its `get_nested` was
  case-sensitive where the cashflow engine resolves case-insensitively — so a title-case
  scenario (`Tax:`) priced tax into cashflow but silently dropped it from the WACC
  build-up. Byte-identical for every valid input (≤ 100) on canonical lower-case configs;
  canon oracle pins pass. Three coverage tests updated to assert both the new early
  out-of-range gate and wacc's own (still-reachable) range checks.
- **API contract freeze — public surface versioned under `/v1` + tornado response typed (#841, #788 P1).**
  The whole client-data HTTP surface (`/cases*`, `/run-pipeline`, `/sensitivity/*`, `/jobs*`,
  `/token`) is now version-pinned under a `/v1` prefix, so the public contract is stable and a
  future breaking change lands additively as `/v2` rather than mutating `/v1` in place; `/health`
  stays deliberately unversioned (infra probe, self-reports `API_CONTRACT_VERSION`). The
  `/v1/jobs` handle URLs (`status_url`/`events_url`) are now `url_for`-derived so they carry the
  mount prefix automatically. The sensitivity tornado response, previously an untyped
  `list[dict[str, Any]]`, is now a pinned `list[SensitivityTornadoRow]` Pydantic model. A
  `tests/app/test_api_contract.py` pass asserts the response-model field sets + types AND the
  generated OpenAPI schema (versioned paths, typed tornado array, pinned operationIds), so an
  accidental contract change fails loudly. KPI-neutral (app/API layer only; no finance path).
- **README full re-verify + re-edit (#854)** — audited every README claim against merged
  `main` and corrected the drift: VERSION 14.15.0 → **15.3.0**, GWTF rule count 62 → **64**,
  stale "Last Updated" date, and the Streamlit dashboard path (it lives under
  `analytics/dashboard/`, not `app/`). Documented the newly-delivered, code-verified
  capabilities that the README omitted: the ERA5 → Weibull → PyWake **bankable-AEP** wind
  pipeline (P50/P75/P90), the **wind rose** (`analytics/wind/wind_rose.py`), the DTU-TopFarm
  **micro-siting optimizer**, the **GIS-for-wind** siting toolchain (`analytics/gis/*`:
  GeoTIFF/GWA/GLO-30 DEM/WorldCover-z₀/boundary-clip/RIX/exclusion/MCDM), the HTML/PDF lender
  report with per-tech comparison + interaction-grid chapters (`app/reports/*`), the NSGA-II
  Pareto optimizer, and the advisory **grid interconnection screening** study
  (`analytics/grid/*`) — with its in-code honesty boundary preserved (screening/design-stage
  only, NOT the bankable connection study; default-off; KPI-neutral; HVRT/frequency reported
  as honest NOT-RUN). Added an install-extras table covering all opt-in extras. Docs-only; no
  code or KPI change.
- **Artifact path normalization, slice-2 (#735)** — routed the remaining artifact/report/export
  writers through the shared `analytics.output_paths.resolve_output_dir` resolver so every artifact
  of a run co-scopes. In `run_full_pipeline_v14.py` the four report/workbook emitters
  (`executive_workbook.xlsx`, `capital_risk_report.html`, `interaction_grid_report.html`,
  `tech_comparison_report.html`) now derive their DEFAULT paths from a single up-front
  `export_dir_scoped` alongside the JSON/CSV dump block, fixing a latent scatter where run-scoping
  the JSON block left the reports un-scoped; explicit user-supplied paths still take precedence
  unchanged. The Monte-Carlo and sensitivity Hydra CLIs and the batch scenario-analytics entrypoint
  (whose engine writes a sibling `*_charts/` directory) route their output directories through the
  resolver too. Added `DEFAULT_MC_OUTPUT_ROOT` and `DEFAULT_SENSITIVITY_OUTPUT_ROOT` to
  `analytics.output_paths` (CCCDIR single-source). Run-scoping is opt-in via `run_scoped`/`run_id`
  cfg knobs (default off); at the default every path is unchanged, so committed-scenario output
  stays byte-identical.
- Closed the remaining #683 W1 Fable-gate ledger items: (a) wind-resource knobs (the IEC 61400-15-2 uncertainty budget / P50 haircut and air-density corrections) are now exposable from the `run_full_pipeline_v14.py` CLI via a `resource_overrides` mapping deep-merged onto the scenario's `resource` block — OFF by default (null → byte-identical; the original scenario on disk is never mutated); (d) `LcosResult.as_dict()` keeps `depth_of_discharge` for an energy_tariff BESS but now discloses in the notes that the reported value is inert in that model's LCOS math (the denominator uses full nameplate energy per cycle, not a DoD fraction) — surfaced, not silently dropped; (b) removed the orphan `conf/scenario_analytics_v14.yaml` (zero code references; the live batch base is `conf/run_scenario_analytics_v14.yaml`). All KPI-neutral: oracle byte-identical across all 27 committed scenarios.
- Surface `min_dscr_period` (the per-period sculpt floor) alongside the fold-corrected `min_dscr` headline in the executive workbook Ratios sheet, so both the #790 fold minimum and the sculpt floor export. Re-point `scripts/generate_solar_assessment_report.py`'s gearing optimiser to constrain on `min_dscr_period` (the sculpt-floor intent) rather than the fold-corrected headline, and correct the now-stale `finance/debt_v14.py` fold-vs-period comment (they diverge on the lendercase and both CEB BESS scenarios since #790). KPI-neutral (display/label follow-ups from the #790 review; #806).
- Error quality (#683, from the #585 review ledger): `as_float`/`as_int` accept an
  optional `key=` context and the cashflow tax-base precedence ladder
  (`tax.depreciable_capex_lkr` → `tax.dep_base_lkr` → `capex.lkr_total` →
  `capex.usd_total`) now names the offending config key in its fail-loud error;
  a present-but-non-string `Financing_Terms.amortization_style` (YAML `5`/`true`)
  is rejected loudly instead of warn-falling-back to the sculpted default
  (unknown *string* styles keep the existing warn-fallback). KPI-neutral:
  canonical pins byte-identical.
- Log hygiene (#683): the A1/#91 placeholder-substitution WARNs
  (`debt_drawdown_pct` / `construction_schedule` absent, both schema paths) now
  dedup ONCE PER PROCESS per placeholder kind (later occurrences drop to DEBUG) —
  the engine's iterative layers (gearing search + balloon-resize bisection) hit
  the extraction path ~111x per canonical pipeline run, spamming ~111 copies of
  each WARN. `finance.debt_v14.reset_placeholder_warn_dedup()` is the
  test-isolation hook (autouse in the debt coverage module). The per-run lender
  disclosure now lives where it belongs: a new "Construction draw and capex
  phasing" item in the #734 model-limitations report block
  (`config/report_defaults.yaml`) — the committed lender case uses both
  placeholders, which the report previously never disclosed. Also #683: the
  wind_resource stale-version-literal lint fence now scans recursively
  (`rglob`), so future subpackages stay fenced.
- CESSPIT fail-loud (#683, from the #618 review ledger): the shared wind sigma
  parser `wind_resource.bankable_aep.budget_from_mapping` now REJECTS unknown
  `resource.uncertainty.*` keys with a `ValueError` that names the offending
  key(s), spells out the full allowlist (the seven IEC 61400-15-2 category
  sigmas plus the caller-consumed `p50_haircut_pct`/`correlation`/`life_years`
  policy knobs) and suggests the nearest valid key for typos ("did you mean
  'wind_measurement_pct'?") — a typo'd sigma (`wind_measurment_pct`) previously
  yielded the ALL-defaults budget silently, the worst failure mode for a
  lender-facing P90. The empty-mapping → all-defaults contract is unchanged,
  and a sweep of every committed scenario/fixture found only allowlisted keys
  under `uncertainty:` blocks (the 7 scenarios carry `p50_haircut_pct` only).
  Brings the wind parser to parity with the solar side's
  `SolarUncertaintyBudget.from_scenario` typo fence.
- **Import levies + indirect-tax config (#738) — the 4th intentional KPI
  re-baseline.** New opt-in top-level `taxes_indirect:` block (single arithmetic
  source `finance/import_levies.py`): Customs Import Duty / PAL / import-SSCL on
  the imported (CIF) capex share and unrecoverable input VAT, CAPITALIZED into
  the financed capex and the depreciable base (flowing coherently to debt
  sizing, IDC, gearing, equity, NPV via the single `_extract_capex_usd` seam +
  its two flat-path mirror delegations), plus unrecoverable VAT on O&M applied
  inside the one shared opex helper (expensed, tax-deductible). Per-line relief
  toggles (`bonded_scheme` / `vat_capex_relieved` / `vat_opex_relieved`) model
  the distinct BOI §17-bonded and SDP instruments. ABSENT block ⇒ byte-identical
  (empirically proven on all 19 committed scenarios). Pre-flight schema guard
  delegates verbatim to the engine resolver (#733a pattern); the capex Monte
  Carlo now perturbs the PRE-LEVY base so trials cannot double-levy; sources &
  uses, the `/run-pipeline` FundingBlock and the lender report disclose the levy
  share inside gross CAPEX as an of-which line.
- **Committed lendercase re-baselined (#738, user-locked PRUDENT posture) — two
  opposing moves in ONE atomic flip of `dutchbay_lendercase_2025Q4.yaml`:**
  1. **Revenue-SSCL REVERSED 2.5% → 0** (`statutory.social_services_levy_pct`).
     The engine WAS charging a 2.5% revenue levy that the SSCL Act First
     Schedule exempts ("generation and supply of electricity other than by
     CEB"); IPP-to-CEB supply is also VAT-exempt (First Schedule Part III
     (b)(iii)). On its own this RAISES the canon (projIRR 2.03% → 2.33%, NPV
     −$70.9M → −$68.3M) — a reversal of a previously committed overstatement,
     now statute-cited in the scenario.
  2. **Import levies ON, prudent:** PAL 5% + import-SSCL 2.5% PAID on the 0.69
     imported share (= $8.2593M duties capitalized; HS 8502.31 CID is Free),
     capex VAT relieved via the BOI §17/bonded route (SINOHYDRO precedent), 18%
     unrecoverable VAT on O&M PAID. This dominates the SSCL reversal.
  **Net canon movement:** projIRR 2.0323% → **1.4552%**, equity IRR −4.9921% →
  **−5.8413%**, NPV −$70.948M → **−$79.273M**, CFADS $191.218M → **$191.111M**,
  gross financed capex $159.6M → **$167.859M** ($1,000 → $1,051.75/kW vs the
  IRENA benchmark banner, still within band), DSCR-solved gearing 0.4275 →
  **0.41** (debt $68.229M → $68.822M on the grossed base; equity at close
  $91.37M → $99.04M), per-period min DSCR HOLDS **1.30** (sculpt re-solves),
  #790 fold headline 1.2884 → **1.2857** (still exactly 1 equity-lockup year),
  prudential NPV −$76.44M → −$84.72M, build-up WACC 9.936% → 10.020%.
  **Blast radius = exactly ONE committed scenario** (empirical before/after
  probe): every other committed scenario config — basecase, equitycase, hybrid,
  5usc, capex-EIA/SINOHYDRO, optimistic/pessimistic, master, Kalpitiya,
  Mullikulam, Kolonnawa, both CEB BESS cases, edge-stress — is byte-identical.
  **29 test re-baselines, each deliberate with an in-test #738 note** (values
  from the live mechanism run, not the design table): the canon pin block
  (`test_multitech_generation`), scenario `expected_results` (+ history entry
  (10)), WHT-on-interest canon + shield-free recompute, fx-hedge BASE pins, API
  endpoint pins (debt/gearing), IDC/tranche regression pins, sens-DSCR /
  fx-integration / estimate-class / cost-WBS ($/kW banner) pins, DSRA funding
  pins (S&U gross capex + of-which levies), debt-autosolve (gross-base debt,
  opt-out fixed-70% fold 0.290→0.256), bind-p90 canon, debt-sizer plateau
  (−0.0499→−0.0584; requested 0.45 now also clamps), balloon-treatment IRRs
  (legacy −0.0177→−0.0257 / sweep −0.0499→−0.0584 / refi −0.3318→−0.3593),
  dep-start-year CFADS pin, WACC-drives-discount pin, breakeven-starved
  residual (bisection path flipped 35→22.5 to 35→47.5 as NPV@35 crossed zero —
  magnitude assert now sign-agnostic), MC plausible-range floor 5%→2%, the
  optimization gearing bracket **re-derived** [0.30,0.42]→[0.30,0.40] (the old
  upper edge would sit inside the new 0.41 clamp region), and
  `test_capex_resolver_unified` premise-fixed to strip the block (its subject
  is the levy-free flat path). `test_senior_fees` instead gained a strip-chain
  fixture proving strip #738 + #737 reproduces the pre-737 canon at 1e-12
  (fee-isolation A/B tests now use a fee-only-off fixture). Variant postures
  ship as thin-delta overlays
  `scenarios/overrides/import_levies_full_relief.yaml` (proven equal to the
  levy-free economics at 1e-12) and `import_levies_full_stack_paid.yaml`
  (~$38.5M uplift, worst case). No report verdict flips: the lendercase was
  already value-destructive/RED, the 1.20x floor is not crossed, and the
  covenant posture (1 lockup year) is unchanged; three-statement tie-outs
  verified all-pass with levies ON (PP&E stays on the pre-levy base by CCCDIR
  design — the equity plug absorbs it, and the lender report's three-statement
  section now carries a reconciliation footnote closing the paid-in-equity vs
  Sources-&-Uses-equity gap in-document, rendered only when levies are
  present). Known net-basis display divergences (documented, tracked as #811):
  `analytics/three_statement.py` PP&E, `analytics/core/returns.py`,
  `multi_tech_tornado` capex coupling, `bess_lcos` — they read the raw
  `capex.usd_total` base by design; the web-app input model
  (`app/models/inputs.py`) has no `taxes_indirect` field yet (#788).
- **KPI headline change (#790, user-decided 2026-07-05):** `kpis.min_dscr` (and its
  `dscr_min` alias) is now the CONSERVATIVE minimum over the per-period sculpt
  series AND the debt engine's fold-corrected covenant minimum (which nets the
  #737 credit-support fee and folds the orphaned bridge service into operating
  year 1 via `dscr_by_year`). The per-period sculpt floor stays surfaced as the
  new `min_dscr_period` KPI. This closes the post-#737 divergence where the KPI
  surface said 1.30 while the lender debt table said 1.2884 — the headline can
  no longer overstate coverage against the per-year table that covenants are
  actually tested on.
  Committed-scenario impact (all in the honest direction; no other KPI moves):
  - **DutchBay lendercase: 1.30 → 1.2884** (fee-netted year-1 fold; consistent
    with the deterministic 1 equity-lockup year).
  - **CEB BESS capacity-charge: 1.30 → 0.9075** and **CEB solar+BESS night-peak:
    1.30 → 0.9063** — no #737 fee involved; their year-1 bridge fold was ALREADY
    reported at ~0.91 by the debt table on main while the KPI said 1.30. Their
    rendered report verdict flips accordingly ("meets" → "breaches the 1.20x
    lender floor"), which is the pre-existing engine fold surfacing, not a new
    computation. Whether that CEB year-1 fold is economically right is filed as
    a follow-up.
  - Basecase / hybrid / all other committed scenarios: byte-identical (their two
    surfaces coincide).
Dependabot policy (#756 post-mortem): semver-major updates on the load-bearing set (pandas/numpy/scipy/pydantic + stubs; mypy/ruff also minors — their breaking level; isort; CalVer black) are now ignored by the weekly `python-deps` group — majors land only as deliberate, gate-cleared migrations (pandas 3.0 = #593). Minor/patch updates keep flowing; Dependabot security updates are settings-driven and unaffected. The #756 grouped bump (103 updates) was closed: it was ResolutionImpossible at install (aiobotocore/botocore conflict), rewrote the deliberate pandas `<3.0` cap in pyproject, and desynced mypy/isort/ruff from the versions the mandatory gates were cleared against.
Controlled `requirements.txt` freeze refresh (#756 post-mortem): the lock is regenerated from a CLEAN venv under new committed policy constraints (`constraints.txt` — pandas<3 per #593, mypy==1.19.0, isort<8, ruff<0.15, CalVer black<27, gate-cleared pandas-stubs/requests), taking ~50 safe minor/patch updates (numpy 2.4.6, scipy 1.17.1, fastapi 0.139, certifi 2026.6.17, …) with a consistent resolution. **84 undeclared stray packages purged** (openai, yfinance, quantlib, xlwings, plotly, tox, pipenv, s3fs/aiobotocore, … — the old lock froze a polluted env; a stray aiobotocore/botocore pair is what made Dependabot's #756 grouped bump ResolutionImpossible). The purge surfaced one genuinely load-bearing stray: `typer` (the frozen legacy `go_with_the_flow_ci.py` driver that `test_ci_driver_targets_exist` imports) — now properly declared in the `[dev]` extra. wind/gis extras are now pinned in the lock too (previously floated via CI's editable install). One obsolete `type: ignore[call-overload]` dropped in `scripts/research/optimization.py` (scipy-stubs 1.17 accepts the callable). Validated in a clean venv: full suite 3606 passed + 95% floor, all four lint gates, byte-identical lendercase KPI oracle under numpy 2.4.6/scipy 1.17.1, `pip-audit` clean (empty allowlist holds).
- **Output-path resolver — single-sourced default roots (#735, slice 1)** — the v14 entrypoints
  each built their artifact directory from a scattered per-config default (`_out/run_full_pipeline_v14`,
  `_out/monte_carlo`, `_out/sensitivity`) with no shared resolver. New `analytics/output_paths.py`
  single-sources the pipeline default root and adds `resolve_output_dir(root, *, run_scoped, run_id)` — its
  default returns the root unchanged (committed runs write the same paths, byte-identical), with an
  opt-in run-scoped mode that groups artifacts under a reproducible `v<engine_version>_<git_sha>`
  subdirectory (reusing `analytics.run_manifest` for MRM-02 provenance). `run_full_pipeline_v14.py`
  now resolves its `export_dir` through it and uses the shared default constant. Routing the other
  entrypoints/configs onto it and converging the naming are follow-up slices.
CI cost diet (Test Suite workflow): (1) merges to `main` now re-validate on **Python 3.11 only** — the one leg the PR gate skips; the PR just validated 3.12 on the same tree, so the full-matrix post-merge re-run duplicated ~32 runner-minutes per merge for near-zero signal (the nightly schedule keeps the FULL 3.11+3.12 cross-version backstop). (2) `TOTAL_SHARDS` 4→6: slowest-shard wall time drops ~490s→~350s, taking the merge-critical path from ~10 to ~7.5 minutes per PR at ~2 runner-minutes extra. (3) **Docs-only fast path**: a new `changes` classifier job skips the pytest shards + coverage combine (steps, not jobs — the required `Test Summary` check still reports) when a PR touches only markdown/`changelog.d/`/`docs/`; a changelog flush now costs ~2 runner-minutes instead of ~35. Fail-safe: any non-doc file, empty or undeterminable diff → full gate. (4) `.test_durations` regenerated against the current 3,661-test collection (51 stale IDs pruned; CI-skipping weasyprint/reportlab-gated tests pinned to skip-cost so local installs don't distort CI shard balance).
- **CI: `fastlane` is now a real fast lane — it no longer re-runs the full test suite (#760, CI-only, KPI-neutral).**
  The required `fastlane` check was running the entire ~3,500-test tree single-process on Python 3.11 (~9m),
  making it the merge-critical long pole and executing the tree twice per PR (the other run being the `test`
  job's 3.12-sharded matrix). `fastlane` is now lint-only (focused ruff + mypy on the v14 entrypoint surface),
  so the gate's wall-clock is the slowest shard, not a serial full-suite job. The full suite still runs exactly
  once per PR (the sharded `test` job on 3.12, gated by `Test Summary`), and the FULL 3.11+3.12 matrix runs on
  push-to-main and the nightly schedule — the 3.11 leg PRs skip is covered post-merge, matching the sharding
  design's documented tradeoff. `fastlane` stays a required status check (name preserved; no ruleset change).
  Also: the sharded split now passes `--durations-path .test_durations` explicitly and `.test_durations` was
  regenerated so all current tests are time-weighted (the in-code comment claiming a count-based split was
  stale — pytest-split was already balancing by duration sum).

- **flake8-bugbear B905 resolved and gated: every `zip()` now declares `strict=` explicitly (#752, KPI-neutral).**
  Follow-up to the B-gate (#758): B905 is removed from the `ruff.toml` ignore list and enforced repo-wide.
  Each of the 15 call sites was resolved per a multi-agent analyze-then-adversarially-verify pass: 13 sites
  that carry a provable equal-length invariant (an explicit `len()` guard, pad-and-truncate-to-`n`, a
  one-to-one list comprehension, `itertools.product` arity, a numpy row width, or two columns of one
  DataFrame) now use `strict=True`, which is output-identical on all valid inputs and converts a latent
  silent-truncation into a loud error; two sites in `wind_resource/power_curve_sourcing.py` use
  `strict=False` because they are legitimately unequal-length (an anticipated, separately-reported mismatch
  state, and a deliberate adjacent-pair `zip(ws, ws[1:])`). No committed KPI changes — the all-scenarios KPI
  oracle is byte-identical (no committed scenario ever triggers a `strict=True` raise).
- **flake8-bugbear B008 resolved and gated: config-dataclass argument defaults use module-level singletons (#753, KPI-neutral).**
  Follow-up to the B-gate (#758): B008 is removed from the `ruff.toml` ignore list and enforced repo-wide.
  All 11 sites passed a frozen-config factory (`CovenantSpec()`, `SensitivityRunConfig()`,
  `DscrSensitivityConfig()`, `TaxSensitivityConfig()`, `TailRiskConfig()`, `AEPTornadoConfig()`) as an
  argument default. Each is replaced by a module-level singleton (`_DEFAULT_*`) built once at import and
  shared read-only. All six config classes were confirmed `@dataclass(frozen=True)` by a multi-agent
  analyze-then-adversarially-verify pass, so the singleton is **behaviour-identical** to the old argument
  default (both share one instance) — B008-compliant with no signature/type change and no `Optional`. Each
  singleton is defined once per module (`sensitivity/{dscr,tax}.py` and `mc/exports.py`, `wind/aep_tornado.py`
  reuse one singleton across their two sites). No committed KPI changes — the all-scenarios KPI oracle is
  byte-identical.

### Removed
- **Removed the dead `VERIFY_PACKAGES.sh` script.** It was a December-2025 "Phase 1-2"
  verification artifact that sourced the nonexistent `.venv311` and checked five
  modules/tests that no longer exist (`finance/tax_profile.py`, `finance/wacc_integration.py`,
  `finance/debt/__init__.py`, `finance/core/epc_helper.py`, `tests/test_phase_1_2_refactoring.py`),
  so it could not run. It is unreferenced anywhere in the repo and is superseded by `make test`
  and `check_venv.sh`.
Retired the toy `run_driver_mc` capital-risk stack (#780, user-approved dead-code removal): `run_driver_mc` (independent-Gaussian bootstrap — no LHS/correlation), `run_capital_risk_layer`, `build_driver_mc_tail_snapshot`, `build_driver_mc_tail_report`, the `scripts/run_capital_risk_layer.py` CLI and their tests. Superseded end-to-end by the canonical MC path: `analytics.mc.engine.MonteCarloEngine` (LHS + Iman-Conover) → `build_capital_risk_report_from_mc_result` → the lender report (opt-in caller `app.reports.capital_risk_emit`, #779/#776). The MC-source-agnostic cores (`compute_capital_risk_layer`, `build_case_metadata_from_trials`, `_tail_report_from_trials`, `emit_npv_distribution_from_trials`, `build_capital_risk_report_from_trials`/`_from_mc_result`) are kept; their guards now run on synthetic per-trial arrays. KPI-neutral.

### Fixed
- **F5-01 operating FX aligned to COD** — parametric LKR/USD cashflow curves now
  advance by the shared debt construction-period count, while capex, import levies
  and capitalized IDC retain the authored financial-close tax basis. Explicit
  config curves and caller `fx_curve=` paths remain verbatim operating paths; an
  active offset hedge requires a separate close-date spot. FX reports reuse the
  exact validated annual-row rates, and the controlled scenario oracles are
  re-baselined to the corrected economics.
- **Forward-compat with newer type stubs (#992 dependency group)** — the weekly group's
  `types-requests` and `pandas-stubs` bumps tightened two signatures and tripped the mypy
  gate. Annotated the NASA POWER request `params` as `dict[str, str | float]` (the exact
  `SupportsItems[...]` shape `requests` accepts) and widened the DSCR zero→NA replacement
  value to `Any` so `pandas-stubs` accepts the `NAType`. Typing-only: runtime is
  byte-identical, and mypy stays clean under both the current and bumped stubs.
- **Async location assessment no longer collides with the frozen lender-case P50 (#996)** —
  the async wind job (`app/jobs/runner.py`) seeds its finance scenario from the frozen
  lender-case base, so a freshly computed P75 tripped BOTH frozen guards:
  `WindAdapterDriftError` (fresh capacity factor vs the frozen `0.332`) and
  `AepReconciliationError` (vs the frozen `464.3` P50). The assessment now declares its run
  `screening`-grade (config-first via `resolve_run_mode`), so the service seam adopts the
  assessment's own capacity factor (overwrite) and skips the frozen-bankable reconciliation
  — a live screening assessment computes its own AEP and has no frozen bankable reference.
  The wind adapter gains a `physical_only` mode so a (possibly stale) wind export can never
  overwrite or veto the scenario's own tariff/FX (#996 Problem #2; mirrors the solar
  adapter, which carries no commercial fields). Authored lender/developer runs are unchanged
  and byte-identical: they keep the strict drift-check and reconciliation. This is the first
  dolphin toward the versioned ResourceAssessment/CaseSnapshot layer; production
  `expected_results` and the downside-debt P90/P50 wiring are untouched and follow in later
  dolphins (D3–D5).
- Dependabot: fully freeze `pydantic-core`, `mypy`, and `pandapower` against standalone
  bot version bumps (#978 post-mortem). `pydantic-core` is exact-pinned by `pydantic`, so
  an independent `pydantic_core==2.47.0` bump against `pydantic==2.13.4` made the lock
  un-installable (`ResolutionImpossible`); a `mypy` patch bump desynced the lock from the
  hardcoded `test-suite.yml` workflow pin; and `pandapower` minors/patches cap `scipy<1.17`,
  which would break the canon-critical `scipy==1.17.1`. Each now moves only via a deliberate,
  gate-verified dolphin. Mirrors the antlr4 lockstep pin (#977).
- **Dependabot: freeze `numpy-typing-compat` against major bumps (#986/#988 post-mortem)** —
  `optype[numpy] 0.17.1` requires `numpy-typing-compat<20251207,>=20250818.1.25`, so the weekly
  group's `numpy-typing-compat 20251206→20260602` bump produced an un-installable lock
  (`ResolutionImpossible`: `numpy-typing-compat==20260602.2.4` vs `optype[numpy]`'s `<20251207`)
  — #986 and #988 closed un-installable. `numpy-typing-compat` now ignores semver-major
  (YYYYMMDD-datestamp) bumps and lifts only in lockstep with an `optype[numpy]` release that
  raises the ceiling. The #987 `pyarrow` guardrail held (pyarrow stayed at 24); this extends the
  grouped-bump lockstep set (#977/#978/#980/#987).
- **Dependabot: freeze `pyarrow` against major bumps (#983 post-mortem)** — `streamlit 1.60.0`
  requires `pyarrow<25`, so the weekly group's `pyarrow 24→25` bump (landing alongside the
  `streamlit 1.60` bump) produced an internally contradictory, un-installable lock
  (`ResolutionImpossible`: `pyarrow==25.0.0` vs streamlit's `pyarrow<25`) — #983 was closed
  un-installable, mirroring #978. `pyarrow` now ignores semver-major bumps (24.x patches stay
  welcome) and lifts only in lockstep with a streamlit release that raises the ceiling.
  Extends the grouped-bump lockstep guardrails from #977/#978/#980.
- **Lender FX methodology wording** — replace the static CBSL/IMF projection claim with
  resolved FX inputs only when the report scenario matches the run manifest config hash;
  missing or mismatched provenance now produces an explicit non-reliance statement.
- **F5-01 construction-period parity restored** — an explicitly present empty
  `debt: {}` mapping again keeps the historical two-period debt default instead of
  falling through to a conflicting top-level `construction_periods` value.
- Populate canonical sensitivity-driver metadata on `ShockResult` so CASPER tornado rows emit
  non-null driver labels and absolute impacts without changing sensitivity results or financial KPIs.
- Route convergence and fixed-debt Monte Carlo covenant-breach probabilities through the shared noise-tolerant primitive so representation-noise values pinned at the DSCR floor are not reported as breaches.
# changelog.d/922.fixed.md
- **Corrected stale async-jobs docstrings (#922)** — `app/jobs/worker.py` no longer claims the
  arq producer path is "NOT YET WIRED". The cutover shipped in #663/#837: `POST /jobs`
  (`app.api.jobs_router.enqueue_job`) enqueues onto the arq queue via `_enqueue_to_arq` when
  `DUTCHBAY_JOBS_BACKEND=redis`, and `get_store` returns a shared `RedisJobStore`; the default
  `memory` backend keeps the in-process `BackgroundTasks` path (byte-identical to pre-#663).
  Also corrected `jobs_router.py`'s "future arq paths" phrasing to describe both live dispatch
  paths. Docstring-only; no behaviour change.
# changelog.d/937.fixed.md
- **Cross-suite test-order dependence: 12 fx tests failed after `tests/lint` in one
  process (#937)** — three import-smoke tests in `tests/lint/test_import_smoke.py`
  (`test_import_contracts_then_fx`, `test_import_monte_carlo_aep_before_analytics_wind`,
  `test_import_speed_baseline`) purged `analytics*` entries from `sys.modules` and
  re-imported in-process to "test fresh". The purge created a second generation of
  module/class objects while already-collected fx test modules kept first-generation
  references: the call-time `ScenarioResult` import in `analytics/fx/fx_integration.py`
  then failed `isinstance()` against gen-1 instances (TypeError), and
  `@patch("analytics.fx_sensitivity_real...")` landed on the gen-2 module while the
  gen-1 code under test read gen-1 globals, bypassing the mock (FileNotFoundError).
  Fixed at the source: the three tests are now fresh-interpreter subprocess probes
  (the `_cold_probe` helper, same pattern as `tests/lint/test_cold_import_order.py`) —
  side-effect-free AND a truer cold import than any in-process purge (parent-package
  attributes and C extensions survive a purge). A regression guard
  (`tests/lint/test_import_smoke_isolation.py`) re-runs the historical poisoner file
  plus one victim from each family in a single child pytest process and fails if the
  leak returns. Tests-only change: `finance/` and `analytics/` are untouched, so the
  canonical KPIs stay byte-identical.
Async wind jobs no longer crash with ``PermissionError`` at pipeline init: the
wind assessment now runs in a per-job ephemeral temp workspace (writable by the
non-root container user) instead of the relative ``outputs/wind_assessment`` /
``inputs/wind_data`` defaults, which the uid-10001 runtime user cannot create.
The workspace holds only scratch and is removed when the job finishes. (#952)
# changelog.d/956.fixed.md
- **Committed-scenario test guards now fail loud (#956)** — the
  `@pytest.mark.skipif(not <scenario>.exists())` guards that silently SKIPPED whole
  tornado / FX / global-SA / BESS / EPC-margin / tax-vintage slices when a **committed**
  scenario YAML was renamed or deleted are converted to hard `assert <path>.exists()`
  checks, so a missing committed scenario now FAILS the relevant test (or, for the
  module-level guard in `tests/analytics/test_multi_tech_tornado.py`, the module's
  collection) instead of masking the breakage as a green skip. All six referenced YAMLs
  were verified git-tracked before converting; 32 guards across eight test files (the 29
  single-line guards plus three multi-line committed-scenario guards found in the same
  sweep). Test-only; no `finance/` or `analytics/` logic touched, canon byte-identical.
- **Stale `.venv311` path drift removed from active scripts.** The canonical
  developer/CI virtualenv is `.venv`, but several scripts still defaulted to or
  activated the retired `.venv311`: `scripts/venv_up.sh` (default `VENV_DIR`),
  `scripts/ci/ci_quick.sh` (venv activation guard), and
  `scripts/datalake_refresh_and_diff.py` (interpreter resolution + usage docstring)
  now all reference `.venv`. Snapshot/manifest exclusion lists
  (`dutchbay_manifest_builder.py`, `make_clean_zip.py`, `scripts/build/make_essential_zip.py`)
  already skipped both `.venv` and `.venv311` and were left intact. Tooling only;
  no engine or financial behaviour changed. (#960)
- **Corrected two cosmetic Sri Lanka tax citations (#963)** — in `finance/cashflow_v14_tax.py`
  the 30% corporate rate is now pinned to the **First Schedule ("Rates of Income Tax")** of the
  Inland Revenue Act No. 24 of 2017 (not the Second Schedule), and the plant & machinery
  depreciation life notes that it can sit under Fourth-Schedule **Class 2 or Class 3** — both
  5 yr (20%/yr), so the plant rate is robust either way. Comment/docstring-only; no tax rate or
  computation changed, canon KPIs byte-identical.
- **Async wind jobs no longer fail at ERA5 with CDS "Your request is too large" (#965)** —
  the async ``/v1/jobs`` wind path (``app.jobs.runner.default_assessment``) now fetches the
  CDS ARCO **single-point timeseries** product
  (``reanalysis-era5-single-levels-timeseries`` via ``wind_resource.era5_retrieval``) instead
  of the legacy gridded ``ERA5Fetcher``, whose hardcoded full-year hourly AREA request CDS
  rejects. The finished hub-height series is injected into the canonical ``WindPipeline`` via a
  new optional ``run_complete_assessment(hub_height_series=...)`` seam (default ``None`` → the
  existing CLI fetch/extrapolate path is byte-identical), so Steps 3-5 and the
  ``export_for_cashflow_model`` contract are unchanged (Dolphin — no duplicate wind/finance
  logic). ``turbine_model`` is now validated at request time on ``WindJobRequest`` against the
  live ``power_curves.yaml`` keys (new ``energy_calculator.available_turbine_models`` single
  source of truth), returning an actionable 422 on POST ``/jobs`` rather than a mid-job
  ``KeyError``. Wind-fetch path only — ``finance/`` and ``analytics/`` are untouched, so the
  canonical KPIs stay byte-identical. The resulting AEP is SCREENING-grade (single-cell ERA5,
  no on-site mast, MCP unwired — #961) and is NOT bankable.
- **`antlr4-python3-runtime` pinned to 4.9.\* to keep the lock installable (#939 fallout).** The weekly
  Dependabot `python-deps` group swept `antlr4-python3-runtime` 4.9.3 → 4.13.2, which is a
  `ResolutionImpossible`: `hydra-core==1.3.4` and `omegaconf==2.3.1` — the config stack the whole CLI
  is built on (GWTF CLI-01, Hydra-only) — both require `antlr4-python3-runtime==4.9.*` (the grammar
  runtime their parsers were generated against), so `pip install -r requirements.txt` could not resolve.
  Canon was never at risk (no core numeric lib moved), but no fresh env or CI image could be built from
  that lock. A `constraints.txt` hard-cap (`antlr4-python3-runtime<4.10`) plus a `.github/dependabot.yml`
  ignore of semver-major **and** -minor bumps (4.9→4.13 is a minor) now hold it on 4.9.\*; patches within
  4.9.\* still flow. Lift only in lockstep with a `hydra-core`/`omegaconf` upgrade that regenerates their
  grammars against a newer antlr runtime. Tooling/lock policy only; no engine or financial behaviour changed.
# changelog.d/boundary-clip-segfault.fixed.md
- **`boundary_clip.clip_to_polygon` no longer segfaults on a loaded polygon** — the natural
  composition `clip_to_polygon(polygon=load_polygon(path))` crashed the interpreter (exit 139)
  inside rasterio's C extension (`mask -> raster_geometry_mask -> geometry_window -> bounds`).
  Root cause was a double extraction, not a rasterio bug: `load_polygon` already returns
  extracted geometries, and `clip_to_polygon` re-extracted them; `_extract_geometries` mistook
  the geometry *list* for a bare ring coordinate list and wrapped it into a malformed
  `{"type": "Polygon", "coordinates": [ {geom} ]}`, whose nested mapping GDAL's coordinate
  bounds walk dereferenced as a C double. `_extract_geometries` is now idempotent (a list of
  geometry/feature mappings is re-extracted, not wrapped), and a pure-Python coordinate
  validator (`_validate_geometry`) rejects any geometry whose coordinates hide a mapping,
  string or short position with a catchable `ValueError` before it can reach the C extension
  (CESSPIT fail-loud). Add-only GIS/reporting layer; `finance/` and `analytics/` finance paths
  are untouched and the canonical KPIs stay byte-identical.
- **`constraints.txt` documentation contradiction fixed.** `RELEASING.md` and the `Makefile`
  `lock` comment both asserted that `constraints.txt` was "retired", but it is the active
  freeze-policy caps file (#756) whose own header documents the `PIP_CONSTRAINT=constraints.txt`
  regeneration recipe. The wording is corrected, and `make lock` now applies
  `PIP_CONSTRAINT=constraints.txt` so a regenerated `requirements.txt` respects the gate-cleared
  version caps (pandas<3, mypy==1.19.0, isort<8, ruff<0.15, black<27, ...) instead of producing
  an unconstrained lock. Tooling/docs only; no engine or financial behaviour changed.
# changelog.d/grid-free-tests-env-independent.fixed.md
- **Grid-free tests made environment-independent** — six `tests/grid/*_grid_free.py`
  tests asserted optional-dependency-ABSENT behaviour (the CASPER `_require_*` guards and
  closed-form fallbacks) by relying on `pandapower` / `opendssdirect` / `andes` genuinely
  missing from the venv, so they failed in any dev environment with the `[grid]` extra
  installed (local `make test` red on a green `main` — the #859 local/CI-divergence class).
  Absence is now SIMULATED per-test with a poisoned `sys.modules` entry
  (`monkeypatch.setitem(sys.modules, "<lib>", None)`), which raises the same `ImportError`
  whether or not the library is installed. No engine code touched; KPI-neutral.
- **Corrected the README Deployment section.** It described the temporary interim in-process
  (`memory`) job posture (#928); as of #943 the durable arq + managed-Redis path is restored
  (`DUTCHBAY_JOBS_BACKEND=redis`, worker process live), so the README now states the current
  durable posture. Documentation only.
# changelog.d/tests-headless-mpl.fixed.md
- **Test suite pinned to the headless matplotlib backend** — `tests/conftest.py` now
  forces `Agg` (env + `matplotlib.use`) before any test can import pyplot. Chart-emitting
  tests (e.g. the capital-risk NPV-distribution PNG) previously instantiated the platform
  GUI backend on developer machines; on macOS the `macosx` backend hard-segfaulted the
  pytest process (exit 139) in sandboxed/SSH shells with no window server. Linux CI was
  never affected (no `DISPLAY` → Agg fallback), so this makes local runs match CI.
  Test-infra only; KPI-neutral.
- **Developer venv bootstrap scripts corrected.** `setup_venv.sh` created a `venv/`
  directory (the project uses `.venv`), gated Python 3.9 (the project requires 3.11), and
  carried a stale "V13"/Desktop-path header; it now targets `.venv`, requires 3.11+, installs
  the `[dev]` toolchain to match `make setup`, and prints `.venv` activation instructions.
  `check_venv.sh` required the retired `pytest.ini` file as a repo-root marker (so it always
  failed the "does not look like the repo root" check) and targeted the nonexistent `.venv311`;
  it now checks `pyproject.toml` + `VERSION` and targets `.venv`. Tooling only; no engine or
  financial behaviour changed.
- **Local mypy on `app/` now matches CI (#859)** — `RedisJobStore`'s `RedisLike`
  parameter type was a plain nominal class, so an installed, typed `redis.Redis`
  (present in the shared dev venv) failed `[arg-type]` at
  `app/jobs/worker.py:59` / `app/api/jobs_router.py:62` locally, while CI — which
  never installs the optional `[jobs]` extra, so `redis` resolves to `Any` — stayed
  green. Made `RedisLike` a `typing.Protocol` (PEP 544) so the sync client is matched
  *structurally*, as its docstring always claimed ("duck-typed get/set"). No runtime
  or KPI change (canon byte-identical); mypy is now clean whether or not `redis` is
  installed.
- **Byte-reproducible executive workbook (`#886`)** — `emit_executive_workbook_from_pipeline`
  (via `build_executive_workbook`) now freezes the volatile `docProps/core.xml`
  `dcterms:created`/`modified` timestamps *and* every ZIP member's `date_time`, so two
  builds of the same data are raw-ZIP-byte identical. This ends the intermittent CI flake
  in `tests/solar/test_solar_resource_trend_export.py` where openpyxl's wall-clock stamp
  made byte-identity assertions non-deterministic. New shared helper
  `analytics.reproducible_workbook.normalize_xlsx_reproducible` (plus the object-level
  `freeze_workbook_reproducible`) is reusable by every openpyxl emitter under the
  KPI-neutral byte-identity discipline. KPI-neutral: only document-metadata timestamps
  change; the canon byte-identity tests are unaffected.
- **Ride-through verdict now comes from the physical envelope, not the solver convergence flag** (`analytics/grid/ride_through.py`, `analytics/grid/ride_through_poc.py`, `analytics/contracts_v14.py`, #875 D4a) — the D4a review caught that `run_ride_through_case` reported a PASS from the raw ANDES RMS convergence flag (`ran=converged`), so a case that converged to a *tripped or collapsed* state was scored as a ride-through, and the HVRT/frequency cases returned a trivial pass from a disturbance that never swelled the voltage / never applied a frequency excursion (same class of bug as the D3 reactive-screen non-convergence fix, 25aceae). Fixed by introducing a DISTINCT `rode_through: bool | None` compliance verdict on `RideThroughResult`, derived from the PHYSICAL EVIDENCE — the post-fault RECOVERED bus voltage vs the entry threshold plus IBR-trip detection — while `converged` is kept as the raw RMS-solve smoke test and is NEVER threaded into the verdict (a pure, grid-free-tested `lvrt_rode_through()` reducer over a frozen `LvrtEvidence`). **LVRT** is physically modeled (a shunt fault injects a real measurable dip; `rode_through` is True only when a dip was injected, no IBR tripped, and the voltage recovered above the entry pu — a deep/long fault that collapses/trips the plant now correctly returns `rode_through=False`). **HVRT** and **frequency** are honestly reported as **NOT-RUN / UNSUPPORTED** (`rode_through=None`, explicit follow-up detail) because a shunt `Fault` can only dip voltage (never swell) and no frequency excursion is modeled yet — an honest `None` replaces the former spurious pass (full HVRT / frequency dynamics are a follow-up dolphin). Also fixed the bus-voltage variable match `name.startswith("V ")` → `name.startswith("v Bus")` so ANDES's lowercase magnitude vars are found and `min_voltage_pu` / `max_voltage_pu` are real floats instead of always-`None`. Grid-free tests add the verdict-reducer truth table (dip+recovery→True, trip→False, non-recovery→False, no-dip/unknown→None, recovery-margin) and the HVRT/frequency NOT-RUN assertions; the `-m grid` lane asserts a measurable dip below the entry pu and a deep-fault FAILURE regression (`rode_through=False`). Advisory-only and KPI-neutral: committed-scenario project/equity IRR, NPV and min DSCR remain byte-identical.
- Three-statement PP&E and paid-in equity now book the levy-inclusive financed capex (#811): `analytics.three_statement._resolve_capex_usd` delegates to the single `finance.debt_v14._extract_capex_usd` resolver when import levies (`taxes_indirect`, #738) or a bottom-up breakdown are declared, so the balance sheet ties out natively to the debt sizing / NPV / equity distribution / Sources & Uses base. On the committed lendercase, paid-in equity now equals the Sources & Uses equity ($99,036,987) exactly, and the #738 pre-levy reconciliation footnote is removed (the statements reconcile in the numbers, not in prose). Levy-free and breakdown-only scenarios take the unchanged flat path (byte-identical); three-statement feeds no pipeline KPI, so the KPI oracle is byte-identical across all 27 committed scenarios. Surfaces (b) returns.py, (c) multi_tech_tornado, (d) bess_lcos are correct-as-is / display-only, and (e) app/models/inputs.py is #788 territory — not changed.
- CI: un-broke the FX Integration Tests workflow (red since the #800 freeze
  refresh first met it on PR #803, which merely woke its path filter — the
  Test Suite gate was green throughout). Root cause, empirically bisected: the
  dotted `--cov=analytics.fx` target under coverage 7.15/pytest-cov 7.1 resolves
  the package by importing it through the pip editable-install finder before
  `tests/conftest.py` runs; the conftest's `del sys.modules["analytics"]` +
  re-import then trips numpy's once-per-process extension guard at collection.
  Fixed by switching to the path-form target (`--cov=analytics/fx`, identical
  fx-only report, no import) and holding the workflow's ad-hoc test-tool pip
  line to the committed freeze via `-c constraints.txt` (#800 policy).
Batch scenario-analytics surface now bears the #737 senior credit-support fee (#789): `ScenarioAnalytics._run_single` mirrors the canonical pipeline's post-debt step — the engine's per-period USD fee is FX-translated at each row's spot rate via the canonical row→debt-period map and the rows are rebuilt with `senior_fee_lkr_series`, so the batch surface's IRR/NPV/CFADS are no longer pre-fee beside fee-netted DSCR/LLCR/PLCR on the same result. Scenarios without the fee keys pass through byte-identical. (The surface remains non-canonical by design: fixed `debt_ratio`, no gearing autosolve, config/default discount.)
- **Bootstrap stale checks fixed (#765)** — `dutchbay_bootstrap.py` now detects the
  repo's `.venv` (legacy `.venv311` still accepted) and validates pytest config via
  `[tool.pytest.ini_options]` in `pyproject.toml` instead of requiring a `pytest.ini`;
  a healthy clone now bootstraps all-✅ / exit 0.
- **DSCR covenant-breach probability: floor-pin FP fabrication removed from four sibling paths (#725, from the #657 review).**
  A strict `arr < floor` comparison fabricates an ~85-93% DSCR-breach probability on any dual-DSCR-sculpted
  scenario, because the sculpt pins per-trial min-DSCR at EXACTLY the covenant (e.g. 1.30) and floating-point
  representation noise (`1.2999999999999996 < 1.30`) counts as a breach; the true probability is 0.0. #657 fixed
  this in `analytics/sensitivity/tail_risk`; the same latent bug lived in four siblings. The noise-tolerant
  primitive (breach only when below the floor by MORE than representation noise, `PROB_BREACH_RTOL = 1e-9`) is
  now extracted into a single source of truth, `analytics/core/covenant_breach.py` (`prob_breach` /
  `is_floor_pinned`), and all paths route through it: `analytics/capital_risk_layer_v14.py`,
  `analytics/core/risk_metrics.py` (DSCR, plus LLCR/PLCR for consistency), `analytics/mc/exports.py`
  (`dscr_breach_probability`, used by both the lender risk table and the CASPER covenant block), and
  `tail_risk` (re-exported). The lender-facing MC `covenant_block` now also carries a `floor_pinned` disclosure
  (a structural 0.0 carries no distributional signal — read the tail from LLCR/PLCR and the balloon). The
  committed defaults were already correct (the flagship `capital_risk_layer` covenant defaults to 1.20, not the
  1.30 sculpt floor), so this is **KPI-neutral for committed scenarios** (all-scenarios KPI oracle
  byte-identical) but removes a false-lender-risk hazard for any authorized `covenant == sculpt-floor` case.
  Each path has a sculpt-pinned repro (prob == 0.0) and a genuine-breach repro (prob > 0).

### Security
- **GitPython `3.1.50` → `3.1.57` (security, #985)** — clears two High-severity advisories
  affecting the pinned `3.1.50`: GHSA-2f96-g7mh-g2hx (CVSS 8.8, CVE-2026-42215 — OS command
  injection via git long-option prefix abbreviation, RCE on clone/fetch/pull/push; fixed
  3.1.51) and GHSA-94p4-4cq8-9g67 (CVSS 7.5 — environment-variable exfiltration via URL
  expansion in `create_remote()`/`Remote.add()`; fixed 3.1.55). GitPython is transitive via
  `streamlit` (which requires `gitpython!=3.1.19,<4,>=3.0.7` — 3.1.57 satisfies); surgical
  single-line lock bump. Also restores the `make security` (pip-audit) CI gate to green.
- **Bump GitPython 3.1.57 -> 3.1.58 to clear five new advisories** — pip-audit began flagging five
  GHSAs against GitPython 3.1.57 (GHSA-9rj7-rf2p-w77r, GHSA-4gmw-gg2m-w46p, GHSA-hh9p-6wh2-4mfc,
  GHSA-wvpp-8hx9-p66j, GHSA-jm78-9fvv-mhgr), all fixed in 3.1.58, which was failing the mandatory
  `make security` gate (and therefore every PR). GitPython is a transitive dependency of streamlit,
  explicitly pinned in `requirements.txt`; 3.1.58 satisfies streamlit's `gitpython!=3.1.19,<4,>=3.0.7`
  constraint, and `pip-audit -r requirements.txt` reports no known vulnerabilities after the bump.
  Dependency-only change; no runtime or KPI impact.
# changelog.d/944.security.md
- **Web prod hardening: security headers + docs posture (#944)** — a pure-ASGI
  `SecurityHeadersMiddleware` (`app/api/security.py`) now stamps `X-Content-Type-Options:
  nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` and a minimal HTMX-wizard
  `Content-Security-Policy` (`default-src 'self'`; `frame-ancestors 'none'`; `object-src 'none'`;
  `base-uri`/`form-action 'self'`; `'unsafe-inline'` still allowed for the wizard's inline
  bootstrap script + `style="width"` bars) on every response. `Strict-Transport-Security`
  (2yr + subdomains) is emitted **only** in the production posture (reusing the #858
  `DUTCHBAY_ENV` switch), so dev never pins `http://localhost`. In production the interactive
  docs + raw schema (`/docs`, `/redoc`, `/openapi.json`) now return `404` — they embed internal
  engineering notes (issue refs, backend detail) with no benefit to a B2B client, who consumes
  the frozen `/v1` contract, not Swagger; they stay reachable in development. Header injection
  touches only the response start message, so the streaming SSE job-events endpoint is
  unaffected. App-layer only; `finance/`/`analytics/` untouched and the canonical KPIs stay
  byte-identical. Refs #928, #858.
- **JWT auth production posture + residual-gap hardening (#858, a #842 follow-up).**
  `app/api/auth.py` gains an explicit `DUTCHBAY_ENV` posture switch (`production` / `prod`
  engages the hardened mode; anything else keeps the permissive dev/backward-compatible
  behaviour). In a production context the auth layer now **fails closed**: a `DUTCHBAY_JWT_SECRET`
  that is a known insecure placeholder (`changeme`, `secret`, `dev`, …) or shorter than 32 chars
  is refused (500, no weak-secret fallback), and `DUTCHBAY_JWT_ISSUER` / `DUTCHBAY_JWT_AUDIENCE`
  become **mandatory** — an unset issuer/audience is a misconfiguration (500) at both token
  issuance and verification, so the surface can never accept an unbound token. Off-production the
  #842 opt-in behaviour is unchanged. `decode_token` additionally rejects future-dated `nbf` / `iat`
  claims (small clock-skew tolerance), closing the `nbf`/`iat` residual #842 flagged. Every new
  branch is covered by a rejection test (bad token rejected, not just good token accepted); the
  finance canon is byte-unchanged. NOTE (ops, user-held, out of code scope): token revocation /
  `jti` denylist / rotation, the secret store, and TLS termination remain deployment concerns —
  a leaked token stays valid until `exp`.
- **Auth hardening — optional JWT issuer/audience binding (#842).** `create_access_token`
  and `decode_token` now accept `issuer` / `audience`; when a `DUTCHBAY_JWT_ISSUER` /
  `DUTCHBAY_JWT_AUDIENCE` is configured, issued tokens carry the `iss` / `aud` claim and
  validation requires an exact match (a valid-signature token minted for a different
  issuer/audience is rejected 401 — cross-audience replay defence). Unset ⇒ neither
  stamped nor enforced, so the binding is opt-in and backward-compatible. Existing token
  hardening is unchanged (HS256 pinned, `alg:none`/alg-confusion rejected, `exp` enforced,
  constant-time signature check, fail-closed signing secret, timing-equalised user
  enumeration). Per-user run isolation on the async job path (the only per-user
  report-read surface — `JobRecord.result` via owner-scoped `GET /jobs/{id}`) is verified
  by an added result-payload isolation test; the synchronous `/cases/report.*` routes
  persist no per-user state. Config-first, no secrets in code; KPI-neutral (auth/API only).

## v15.3.0 - 2026-07-03

### Added
- **MC contract cleanup: honored `monte_carlo.sampling_method` alias + populated `MonteCarloRunMeta` provenance stamp (#648, #649, metadata-only, KPI-neutral).**
  Two CCCDIR follow-ups from the Sobol QMC (#589) Fable review, both pure metadata:
  - **`monte_carlo.sampling_method` is now a honored DEPRECATED ALIAS for the live
    `monte_carlo.sampler` selector (#648).** It was a decorative, never-read config key, so a
    scenario setting `sampling_method: sobol` silently ran LHS. `MonteCarloEngine._resolve_sampler`
    now accepts it, maps it onto `sampler` with a `DeprecationWarning`, and — when both keys are
    present and disagree — the live `sampler` key wins (the alias is ignored with a warning, never
    silently overriding). Aliased rather than deleted, per CESSPIT / ask-before-delete. The nine
    committed scenarios (and the integration fixture) are migrated `sampling_method: lhs` ->
    `sampler: lhs` (== the default, byte-identical) so they no longer emit the deprecation warning;
    the `contracts_v14.MonteCarloScenario.sampling_method` field carries a deprecation note.
  - **`MonteCarloRunMeta` is populated with real run values and wired onto the result surface
    (#649).** It was constructed once in `__init__` with a permanent `n_trials=0` placeholder and
    only `config_hash` was ever consumed. It is now refreshed in `run()` with the EFFECTIVE trial
    count (which may exceed the request under Sobol's power-of-two rounding) via `_build_run_meta`,
    and surfaced as a JSON-safe `result.metadata["run_meta"]` provenance record (n_trials, seed,
    sampler, common_random_numbers, param_names, config_hash) — a truthful run manifest instead of a
    semi-vestigial object. Additive/read-only, same KPI-neutral contract as the convergence /
    percentile_ci diagnostics.
  - **KPI-neutral:** all committed-scenario KPIs verified byte-identical via the all-scenarios KPI
    oracle (27 scenarios, branch vs origin/main, zero KPI-bearing mismatches).
- **`docs/STANDARDS_WATCH.md` — tracked-deferral register for external-standard re-checks (#620, docs-only, KPI-neutral).**
  Records the two remaining #620 items as owned, dated deferrals rather than losing them in the
  issue tracker: (1) the **IFC Sustainability Framework Phase I** re-check (~Q4 2026 — the 2012
  Performance Standards remain in force; do not pre-emptively rewrite the ESIA/safeguards
  citations), and (2) the **6-month DSRA** business confirmation against the intended CEB-PPA
  lender term sheet (the engine funds `reserves.dsra_months: 6`; confirm before financial close,
  KPI-moving if the lender differs). The already-landed **ATB-vintage** citation refresh (#620a,
  commit `0f24863`) is recorded as DONE for a complete watch list. No engine code touched; no
  computed KPI changes.
- **ADR: P50-haircut layering ruled intentional — builder-policy 5% vs kernel-identity 0% (#653, docs-only, KPI-neutral).**
  New `docs/P50_HAIRCUT_LAYERING_DECISION.md` codifies the user ruling on the #587 Fable
  follow-up: the config/builder layer
  (`analytics.wind.aep_summary_builder._uncertainty_from_config`) deliberately defaults a silent
  `p50_haircut_pct` to the recommended `RECOMMENDED_P50_HAIRCUT_PCT` (5.0%), while the exceedance
  KERNEL (`wind_resource.bankable_aep.exceedance_levels`, and its solar twin) keeps a `0.0`
  identity default and NEVER embeds the policy in the math. The `wind_resource.energy_calculator`
  timeseries-diagnostic path stays raw-modelled (kernel-identity, hard-pinned), surfacing rather
  than silently applying any declared haircut. Records the two layers' distinct roles, why the
  kernel must not become a policy layer (CESSPIT — no policy in the math, no double-apply), the
  wind-only scope (solar exceedance intentionally 0.0), and the audit trail (#587 wired the
  builder default, #618 shared the policy-free sigma parser, #654 codified the flagship 2.0%
  calibration note). Resolves the prior "pending #653" in-code pins. **No haircut value or
  default changes anywhere** — every committed scenario already sets its haircut explicitly, so
  all committed-scenario KPIs are byte-identical. Closes #653.
- **Live FX-sensitivity CLI surface + legacy `fx.fx_shock` base-key retirement (#659, analysis-only, KPI-neutral).**
  Closes the residual FX-reporting scope of #659 in two parts:
  - **New `scripts/run_fx_sensitivity.py`** — a thin argparse CLI (the FX analogue of
    `scripts/run_tornado_from_cli.py`; `scripts/` is the sanctioned argparse carve-out per
    `tests/lint/test_entrypoints_hydra_only.py`) that wraps
    `analytics.fx_sensitivity_real.FXSensitivityAnalyzer.analyze_fx_sensitivity`. It loads a
    scenario, sweeps the three LIVE engine FX levers (`fx.start_lkr_per_usd` / `fx.hedge_ratio`
    / `fx.spread_bps`, all wired by the FX-forward-hedging build #652/#666) around the
    scenario's own base, and emits a SINGLE JSON object to stdout or `--output`: the
    `fx_rate_points` / `hedge_ratio_points` / `spread_points` series plus the six engine-driven
    linear-fit summary sensitivities (`fx_rate_irr`/`fx_rate_npv`/`hedge_ratio_irr`/
    `hedge_ratio_npv`/`spread_irr`/`spread_npv`) and the scenario base metrics. The `fx_rate`
    IRR/NPV slopes are negative on the flat-LKR lender case (a weaker LKR erodes USD returns —
    the core bankability risk this surface quantifies). Fail-loud on a bad scenario / degenerate
    step count / negative spread band (exit 2, no traceback; CESSPIT).
  - **Retired the dead `fx.fx_shock` base key** from `FXSensitivityAnalyzer.run()`. The base
    evaluation used to seed `{"fx": {"fx_shock": 0.0}}`, but `fx.fx_shock` is a key the v14
    cashflow engine never reads (Fable finding from the #666 review), so it was inert; it is
    replaced with a clean no-override base call (`{}`). Proven byte-identical: the base metric
    is unchanged (a dedicated real-engine base-identity test pins `{} == {"fx": {"fx_shock":
    0.0}}`), and the stale "old keys" comment is corrected.
  - **Analysis surface only — no committed-scenario caller changes**, so every committed
    scenario's KPIs are byte-identical (verified via the all-scenarios KPI oracle, before-vs-
    after within the worktree).
- **Live long-term wind-resource & trend section wired into the lender report (#178 → #656, opt-in, disclose-only, KPI-neutral).**
  The Mann-Kendall + Sen's-slope trend analysis (`wind_resource.long_term_trend`) was complete
  and tested but reached no live path. It is now wired end-to-end as a report disclosure:
  - `wind_resource.era5_retrieval.ERA5RequestConfig` gains an opt-in `analyze_trend` flag
    (DEFAULT OFF; `download.analyze_trend` in YAML). When true, `run()` computes the trend on the
    SAME already-retrieved hub-height ERA5 series — **no second CDS fetch** — and attaches it
    under `result["long_term_trend"]`. A record shorter than `long_term_trend.MIN_TREND_YEARS`
    (10 yr) degrades **explicitly** (a recorded `analyzed: false` reason), never with a spurious
    tau (CESSPIT — fail-loud, no silent default).
  - `app.reports.report_model.ReportContext` gains an optional `resource_trend`
    (`ResourceTrendBlock`) projected from the live `analyze_long_term_resource` output
    (`render_trend_markdown` narrative + `trend_summary_dataframe` table, **not re-derived** —
    CCCDIR one-source-of-truth), and the lender report template renders an optional
    "Long-Term Wind Resource & Trend" section following the existing omit-when-absent pattern.
  - **Report / VALIDATE-only:** the section discloses a forward-looking P50 basis (IEC 61400-15-1
    / MEASNET) and explicitly states it does **not** overwrite the committed/frozen scenario P50.
    No engine, finance, or scenario-YAML value changes. Every existing report caller (the API
    report routes) supplies no ERA5 series, so `resource_trend` stays `None` and the rendered
    report is unchanged — all-scenarios KPIs are byte-identical (verified via the all-scenarios
    kpi oracle).
- **Distributional tail-risk for the lender report — first slice: MC per-case trial arrays + VaR/CVaR wire (#657, additive, opt-in, KPI-neutral).**
  `analytics.capital_risk_layer_v14.run_driver_mc` gains an opt-in `collect_trials=True`
  flag that additionally records the full per-trial metric arrays
  (`project_irr`/`equity_irr`/`project_npv`/`equity_npv`, per-trial `dscr_min`, and
  per-trial `llcr`/`plcr` scalars — coverage ratios are scenario scalars in
  `finance/debt_v14.py`, so one value per trial is the correct per-trial shape). The
  default three-key return (`equity_irr`, `equity_npv`, `min_dscr`) is preserved
  byte-for-byte; the RNG draw sequence is unchanged by the flag, so aggregate statistics
  are reproducible across both modes for a given seed.
  - `build_case_metadata_from_trials` packages those arrays into the exact
    `case["metadata"]["trials"][metric_key]` bucket shape that
    `analytics.sensitivity.tail_risk._extract_trials_from_case` reads — the shared
    metadata-plumbing prerequisite for all three distributional consumers, with no shape
    fork. `build_driver_mc_tail_snapshot` wires the previously-unconsumed distributional
    path onto these real arrays, producing per-metric VaR (P5/P10), CVaR / expected
    shortfall, and — for DSCR-like metrics — covenant-breach probability. This is exactly
    the distributional disclosure a project-finance due diligence wants and that the
    deterministic tornado path cannot give.
  - CESSPIT fail-loud preserved: `require_trials=True` yields an explicit `no_trials` note
    row when a metric's array is absent, never a silently fabricated distributional
    statistic. All evaluation flows through `evaluate_with_overrides` and no IRR/NPV math
    is added outside `finance/irr.py` (CCCDIR / ARCH-04). KPI-neutral report-layer metadata
    only — all committed-scenario KPIs are byte-identical (multi-scenario oracle).
  - Follow-ups filed for the two remaining wires of #657: `tail_risk_report` render into
    the capital-risk report output (needs the per-year DSCR/LLCR/PLCR `(n_scenarios,
    n_years)` matrix), and the `plot_npv_distribution` PNG from the same trial arrays.
  - **DSCR covenant-breach probability now robust to sculpt floor-pin representation noise
    (#657, Fable blocker — was a false lender risk number).** A dual-DSCR sculpt pins each
    trial's per-trial minimum DSCR at the covenant floor *by construction*, so the
    `dscr_min` trial array clusters at the floor to within ~1e-16 floating-point noise
    (values like `1.2999999999999996` for a 1.30 floor). The strict `arr < floor`
    comparison in `analytics.sensitivity.tail_risk._prob_breach` counted that sub-ULP
    scatter as breaches and reported an 85-93% DSCR breach probability on the flagship
    lender case whose true value is 0.0. `_prob_breach` now counts a breach only when a
    trial sits below the floor by more than representation noise (`arr < floor` and not
    `np.isclose(..., rtol=1e-9)`) — far tighter than any real DSCR margin, so genuine
    breaches are still counted. When the trial array is fully pinned at the floor,
    `build_driver_mc_tail_snapshot` now emits a disclosed `degeneracy` note on the DSCR row
    (`dscr_min_pinned_at_floor`): sculpted amortization makes per-trial min-DSCR invariant,
    so the informative lender tail lives in LLCR/PLCR and the balloon, not min-DSCR. Report
    diagnostic only — committed-scenario KPIs remain byte-identical (multi-scenario oracle).
- **PAWN (median-KS) global-sensitivity block in the lender report + PAWN (X, Y) given-data reuse (#645, additive, default-absent = byte-identical).**
  The lender report's Global Sensitivity area now carries an optional **PAWN** subsection
  alongside the existing Morris screening. PAWN (Pianosi & Wagener 2018) is a
  *distribution*-based (median Kolmogorov-Smirnov) index that stays bounded in [0, 1] and,
  unlike variance-based Sobol, is robust on the skewed / covenant-pinned (DSCR-floor) KPIs
  that are exactly the DutchBay case — so it is the natural complement to the Morris
  elementary-effects screening.
  - `app.services.report_global_sa.compute_report_global_sa_pawn` maps the canonical
    `analytics.sensitivity.global_sa.run_pawn` result to a render-ready `GlobalSABlock`
    (drivers ranked by median KS), reusing the same temp-file + CASPER degrade path as the
    Morris adapter (a nan_poisoned / flat_metric flag, a raising runner, or an empty result
    omits only that subsection — never sinks the core report; no SA logic reimplemented,
    CCCDIR). `GlobalSADriver` gains optional `median_ks` / `ks_cv` fields; `report.html.j2`
    renders the block as section 4g with the finite-sample **noise-floor** caveat (an inert
    driver measures a median KS of ~0.15 at n=256, s=10, so low-end ranks are sampling noise,
    not influence). Wired best-effort into the report route (`app/api/main.py`) via a new
    `global_sa_pawn` context field on `build_report_context`.
  - `run_pawn` gains optional **`given_x` / `given_y`** kwargs: pass a prior sweep's design
    matrix and its per-metric output vectors to REUSE them at zero extra evaluation cost (the
    given-data path — a Sobol / MC design already paid for can be re-decomposed by KS for
    free). `given_x` and `given_y` must be supplied together and shape-match the problem and
    each other or a `ValueError` is raised (CESSPIT — no silent LHS fallback); `n` is then
    ignored (`n_runs = len(given_x)`), and the reused design produces indices identical to the
    self-sampled path (closed-form Ishigami test). The self-sampled default is unchanged, so
    every committed scenario's KPIs are byte-identical (verified via the all-scenarios kpi
    oracle) and the report is byte-identical when the PAWN block is absent (default).
  - **Non-finite `given_x` is now a hard `ValueError`, naming the offending column and count
    (#645, Fable blocker — mirrors the #644 CESSPIT pattern).** `_validate_given_data` had
    validated `given_x`'s shape/alignment but not its finiteness, so a NaN/inf slipped in
    silently; PAWN then slices X with `np.nanquantile`, dropping those rows from the
    *conditional* CDFs while still counting them in the *unconditional* CDF — corrupting every
    reported KS index while the function's docstring promised "every mismatch raises
    ValueError." Unlike the Y-side (which takes the #644 row-mask), X cannot be masked without
    breaking PAWN's conditional design, so non-finite X is rejected outright. The finite reuse
    path is unaffected (indices stay bit-identical); no committed scenario exercises the
    given-data path, so all KPIs remain byte-identical.
  - The `--method pawn` CLI dispatch is tracked separately (#658); this change is the report
    surface + (X, Y)-reuse half only.
- **PAWN method + tax / DSCR presets exposed on the sensitivity CLIs (#658, closes #645, opt-in, report-only, KPI-neutral).**
  Three verified-existing, tested-but-CLI-orphaned sensitivity runners are now reachable from the
  two thin `scripts/` sensitivity CLIs. All additions are opt-in and change no computed KPI — the
  deterministic pipeline is untouched (all-scenarios kpi oracle byte-identical); the default
  behavior of both CLIs is unchanged.
  - `scripts/run_global_sensitivity.py` gains `--method pawn` (alongside `morris`/`sobol`;
    default stays `morris`) dispatching to `analytics.sensitivity.global_sa.run_pawn` with a new
    `--s` slice-count flag (`run_pawn` takes `n=`/`s=`, not `n_trajectories=`). PAWN is the
    moment-independent, KS-based index that stays bounded in `[0, 1]` on skewed / covenant-pinned
    KPIs where Sobol misbehaves. The stderr headline reports the median-KS ranking and discloses a
    `flat_metric` (covenant-pinned) or `nan_poisoned` (#644 finite-mask) block rather than
    presenting a zeroed ranking as an influence ranking (CESSPIT fail-loud). Prerequisite #644
    (partial-NaN finite mask) is merged, so `--method pawn` cannot emit fabricated rankings on a
    partially-NaN metric column.
  - `scripts/run_tornado_from_cli.py` gains `--preset tax` and `--preset dscr` (mutually exclusive
    with `--parameters`; each supplies its own drivers and fixes its own metric) routed through the
    sanctioned one-way wrappers `analytics.sensitivity.tax.run_tax_one_way` /
    `analytics.sensitivity.dscr.run_dscr_one_way`. The tax preset sweeps `tax.corporate_tax_rate`
    (pct band) + `tax.tax_holiday_years` (absolute 0→10) on `project_irr`; the DSCR preset sweeps
    the covenant levers (`Financing_Terms.target_dscr` / `debt_ratio` / `tenor_years`) on the
    canonical live `min_dscr` KPI key. The DSCR preset pins `min_dscr` (the key the gateway always
    emits — `analytics/core/metrics.py` sets both `min_dscr` and its `dscr_min` alias) rather than
    the `DscrSensitivityConfig` field default `dscr_min`, resolving the metric-key mismatch
    explicitly with no silent-KeyError / silent-fallback path.
  - These `scripts/` argparse additions stay within the thin-utility carve-out sanctioned by
    `tests/lint/test_entrypoints_hydra_only.py` / `test_no_argparse_anywhere.py` (both green); no
    argparse is introduced under `finance/`, `analytics/`, `dutchbay_v14chat/` or the canonical
    root entrypoints. Supersedes the `--method pawn` ask of #645 (its report-block extras remain
    out of scope).
- **Per-project approved AEP sources registered from YAML (#661, config-first provenance widening, opt-in, KPI-neutral).**
  A scenario may now declare an optional `resource.power_curve.approved_sources_yaml` naming a
  project-local YAML manifest of vetted AEP/curve sources (`{source_id: {type, description,
  iec_standard, [curve_key], ...}}`). At authored-scenario load and at both inline-config
  boundaries (the API and app-service seams), the new
  `analytics.aep_provenance.register_scenario_approved_sources` loads that manifest and registers
  each entry into the process-global `APPROVED_SOURCES` **before** the provenance guard
  (`enforce_aep_provenance`) runs — so a project can admit its own vetted turbine/source from
  config (ARCH-01) rather than editing the code registry, and all three live guard call sites
  (`enforce_aep_provenance`, `validate_curve_selection`, `validate_config_aep_provenance`) then
  accept it.
  - **Provenance-widening only, cannot weaken the contract.** Each entry is schema-validated by
    `aep_loader.register_approved_source` (required `type`/`description`/known `iec_standard`), and
    with the default `overwrite=False` a project YAML that re-declares a built-in `source_id` is
    refused — so config-driven registration admits new sources but cannot silently overwrite the
    placeholder / curve-key cross-check controls on the shipped entries.
  - **Fail-loud once declared (CESSPIT).** A declared `approved_sources_yaml` that is missing,
    unreadable, malformed, or non-string raises `AepProvenanceError`; the relative YAML path
    resolves against the scenario file's directory. No-op when the key is absent (the common
    case), so no committed scenario is affected and all-scenarios KPIs are byte-identical
    (verified via the all-scenarios kpi oracle).
  - `aep_loader.load_approved_sources_from_yaml` (and `register_approved_source`) are now in the
    module `__all__` (CASPER clean API surface).
- **Richer board-deck charts + embedded / live-formatted batch Excel (#662, opt-in, KPI-neutral).**
  The batch scenario-comparison export (`analytics.scenario_analytics.ScenarioAnalytics`, behind
  `run_scenario_analytics_v14.py`) gains a board-deck-grade enrichment on the charts-enabled path
  (`charts=true`):
  - `_export_charts` now also emits the cross-scenario `ChartGenerator` visuals into the
    `*_charts` sidecar — a KPI-comparison bar (`kpi_comparison.png`), a DSCR-comparison line with
    the 1.0 covenant floor (`dscr_comparison.png`), and an end-of-horizon debt waterfall
    (`debt_waterfall.png`) — alongside the existing per-scenario DSCR series and IRR histogram,
    and returns the written PNG paths.
  - The single `.xlsx` deliverable now embeds those PNGs into a dedicated `Charts` sheet
    (`ExcelExporter.add_chart_image`) and applies a **live** `CellIsRule` (`lessThan` 1.0) to the
    `DSCR_View` covenant column (`ExcelExporter.add_conditional_formatting`) — this re-evaluates as
    the reader edits, unlike the pre-existing static highlight fill.
  - **MRM-02 provenance** stamps every enriched artefact: a `Report_Cover` sheet and a
    `charts_metadata.json` sidecar carry the scenario list, scenarios directory, engine `VERSION`,
    commit, and economics basis, so any reported KPI set is reconstructable.
  - **DEFAULT OFF = byte-identical (#662).** With `charts=false` (the default for existing callers)
    the workbook is unchanged: no `Report_Cover`, no `Charts` sheet, no conditional-formatting rule,
    no charts directory. The two new `export_summary_and_timeseries` knobs
    (`dscr_conditional_threshold`, `embed_chart_images`) default to `None`. Exports are downstream of
    KPIs, so all committed-scenario KPIs are byte-identical (verified via the multi-scenario oracle).
    No new dependency (openpyxl / matplotlib already present, both optional).
- **Spatial-representativeness verdict wired into the GIS export / DataLake manifest (#660, WIND-10/#484, read-only diagnostic, KPI-neutral).**
  `analytics.gis.gis_export.run_gis_export` now retains the native n×n `CellResult`
  neighbourhood it samples per grid (previously discarded after `assemble_grids`) and runs
  the already-tested-but-unwired `wind_resource.era5_grid.spatial_representativeness` on it,
  attaching the `assessed: True` verdict (neighbourhood ws spread + centre-cell deviation vs
  tolerance) to BOTH the returned per-grid summary and each grid's `DataLake_Manifest_All.json`
  entry. Each interpolated (downscaled) grid carries its native source grid's verdict rather
  than recomputing one on the smoothed field. An even-`n` native grid (no well-defined centre
  cell) records an explicit `assessed: False` + reason instead of silently skipping the
  diagnostic (CESSPIT). The single-cell `wind_resource.era5_retrieval.run` result STAYS
  `assessed: False` (a single-point timeseries genuinely has no neighbourhood) but its reason
  string now points at the wired GIS-export path. `build_manifest_entry` gains an optional
  `representativeness` argument whose key is OMITTED when absent, so a manifest produced
  without a verdict is byte-identical to the pre-#660 manifest. Purely a provenance
  disclosure — it alters no exported raster, AEP or KPI (all-scenarios oracle byte-identical).
- **Tariff-breakeven and equity-IRR tariff solvers — on-demand analysis tools (#615, KPI-neutral).**
  Two additions to `analytics.core.parameter_solvers`, both routed ONLY through the
  `evaluate_with_overrides` gateway (ARCH-02: no direct IRR/NPV math — that stays in
  `finance/irr.py`), and with no committed-scenario caller so the KPI oracle is byte-identical
  across every scenario:
  (1) `solve_for_tariff_given_irr` is generalized with a `metric` parameter
  (`project_irr` | `equity_irr`); the project-IRR path is the default and unchanged, and a new
  `solve_for_tariff_given_equity_irr` wrapper pins the equity KPI. Both preserve the existing
  `_assert_override_is_live` / `_assert_target_bracketed` fail-loud guards and fail loud
  (CESSPIT) via a new `_require_kpi_present` check when the scenario computes no equity
  distribution (so `equity_irr` is absent) instead of silently solving project IRR.
  (2) `solve_tariff_breakeven` — a first-class breakeven surface (tariff at NPV=`target`, default
  NPV=0; or the tariff hitting an IRR hurdle) returning the centralized
  `contracts_v14.BreakevenResult` (CCCDIR: no new contract types) with `status`
  (`converged` | `max_iterations` | `unbracketed` | `error`) and the searched `bracket`
  populated, rather than a bare float — so a batch sweep gets structured infeasibility instead of
  a raised exception. HONEST convergence status (Fable blocker on #615): the underlying
  root-finders return the last midpoint on iteration exhaustion (they raise only when NO midpoint
  could be evaluated) and merely log a warning, so a naive wrapper would stamp `status="converged"`
  on a bound that misses the target by orders of magnitude. `solve_tariff_breakeven` now RE-VERIFIES
  the returned tariff via one extra `evaluate_with_overrides` evaluation and emits
  `status="converged"` ONLY when `|achieved - target| <= tolerance`; otherwise it reports
  `status="max_iterations"` with the residual (`achieved`, `target`, `abs_residual`, `tolerance`)
  in `metadata`. The inaccurate "raises on non-convergence" docstring claim (and the
  `solve_for_tariff_given_irr` / `_npv` "Raises: … fails to converge" sections) were corrected to
  state the true behaviour (they return the last bound on exhaustion, not raise). No behaviour
  change to the numeric bisection core. CLI exposure is deferred (module status note updated); any
  future CLI must be Hydra-only (R3).
- **Distribution-free order-statistic CI for the MC P90/P95 tail band + a Wilson breach-probability CI (#642, read-only/additive, KPI-neutral).**
  The convergence diagnostic (#590/#643) bounds only the *mean's* Monte Carlo error
  (`z·sd/√k`), but a lender reads the **P90/P95 band** (and the DSCR covenant breach
  probability), which converge slower than the mean. New
  `analytics.mc.convergence.percentile_ci_diagnostic` adds a distribution-free confidence
  interval for those percentiles — the classic **binomial order-statistic** interval (normal
  approximation to the rank bounds `n·p ± z·√(n·p·(1-p))`, floored/ceiled *outward* so
  coverage is conservative), with **no distributional assumption on the metric** (unlike the
  mean CI's i.i.d.-normal SE) — plus a **Wilson-score** CI for `P(dscr_min < covenant)`. It is
  computed from `result.trials` only and surfaced additively under
  `result.metadata['percentile_ci']` alongside `metadata['convergence']`. When `n` is too
  small to place a required rank (e.g. the P95 upper bound below ~73 trials) that bound is
  reported as `None` — loud omission, never a silent clamp to the extreme order statistic
  (CESSPIT). The `dscr_min` breach threshold is wired from the resolved DSCR covenant
  (`analytics.mc.covenant.resolve_min_dscr_covenant`, single source of truth). Student-t
  small-`k` widening is out of scope (documented): it refines the normal-theory *mean* SE and
  has no order-statistic analogue. `numpy`-only, import-light per the module charter (CASPER).
  Read-only/additive — same contract as #590; all committed-scenario KPIs verified byte-
  identical (all-scenarios kpi oracle).
- **Producer-side long-term-trend emission into the frozen wind export (#656, slice 4, opt-in, KPI-neutral).**
  Closes the loop opened by slice 3: a wind producer now MINTS the `long_term_trend` block that the
  finance-CLI Executive Workbook step decodes into the "ResourceTrend" sheet, so the sheet is
  producible end-to-end (no longer only from hand-/test-built exports). New
  `wind_resource.long_term_trend.build_resource_trend_export_block` computes the Mann-Kendall /
  Sen's-slope trend on an already-retrieved multi-year hub series and encodes it via the
  slice-3 `serialize_resource_trend` (exact inverse of the consumer decoder). It DEGRADES EXPLICITLY
  on a record shorter than `MIN_TREND_YEARS` (10 yr; IEC 61400-15-1 / MEASNET) — `{"analyzed": false,
  "reason": ...}`, never a spurious tau (CESSPIT). `WindPipeline.run_complete_assessment` gains an
  opt-in `analyze_trend` flag (DEFAULT OFF) that computes the block on the SAME series (no second CDS
  fetch) and attaches it under `long_term_trend`; `scripts/run_wind_analysis_v14.py`
  (`analyze_trend` in `conf/wind_analysis.yaml`, default false) surfaces it at the export top level so
  a frozen export captured from its stdout carries it. **Report/VALIDATE-only:** the block never
  touches the retrieved series, the committed AEP, or any KPI — the finance adapter reads only the
  `cashflow_export` contract — so every existing caller is byte-identical. (Also cleaned a
  pre-existing unused `sys` import in the wind CLI.)
- **Single-scenario Executive Workbook emission — a genuine live caller for `build_executive_workbook` (#656, slice 3, opt-in, KPI-neutral).**
  `analytics.executive_workbook.build_executive_workbook` shipped orphaned in PR #179 (its only
  caller was a unit test). This wires it into the canonical single-scenario CLI. New helpers
  `frames_from_pipeline_result` (assembles the five finance sheets — Summary / Cashflow /
  DebtService / Ratios / ScenarioSummary — from a plain `run_v14_pipeline` result; no financial
  value is derived, CCCDIR one-source) and `emit_executive_workbook_from_pipeline` (the live
  caller). `run_full_pipeline_v14.py` gains an opt-in Hydra step (`emit_executive_workbook`,
  default `false`; `executive_workbook_path`, default `<export_dir>/executive_workbook.xlsx`) that
  writes the workbook after a successful finance run and echoes the path under
  `result['executive_workbook_path']`. The long-term wind-resource trend reaches the optional
  "ResourceTrend" sheet by riding INSIDE the frozen wind export as a JSON-safe `long_term_trend`
  block — the finance CLI runs no live ERA5 (it stays cdsapi-free by design). `serialize_resource_trend`
  (producer encoder) and `resource_trend_df_from_wind_export` (consumer decoder) are exact inverses,
  so the tidy (Metric, Value) `summary_df` from `wind_resource.long_term_trend.analyze_long_term_resource`
  round-trips to the sheet unchanged. **Additive + default-off:** committed scenarios leave the step
  off, so all-scenario KPIs are verified byte-identical (all-scenarios kpi oracle). A producer-side
  emit (WindPipeline / era5 export carrying the trend block) is the natural next slice.
- **Project→equity IRR bridge in the lender report + OpenDSS-curtailment deferral ADR (#621, additive, KPI-neutral).**
  Two halves of the deferred/gated cluster.
  - **IRR bridge (built):** a new disclosure-only section that reconciles the engine's PUBLISHED
    project (unlevered) IRR to its published equity (levered) IRR, decomposing the leverage uplift
    into labelled legs — **leverage**, **cost of debt**, **tax shield** — plus an explicit
    **residual**. New frozen contracts `analytics.contracts_v14.IrrBridgeComponent` /
    `ProjectEquityIrrBridge` (CCCDIR — result types centralised) and builder
    `analytics.irr_bridge.build_project_equity_irr_bridge[_from_run]`. All IRR arithmetic is
    delegated to `finance.irr` (R7 single source of truth); the two endpoints are the headline
    KPIs and are never recomputed — the legs only *explain* the gap. Each leg is one substitution
    step on the engine's own published per-year figures (`cfads_usd` / `interest_usd` /
    `effective_tax_rate` and the authoritative equity return vector), and the residual is the
    closing term so that `sum(legs) + residual == equity_irr − project_irr` **exactly** (asserted
    at build time — CESSPIT; IRR is non-additive, so the residual honestly carries the interaction
    plus principal timing, covenant lockup, DSRA, WHT and terminal value). Wired into the lender
    report via a new `run_result` argument to `app.reports.report_model.build_report_context`
    (rendered as "Project → Equity IRR Bridge" with a new signed-percentage-point formatter
    `fmt_pp`). **Additive + default-off:** the section renders only when the caller supplies the
    full run result AND it carries a computed equity distribution; absent that, the section is
    omitted and no headline KPI is touched. All committed-scenario KPIs verified byte-identical
    (all-scenarios kpi oracle).
  - **OpenDSS power-flow curtailment (deferred):** recorded as an ADR
    (`docs/OPENDSS_CURTAILMENT_DECISION.md`) per the adapt+defer verdict — do NOT build the
    OpenDSSDirect integration (no CEB feeder data, no new hard dependency). The gate: real feeder
    data **and** explicit user authorization for the `OpenDSSDirect.py` dependency **and** a
    default-off config gate. The existing energy-balance shared-POI seam
    (`analytics/portfolio/poi_curtailment.py`) is preserved unchanged
    (`resolve_shared_poi_curtailment` still returns `None` absent the opt-in config).
- **Morris optimal-trajectories mode + SA method-selection decision tree (#617, opt-in, KPI-neutral).**
  `analytics.sensitivity.global_sa.run_morris` gains an optional `optimal_trajectories:
  Optional[int] = None` knob forwarded to SALib's `morris.sample`. When set, SALib draws
  `n_trajectories` candidate trajectories and keeps the `optimal_trajectories` subset with the
  widest spread in the input box (Campolongo/Ruano enhancement), dropping the cost from
  `n_trajectories·(D+1)` to `optimal_trajectories·(D+1)` evaluations while covering more of the
  space — the OSeMOSYS "10-from-100 at step-size-4" guidance. The chosen value is recorded in
  the result metadata next to `n_trajectories` / `n_runs`. `scripts/run_global_sensitivity.py`
  exposes a Morris-only `--optimal-trajectories` flag (fail-loud usage error if combined with
  `--method sobol`).
  - **Fail-loud validation (CESSPIT, no silent clamping).** `run_morris` raises `ValueError`
    unless `2 <= optimal_trajectories < n_trajectories`; it validates itself rather than defer
    to SALib, whose own bound check is inconsistent (it silently accepts `0`).
  - **DEFAULT OFF = byte-identical (#617).** `optimal_trajectories=None` is the vanilla Morris
    path: the SALib sampling call is verified byte-identical to the prior no-kwarg call, so the
    lender report's Morris SA section and all committed-scenario KPIs are unchanged. MRM-01: the
    subset selection is seeded (deterministic for a fixed `seed`).
  - New `docs/SENSITIVITY_DECISION_TREE.md` documents the SA method funnel (Morris screen →
    Sobol on the top subset → PAWN cross-check → local tornado), cross-linked from the
    `global_sa` module docstring.
- **Conditions-precedent (CP) checklist register — first slice of the feasibility-report generator (#616, config-first, soft-by-default, KPI-neutral).**
  New `analytics.conditions_precedent` adds the config-first data model for a DFI/lender
  conditions-precedent checklist: the discrete named line items that must be satisfied (or
  explicitly waived) before first drawdown / financial close — e.g. `ppa_executed`,
  `esia_approved`, `epc_contract_signed`, `security_package_perfected`. This is finer-grained
  than the development-readiness R/A/G register (`analytics.development_readiness`, which rolls
  a whole workstream to one status): the CP checklist tracks each named condition to a
  satisfied / waived / pending state and reports how many CPs remain outstanding (and so gate
  drawdown), rolled up overall and per workstream.
  - The taxonomy (satisfaction scale, canonical CP workstreams, and named CP items) lives in
    `config/conditions_precedent.yaml`; the enforcement policy resolves
    `scenario conditions_precedent.{enforce,require_complete}` → `config/defaults.yaml`
    `defaults.conditions_precedent.*` (CESSPIT / CCCDIR — no Python literals). Mirrors the
    development-readiness (#C11) and evidence-register (#C5) patterns.
  - **Soft by default, DEFAULT OFF** (`enforce: false`, `require_complete: false`). A scenario
    with no / partial checklist is reported on, never broken; `validate_conditions_precedent`
    is a pure detector (raises / warns / no-ops) wired into the same three seams as the
    readiness / evidence guards (`analytics.scenario_loader`, `api.pipeline_api`,
    `app.services.pipeline_service`). It changes no computed number. No committed scenario
    declares a `conditions_precedent` block, so all-scenarios KPIs are byte-identical
    (verified via the all-scenarios kpi oracle).
  - Registered in the central config schema (`RequiredFieldSpec`, module `conditions_precedent`,
    optional / warning-only) so it appears in the lender schema export.
  - This is slice 2 of 5 of the feasibility-report generator (#616). The remaining slices
    (20-section feasibility schema, IC executive summary + red-flag section, bankability
    evidence-completeness score, route/template wiring) are tracked as follow-up issues.
- **`MonteCarloResult.sampling_method` is now populated from the sampler actually used (#648a, provenance wiring, KPI-neutral).**
  The `sampling_method` field on `MonteCarloResult` (`analytics.contracts_v14`) existed but was
  never set, so every result reported the `None` default while the sampler identity lived only in
  the loose `metadata["sampler"]` dict (`"lhs"` or the opt-in `"sobol"`). `aggregate_trials`
  (`analytics.mc.aggregate`) now passes `sampling_method=meta.get("sampler")` into the result on
  BOTH the canonical LHS and the opt-in Sobol path, so the lender-facing MC risk blocks can
  attribute the bands to their generation method as a first-class field (CCCDIR). Pure additive
  metadata: the deterministic pipeline KPI oracle is byte-identical across all committed scenarios
  (they run LHS), and no config interpretation changes — the dead `monte_carlo.sampling_method`
  config key retirement remains gated in #648.
- **Opt-in solar frozen-export ingestion in the canonical CLI (#614, default OFF, KPI-neutral).**
  `run_full_pipeline_v14.py` + `conf/run_full_pipeline_v14.yaml` gain the opt-in,
  default-null Hydra keys `solar_assessment_json` (+ `solar_adapter_mode` /
  `solar_tolerance_pct` / `solar_export_scenario` / `solar_technology`), the photovoltaic
  analogue of the Sprint-19 wind ingestion path. When set, the CLI consumes a **frozen**
  solar export through the pvlib-free
  `solar_resource.cashflow_adapter.solar_export_to_scenario_patch` — patching the per-tech
  `generation.technologies.<tech>` block and re-blending `project.capacity_factor` — with
  semantics matching `app/services/pipeline_service.run_integrated_case` (it chains AFTER any
  wind patch). `compute_solar_aep` / `pvlib` are NEVER imported in the finance path, and
  there is deliberately no solar auto-orchestrate analogue: lender-grade runs consume an
  audited frozen export (CASPER/frozen-export design). Ingestion failures fail loud with a
  structured error JSON (`status='error'`, `phase='solar_resource_ingestion'`, or
  `error_type='SolarAdapterDriftError'` with `solar_value`/`drift_pct`) and exit 1 before
  finance. This closes #614's "or document" alternative — hybrid solar parity is via the
  frozen export, not a producer re-run. DEFAULT ABSENT = byte-identical: no committed
  scenario passes a solar export, verified via the all-scenarios KPI oracle (all 27 scenarios
  unchanged).
- **P90 (downside) debt-sizing detail surfaced in the lender report (#613, render-when-present, KPI-neutral).**
  The lender pack already renders "Binding sizing constraint … (P50/P90)" by default for
  every `debt_sizing: dual_dscr` scenario (`report.html.j2` via `api.pipeline_api._extract_debt`);
  #613 was a verification issue confirming that and closing the residual gap: for a scenario
  that opts into the downside-binding solve (`Financing_Terms.bind_downside`), the underlying
  P90 sizing detail was computed in the engine but never serialised, so its lender pack showed
  only the "(P90)" tag without the two gearing solves. `api.pipeline_api.DebtBlock` +
  `_extract_debt` now carry the optional additive fields `solved_gearing_p50`,
  `solved_gearing_p90`, `target_dscr_p90`, `downside_ratio`, `downside_source` — pure
  serialisation from `debt_result['dual_dscr']`, no finance logic — and the template renders
  the "Gearing solves (P50 / P90)", "P90 target DSCR" and "Downside CFADS ratio (P90/P50)"
  rows only when the P90 solve is present. `finance.debt_v14._maybe_autosolve_dscr` now also
  records the resolved `target_dscr_p90` on the `dual_dscr` detail (a pure metadata write,
  only when `bind_downside` is active). DEFAULT ABSENT = byte-identical: no committed scenario
  gains `bind_downside`; the default P50-only lender report is unchanged (the P90 rows stay
  omitted), and only the one committed scenario that already opts in
  (`dutchbay_hybrid_windsolar_2025Q4.yaml`) shows the new detail. All committed-scenario KPIs
  verified byte-identical (all-scenarios kpi oracle).
- **Opt-in MERRA-2 second-source cross-validation of the ERA5 wind resource (#612, disclose-don't-mutate, KPI-neutral).**
  New `wind_resource.crossval` runs a VALIDATE-mode sanity check of an independent reanalysis
  (MERRA-2) against the declared ERA5 baseline — the same disclose-don't-mutate contract as
  `wind_resource.arco_assessment` / `wind_resource.mcp`. `build_crossval_assessment` takes an
  **injected** second-source hub-height wind series, fits a Weibull, runs the canonical AEP
  engine on that fit for the *implied* CF/AEP, and returns a `mode:"validate"` disclosure block:
  the Weibull drift vs the declared `wind_resource.weibull_a/k` and the mean-ws / CF / AEP
  deviation vs the frozen `resource.wind` headline. It NEVER writes `wind_resource.*`,
  `resource.wind.*`, or the frozen AEP export — adopting a second source stays a deliberate,
  dated re-baseline.
  - **Strictly opt-in, DEFAULT OFF (CESSPIT).** `crossval_settings` returns `None` unless
    `resource.crossval.enabled` is true, so scenarios without the block are byte-identical (the
    disclosure block simply does not exist). Registered via the `RequiredFieldSpec` pattern
    (`analytics.wind.crossval_interface_schema`, module `"crossval"`) and auto-enforced by
    `schema_guard.validate_config_for_v14` ONLY when `resource.crossval` is declared — mirroring
    the existing wind/era5 auto-enforce hook. All committed-scenario KPIs verified byte-identical
    (all-scenarios kpi oracle).
  - **MERRA-2 is the implemented second source for the Sri Lanka flagship site** via the
    no-authentication NASA POWER hourly endpoint (`fetch_merra2_series`) or a user-supplied local
    series file; the `requests` import is CASPER call-time-guarded (no new import-time dependency).
    NEWA is documented as EU-coverage-only and is a labelled `source_type` only — never fetched
    (`load_reference_series` raises for it, pointing to a local series instead). No credentialed or
    paid API is used. Core comparison functions take injected `pd.DataFrame` series so CI exercises
    the whole path with ZERO network (the live fetch is monkeypatched at the `requests` boundary).
  - **Registry-clearing hardening in `schema_guard._ensure_module_registered`:** when a mapped
    interface module is already imported but its specs are absent from the process-global registry
    (e.g. a test snapshots/restores `config_schema._REGISTRY`, or evicts the `analytics.*` graph),
    the module is now `reload`-ed to re-run its import-time registration. Behaviour-neutral in the
    normal single-import lifecycle (the branch only fires when specs are missing), and it re-registers
    ALL python modules backing a multi-module logical name (e.g. `cashflow`).
- **Opt-in NREL-BLAST separable calendar+cycle BESS aging curve (#606, opt-in, KPI-neutral).**
  `finance.bess_revenue` gains a `revenue.soh_model` selector: the default (absent) `geometric`
  keeps the compounding `(1 − mdsc_fade_pct_annual)^t` state-of-health curve unchanged, while
  the new `separable_calendar_cycle` models calendar aging (loss ∝ time) and cycle aging
  (loss ∝ equivalent-full-cycle throughput = `cycles_per_year × depth_of_discharge`) as a
  linear superposition — the NREL **BLAST** decomposition used by SAM. New `revenue.*` keys
  `calendar_fade_pct_annual` and `cycle_fade_pct_per_efc` get fail-loud CESSPIT validation
  (non-numeric / out-of-`[0,1)` / a combined annual rate outside `[0,1)` raise with the full
  config path); the two models are mutually exclusive (mixing `mdsc_fade_pct_annual` with the
  separable keys, or an unknown `soh_model`, raises — no silent precedence). The `mdsc_floor_soh`
  floor and `augmentation_schedule` origin-reset semantics apply identically to both models.
  The curve is honoured by BOTH consumers through the single source of truth
  `mdsc_soh_for_year`: the resolver collapses the separable channels into one annual rate stored
  on the spec and threaded through `LcosSpec` / `resolve_lcos_specs` / the `compute_lcos`
  `soh_lookup`, so the cashflow revenue path and `finance.bess_lcos` can never diverge. The
  per-model depth-of-discharge defaults are now imported by `bess_lcos` from `bess_revenue`
  (single source of truth). DEFAULT OFF = byte-identical: both committed BESS scenarios
  (`ceb_bess_10mw_capacity_charge.yaml`, `ceb_solar_bess_nightpeak_10mw.yaml`) keep the
  geometric curve, and all committed-scenario KPIs are verified byte-identical (all-scenarios
  kpi oracle).
- **TCFD-aligned climate-risk fields in the risk / evidence register (#607, additive, KPI-neutral).**
  `RiskItem` (config) and its render twin `RiskRow` gain an OPTIONAL
  `climate_risk_category: physical | transition` field (pydantic `Literal`, `extra="forbid"`
  preserved) threaded through `_build_risk_register`; the report template renders a TCFD tag
  in the Risk Register only when the field is present (untagged rows render unchanged), so
  every existing config still loads. `config/evidence_register.yaml`'s `material_assumptions`
  taxonomy gains a `climate_risk` (CCRA-exists) entry, matching Equator Principles 4's
  mandatory TCFD-structured Climate Change Risk Assessment; enforcement stays soft
  (`enforce=false`, `require_complete=false` in `config/defaults.yaml`), so a scenario without
  a CCRA entry is warn-only, never blocked. The committed `report_defaults.yaml` tags
  Resource/Curtailment as `physical` and Regulatory/Tariff as `transition`; the lendercase
  scenario declares an honest `assumption`-tier `climate_risk` entry (analyst screen, not a
  commissioned CCRA). Pure detector + presentation — committed-scenario KPIs are byte-identical.
- **Scenario-YAML wiring for `resource.solar.uncertainty` (#604, opt-in, KPI-neutral).**
  `SolarResourceConfig.from_scenario` now accepts an OPTIONAL `resource.solar.uncertainty`
  mapping instead of rejecting it as an unknown key, closing the wind/solar asymmetry (wind
  already reads `resource.uncertainty`). The new pure helper
  `solar_resource.exceedance.solar_uncertainty_from_config` peels the `p50_haircut_pct` /
  `correlation` / `life_years` exceedance knobs off the block before building the
  `SolarUncertaintyBudget` (mirroring `analytics.wind.aep_summary_builder._uncertainty_from_config`);
  unknown budget keys still fail loud, now at config construction (CESSPIT pre-flight).
  `compute_solar_aep` consumes the block when `emit_exceedance=True` with precedence
  explicit kwarg > scenario block > module default (its exceedance kwargs are now
  `None`-sentinel defaults). DEFAULT ABSENT = byte-identical: no committed scenario carries
  the block, `emit_exceedance` stays default-False, and the absent-block solar haircut
  default remains **0.0** — the wind-side no-EYA `RECOMMENDED_P50_HAIRCUT_PCT` policy
  default (#587) deliberately does NOT port to solar (a separate user/policy decision).
  All committed-scenario KPIs verified byte-identical (all-scenarios kpi oracle).
- **Opt-in pymoo NSGA-II backend for the multi-objective Pareto optimizer (#603).**
  `analytics.sensitivity.optimizer.run_pareto_search` now accepts `plan_kind="pymoo"`: an
  adaptive NSGA-II search over each swept parameter's `[min(values), max(values)]` range,
  for >=2-parameter trade-offs (e.g. tariff vs gearing) where the Cartesian `grid` plan
  explodes past `max_points` and a coarse grid or the lightweight `lhs` sampler
  under-resolves the frontier.
  - Evaluation stays exclusively on the `analytics.evaluation_v14.evaluate_with_overrides`
    gateway (CCCDIR); results reuse the existing `ParetoPoint`/`ParetoResult` contracts, and
    the frontier is recomputed over ALL evaluated points with the module's own
    `pareto_frontier()`, so dominance semantics are identical to the `grid`/`lhs` plans.
  - Deterministic given `seed` (MRM-01); the process-global `random`/`numpy.random` states
    pymoo seeds are snapshot and restored around the run. The evaluation budget is
    `n_samples` (enforced `<= max_points`, keeping `max_points` the hard cap), shaped as
    `pop_size x n_gen` generations so the engine is never called more than `n_samples` times.
    A new keyword-only `pop_size` argument (default 32) shapes the population and is ignored
    by `grid`/`lhs`.
  - CASPER: pymoo is OPTIONAL — call-time `_require_pymoo()` guard mirroring
    `_require_salib` (actionable install message), import-safe module, and a new `[pareto]`
    extras group in pyproject (`pip install -e ".[pareto]"`); the base finance install and
    the default `grid`/`lhs` paths never import pymoo. Backend tests are
    `pytest.importorskip("pymoo")`-gated; the missing-dependency fail-loud path is tested
    without pymoo.
  - DEFAULT OFF / KPI-neutral: no committed scenario or caller selects the backend; all
    committed-scenario KPIs are oracle byte-identical.
- **Opt-in `method="bounded"` scalar optimizer mode in `optimize_parameter` (#602).**
  `analytics.optimization_v14.optimize_parameter` now accepts `method="grid"` (default — the
  unchanged exhaustive `np.linspace` sweep) or `method="bounded"`, which refines the constrained
  optimum with `scipy.optimize.minimize_scalar(method="bounded", bounds=(lower, upper))` over the
  same `evaluate_with_overrides` gateway (CCCDIR — no finance logic reimplemented; scipy is already
  a core dependency). Constraint-infeasible evaluations (judged with the same `_bound_slack`
  tolerance the grid path uses) and non-finite objectives are penalized with a large finite value
  so the search is steered back into the feasible region, and the converged point is re-checked:
  `best` is `None` if the solver converged on a penalized point — an infeasible point is never
  silently returned. Fail-loud validation (CESSPIT): unknown `method`, non-finite or inverted
  brackets, and invalid `bounded_xatol`/`bounded_maxiter` raise `ValueError`; non-convergence
  within `bounded_maxiter` raises `RuntimeError`. The search is deterministic (Brent/golden
  section, no randomness); `curve` holds the evaluation trace in evaluation order. Validated by
  analytic-optimum convergence tests (interior max/min, penalization wall, all-infeasible,
  NaN-objective, determinism) and a grid-vs-bounded cross-check on the committed lender case's
  DSCR-sculpt plateau, where the boundary-optimum divergence (bounded searches the open interval,
  the grid evaluates endpoints exactly) is documented and bounded at ~1e-4 IRR. Default
  `method="grid"` keeps all existing callers byte-identical; committed-scenario KPIs verified
  byte-identical via the multi-scenario kpi oracle (19 KPI-bearing scenarios).
- **Opt-in Gaussian-copula dependence for MC correlation (#601, default off — KPI-neutral).**
  `monte_carlo.correlation.method` now dispatches: the default `iman_conover` path is
  bit-identical to the previous single-path code (pinned by a reference-algorithm test and
  verified byte-identical via the all-scenarios KPI oracle), while `method: gaussian_copula`
  opts into Gaussian-copula dependence built from EXACT normal scores — the raw draws are
  whitened against their own sample covariance and recorrelated, so the scores carry the
  target correlation exactly instead of Iman-Conover's O(1/sqrt(n)) approximate Spearman
  (SOTA link-research digest correction). The quantile map onto each driver's empirical
  marginal reduces to a gather-by-rank, so marginals are preserved exactly; seeded
  determinism is pinned (MRM-01). Honest limitations documented in the docstring: the matrix
  parameterizes the LATENT-NORMAL scale (induced Spearman = (6/pi)*arcsin(rho/2), e.g. 0.60
  induces ~0.582, a distortion BOTH methods share), and a Gaussian copula has ZERO asymptotic
  tail dependence — the issue's tail-crisis motivation (FX-crisis x curtailment) requires a
  t-copula, an explicit non-goal left as a follow-up. `gaussian_copula` requires
  n_trials > n_params (fails loud). Unrecognized `correlation.method` values (e.g.
  `cholesky`) now FAIL LOUD at apply time instead of silently running Iman-Conover while the
  config claims another structure (CESSPIT); the engine's Sobol'+correlation warning now
  names the active method. No committed scenario sets a non-default method.
- **P99 (and P1) first-class in the Monte Carlo default percentile set (#599, additive-only,
  committed KPIs byte-identical).** `analytics.mc.aggregate` now exposes `DEFAULT_PERCENTILES =
  (1, 5, 10, 50, 90, 95, 99)` — extending the previous `(5, 10, 50, 90, 95)` default — because
  senior-debt loan-size capping is conventionally set at P99. Tail direction is handled
  explicitly per the #563 exceedance convention in `analytics.mc.exports`: the keys are RAW
  percentiles, so for higher-is-better metrics (DSCR/IRR/NPV/LLCR/PLCR) the lender's downside
  "P99" is the raw **1st** percentile (key `1`, shipped alongside), while the raw 99th (key `99`)
  is the upside tail — the raw 99th must never be reported as downside P99. Additive-only proof:
  each requested percentile is computed independently (`np.percentile` per level), so every
  pre-existing percentile key/value is unchanged (empirically verified: 0 removed / 0 changed,
  additions only at levels 1 and 99). Scenarios pinning `monte_carlo.percentiles` are unaffected —
  all committed lender/capex scenarios pin `[10, 25, 50, 75, 90]` (byte-identical, verified); the
  two committed scenarios WITHOUT a pin (`dutchbay_mc_enhanced_2025Q4.yaml`, which has no
  `monte_carlo` block at all, and `dutchbay_sprint17_enhanced.yaml`, whose legacy block has no
  `monte_carlo.parameters`) cannot produce MC artifacts through the canonical engine (fail-fast
  `MonteCarloConfigError` before aggregation, unchanged) and so needed no pin; the wind-resource
  MC (`config/wind_dutchbay_150mw.yaml`) computes its own percentiles and never consumes this
  default. The deterministic KPI surface is outside the MC aggregator entirely (kpi-oracle
  byte-identical across all committed scenarios).
- **BESS LCOS advisory sanity band vs PNNL ESGC 2024 / Lazard LCOS v10.0 non-ITC (#605, report-only).**
  `analytics.cost.benchmark.lcos_benchmark()` (mirroring `capex_benchmark`) checks the computed
  read-only LCOS (`finance.bess_lcos`) against the **USD 115–254/MWh non-ITC literature band**
  (Lazard LCOS v10.0, June-2025 LCOE+, unsubsidised — Sri Lanka has no US ITC; methodology
  cross-anchored to PNNL ESGC 2024). The band, source labels, and vintage are config-sourced from
  `defaults.cost_reference` in `config/defaults.yaml` (CCCDIR — no Python-literal anchors). Each
  per-BESS LCOS dict in the `ScenarioAnalytics` batch view gains an **additive** `benchmark`
  advisory (`within_band`/band/sources/note); an out-of-band LCOS **logs a WARNING citing the
  sources** — no raise, no value change — and an undefined LCOS (`None`, e.g. zero discharged
  energy) yields an explicit not-comparable note (`within_band: null`), never a crash or silent
  zero. Joins the fixed-dispatch limitation notes from #596: the model's LCOS is a fixed-cycling
  basis, so an out-of-band value is a review prompt, not an error. Every existing reported
  `lcos_usd_per_mwh` value and all committed-scenario KPIs are byte-identical.
- **Wind artifact hygiene (#618, KPI-neutral: committed scenarios byte-identical, frozen AEP artifacts untouched).**
  Three fixes on the `wind_resource` timeseries-diagnostic path (finance reads the frozen
  `aep_summary` JSON, so lender KPIs cannot move):
  - **Version strings**: `wind_resource.__version__`, the `ERA5Fetcher`/`WindPipeline`/
    `EnergyCalculator`/`WindAnalyzer` init logs, the ERA5 download-metadata `version` field and the
    `WindPipeline` results-metadata `version` field now derive from
    `analytics.run_manifest.engine_version()` (the repo `VERSION` file) instead of the stale
    hardcoded `1.0.0`/`1.1.0 (CCCDIR Compliant)` literals (runtime JSON artifacts now stamp e.g.
    `15.2.0`). Owned here per the #584 hand-off; a source-scan test fences the literals out.
  - **`resource.uncertainty.*` plumbing**: `EnergyCalculator.calculate_net_aep` builds its IEC
    61400-15-2 exceedance budget from an optional `uncertainty` mapping (new constructor knob,
    passed through `WindPipeline`) via a new shared, policy-free sigma parser
    `wind_resource.bankable_aep.budget_from_mapping` — the same parser
    `analytics.wind.aep_summary_builder._uncertainty_from_config` now delegates to, so the two
    consumers cannot drift. `correlation` and `life_years` are honoured; **`p50_haircut_pct` is
    deliberately NOT applied on this path** (kernel 0.0 pinned; a declared key is logged, not
    silently used) — the builder-vs-kernel haircut-policy question remains the user-gated #653 and
    is NOT settled here. Absent config = the previous `UncertaintyBudget()` defaults, exactly.
  - **Air density on timeseries AEP**: `EnergyCalculator.calculate_gross_aep` (and the monthly
    profile, for consistency) now applies the IEC 61400-12-1 velocity correction
    `(rho_site/rho_ref)**(1/3)` when `air_density_site_kgm3` is supplied (new constructor knobs,
    `ref` defaulting to the IEC 1.225 kg/m^3), matching the bankable path's
    `density_velocity_factor`; absent = factor 1.0, no correction — parity with
    `aep_summary_builder`'s fallback when a scenario declares no densities. The factor used is
    disclosed in the gross-AEP result.
- **FX forward hedging modelled in the cashflow engine (#652/#659, user-authorized KPI-capable feature).**
  Two optional `fx` config levers let a scenario replace part of its per-year LKR→USD conversion with a
  locked covered-interest-parity (CIP) forward rate instead of the projected spot:
  - `fx.hedge_ratio` (decimal 0.0–1.0, default **0.0**): fraction of each year's LKR CFADS/revenue
    converted at the forward.
  - `fx.spread_bps` (basis points, ≥0, default **0.0**): hedging cost loaded onto the forward as
    `forward · (1 + spread)`.

  The engine is USD-equivalent-numeraire, so FX risk enters only where LKR CFADS becomes `cfads_usd`
  (the stream debt sizing and DSCR run on, `finance.debt_v14`). The conversion is now a blend,
  `cfads_usd = (1−h)·(cfads_lkr/spot_t) + h·(cfads_lkr/(fwd_t·(1+spread)))`, applied consistently in
  both `calculate_single_year_cfads` and `build_annual_rows_efficient` (the two builders remain
  identical). The forward curve is CIP,
  `fwd_t = spot_0 · ((1+r_lkr)/(1+r_usd))^t`, anchored on the same `spot_0` the spot path uses; `t=0`
  yields spot. `(r_lkr, r_usd)` are resolved from `Financing_Terms.rates` using the **same key priority
  and normalization as `finance.debt_v14._solve_mix`** (`lkr_nominal`/`lkr_min`;
  `usd_nominal`/`usd_commercial_min`) — the forward uses the rates the facility is actually serviced at.
  A hedge with unresolvable rates fails loud; `fx.hedge_ratio`/`fx.spread_bps` are range-validated in
  both `finance.cashflow_v14_params.validate_parameters` and the strict `analytics.schema_guard`
  pre-flight gate (CESSPIT).

  - **Byte-identity:** at `hedge_ratio = 0` (the default) the blend is never evaluated — the original
    `value_lkr / spot` arithmetic is returned unchanged — so all committed scenarios are
    **kpi_oracle byte-identical (argv-correct, verified across all 27 committed scenarios)**. The
    feature is inert until a scenario opts in.
  - **Direction (verified, canonical lender case):** the CIP forward drift `(1+r_lkr)/(1+r_usd)−1`
    ≈ **5.48%/yr** is fractionally **below** the projected spot drift `fx.annual_depr` = **5.89%/yr**,
    because the committed `lkr_nominal` (13.39%) was itself built as additive UIP (usd 7.5% + drift
    5.89%). The forward is therefore slightly *less* depreciated than spot, so hedging yields marginally
    *more* USD and **raises** project IRR (2.68% → 2.94% at full hedge) / NPV / LLCR. `min_dscr` is
    invariant at the 1.30 target because debt auto-sizes to it (the effect surfaces in IRR/NPV/LLCR).
    This corrects the original design assumption that hedging would lower returns, which presumed
    `r_usd ≈ 6%`; with the scenario's own rates the FX forward is near a wash — the LKR rate already
    prices the depreciation via UIP.
  - **Limitations:** the CIP forward uses the project's LKR/USD *debt* rates (not risk-free money-market
    rates) as the parity inputs, a deliberate, auditable simplification (the rate the borrower actually
    transacts at). Hedge behaviour is pinned end-to-end by an integration regression test that overlays
    the lever on the live lender case (`tests/integration/test_fx_hedge_lendercase.py`), avoiding a
    duplicated hedged scenario fixture.
- **BESS LCOS fixed-dispatch limitation note extended to the energy-tariff model (#596,
  documentation/notes only, KPI-neutral).** `finance.bess_lcos.resolve_lcos_specs` now appends a
  fixed-dispatch-basis note for `model: energy_tariff` (a fixed `cycles_per_year` at full nameplate
  energy per cycle — RTE/SoH-derated, no depth-of-discharge factor, the post-M1/#557 revenue-export
  basis), mirroring the existing capacity-charge cycles-at-DoD note; the note surfaces additively in
  `LcosResult.notes` / `as_dict()` and hence in the analytics `bess_lcos` report block. The module
  docstring's LIMITATIONS block now states, for BOTH revenue models, that dispatch is not simulated
  or optimised — the fixed `cycles_per_year` basis is a known, intentional simplification versus
  2025–2026 MILP/stochastic dispatch-optimisation LCOS — and the discharged-energy formula reflects
  the model-gated `dod_factor` (M1) instead of an unconditional `depth_of_discharge`. No numeric
  field of `LcosSpec`/`LcosResult` changes; all committed KPIs byte-identical.

### Removed
- **Verified dead code removed (#583, #664, KPI-neutral).** A user-approved batch of symbols
  and whole modules with ZERO live production consumers at current `main`, each re-grepped across
  the whole repo (production `.py`, tests, `__all__`, docs, config) before deletion. All committed
  scenario KPIs are byte-identical (all-scenarios KPI oracle, before-vs-after within the worktree).
  Paired test files, `__all__` entries and dangling doc/config comments referencing only the
  deleted symbols were removed alongside each item.
  - `finance/cashflow_v14_production.py`: the divergent 2nd degradation implementation
    `apply_degradation_profile` + its `_load_degradation_config` helper (the live path is per-tech
    `degradation` in `_calculate_net_production` / `calculate_net_production_for_year`) — removed
    with the `__all__` entry, the now-orphaned `logging`/`pathlib.Path`/`typing.cast`/`numpy`/`yaml`
    imports, the two paired tests (`tests/finance/test_prod_coverage.py`,
    `test_production_degradation.py`), and the dangling `degradation:` fallback doc-comments in
    `config/defaults.yaml` that named `_load_degradation_config` (the inert reference-default
    `defaults.degradation` YAML block is retained and re-annotated as inert).
  - `analytics/mc/exports.py`: the unused `DEFAULT_PERCENTILES` constant (name-shadowed the live
    `analytics.mc.aggregate.DEFAULT_PERCENTILES`) + the now-orphaned `typing.Tuple` import.
  - `analytics/contracts_v14.py`: the dead `check_covenant_breach_with_tolerance` (in `__all__`)
    + the targeting lines in `tests/contracts/test_contracts_v14_import_surface.py`.
  - `analytics/sensitivity/config_lookup.py`: whole module (`_ConfigLookup` / `_flatten_dict`,
    superseded by `engine._resolves_in_config`) + its coverage test.
  - `analytics/sensitivity/adapters.py`: the orphan wrapper `build_tornado_result_from_engine`
    (the engine calls `engine_to_tornado_result` directly) + the now-orphaned `typing.Mapping`.
  - `analytics/sensitivity/viz.py`: whole module (`plot_tornado` / `plot_heatmap_matrix`
    non-functional placeholders, imported nowhere; the live plotter `plot_tornado_chart` is a
    distinct symbol and is untouched).
  - `scripts/analysis/fx_correlation_module.py`: whole module (`FXCorrelationModule`, superseded by
    `analytics/fx/fx_calibration.py`) + the archived
    `legacy_tests/archive/test_fx_dual_regime_standalone_fixed.py` and the coupled path-loading
    test `tests/analytics/test_fx_correlation_var.py`; the stale doc-reference in
    `analytics/fx/fx_calibration.py` was pruned.
  - `scripts/ci/parameter_validation.py`: whole module (`validate_project_parameters`, a dead
    bridge to the non-existent `dutchbay_v13`).
  - `scripts/research/optimization.py`: the toy test-shim `solve_tariff` (NOT the live
    `analytics.core.parameter_solvers.solve_tariff_breakeven`, which is untouched).
  - `scripts/research/charts.py`: the unused `equity_fcf_series` plot helper.
  - `scripts/research/legacy_v12.py`: the dead `FinancialResults` dataclass + the now-orphaned
    `dataclasses.field` import.

### Fixed
- **Long-term trend block is JSON-serializable on the `run()` success path (#656, KPI-neutral).**
  With `analyze_trend=True`, `wind_resource.era5_retrieval.run()` attached the raw `TrendResult`
  dataclass and a pandas `DataFrame` under `result["long_term_trend"]`, so `main()`'s
  `print(json.dumps(result))` crashed with `TypeError: Object of type TrendResult is not JSON
  serializable` **after** the full CDS retrieval + analysis. `run()` now attaches a **JSON-safe
  projection** (`dataclasses.asdict(trend)`; `summary_df.to_dict(orient="records")`; markdown /
  `period_aep` / `recommendation` pass through verbatim), so the whole result round-trips through
  `json.dumps` and downstream JSON consumers get clean data. The rich objects remain available to
  `report_model` via a direct `analyze_long_term_resource` call (that consumer wants the dataclass
  + DataFrame). The `analyzed: false` short-series shape and the disclose-don't-mutate invariant
  (committed AEP identical with the trend on/off) are unchanged; default-off all-scenarios KPIs
  remain byte-identical.
- **`SOLVER_REGISTRY['target_equity_irr']` no longer silently solves the WRONG KPI (#615, KPI-neutral).**
  The registry key `target_equity_irr` pointed at `solve_for_tariff_given_irr`, which was
  hardcoded to the `project_irr` KPI — so `get_solver("target_equity_irr")(…)` returned the
  tariff for a target PROJECT IRR while claiming to target equity IRR. It now resolves to the
  new `solve_for_tariff_given_equity_irr` (equity-IRR-pinned), which fails loud when the
  scenario computes no equity distribution. These solvers have no committed-scenario caller, so
  the KPI oracle is byte-identical; the fix corrects an analyst-facing answer, not a model KPI.
- **Global SA: shared finite-mask stops a partial-NaN metric column poisoning Sobol/Morris/PAWN
  indices (#644, KPI-neutral).** A metric column with SOME non-finite entries (an engine KPI
  returning `None` on a subset of sample rows) passed the `_is_flat_output` guard — which inspects
  only finite values — and fed NaNs straight into SALib `analyze`, yielding all-NaN indices plus a
  fabricated insertion-order `ranking` (`sorted()` over NaN keys). All three runners in
  `analytics.sensitivity.global_sa` now mask non-finite outputs BEFORE `analyze` via a shared
  helper (`_apply_finite_mask`) that respects each estimator's sample design: **Sobol** drops whole
  Saltelli blocks (`D+2` rows, `2D+2` with second order) and **Morris** whole trajectories
  (`D+1` rows) containing any non-finite output — never single rows, which would corrupt the
  A/B/AB and elementary-effect pairing (verified against SALib 1.5.2's block indexing) — while the
  given-data **PAWN** masks row-wise. Masking is deterministic (a pure function of the output
  vector, MRM-01) and loudly disclosed (CESSPIT): a `logger.warning` carries the metric name and
  dropped block/row count + share, and a `masked` disclosure dict is attached to the per-metric
  result. Documented thresholds (the issue names none): above a 10% dropped share the warning
  escalates; above 50% the metric is flagged **`nan_poisoned`** with zeroed indices (the NaN
  analogue of `flat_metric`, logged at ERROR) instead of analyzing an unrepresentative residue —
  flag-not-raise, so one poisoned metric cannot destroy the other metrics' indices in the same
  run. The all-NaN column still resolves via `_is_flat_output` (unchanged), clean-data index
  values are bit-identical to a direct SALib `sample->analyze` (pinned by test), and all committed
  scenarios are **kpi_oracle byte-identical (argv-correct)** — the guard is unreachable on the
  committed lender case, whose worst-corner KPIs are all finite.

  **Report layer (Fable-review blocker):** the lender report's Global-SA adapter
  (`app.services.report_global_sa.compute_report_global_sa`) previously read only
  `drivers`/`ranking` and stripped the flags, so a flagged metric's ZEROED placeholder drivers
  rendered a "Global Sensitivity — Morris Screening" section with every driver at 0.00% and no
  caveat — a confident false claim (e.g. "FX does not influence the IRR"). The adapter now takes
  its documented CASPER degrade path for a `nan_poisoned` — and, same placeholder shape, a
  `flat_metric` — target metric: it returns `None` (section omitted, engine reason logged),
  pinned end-to-end (adapter returns `None`; the template's existing `if ctx.global_sa` guard
  omission is already pinned). Two same-surface refinements from the same review: a flagged
  (`flat_metric`/`nan_poisoned`) Sobol metric now carries `interactions_present=None` ("not
  computed") instead of a definitive `False` no index backs (the CLI's truthy check degrades
  identically), and the masking disclosures pluralize their sample unit correctly
  ("trajectories", not "trajectorys").
- **MC CLI artifact no longer carries two conflicting `n_trials` (#647, KPI-neutral).** On the
  opt-in `monte_carlo.sampler: sobol` path (#589) a non-power-of-two trial request is rounded UP
  to the next 2**m and ALL points are evaluated; the engine already stamped the evaluated count in
  `metadata.n_trials` (plus the `sobol_n_requested`/`sobol_n_used` disclosure pair when they
  diverge), but `cli_monte_carlo_hydra` kept echoing the REQUESTED count at the payload/artifact
  top level — one `monte_carlo_summary.json` told two different trial-count stories. The CLI now
  sources the top-level `n_trials` (and the completion log line) from `result.metadata`, so
  top-level == metadata == trials actually run, with the original request still disclosed via
  `metadata.sobol_n_requested`. The pre-run error payload keeps the requested count (no result
  exists there — now commented as such). Default `lhs` path is untouched (requested == used);
  no other code reads the artifact's top-level `n_trials` (verified). Pinned by a CLI-level
  subprocess test (`tests/analytics/test_mc_sobol_sampler.py`) driving a 12→16 Sobol run and
  asserting stdout payload + written artifact agree with metadata.
- **Fail-loud-erosion cluster: silent-swallowing finance helpers hardened (#585, KPI-neutral).**
  Five verified erosions of the fail-loud stance closed; all committed scenarios verified
  **kpi_oracle byte-identical (argv-correct, 19/19 KPI-bearing scenarios)** — each fix only converts a
  previously-silent malformed/missing input into a raise or WARNING:
  - `finance.cashflow_v14_utils.as_float`/`as_int` now **raise `ValueError` on a present-but-malformed
    value** (e.g. `"12,5"`, a mapping) instead of silently returning the default; `None` still yields
    the default. A silent fallback here could move a tax/capex base with no trace (the call sites are
    precedence chains). The `as_float_or_none`/`as_int_or_none` probe variants keep their documented
    swallow semantics — the project-life heuristic tree-walk and capacity candidate scans depend on
    them (pinned by test). The `finance.utils` twin module (used by `debt_v14`/`epc_helper_v14` with
    explicit engine defaults) is out of this issue's scope and unchanged.
  - `validate_parameters` converts the new `as_int` raise for a malformed `tax.depreciation_years`
    into a **field-named validation error** (previously a malformed value silently PASSED validation);
    the validator keeps its report-all contract.
  - `finance.debt_v14` `amortization_style` is now **whitelisted** (`annuity`/`fixed` → annuity;
    `sculpted`/`auto` → DSCR-sculpted) mirroring the `balloon_treatment` whitelist. `auto` — used by
    committed scenarios — is an explicit, documented sculpted alias, not a fall-through accident; an
    unknown style WARNs and falls back to sculpted (exactly the old silent behaviour, now loud).
  - The compact `debt:` schema now emits the **same placeholder-substitution WARNs** as the
    `Financing_Terms` path (A1/#91) when it substitutes the `[0.5, 0.5]` even draw or `[40, 60]`
    construction phasing; the `Financing_Terms` path additionally WARNs on its previously-silent
    `[40, 60]` construction-schedule substitution. Values are unchanged.
  - `finance.debt_v14._pmt` raises a clear `ValueError` when `nper <= 0` with a non-zero rate instead
    of a raw `ZeroDivisionError` (defensive: the sole caller guards `amort_years > 0`); the
    `rate == 0` degenerate contract is untouched.
  The `_extract_project_life_years` heuristic tree-walk already WARNs (the issue's "silent" was
  overstated); its warning is now pinned by a dedicated test. Dedicated failure tests cover every new
  raise/warn path.

### Changed
- **Tooling: consolidate the lint stack toward ruff — retire flake8 + pylint (#610, tooling-only, KPI-neutral).**
  The dev/CI toolchain declared five overlapping linters (ruff/black/isort/flake8/pylint). flake8 is
  now RETIRED from `pyproject [dev]`, the `requirements.txt` lock, `fx-tests.yml` (its only invocation
  was an advisory `continue-on-error` FX-scoped step, never a mandatory gate), and the `scripts/ci/*`
  helper scripts — its rule families all live in ruff (E/W pycodestyle, F pyflakes, B flake8-bugbear,
  C90 mccabe), and the mandatory repo-wide `ruff check .` gate in `test-suite.yml` already enforces
  E/F, so no enforced check is lost. **black (format) and isort (import order) are KEPT unchanged:**
  ruff's own isort (`I`) cannot reproduce isort `profile=black` byte-for-byte on this tree (isort keeps
  an aliased `from X import a as b` on its own line while merging non-aliased siblings; 3 files diverge
  irreducibly, and `force-single-line`/`force-sort-within-sections` are far worse at 433/163 diffs), so
  per the issue's "don't drop it if import order changes" guardrail isort-the-tool stays. **pylint is
  retired from the toolchain too** (it was never a gate — only a non-blocking `--exit-zero` call in the
  unwired `scripts/ci/*` helpers): `pylint --errors-only` over the engine is a wall of false positives
  on the CASPER optional-dependency (`_require_*`-guarded imports) and dynamic-`__all__` re-export
  patterns (E0603/E0611/E0401/E1133), so a scoped real-error pylint pass is not viable here. Net: five
  linters -> four (ruff/black/isort/mypy), same enforced gate, a lighter CI install. Enabling ruff's `B`
  (flake8-bugbear) rule set as a mandatory gate is a documented follow-up (the tree carries ~18 `B904`
  `raise ... from` findings that need code fixes first, out of scope for this tooling-only change).
- **Dead `pyxirr==0.10.8` lock line removed from `requirements.txt` (#619, remainder — user-gated W5 half, KPI-neutral).**
  `pyxirr` is imported nowhere in the repo (verified: zero `.py` references) and is neither an abstract
  dependency in `pyproject.toml` nor a transitive requirement of any installed package (`Required-by:` is
  empty), so a clean regeneration of the lock from `pip install -e '.[...]'` + `pip freeze` would not
  re-emit it — the pin was an orphaned leftover. Deleting the single alphabetical line (between `pytz` and
  `PyYAML`) matches the documented regeneration output; no production IRR engine change (finance.irr stays
  the single source of truth per ARCH-04). The `RandomState`/`datetime.utcnow()` halves of #619 were already
  fully swept (test fixtures by #619a's autonomous half, `pipeline_v14_enhanced` utcnow by #586b) — zero live
  sites remain, so this completes #619. Lock-only change; committed scenario KPIs are byte-identical.
- **CI: shard the Test Suite into a parallel matrix to cut PR wall-clock (#729, infra-only, KPI-neutral).**
  `test-suite.yml`'s single `Run Tests` job (the full ~3,400-test tree + 6-package coverage on one
  runner, which had drifted to ~12-17 min as the suite grew) is split into a 4-way `pytest-split`
  shard matrix (`--splits 4 --group N`, still `-n auto` within each shard), so the gate's wall-clock
  is the slowest shard (~a quarter) instead of the whole run. The R8/TEST-02 95%-coverage floor is
  preserved exactly: each shard writes coverage DATA ONLY (distinct `COVERAGE_FILE`), and a new
  `coverage` gate job runs `coverage combine` + `coverage report --fail-under=95` over the union;
  `Test Summary` now also gates on it. `pytest-split>=0.8` added to the dev/test extras. No engine
  code touched — committed KPIs and the coverage gate strength are unchanged.
- **`build_lhs_plan` now samples via `scipy.stats.qmc.LatinHypercube` (#598, KPI-neutral).**
  The Pareto optimizer's `lhs` plan builder (`analytics.sensitivity.optimizer.build_lhs_plan`)
  replaces its hand-rolled stratified sampler — whose own docstring admitted it was "NOT full
  LHS" — with a formal scrambled Latin Hypercube: `qmc.LatinHypercube(d=len(grid),
  scramble=True, rng=np.random.default_rng(int(seed)))`, giving Koksma-Hlawka error bounds and
  no new dependency (scipy is already a base dep, `scipy>=1.10`). The public signature and
  semantics of `build_lhs_plan(grid, *, n_samples, seed=123)` are unchanged: same
  `List[(label, overrides)]` shape, same `[min(values), max(values)]` per-parameter ranges,
  same `f"{name}~{v:.6g}"` labels, same fail-loud validation (empty grid / `n_samples<=0`).
  - MRM-01: the drawn VALUES differ from the legacy stream (it is now genuine LHS), but this is
    an accepted change — `build_lhs_plan` has NO pipeline/report/committed-scenario caller (its
    only consumer is the on-demand `run_pareto_search(plan_kind="lhs")` analytics tool) and no
    test or artifact pins the specific value stream (tests assert shape, per-dimension bounds,
    same-seed reproducibility, the one-point-per-stratum LHS property and a degenerate pinned
    parameter — not values). All committed-scenario KPIs verified byte-identical (all-scenarios
    kpi oracle, 27 scenarios).
  - CASPER: `from scipy.stats import qmc` is a lazy call-time import with a fail-loud
    `ImportError` guard (actionable message; `grid` plan still needs numpy only), mirroring the
    established `analytics.mc.samplers` Sobol pattern (#650). Scaling uses the same manual
    `lo + u*(hi-lo)` affine map (NOT `qmc.scale`, which raises on a degenerate `lo == hi`
    parameter), so a pinned parameter yields a constant column exactly as before.
  - Scrambling/seed semantics (documented honestly): `scramble=True` applies an Owen-style
    random-linear scramble jittering each point within its stratum; the single seeded
    `default_rng` drives both the per-dimension stratum permutation and that scramble, so the
    output is a pure deterministic function of `(seed, n_samples, len(grid))`.
- **CASPER `mc_risk` covenant floor unified on the MC engine's resolver (#639).** The
  `mc_risk` block's DSCR breach floor was resolved from the pipeline's
  `debt_covenants.dscr_threshold` snapshot (= `Financing_Terms.target_dscr` only), while the
  MC engine's fixed-debt breach test used the 4-path precedence
  `constraints.min_dscr_covenant` → `Financing_Terms.target_dscr` → `Financing_Terms.min_dscr`
  → `monte_carlo.min_dscr_covenant` (default 1.30) — two resolutions that could disagree on
  the same scenario. The resolvers were extracted verbatim from `analytics.mc.engine` into the
  dependency-light `analytics.mc.covenant` (MOVE → SHIM; the engine re-exports them unchanged
  under their original private names), and `casper_payload` now resolves the floor with the
  shared resolver over the raw `ScenarioResult.config`, falling back to the
  `debt_covenants.dscr_threshold` snapshot and then the `CovenantSpec` default (1.30) only
  when no raw config is attached (bare-string/synthetic scenarios). Verified against all
  committed scenarios: every lendercase has both resolutions in agreement at 1.30
  (kpi-oracle byte-identical; the floor is not part of the committed KPI surface); the only
  runtime `mc_risk` movers are the two non-bankable mixed-covenant configs, which now adopt
  the engine floor the way the covenant surface always intended
  (`dutchbay_equitycase_2025Q4` 1.40 → 1.30; `edge_extreme_stress` 1.25 → 1.15), with the
  floor used still surfaced explicitly in `mc_risk.covenant.dscr_floor`. The four
- **Run manifest is now stamped inside the engine (#577, half 2 — engine-internal provenance,
  KPI-neutral).** `run_v14_pipeline_enhanced` stamps `result["run_manifest"]` itself, immediately
  after config resolution + schema validation, hashing the ALREADY-RESOLVED post-override config it
  actually evaluates (no re-load) — so every caller (CLI, web API, `evaluation_v14` gateway,
  MC/sensitivity per-trial entries, scripts) now receives a manifest whose `config_sha256` binds to
  the exact inputs, for both path and inline-Mapping configs. Outer stampers defer to it:
  `run_full_pipeline_v14` becomes stamp-if-absent (new `_stamp_manifest_if_absent` helper; the
  `_load_manifest_config` re-load with its loud degraded-path WARNING from half 1 is retained as the
  fallback), `api.pipeline_api.run_pipeline` returns the engine manifest instead of rebuilding one,
  and `app.services.pipeline_service.run_finance_case`'s existing stamp-if-absent guard is kept as a
  defensive fallback. `analytics.run_manifest.git_sha()` is now process-cached (`lru_cache` on the
  `git rev-parse HEAD` probe) so per-trial manifest stamping no longer forks a git subprocess per MC
  trial; the `DUTCHBAY_GIT_SHA`/`GIT_COMMIT` env override deliberately stays outside the cache and is
  consulted on every call. `ScenarioAnalytics` batch stamps are unchanged (that surface builds
  cashflow/debt/KPIs directly and never calls the engine). Additive metadata only: committed scenario
  KPIs are kpi-oracle byte-identical.
- **Batch-path economics now labelled non-authoritative in every emitted JSON (#611).** The batch
  comparison CLI (`run_scenario_analytics_v14.py` → `analytics.scenario_analytics`) computes DSCR/IRR
  on a deliberately lighter basis than the canonical pipeline (PIPE-1, #472: no build-up WACC, no
  two-pass interest tax shield, no equity waterfall), but only a docstring said so. Both emitted JSON
  payloads — the persisted `output_summary_json` (serialised `BatchResultSummary`, which gains a
  `basis` field defaulting to the new `analytics.scenario_analytics.BATCH_ECONOMICS_BASIS`) and the
  CLI stdout summary (now built by `run_scenario_analytics_v14._build_stdout_payload`) — carry a
  machine-readable `basis: "comparison_snapshot"` marker so a consumer cannot mistake batch numbers
  for `run_full_pipeline_v14.py` economics. Strictly ADDITIVE: no existing key is renamed, removed or
  revalued (downstream consumers grep-verified: tests only); committed scenario KPIs are
  kpi-oracle byte-identical. JSON-shape tests extended to pin the marker at both emission points.
- **Frozen-contract pattern extended to the report/job models (#608, KPI-neutral).** All 13
  report-section models in `app/reports/report_model.py` (`KpiRow`, `AssumptionRow`, `RiskRow`,
  `ReadinessRow`, `Verdict`, `ReportContext` — previously `extra="forbid"` only — plus
  `EvidenceRow`/`EvidenceBlock`, `MultiTechRow`/`MultiTechBlock`, `ThreeStatementBlock`,
  `WaterfallRow`/`WaterfallBlock`, which had no `model_config`) and `JobRecord` in
  `app/jobs/models.py` are now `ConfigDict(frozen=True)`, matching the 15 frozen pydantic contracts
  in `analytics/core/{returns,risk_metrics}.py`, `analytics/pipeline_analytics_v14.py` and the two
  cashflow adapters. Each model's existing `extra` policy is preserved (no silent forbid/ignore
  flips), and `JobProgress`'s deliberate `extra="ignore"` (computed-`pct` JSON round-trip) is
  untouched. Post-construction attribute assignment now raises `ValidationError`; derive variants
  with `model_copy(update=...)` — the path both job stores already use, so `InMemoryJobStore`/
  `RedisJobStore` update flows are unchanged. Report contexts are built once in
  `build_report_context` and consumed read-only by the renderer/API, so no production mutation site
  existed; the single test that mutated a fetched `JobRecord` in place
  (`tests/app/test_jobs_store.py::test_get_returns_detached_copy`) now asserts frozen semantics and
  covers deep-copy detachment via the nested mutable `progress` instead. Committed scenario KPIs are
  kpi-oracle byte-identical; passes the CI `pydantic.mypy` strict gate (#594).
- **Tiered MCP bankability guard on measurement-campaign duration (#597).** `wind_resource.mcp`
  previously enforced only a 24-sample statistical floor (`DEFAULT_MIN_CONCURRENT`, one day of hourly
  data) while its own comment conceded a bankable MCP needs months of concurrent data. `run_mcp()` now
  tiers the guard: below the unchanged hard floor it still raises unconditionally; in the band
  `min_concurrent <= n < BANKABLE_MIN_CONCURRENT` (new constant, 2,880 hourly samples ~= 4 months;
  Sheridan et al., Wind Energy Science 2025 — long-term capacity-factor errors ~47%/26%/16% at 1/3/6
  months) it fails loud (CESSPIT, no silent sub-bankable fits) unless the caller passes the new
  explicit opt-out `allow_below_bankable=True`, which downgrades the failure to a `logger.warning`
  bankability disclosure; at or above the threshold it runs clean. `mcp_settings()` resolves the
  matching scenario knob `resource.wind.mcp.allow_below_bankable` strictly (boolean only, non-boolean
  values raise; defaults OFF) and returns it alongside `method`/`min_concurrent`. The opt-out never
  bypasses the hard floor. The module remains opt-in with no scenario consumer, so committed
  scenarios are kpi-oracle byte-identical (verified empirically across all 27). Tier boundaries
  (23/24, 2,879/2,880), the override path, and the strict knob are pinned in `tests/wind/test_mcp.py`.
- **Batch discount-rate default consolidated to a single source of truth (#586).** The default was
  stated three times with two different values: a silent `0.10` fallback in
  `run_scenario_analytics_v14.py`, the authoritative `0.12` in `conf/run_scenario_analytics_v14.yaml`,
  and a `0.10` constructor default in `analytics.scenario_analytics.ScenarioAnalytics`. Now: the
  packaged YAML (`default_discount_rate: 0.12`) is THE source for batch runs and the CLI **fails loudly
  (`ValueError`) if the key is missing** instead of silently substituting 0.10 (CESSPIT — config
  explicit, no silent defaults); the direct-API constructor default is defined once as
  `analytics.scenario_analytics.DEFAULT_GLOBAL_DISCOUNT_RATE` (still `0.10`). No resolved value moves
  for any committed run: the packaged config always carries the key, invalid-value handling is
  unchanged, and direct-API callers keep 0.10. The only behavioural change is fail-loud on a config
  that omits the key (e.g. a `~default_discount_rate` Hydra delete-override), previously a silent
  0.10. Regression-pinned in `tests/analytics/test_run_scenario_analytics_discount_default.py`,
  including a pin on the committed YAML 0.12 so the authoritative batch value cannot drift silently.
- **Legacy `np.random.RandomState` retired from the test suite (#619, autonomous half).** The four
  remaining `RandomState` sites — all synthetic-input fixtures under `tests/analytics/`
  (`test_capital_risk_layer_v14.py` seed 0, `test_mc_aep_weibull.py` seed 7,
  `test_oem_parser.py` seeds 42/43) — moved to `np.random.default_rng(seed)` (PCG64) per NEP 19,
  completing the migration the #473 MC-5 dolphin applied to the production RNG. Determinism under
  fixed seeds is preserved (MRM-01); the sampled streams change, but every consuming assertion is
  band/ordering/statistical and was verified to hold with comfortable margins on the new streams
  (tightest: DSCR breach-prob 0.096 vs 0.106 ± 0.04; MC-AEP p50 402.76 vs 402.6 ± 10), so no
  assertion was re-baselined and no site needed seed-stream pinning. Test-only; the committed
  scenario KPI surface is kpi-oracle byte-identical. The `datetime.utcnow()` half of #619's sweep
  has exactly one live site (`analytics/pipeline_v14_enhanced.py:80`), owned by #586b and
  deliberately not touched here; the dead `pyxirr` lock line is removed in #619's W5 remainder half
  (see Changed, above), while the QuantLib lock fork stays user-gated (W5).
- **hydra-core pinned 1.3.2 → 1.3.3 + declared as an abstract runtime dep + maintenance-risk ADR (#609).**
  The reproducibility-lock pin moves to 1.3.3 (upstream is packaging-only — removes `setup.py`'s
  `pkg_resources` dependency, hydra#3207 — so runtime behaviour and all committed KPIs are unchanged;
  its transitive requirements were already satisfied by the lock, so no other pin moves).
  `hydra-core>=1.3.3` is now declared in `pyproject.toml [project.dependencies]`: the packaged
  `analytics.cli.*_hydra` modules import `hydra` at module scope, so its previous absence meant
  regenerating the lock from pyproject (the lock header's own recipe) would have silently dropped a
  load-bearing package. New ADR `docs/HYDRA_MAINTENANCE_DECISION.md` records the stalled upstream
  cadence (1.3.2 Feb-2023 → 1.3.3 Jun-2026, maintainer-status question unanswered) as an accepted
  risk — stale but stable: narrow `@hydra.main`+dotlist surface, everything pinned, OSV/pip-audit
  clean — with an OmegaConf + thin-CLI fallback plan (omegaconf is already a direct runtime dep) and
  explicit re-evaluation triggers.
- **`pydantic.mypy` plugin registered in the effective mypy config (#594, tooling-only, KPI-neutral).**
  `mypy.ini` (the config both CI gates actually read — `pyproject.toml`'s `[tool.mypy]` merely points
  `config_file = "mypy.ini"`) now sets `plugins = pydantic.mypy` plus the strictest `[pydantic-mypy]`
  profile (`init_forbid_extra`, `init_typed`, `warn_required_dynamic_aliases`). The CASPER-family
  frozen-contract boundary (pydantic v2 models in `analytics/core/risk_metrics.py`,
  `analytics/core/returns.py`, `analytics/fx/fx_contracts.py`,
  `finance/equity_distribution_v14_hydra.py` and the `api/`/`app/` layers) is now genuinely
  type-checked: precisely-typed synthesized `__init__` signatures, unknown constructor kwargs
  rejected, dynamic required aliases flagged. Verified against the CI-pinned mypy 1.19.0 +
  pydantic 2.13.4: zero new errors on both CI invocations (library/engine surface and the relaxed
  `scripts/` gate), plugin activation positively confirmed via an out-of-tree probe model. The now
  inert `[mypy-pydantic.*] ignore_missing_imports` block (pydantic v2 ships `py.typed`) is kept and
  annotated; its removal is deferred as a user-gated cleanup. No runtime code changed; kpi_oracle
  byte-identical across all committed scenarios.
- **CVaR labelled explicitly as Expected Shortfall + quantified small-sample caveat (#600, KPI-neutral).**
  The user-facing display label from `analytics.core.risk_metrics.TailRiskAnalyzer.calculate_var_cvar`
  moves `CVaR(95%)` → `CVaR/ES(95%)` (CVaR and Expected Shortfall are the same statistic; the label now
  names both). Docstrings at every CVaR computation surface (`analytics/core/risk_metrics.py`,
  `analytics/mc/engine.py::_tail_risk`, `analytics/capital_risk_layer_v14.py`,
  `analytics/sensitivity/tail_risk.py::_cvar`) plus `docs/ANALYTICS_INTEGRATION.md` now state
  CVaR == ES and carry a quantified small-sample caveat: the tail mean rests on only
  `(1 - confidence) * n` trials — at n=1000 a 1% tail averages ~10 raw trials (noisy for a
  covenant/pricing input) — and ES converges slower than the mean, so a tight mean CI from the
  post-hoc convergence diagnostic (`analytics/mc/convergence.py`, #643) does not certify the tail;
  the `>= max(20, 1/(1-confidence))`-sample floor in `capital_risk_layer_v14` is documented as a
  degeneracy guard, not statistical sufficiency. Strings/docs/Markdown only: no numeric computation,
  default, or config key changes (`cvar_confidence`/`cvar_alpha` untouched); committed scenario KPIs
  byte-identical (labels never enter committed KPI artifacts).
- **FX sensitivity sweeps wired to the live hedge engine (#652/#659).** With FX forward hedging
  modelled in the engine (above), the analysis layer's sweeps now drive the live keys end-to-end:
  - `FXSensitivityAnalyzer.run()`'s spread sweep drives `fx.spread_bps` (the legacy, engine-ignored
    `fx.spread_shock_bps` override and its "unmodeled lever" warning are retired) **jointly with an
    active hedge** — the engine prices a spread only on the hedged fraction, so the sweep runs at the
    scenario's own `fx.hedge_ratio` when > 0, else at a documented reference FULL hedge (h = 1.0); the
    coefficient reads "metric change per bp of hedging cost, if fully hedged".
  - **Spread-shock semantics settled:** `FXSensitivityConfig.spread_shocks_bps` are DELTAS (bps)
    around the scenario's base `fx.spread_bps`; the swept absolute spread is `base + shock` and a
    delta that crosses zero **fails loud** (never clamps), mirroring the engine's `>= 0` gate. The
    default grid moves `[-100, 0, 100]` → `[0, +50, +100]` so no unhedged (base-0) scenario can trip
    the gate.
  - `analyze_fx_sensitivity` now **uses** its `hedge_ratio_steps` / `spread_variation_bps` /
    `spread_steps` parameters (previously accepted and silently ignored — `hedge_ratio_points` /
    `spread_points` always came back empty): both sweeps are populated from the real pipeline, and
    `calculate_summary_metrics` fits engine-driven `hedge_ratio_irr/npv_sensitivity`,
    `spread_irr/npv_sensitivity` and `fx_rate_npv_sensitivity` (fx-rate IRR was previously the only
    fitted summary).
  Committed KPIs are untouched (analysis layer only; the engine is not modified). On the canonical
  lender case the surfaced sensitivities read: hedging raises IRR/NPV (CIP forward below spot, see
  the feature entry above), and each bp of spread is a cost (negative slope) under the reference
  hedge.
- **BESS default round-trip efficiency re-baselined 0.90 → 0.85 (#588, user-authorized KPI-move).**
  The default AC-AC round-trip efficiency (`finance.bess_revenue._DEFAULT_ROUND_TRIP_EFFICIENCY`) moves
  from the Ember-2025 upper-end 0.90 to NREL ATB 2024's representative utility-scale Li-ion figure (Cole &
  Karmakar 2023) — a conservative mid-market value. The duplicate mirror in `finance.bess_lcos` is
  **removed** and now imports the canonical constant (single source of truth — the two could previously
  drift; CCCDIR). Blast radius (all verified in the venv):
  - **Energy-tariff BESS** (the committed CEB Solar+BESS night-peak scenario, which explicitly overrode to
    0.90 → moved to 0.85 to match): revenue and the LCOS denominator are both linear in RTE, so both fall
    **−5.56%** (0.85/0.90); year-1 night-peak export 601.8M → 568.4M LKR, project IRR 9.72% → 8.77%.
  - **Capacity-charge BESS**: **revenue and every cashflow/return KPI (project IRR, NPV, DSCR) are
    RTE-independent and do NOT move** (revenue = R×MW×12). Its **reported LCOS analytic DOES move +5.88%**
    (76.19 → 80.67 USD/MWh) — correctly: LCOS is cost per *discharged* MWh, and a less-efficient pack
    discharges less per cycle, so a more realistic RTE gives a more realistic (higher) cost. This is a
    reporting metric, not a covenant/return KPI, and no test pins its value; it is disclosed, not frozen.
  - **Wind-only lender case**: carries no BESS revenue, so its committed KPIs (projIRR/eqIRR/DSCR/NPV) are
    **byte-identical (kpi_oracle-verified, argv-correct)**.
  Scenario/test pins updated accordingly.
- **Recommended default P50 over-prediction haircut wired at the config layer (#587).** The AEP
  summary builder's `resource.uncertainty.p50_haircut_pct` policy default moves from 0.0 to a
  documented `RECOMMENDED_P50_HAIRCUT_PCT` (**5.0%**, `wind_resource.bankable_aep`): a scenario
  that is SILENT on the haircut now corrects for the well-documented pre-construction P50
  over-prediction bias (Hammond & Simley, WES 2026: −6.6%/−7.4%; the ~0–7% range in the
  operational-vs-predicted validation literature) rather than assuming a naive 0%. The
  `exceedance_levels` KERNEL keeps its 0.0 identity default — this is a *policy* default applied only
  at config-consumption, never in the math (wind-only by design; the solar layer intentionally stays
  0.0). **KPI-neutral for every committed scenario, and every committed scenario is now made explicit**
  so the default never silently applies on a regeneration: the has-EYA DutchBay scenarios set
  `p50_haircut_pct: 2.0` (lender/5usc/hybrid, and now the two capex variants — previously they carried
  only a pinned/frozen 464.3 AEP, not an explicit knob), and the two no-EYA fixtures (kalpitiya_160m,
  mullikulam) set `0.0` (their frozen artifacts were built at 0%). Finance never recomputes AEP (it
  bills off the config `capacity_factor` / frozen `aep_summary_path`), so the wind lender case is
  **kpi_oracle byte-identical (argv-correct), and all 19 evaluable scenarios are byte-identical vs the
  parent**; the recommended default now governs only *future new* no-EYA scenarios. (Verify-before-apply:
  the issue's premise that the haircut was "unused at 0.0" was stale — it was already wired via
  WIND-5/#484; per user direction the flagship 2.0% is left untouched, tracked as a separate
  calibration note — see the OEM-EYA-bias caveat issue.)
- **Dependency version bounds tightened (SOTA benchmarking #592/#593).** `pandas>=2.0` gains a `<3.0`
  cap — pandas 3.0 (Jan 2026) makes Copy-on-Write mandatory and infers a default str dtype
  (unconditional breaking changes), so 3.0 must be a deliberate, KPI-oracle-verified migration, not an
  incidental resolve. The opt-in `[wind]` extra's `cdsapi>=0.6` floor is raised to `>=0.7.2`: the
  CDS-Beta platform is the sole live Copernicus endpoint since 26 Sep 2024 and needs `cdsapi>=0.7.0`
  (0.7.2+ recommended); a pre-CDS-Beta version resolves but silently fails against the live endpoint.
  Spec-metadata only — the pinned lock (`requirements.txt`, `pandas==2.3.3`) already satisfies the cap
  and `cdsapi` stays out of the base lock as an optional extra, so the installed test environment and
  the KPI oracle are unchanged.
- **Reconcile the frozen net-AEP P90 against the bankable summary export, restoring P50<->P90 guard
  symmetry (round-2 audit).** `analytics.aep_reconciliation` reconciled only
  `expected_results.net_aep_p50_gwh` (against `capacity_mw · CF · 8.760`); the frozen
  `net_aep_p90_gwh` had no load-time guard, yet it drives the hybrid P90-binds-gearing
  (`finance.debt_v14._resolve_downside_ratio` reads the P90/P50 ratio to size the `min(P50, P90)`
  gearing), so a stale P90 could silently move committed hybrid economics — and the only test that
  reconciled it against the live wind+solar model was `pvlib`-gated and skipped in the default CI
  gate. New `reconcile_frozen_p90_with_bankable_summary` (called from
  `reconcile_capacity_factor_with_bankable_aep`, independent of capacity/CF) fails loud when the
  frozen `net_aep_p90_gwh` diverges beyond tolerance from the authoritative
  `exceedance.net_aep_p90_1yr_gwh` in the scenario's `aep_summary_path` export — a `pvlib`-free check
  that runs in the default gate. No-op unless both values are present. KPI-neutral: all five committed
  scenarios that carry both agree exactly (hybrid 471.0, four wind-only cases 404.4 via the 10 MW
  summary), so nothing raises and the KPI oracle is byte-identical; kalpitiya/mullikulam summaries
  carry no P90 and are a clean no-op. Adds pass/fail/no-op regression tests.
- **Closed a username-enumeration timing oracle on the `/token` login route (round-2 audit, CWE-208).**
  `app.api.auth.authenticate_user` short-circuited on an unknown username (`encoded is None or not
  verify_password(...)`), so the ~600k-iteration PBKDF2 ran only for a *known* username with a wrong
  password; an unknown username returned the 401 in microseconds. Both cases already return the
  identical body, so timing was the only distinguishing signal — an unauthenticated caller could
  enumerate valid client usernames on the public, unrate-limited `/token` route. The unknown-username
  path now runs a PBKDF2 verification against a fixed module-level dummy hash and discards the result,
  equalizing the cost so the two paths are indistinguishable by response time. Adds a regression test
  asserting `verify_password` is invoked (against the dummy hash) on the unknown-user path. Web-authn
  hardening only; no `finance/` code and no committed KPI touched. KPI-neutral.
- **Fixed the dead-and-broken `FXSensitivityAnalyzer.analyze_fx_sensitivity()` public surface
  (round-2 audit).** Its helper `_run_pipeline_with_fx_params` built an inline dict config and passed
  it to `run_v14_pipeline_with_analytics`, which hard-guards its config to `(str | Path)` (added in
  #156), so the method always raised `TypeError` before returning a `RealFXSensitivityResult` — a
  permanently-broken public method that every test hid by monkeypatching the pipeline. It now routes
  the FX overrides through the path-based contract gateway `evaluate_with_overrides(base_config_path,
  {"fx": {...}}, return_full_result=True)` — the same seam `run()` already uses (the module-level
  wrapper gains a `return_full_result` passthrough) — and drops the unused `copy` import. Adds a
  non-mocked end-to-end regression that drives `analyze_fx_sensitivity` on the real lender scenario
  (so the previously-dead method is genuinely exercised) and reworks the monkeypatched tests onto the
  gateway seam. KPI-neutral: this analytics surface feeds no committed KPI (verified byte-identical
  via the KPI oracle); it previously failed loud rather than emitting a wrong number.
- **Normalized the `Financing_Terms.rates` tranche rates in `_solve_mix` (round-2 audit, FIN-02).**
  `finance.debt_v14._solve_mix` read the per-tranche rates (`lkr_nominal` / `usd_nominal` /
  `dfi_nominal` / `*_min`) with a bare `_as_float`, unlike the sibling `debt`-block path which
  already normalizes via `_rate_decimal`. A canonical `Financing_Terms.rates` entry authored in
  percent form (e.g. `lkr_nominal: 13.39` instead of `0.1339`) therefore reached the amortization
  arithmetic as `interest = balance * 13.39` (1339%/yr) with no error — the cost-free-debt guard only
  rejects `rate <= 0` — silently corrupting IDC/DSCR/every downstream KPI, and the result depended on
  which config shape was used. The rates now route through `_rate_decimal` (percent-form → decimal for
  any value > 1.0), matching the other path. KPI-neutral: every committed scenario declares decimal
  rates (< 1.0), so this is byte-identical for them (verified via the KPI oracle across the lender,
  base, equity and hybrid scenarios); it only rescues a mis-scaled percent-form input. Adds a
  regression test that a percent-form tranche rate resolves to the same schedule as its decimal form.
- **Sized the fund-at-close DSRA off operating year 1, not the synthetic half-year bridge period
  (round-2 audit).** `finance.debt_v14._build_funding` sized the funded Debt Service Reserve off
  `debt_service_total[construction_periods]`, which on the `_build_cfads_timeline` debt timeline is the
  synthetic half-year "bridge" lead-in period rather than operating year 1 (index
  `construction_periods + 1`). When `interest_only_years < 2` the bridge bears only a half-year of
  interest, so the DSRA was under-reserved (~50% low at io=0), understating equity-at-close and
  overstating equity IRR (the reserve is added to equity at financial close and surfaced at
  `api/pipeline_api.py`). It now reuses the engine's own operating-year-1 debt period (row 0 of
  `annual_row_debt_period_map`, the same period the year-1 DSCR is computed against), so it is correct
  whether or not a bridge period exists. KPI-neutral: every committed scenario uses
  `interest_only_years: 2` (bridge == op-year-1) and none enable `dsra.fund_at_close`, so the DSRA is
  0 for all of them; committed KPIs are byte-identical across the lender, base, equity and hybrid
  scenarios (verified before/after). Adds a regression test that forces io=0 and asserts the reserve
  is sized off operating year 1, not the bridge.
- **Stopped masking engine regressions behind first-party `ImportError`->`pytest.skip` in three
  integration test modules (round-2 audit).** `tests/integration/test_monte_carlo_integration.py`,
  `test_degradation_flow.py`, and `test_pipeline_end_to_end.py` wrapped FIRST-PARTY analytics imports
  (`MonteCarloEngine`, `MonteCarloResult`, `run_monte_carlo_analysis`, `analyze_dscr_sensitivity`) in
  `try/except ImportError -> pytest.skip(allow_module_level=True)`. Those symbols pull no optional
  dependency, so the guard could never legitimately fire for a missing extra — it only ever masked a
  rename/removal, silently skipping ~46 (15+15+16) engine regression tests while the suite stayed
  green (and the import-smoke lint does not bind-import the three symbols, so a rename passed smoke
  too). The first-party imports are now UNGUARDED so a broken symbol fails loudly at collection,
  matching the earlier D1 remediation. The per-test `@_REQUIRES_SENSITIVITY` marker guard in
  `test_pipeline_end_to_end.py` is left intact (it skips individual tests, not the whole module).
  Test infrastructure only; no `finance/` code and no committed KPI touched. KPI-neutral.
- **Report the P90/P95 downside (exceedance) tail for higher-is-better metrics in the Monte Carlo
  lender risk table (round-2 audit).** `analytics.mc.exports.build_lender_risk_table` emitted the raw
  90th/95th percentile — the favourable UPSIDE — for DSCR(min), project IRR/NPV and LLCR/PLCR,
  contradicting the exceedance convention used everywhere else (the sibling "Worst-year DSCR (P95
  downside)" row is the 5th pct; the AEP P90 is the 10th pct in `capital_risk_layer_v14`) and
  understating tail risk to a lender. For these higher-is-better metrics the `P90`/`P95` columns now
  report the adverse low tail (P90 = 10th pct, P95 = 5th pct), consistent with that sibling row.
  Off the committed-KPI path: this table feeds only the example lender-pack export, not the
  pipeline / `report_model` / api, so no committed KPI moves. Adds a deterministic
  direction-asserting regression test. KPI-neutral.
- **Migrated all scenario YAMLs and test fixtures to `enhanced_capital_allowance_multiple`
  (audit D8, step 2 of 2).** All 22 `scenarios/*.yaml` keys and the dict-key test fixtures now use
  the canonical multiplier name; each numeric value is byte-preserved, so committed KPIs are
  unchanged (verified byte-identical across the lender, base, equity and hybrid scenarios). Fixed the
  orphan `scenarios/test/base_scenario.yaml`, whose value was the percent-form `125` (never loaded —
  `enhanced_allowance_applies: false` and no consumer references it — but a latent unit-error that the
  `> 3.0` guard would reject): now `1.25`. The deprecated `enhanced_capital_allowance_pct` YAML alias
  remains supported (with a `DeprecationWarning`) per the deprecation lifecycle; the frozen
  `legacy_scenarios/archive/` copy is deliberately left untouched. KPI-neutral.
- **Renamed the tax field `enhanced_capital_allowance_pct` → `enhanced_capital_allowance_multiple`
  in the finance engine, with a deprecated YAML alias (audit D8, step 1 of 2).** The field is a
  MULTIPLIER on the depreciable base (1.0 = standard 100% allowance, 1.5 = a 150% enhanced
  allowance), never a percent, so the `_pct` suffix violated FIN-02 (unit-suffixed names). The
  `TaxConfig` dataclass field, its validators, the depreciation reader in `cashflow_v14.py`, and the
  contract doc comments now use `_multiple`; `TaxConfig.from_yaml` gains a
  `_get_enhanced_allowance_with_compat` helper (mirroring `_get_tax_rate_with_compat`) that accepts
  the new key and still resolves the legacy `enhanced_capital_allowance_pct` with a
  `DeprecationWarning`, so every existing scenario loads unchanged. KPI-neutral: committed KPIs
  (project/equity IRR, DSCR, LLCR/PLCR, NPV, WACC, CFADS) are byte-identical across the lender, base,
  equity and hybrid scenarios (verified before/after). Scenario YAMLs and dict-key test fixtures
  still carry the deprecated key; migrating them to the canonical key is step 2 (the alias remains as
  the backward-compat shim per the deprecation lifecycle).
- **Fixed a currency + phase mismatch in the enhanced-analytics returns view (audit D12).**
  `analytics.pipeline_analytics_v14._calculate_returns_analysis` built the CFADS series in LKR
  (`cfads_final_lkr`) while taking debt service from the USD, period-indexed
  `debt_result["debt_service_total"]` (which carries a construction/bridge lead-in) — a currency
  mismatch of ~one FX rate plus a multi-year phase offset that made debt service effectively vanish
  and grossly inflated the geared equity IRR on this surface. Both series are now read from the
  enriched per-row USD fields (`cf_pre_debt` and the operating-year-aligned, bridge-folded row-level
  `debt_service_total`), and the local `ReturnsConfig` neutralises `capex_fx_rate` to 1.0 so CAPEX
  and the equity base stay in USD too. Off the committed-KPI path: this `returns_analysis` surface
  feeds no committed IRR/DSCR/LLCR/PLCR/NPV/WACC/CFADS value (those come from the finance engine) and
  its only reader is an unreached fallback in `fx_sensitivity_real`; no pinned test value changes.
  KPI-neutral. Adds a regression test that geared equity IRR sits below project IRR when debt is
  priced above the project return, plus a docstring note that the returned `AllReturns` `*_lkr`
  fields carry self-consistent USD on this call path.
- **Corrected the read-only LCOS discharged-energy basis for `energy_tariff` BESS (audit M1).**
  `finance.bess_lcos.compute_lcos` applied a 0.40 depth-of-discharge to the discharged-energy
  denominator for the `energy_tariff` model, but `bess_revenue` exports the FULL nameplate energy
  per cycle for that model (no DoD) — so the reported LCOS was overstated by 1/0.40 = 2.5x. The DoD
  is now gated by `revenue_model` (applied only to `capacity_charge`, which IS dispatched to a
  fractional depth on call). Read-only reporting number, strictly off the cashflow path: no
  committed IRR/DSCR/NPV/CFADS/covenant value and no pinned test value changes; only the reported
  `energy_tariff` LCOS moves (2.5x lower, now consistent with its revenue energy basis).
- **Repo-wide `black` + `isort` reformat, and both promoted to mandatory CI gates.** Ran `isort .`
  + `black .` across the whole repo (210 files reformatted), clearing the ~212-file backlog that had
  kept `black` advisory (`|| true`). Added a `[tool.isort]` config (`profile = "black"`, `legacy/`
  excluded) so the two formatters converge instead of fighting — a hard prerequisite for enforcing
  both. The `test-suite` lint job now runs `black --check` and `isort --check-only` as MANDATORY
  gates (no `|| true`), matching `ruff`/`mypy`. Purely mechanical and behavior-preserving — the full
  test suite is unchanged. KPI-neutral. (A `.git-blame-ignore-revs` entry for the reformat commit
  follows so `git blame` skips it.)
- **CI cost reduction (~50–70% fewer minutes, zero tests touched).** Added a `concurrency` group
  with `cancel-in-progress` (scoped to `pull_request` events, so `main`/scheduled runs are never
  cancelled) to all four heavy workflows — a new push now aborts the superseded in-flight run
  instead of letting stale runs pile up. Dropped the `test-suite` `push` trigger from
  `[main, develop, feature/*, resolution/*]` to `[main]` only: feature/PR branches validate via
  `pull_request`, removing the push+pull_request double-run that doubled CI cost per PR commit
  (work reaches `main` only through PRs, so nothing loses a gate). `regression-smoke` drops the
  stale `v14chat-upgrade` branch. The suite still runs `-n auto` across all cores and all three
  required checks (`Test Summary`, `fastlane`, `smoke`) still run on every PR — deliberately NOT
  paths-scoped, since a paths-skipped required check would block PRs indefinitely.
- **Fixed a check-name collision** surfaced by the review: `fx-tests.yml` had two jobs whose display
  names (`Test Summary`, `Code Quality Checks`) collided with `test-suite.yml`'s jobs — and
  `Test Summary` is a *required* status check, so on an FX-touching PR two different "Test Summary"
  checks appeared, making the required-check identity ambiguous. Renamed the fx-tests jobs to
  `FX Test Summary` / `FX Code Quality Checks` (job IDs unchanged, so `needs:` is unaffected).
- **CI: dropped the redundant advisory black/isort steps from `fx-tests.yml`.** The FX code-quality
  job carried FX-scoped `black --check` / `isort --check-only` steps with `continue-on-error: true`
  (advisory only, predating the repo-wide gate). Formatting and import order are enforced repo-wide
  by the MANDATORY lint gate in `test-suite.yml` (#545), which strictly supersedes the advisory
  checks, so they only added CI time and a perpetually ignorable signal. The two steps are removed
  and `black`/`isort` dropped from that job's installs; the advisory mypy and flake8 steps are
  intentionally untouched (their fate belongs to the gated lint-stack consolidation, #610). No
  gate is weakened: the mandatory repo-wide black/isort checks still block every PR.

### Fixed
- **Hygiene cluster, docs/header/naming shims (#586, dolphin a of 3 — KPI-neutral).**
  - `finance/debt_v14.py`: replaced the corrupted stray header (`# [File content too long...]`,
    a leftover editing artifact) with the module's real docstring, now at the top of the file
    where Python actually binds `__doc__` (it previously sat as an inert string literal below
    the imports). Comment/docstring-only; no code change.
  - `analytics/pipeline_v14_enhanced.PipelineMetrics.timestamp`: deprecated naive
    `datetime.utcnow()` → tz-aware `datetime.now(timezone.utc)`. The ISO metadata timestamp now
    carries an explicit `+00:00` offset, matching the tz-aware run manifest. Metadata-only; no
    KPI reads this field. (Owned here; struck from the #619 repo-wide utcnow sweep.)
  - `analytics/mc/samplers.generate_lhs_samples`: the misleading `common_random_numbers`
    parameter is renamed `shared_permutation_stream` (it selects the permutation-stream
    derivation — CRN across runs comes from passing the same `seed`, not from this flag). The
    old keyword keeps working as a deprecated alias (DeprecationWarning; conflicting values
    fail loud with ValueError); output for either spelling is bit-identical. The engine-level
    `common_random_numbers` config/API/metadata name is unchanged — at that level it genuinely
    toggles the MC-9 CRN feature.
  - `analytics/core/sensitivity_runner`: the path-based entry point is canonically named
    `run_sensitivity_analysis_from_path`, disambiguating it from the engine orchestrator
    `analytics.sensitivity.run_sensitivity_analysis` (same exported name, incompatible
    keyword-only/in-memory signature). The historical `run_sensitivity_analysis` export remains
    as an additive module alias (same object) in both the module and `analytics.core.__all__`;
    all existing imports keep working. Alias retirement is deferred to a user-approved batch.
  - `analytics/pipeline_analytics_v14._calculate_risk_analysis`: documented (labeling only)
    that the enhanced-analytics risk path deliberately reads `cfads_final_lkr`, so its
    level-denominated outputs (VaR/CVaR, CFADS percentiles) are LKR-based — unlike the returns
    path, which #559 made USD-consistent. No numeric change; a USD re-basing of risk outputs
    requires separate user authorization.
  Validators, Sobol power-of-2, deep-merge and discount-default items are dolphins b/c of #586.

### Fixed
- **Hygiene cluster #586 (dolphin B of 3): validators + Sobol n gate + deep-merge aliasing.**
  Three fail-loud/additive consistency fixes; all committed scenario KPIs verified byte-identical
  (argv-correct kpi_oracle before/after across all 27 committed scenarios).
  - `project_life_years` schema validator (`finance.cashflow_v14._register_cashflow_schema`) now
    accepts integral floats (`20.0`) — the engine's own extraction (`as_int_or_none` → `int(value)`)
    already coerced `20.0` to `20`, so the strict pre-flight guard was rejecting configs the engine
    reads fine. It now also rejects `bool` (the old `isinstance(v, int)` let `True` pass as "1 year")
    and keeps rejecting non-integral floats (`20.5` fails loud rather than being silently truncated),
    non-positives, and strings. All committed scenarios carry plain-int year counts and validate
    identically.
  - `analytics.sensitivity.global_sa.run_sobol` now validates `n` is a positive power of 2
    (`ValueError`) before sampling. SALib's `sobol` sampler draws a base-2 Sobol' sequence whose
    balance properties only hold at powers of 2 — SALib merely warns and degrades the S1/ST
    estimates, so the gateway fails loud instead. The documented default `n=256` is unaffected.
  - `analytics.evaluation_v14._deep_merge_config` no longer aliases nested branches: the old
    shallow `dict(base)` seed left every branch NOT named in the overrides shared with the base
    config's own sub-dicts (and inserted override branches by reference), so an in-place mutation
    of the merged config could silently leak into the caller's base — a real hazard for
    Monte-Carlo / sensitivity loops that re-merge the SAME base mapping thousands of times. The
    merged dict is now structurally independent of both inputs (nested mappings and lists freshly
    copied; immutable scalar leaves shared; merge values and key order unchanged, pinned by
    regression tests). Limitation: exotic non-YAML containers (tuples, sets, arrays) still pass by
    reference and are documented as out of contract.

## v15.2.0 - 2026-07-01

_Consolidates everything merged since the v15.0.0 tag: the #529 solar re-baseline (which bumped the
interim `VERSION` to 15.1.0 but was never separately tagged) plus the #481 report-residuals work
(RPT-2/4/6/7/8/9) and its follow-ups. Committed wind-only lender-case economics are unchanged by
everything except #529 (hybrid solar P50 re-baseline)._

### Fixed
- **`finance.irr.irr` no longer trusts a `numpy_financial` result that is not actually a root (#595,
  audit §3.4).** `numpy_financial.irr` (frozen at v1.0.0) can return an in-band value that does not zero
  the NPV for multi-sign-change series (numpy-financial #28/#33/#39) — e.g. `irr([1, 1, -1, 1e-135])`
  returned `0.0` while `NPV(0.0)=1.0` and the true root is `~-0.382`. `irr` accepted the library result
  unchecked whenever it fell within `[lower, upper]`. It now verifies the candidate zeroes the NPV via a
  new `_is_npv_root` (relative to the discounted-absolute magnitude — scale- and steepness-invariant)
  and falls back to the robust bisection solver when it does not. Adds a **Hypothesis property test**
  asserting any returned root zeroes the NPV over an adversarial sign-changing-cashflow corpus (the
  guardrail that surfaced this). No-op for the well-conditioned committed cashflows (`numpy_financial`
  returns the correct root, the guard passes) — full suite 3019 green and the KPI oracle byte-identical.
- **Tail-risk snapshot: fixed inverted cost-driver labels and removed the false VaR/CVaR advertising
  (audit D5/D10, #576).** (1) `_tornado_tail_stats` keyed `downside`/`upside` to the shock *direction*
  (`min(low_case)` / `max(high_case)`), so for a cost driver — whose low-cost case is the *better*
  outcome — the lender-facing tail table reported the better figure as the "downside." They are now
  keyed to the KPI *outcome*: the worst and best KPI across all of the parameter's shock cases. (2) The
  live tornado path computes only 3-point downside/upside/impact — no distributional VaR/CVaR or
  breach probability (those need Monte Carlo trial arrays) — yet the module docstring/config promised
  them and the per-metric summary echoed `cvar_alpha`/`percentiles`/`dscr_floor`, which CASPER
  surfaced verbatim as if computed. The echoes are removed and the docstrings rewritten to state
  plainly what the live path does and does not compute (the distributional helpers remain as a
  separate, explicitly-unwired MC-backed API; use `analytics.mc` for real tail risk). Re-pins the
  tests that encoded the echoes and adds a cost-driver label regression test. KPI-neutral (a
  read-only tail table; deterministic KPIs untouched); oracle byte-identical.
- **The `debt` logical module now registers validation specs; strict `['cashflow','debt']` no longer
  guards zero debt fields (audit D11, #579).** `finance.debt_v14` registered no `RequiredFieldSpec`s, so
  `get_required_fields('debt') == []` and the canonical strict validation guarded nothing on the debt
  block. The debt engine is intentionally default-tolerant (a missing `tenor_years` defaults to 15) and
  several committed scenarios carry no debt block, so the new specs are **validate-when-present**
  (`required=False`): a missing value passes untouched, but a *present* malformed value — a non-positive
  tenor, a non-numeric/negative rate, or an out-of-[0,1] gearing — now fails loud at pre-flight instead
  of silently reaching the sizer. Every committed scenario's declared debt values already satisfy these
  (full suite 3012 green; KPI oracle byte-identical). The `irr` logical module **intentionally**
  registers no config specs (IRR/NPV are computed, the discount rate lives under the `wacc`/config
  surface with a documented default, and no live caller validates `irr`); this disposition is now
  documented at `schema_guard._MODULE_IMPORTS`.
- **Run manifest no longer silently degrades its config hash (audit D8, #577).** The CLI re-loaded the
  scenario config to hash it under a bare `except` with **no log line**, so a successful run could ship
  a manifest whose `config_sha256` binds to the file *path* rather than the resolved *contents* —
  tamper-evidence void, unnoticed. Extracted `_load_manifest_config`, which logs the degrade at WARNING
  with the traceback before falling back to the non-binding `{config_path: ...}` (the run is not
  aborted). Adds happy-path and degrade-warns tests. KPI-neutral; oracle byte-identical. (The broader
  engine-stamp-the-manifest half of #577 — so direct callers also get a manifest — remains as tracked
  follow-up.)
- **Reconciled the divergent NaN wind-shear-alpha fill across the two ERA5 paths (audit D13, #580).**
  When alpha (`ln(ws100/ws10)/ln(h_hi/h_lo)`) is uncomputable, `ERA5Fetcher` filled it with a
  config-driven `alpha_default` (0.143, the 1/7-power-law coastal/neutral value) but `era5_retrieval`
  filled it with `alpha_min` (0.05, the clip *floor*) — understating shear on gap-filled hours.
  `ERA5RequestConfig` gains an `alpha_default` field (default 0.143, overridable via
  `download.alpha_default`) and `build_hub_height_series` now fills NaN alpha with it before clipping,
  matching `ERA5Fetcher`. Bounded to gap-filled hours on the wind-diagnostic path; the committed frozen
  wind export is unaffected, so no lender KPI moves — oracle byte-identical. Adds a NaN-fill regression
  test and a `from_yaml` wiring test.
- **FX pre-flight now numeric-validates `start_lkr_per_usd` and `annual_depr`, not just their presence
  (audit D14, #581).** `schema_guard._validate_fx_section` only key-presence-checked the FX mapping, so
  `fx.annual_depr: 'not-a-number'` passed the gate (the loader would raise later, but CESSPIT wants the
  gatekeeper to name the field). It now rejects a non-finite `start_lkr_per_usd`/`annual_depr` and a
  non-positive `start_lkr_per_usd`, using `float()` semantics that mirror `scenario_loader._resolve_fx`
  (so numeric strings still pass — no over-tightening). Defense-in-depth only; every committed scenario
  has valid numeric FX, so full suite (3004) and the KPI oracle are unchanged. KPI-neutral.
- **Renamed the batch `ScenarioResult` to `BatchScenarioResult` to end a name collision with the
  canonical contract (audit D9, #578).** `analytics/scenario_analytics.py` defined a structurally
  different `ScenarioResult` dataclass sharing the name of the canonical
  `analytics.contracts_v14.ScenarioResult`, with no import/alias between them — a CCCDIR
  (FRAMEWORK-03) violation where two distinct result surfaces answered to one name. The batch
  comparison container is renamed `BatchScenarioResult` (matching the neighbouring
  `BatchResultSummary`), its docstring now names the canonical contract it is distinct from, and the
  two test modules that constructed it are updated. No shim — it is an internal batch container, not a
  public contract, and the only importers were tests. KPI-neutral; oracle byte-identical.
- **Global SA now flags a structurally-flat metric instead of emitting out-of-[0,1] Sobol indices
  (audit D4, #575).** The tornado engine guards a covenant-pinned metric with `_flag_degenerate_metric`,
  but global SA (`analytics/sensitivity/global_sa.py`) had no counterpart: a near-constant `min_dscr`
  (in `DEFAULT_METRICS`; debt is sized to the DSCR target, so the ratio is invariant to the swept
  drivers) made SALib return negative `S1` and `ST>1` with no warning and spurious `interactive`
  flags. `run_sobol`/`run_morris` now pre-check each metric's output range and, when
  structurally flat, log a loud covenant-aware warning and emit zeroed, in-band indices with
  `flat_metric: True` + `flat_metric_reason`, skipping the undefined decomposition. Real metrics carry
  `flat_metric: False` and are unchanged (Ishigami structure preserved). Read-only supplementary
  section — KPI-neutral, oracle byte-identical.
- **Wind monthly-energy profile no longer collapses all 8760 hours into month 1 (audit D3, #574).**
  `EnergyCalculator.calculate_monthly_energy` ran `pd.to_datetime(df.index).month`, which on the
  `WindPipeline` orchestrator's integer `RangeIndex` read the values as epoch-nanoseconds and bucketed
  every hour into January — a silent, meaningless `monthly_profile`, masked by a `DatetimeIndex` test
  fixture and a monkeypatched calculator. A new `_month_of_row` helper uses a `DatetimeIndex` directly
  and synthesizes a reference non-leap-year hourly calendar for a positional/`RangeIndex`, so each row
  maps to its true month. Adds a regression test exercising the real `RangeIndex` shape end-to-end
  (12 months present, not one bucket). Diagnostic (`wind_resource`) path only — the bankable AEP is
  index-independent (`analytics.wind.aep_summary_builder`), so **no lender KPI moves**; KPI oracle
  byte-identical.
- **`pct_to_decimal` fails loud on out-of-range rates instead of silently mis-scaling (audit D7,
  #573).** The `finance/cashflow_v14_utils.py` normalizer read *any* value `> 1.0` as a percentage,
  so `150 → 1.5` and `1.5 → 0.015` passed silently — a fail-loud violation. It now raises for a value
  `> 100` (valid under neither the decimal `<= 1` nor the percentage `<= 100` reading), keeps the
  `(1, 100] → /100` percent branch and the `<= 1` decimal branch (negatives, e.g. deflationary
  escalation, pass through unchanged). Every value on the canonical/committed path is `<= 100`
  (capacity factor, losses, fees, tax, escalation), so it is **byte-identical** for real inputs and
  only turns a previously-silent mis-scaling into a loud error. `validate_parameters` keeps its
  field-named "out of range" errors (tax / capacity factor / grid loss / risk haircut) via a local
  wrapper that degrades an impossible rate to its raw value rather than propagating the raise, so
  strict validation still names the offending field. (Note: `finance/wacc_v14.py` carries its own
  separate `_pct_to_decimal`; left untouched as it is not on the D7 path.) Adds fail-loud and
  negative-passthrough tests; full suite green. KPI-neutral, verified via the KPI oracle.
- **Post-tax risk haircut no longer inverts on loss years (audit D6, #572).** `_apply_risk_haircut`
  used `cfads * (1 - h)`, which on a *negative* post-tax CFADS *shrank* the loss toward zero
  (`-1000 → -900`) — softening the very downside the haircut exists to stress. It now worsens CFADS
  in the adverse direction regardless of sign: the non-negative branch keeps the exact
  `cfads * (1 - h)` expression (so the committed all-positive lender case is **byte-identical**, no
  floating-point reassociation), and a negative CFADS is deepened via `cfads * (1 + h)`. The reported
  `risk_haircut_amount_lkr` is consequently `h · |posttax|` (always a reduction). The two consistency
  tests whose fixtures are loss-making are re-pinned to the sign-safe invariant; a new unit test pins
  `-1000 → -1100`. KPI-neutral on every committed scenario (all post-tax CFADS positive), verified via
  the KPI oracle.
- **A single partial-KPI Monte Carlo trial no longer crashes the whole run (audit D2, #571).**
  `MonteCarloResult` requires every `trials[]` array to share one length (row alignment for
  breach/joint analytics), but `analytics/mc/aggregate.py` skipped `None` *per key*, so one trial
  missing a single KPI (e.g. an equity distribution that failed on that draw) produced ragged arrays
  and the frozen contract raised `ValueError`, aborting the entire lender pack instead of degrading.
  Replaced with a documented **complete-case** policy: a metric is "observed" if at least one trial
  produced a finite value for it, and a trial is aggregated only if it produced a finite value for
  every observed metric; partial trials are excluded from the arrays, counted in `failed_iterations`,
  and surfaced via a new `metadata['partial_trial_count']`. Non-numeric values are treated as missing
  rather than crashing. Byte-identical on runs where every trial is complete (all committed scenarios
  and tests). Adds regression tests covering the single-partial, different-missing-keys, and
  non-numeric cases. KPI-neutral (MC robustness).
- **Monte Carlo Iman-Conover rank correlation was numerically inert (audit D1, #570).** The reorder
  in `analytics/mc/correlation.py` scattered each marginal by rank (`out[y_ranks[:, j], j] =
  col_sorted`) — the INVERSE permutation — so the induced Spearman correlation collapsed to ~0 while
  the run metadata reported `correlation_enabled=true`. The committed lender case ships
  `monte_carlo.correlation.enabled: true` with authored 0.35/0.20 pairs, so its reported P50/P90/VaR/
  CVaR/breach bands were computed as if all drivers were independent, understating joint tail risk.
  Fixed to a GATHER by rank (`out[:, j] = col_sorted[y_ranks[:, j]]`), so each column's rank vector
  matches the correlated normals' and the target correlation is reproduced (empirically: target
  ρ=0.5 → induced +0.486 post-fix vs +0.011 pre-fix) while preserving the exact marginal. Adds two
  property tests asserting the *induced* Spearman matches the target (and stays ~0 at a zero target) —
  the pre-existing wiring test only checked `a != b`, which is why the bug survived. **KPI impact:**
  MC risk bands only; the committed deterministic covenant KPIs (project/equity IRR, DSCR, NPV, LLCR,
  PLCR) are MC-independent and verified byte-identical via the KPI oracle.
- **`pyproject.toml` version synced to `VERSION` (15.0.0 → 15.1.0).** The #529 release bumped the
  `VERSION` file to 15.1.0 but left `pyproject.toml` at 15.0.0; per `RELEASING.md` the two must be
  kept in lockstep. Packaging metadata only — no code or KPI change.

### Added
- **Optional Sobol' QMC Monte-Carlo sampler (#589).** New
  `analytics.mc.samplers.generate_sobol_samples` adds a scrambled Sobol' low-discrepancy
  (quasi-Monte-Carlo) draw as an **opt-in** alternative to the canonical LHS sampler, selected
  per-scenario via `monte_carlo.sampler: "sobol"` (default `"lhs"` — **byte-identical** to every
  existing run; the deterministic base case does not invoke MC at all, so the oracle is untouched).
  Deliberately opt-in, not the default: a scrambled Sobol' net's star discrepancy is `~O((log n)ᵈ/n)`
  versus MC's `O(n⁻¹ᐟ²)` RMSE, an advantage realised only for *smooth, low-effective-dimension*
  integrands, and DutchBay's binding KPIs are **not** smooth in the drivers (`min_dscr` clamps at the
  covenant floor; `equity_irr` kinks where debt is sized) — QMC buys little there and can alias against
  the sequence, so it is offered as an honest convergence option for the smoother KPIs (`project_npv`,
  mean `project_irr`) only. Because a scrambled Sobol' net keeps its balance/discrepancy guarantee only
  at `n = 2**m` (SciPy warns, and the property is genuinely lost, if a non-power-of-2 subset is
  truncated), a requested trial count is rounded **up** to the next power of two and all `2**m` points
  are used; the engine records `sobol_n_requested` / `sobol_n_used` in `result.metadata` so a consumer
  never mistakes the effective count for the request. Scaling uses the SAME per-dimension affine map as
  LHS (`lo + u·(hi−lo)`) rather than `qmc.scale`, so a **pinned driver** (`lo == hi`, an engine-accepted
  config shape) yields a constant column instead of the raw, param-anonymous `ValueError` `qmc.scale`
  raises on a non-strict bound — Sobol never fails on a config LHS accepts (CASPER). When Sobol is
  combined with an enabled correlation block the engine emits a one-time warning: Iman-Conover
  rank-reordering preserves the marginals but destroys the *joint* low-discrepancy structure, so the QMC
  benefit is limited to the marginals. `common_random_numbers` is recorded `null` (not a misleading flag)
  on a Sobol run, since CRN is inapplicable to a deterministic net. SciPy (`scipy.stats.qmc`) is imported
  lazily inside the sampler (CASPER — the module top-level stays numpy-only). Additive, read-only —
  KPI-neutral / oracle byte-identical; full suite green. Adds discrepancy, power-of-two-rounding,
  determinism, pinned-column, sampler-normalization and engine-switch tests. Independently re-evaluated
  by a **Fable-model** 3-lens adversarial review (QMC-numerics / KPI-neutrality / contracts-CASPER):
  initial gate **BLOCK** on two confirmed one-line defects — the pinned-`lo==hi` `qmc.scale` crash and a
  sibling `MonteCarloRunMeta` `sampler="lhs"` hardcode (a latent frozen-contract lie) — both fixed and
  re-gated **MERGE**; follow-ups filed #647 (CLI requested-vs-used `n_trials`), #648 (retire dead
  `monte_carlo.sampling_method` + wire `MonteCarloResult.sampling_method`), #649 (vestigial RunMeta).
  (This is the last of the P1
  methodology backlog; see the 2026-07-02 SOTA link-research digest for why QMC is framed as opt-in.)
- **PAWN (moment-independent) global sensitivity analysis (#591).** New
  `analytics.sensitivity.global_sa.run_pawn` adds a distribution-based (Kolmogorov-Smirnov) SA index
  alongside the variance-based Sobol/Morris. PAWN (Pianosi & Wagener 2018) stays bounded in [0,1] and,
  unlike variance-based Sobol, does not misbehave on bimodal / DSCR-floor-pinned outputs — exactly the
  DutchBay case — so it is the right complement for skewed KPIs (`min_dscr`, `equity_irr`). It is a
  given-data method (`SALib.analyze.pawn`, zero new dependency), driven here by its own LHS sample, and
  reports the **median** KS statistic per driver (with mean / CV). Empirically confirmed that a
  structurally-flat metric (a covenant-pinned `min_dscr` carrying only FP jitter) produces *spurious*
  non-zero PAWN indices, so the same `_is_flat_output` / `_flat_metric_reason` guard the Sobol path uses
  is applied — flagging and zeroing rather than reporting noise. A finite-sample noise floor (~0.15
  median KS for an inert driver at `n=256`, `s=10`) is documented. Additive, read-only — KPI-neutral /
  oracle byte-identical; full suite green. Adds Ishigami-ranking and flat-metric tests. (`run_pawn` is a
  standalone API for now; CLI/report wiring — and a shared partial-NaN finite-mask for
  Sobol/Morris/PAWN — are tracked follow-ups. Independently re-evaluated by a Fable-model adversarial
  review, gate MERGE.)
- **Monte Carlo convergence diagnostic (#590).** New `analytics/mc/convergence.py` computes a
  read-only per-metric convergence trace from the final trial arrays — running mean plus the CI
  half-width `err_k = z · sd_k / √k` (95% by default; equivalent to a Welford online accumulator) at
  log-spaced checkpoints ending at `n` — and the engine attaches it to `result.metadata["convergence"]`
  (headline `final_rel_ci_halfwidth = err_N / |mean|`, reported as `null` when the mean is within one
  half-width of zero — its sign is not even resolved, and the committed lender IRRs sit near zero, so a
  naive `|mean|` denominator would blow up to a spurious huge number), so a reader can see whether
  `n_trials` sufficed for THIS scenario. Each per-metric block is tagged `statistic: "mean"`. Deliberately
  a diagnostic, not an early-stopping rule: it never changes `n_trials` or any reported band (that would
  move the P50/P90 bands), so it is **KPI-neutral / oracle byte-identical**. Documents its limits (i.i.d.
  normal SE is approximate under LHS; bounds the MEAN only — P90/P95/P99/ES converge slower, so a tight
  mean-CI does not certify the bands a lender reads). Adds unit + engine-integration tests. (Independently
  re-evaluated by a Fable-model adversarial review — gate MERGE; its near-zero-mean and self-marker nits
  applied here; a P90 order-statistic CI is filed as a follow-up.)
- **CASPER payload now surfaces the lender-grade Monte Carlo risk table (`mc_risk`).** The
  `analytics.mc.exports.build_casper_risk_blocks` builder — a P50 + P90/P95 *downside* (exceedance)
  table for DSCR/IRR/NPV/LLCR/PLCR plus `Prob(DSCR < floor)` and the worst-year DSCR P95, computed
  from raw MC trial arrays — had **no production consumer** (flagged in the #576 tail-risk follow-up:
  it is the genuine distributional VaR/CVaR-style tail risk the one-way tornado path structurally
  cannot produce). It is now wired into `_casper_to_dict` as an additive `mc_risk` block. CASPER
  discipline: it degrades to `null` (never crashes the payload) when Monte Carlo was not run, when the
  result is summary-only (no raw `dscr_min` trial array), or when the optional `pandas` export
  dependency is absent; the DSCR covenant floor is resolved **config-first** from
  `debt_covenants.dscr_threshold` (falling back to the documented `CovenantSpec` default and surfaced
  explicitly in the emitted covenant block — no silent floor); the `DataFrame` is converted to
  JSON-safe records. Additive customer-visible key, so no `casper_result_v1` version bump (same posture
  as the earlier `generation` / `technology_breakdown` additions). Cells are **strict-JSON**-safe
  (non-finite floats — the covenant-row `NaN` placeholders — map to `None`, matching the payload's
  None-for-missing convention, so `json.dumps(allow_nan=False)` does not raise), and the guard is
  narrowed to the sanctioned degradation paths (`KeyError`/`RuntimeError`/`ImportError`) so a genuine
  bug propagates rather than being swallowed. Adds surfaced/absent/summary-only/config-first-floor/
  strict-JSON tests. Read-only; KPI-neutral (oracle byte-identical). Re-scopes the `mc/exports.py` item
  in #583 from "remove dead code" to "wired". (Adversarially reviewed against GWTF/CESSPIT/CCCDIR/CASPER
  before merge; the floor-source-consistency and docs follow-ups are tracked separately.)
- **Committed lender case now declares full assumption provenance (#481 RPT-2 follow-up).** The
  `dutchbay_lendercase_2025Q4.yaml` scenario gains an `evidence_register.entries` block declaring a
  source · as-of · tier for all 10 material assumptions (tariff, capex, opex, capacity_factor, fx,
  debt_terms, degradation, inflation, tax, discount_rate) — so the report's Evidence Register renders
  **10 of 10 covered** and the deepened Assumptions Register shows real provenance instead of
  em-dash. Honestly tiered against the development-readiness register: the flat 20.3 LKR tariff and
  the indicative debt terms are `assumption` (not yet executed), FX is `measured`, capex / opex /
  degradation / tax are `benchmark`, and capacity factor / discount rate are `derived`. A pure
  detector (`enforce: false`) — verified byte-identical KPIs (projIRR 0.0268 / minDSCR 1.30 / NPV
  −$65.46M / CFADS $202.33M unchanged). KPI-neutral.
- **Real end-to-end lender-report integration test (#481, RPT-7/8).** Adds
  `tests/integration/test_lender_report_e2e.py`: it drives a `WindFarmInputs` submission through the
  production report path (scenario → `run_finance_case` → `build_report_context` →
  `render_report_html`) and asserts the live pipeline KPIs reach the report, every major section
  renders (incl. the cash-flow waterfall and the three statements), the rendered waterfall's total
  CFADS ties to the headline `total_cfads_usd` KPI, the production builder's tornado + Morris
  global-SA sections render, and the auth-gated `POST /cases/report.html` route renders over HTTP —
  plus a gated PDF-render smoke. (The pre-existing `tests/integration/test_assessment_report.py`
  covers the solar script, not the lender report.) Test-only; KPI-neutral.
- **Async arq worker formalized as a deferred, Redis-gated follow-up (#481, RPT-6).** Documented
  the as-built status of the async ERA5 path in `docs/WEB_SERVICE_ROADMAP.md` — the worker
  (`app/jobs/worker.py`) and `RedisJobStore` are built and unit-tested but NOT wired; the live
  `POST /jobs` path runs in-process via `BackgroundTasks` / `InMemoryJobStore` through the
  `get_store` seam; the cutover (route enqueues to arq + `get_store` returns a `RedisJobStore`
  behind `[jobs]`) is a single Redis-gated switch that cannot be CI-verified without a live Redis.
  Added a gated import smoke test (`tests/app/test_jobs_worker.py`, skipped without the `[jobs]`
  extra) that guards the worker module against bit-rot. No production code change; KPI-neutral.
- **Assumptions register deepened + run-manifest left-aligned (#481, RPT-2/RPT-4).** The report's
  assumptions register now shows value · source · as-of · impact: source and as-of are
  cross-referenced from the scenario's evidence register where a material assumption maps to the
  line (no fabricated provenance — blank otherwise), and impact is a static, model-grounded note of
  the KPI each assumption most directly moves (tariff/resource dominate revenue; CAPEX drives
  gearing; FX erodes LKR revenue). Source/as-of are inert (render em-dash) until a committed
  scenario declares `evidence_register.entries`; populating that provenance is a separate data
  task. A malformed register (e.g. a bad `min_tier`) now degrades the cross-ref + evidence section
  gracefully instead of failing the whole report. Separately, the run-manifest values (run id,
  engine version, git SHA, config hash — identifiers, not numbers) are now left-aligned instead of
  right-aligned-numeric. Additive, read-only, KPI-neutral.
- **Cash-flow waterfall by payment priority in the report (#481, RPT-2).** New
  `analytics.three_statement.build_cashflow_waterfall` regroups the engine's OWN published
  per-operating-year USD figures into the lender priority cascade — CFADS (`cf_pre_debt`, the
  risk-haircut CFADS the DSCR uses) → scheduled senior debt service (`debt_service_total`, the DSCR
  denominator) → balloon sweep at maturity (shown SEPARATELY: senior to equity but excluded from
  the scheduled DSCR) → cash to equity (`cf_after_debt`) — per operating year plus project-life
  totals. Sourced from the engine, NOT reconstructed, so the section ties line-for-line to the rest
  of the report (CCCDIR — one source of truth): total CFADS matches the headline CFADS KPI and the
  scheduled debt service matches the Debt Structure & DSCR Profile section, so the report never
  presents two contradictory coverage numbers. The model sweeps 100% of post-senior cash to equity.
  Additive, read-only, KPI-neutral.
- **Synchronous-route hardening: PDF-filename sanitisation + bounded, time-limited compute (#481,
  RPT-9).** The `POST /cases/report.pdf` download filename is now sanitised
  (`_sanitise_filename_component`, `[A-Za-z0-9._-]` only) before it is interpolated into the
  `Content-Disposition` header, so no variant can break the quoted string or inject header bytes
  (defence in depth — the only current caller passes a constrained scenario-variant literal). The
  synchronous `/cases*` compute routes now run under a wall-clock ceiling (`_run_with_timeout`,
  default 120 s, env-overridable via `DUTCHBAY_SYNC_ROUTE_TIMEOUT`): a pathological hang returns
  `504` and frees the request instead of blocking the worker indefinitely. Honest limitation: the
  worker thread cannot be force-cancelled, so the ceiling bounds the client wait, not the
  computation — therefore the compute is also concurrency-bounded
  (`DUTCHBAY_SYNC_ROUTE_MAX_CONCURRENCY`, default 8) with a `503` load-shed when full, and a
  timed-out compute *keeps its slot for the worker thread's full lifetime* (held via
  `asyncio.shield`), so a slow client cannot accumulate unbounded background compute. The route
  `operation_id`s are pinned (`run_case` / `run_case_report_html` / `run_case_report_pdf`) so the
  client-facing API contract is decoupled from internal handler renames. KPI-neutral.
- **Three-statement output (P&L / cash flow / balance sheet) + tie-out checks (#479).** New
  `analytics.three_statement` assembles the three articulating statements from the engine's own
  outputs (no new finance logic), presented in USD (the reported-KPI numeraire — LKR P&L lines
  converted at each year's FX; the per-year debt figures are read from the engine's enriched
  `annual_rows` columns `interest_usd` / `debt_service_total` / `balloon_resolution`, which are
  phase-correct and fold the construction bridge into operating year 1, rather than re-derived
  from raw period indices). The balance sheet balances **by construction** (equity is the
  funding plug; cash, debt, depreciation and retained earnings roll forward), so
  `balance_sheet_balances` / `cashflow_reconciles` / `retained_earnings_rolls` are articulation
  invariants asserted as a guard against a builder regression. The genuinely **independent**
  tie-out is `debt_retires_to_residual`: the per-row principal + balloon repayments must
  amortise the engine's stated drawn debt down to its stated balloon residual (it has teeth —
  catches a debt stream that does not retire the financed debt). Surfaced as a report section
  with the tie-out status + the three statements. Verified on the committed hybrid and wind-only
  lender cases: balance residual $0.00, debt-retirement residual $0.00, year-1 interest incl.
  the bridge, the lender case's balloon residual carried correctly. Additive, read-only, KPI-neutral.

### Changed (KPI-moving — interim VERSION 15.0.0 -> 15.1.0, now shipped in 15.2.0)
- **Solar TMY ingest + hourly thermal; committed hybrid solar P50 re-baselined (#529,
  SOLAR-6/12).** `solar_resource.pv_producer` gains an opt-in `resource.solar.tmy_path`: when
  a FROZEN hourly TMY is supplied it uses the TMY's measured hourly GHI/DNI/DHI **and** its
  hourly ambient temp / wind for Faiman cell temperature (SOLAR-12), replacing the clear-sky
  year scaled to `annual_ghi_kwh_m2` and the scalar annual-mean temperature. Absent
  `tmy_path` the clear-sky path is byte-identical. Provenance: **frozen** (a committed PVGIS
  TMY at `inputs/solar_tmy/kalpitiya_pvgis_tmy_8.27N_79.75E.csv`), keeping finance
  pvlib/network-free + reproducible (the #469 ERA5 discipline).
  **KPI-MOVING re-baseline of the committed hybrid** (`dutchbay_hybrid_windsolar_2025Q4`):
  the frozen PVGIS TMY's real GHI (1871 kWh/m², vs the declared 2000) plus hot-hour thermal
  lower the modelled solar P50 CF **0.179 -> 0.1685 (-5.9%)**, solar AEP 78.4 -> 73.8 GWh,
  the blended project CF 0.295502 -> 0.292997, combined net P50 542.7 -> 538.1 GWh and net
  P90-1yr 475.1 -> 471.0 GWh (`aep_summary_dutchbay_hybrid.json`). The P90 binds the gearing
  (D4.6), so the hybrid financials move: **project_irr 0.01958 -> 0.01855, equity_irr
  -0.0272 -> -0.0285, project_npv -91.65M -> -92.67M, total CFADS 237.78M -> 235.66M;
  min_dscr holds 1.30** (debt sculpted to target). The wind-only lendercase is unaffected
  (no solar). Pins updated: scenario YAML, the frozen AEP summary, and
  `tests/finance/test_hybrid_scenario.py`.

### Added
- **Measure-correlate-predict (MCP) for the long-term wind resource (#477, WIND-1).** New
  `wind_resource.mcp` correlates a short on-site mast record against the concurrent ERA5
  reference and applies the fitted transfer to the full long-term reference to predict the
  long-term on-site wind-speed distribution (IEC 61400-15-2 / MEASNET). Two methods:
  `variance_ratio` (default — preserves on-site variance and the energy-relevant tail) and
  `linear_regression` (OLS; variance-deflating, diagnostic). Returns the transfer, the
  predicted long-term mean, and a Weibull fit of the predicted distribution (reusing
  `fit_weibull_on_series`). Opt-in via `resource.wind.mcp.enabled` — sites without a mast keep
  raw ERA5 (the default), so committed scenarios are byte-identical; like the other producer
  physics it feeds the frozen export only at a dated, authorized re-baseline. KPI-neutral.
- **Multi-technology report section + shared-POI curtailment seam (#476, ARCH-4/5).**
  **ARCH-4:** the lender report now renders a Multi-Technology Breakdown section for hybrid
  plants — per-technology net AEP, AEP/CFADS/CAPEX shares, OPEX and cost-of-equity, plus the
  financed-vs-attributed CAPEX residual and project blended WACC. Pure presentation, reusing
  the ARCH-2 generation view and the ARCH-3 work-breakdown; rendered only for 2+ generation
  technologies and omitted for single-tech/legacy reports. **ARCH-5:** a shared
  point-of-interconnection curtailment model (`analytics.portfolio.poi_curtailment`)
  computes, from per-technology hourly injection profiles against
  `generation.shared_poi.limit_mw`, the energy curtailed when combined injection exceeds the
  shared export limit (physically lost, distinct from grid-instructed curtailment the SPPA
  pays as deemed energy). Opt-in: absent a POI limit or hourly profiles it returns nothing,
  so curtailment is not modelled for any committed scenario (the DutchBay 220 kV line is a
  separate CEB project, not a binding POI; the seam dovetails with the hourly profiles
  tracked in #529). Both additive and **financially KPI-neutral** — no committed scenario's
  economics change; the committed hybrid's rendered report gains the additive Multi-Technology
  Breakdown section (presentation only).
- **Multi-tech residuals: margin-weighted per-tech CFADS + technology-type pre-flight
  validation (#488, ARCH-2/6).** **ARCH-2:** the multi-tech generation view
  (`build_multi_tech_from_run`) now apportions the run's combined CFADS by per-technology
  **operating margin** (revenue = net AEP x per-tech tariff / FX, minus per-tech opex from
  the ARCH-3 work-breakdown) instead of by raw AEP, so a technology with a different tariff
  or opex intensity gets a correct CFADS share (the old AEP split mis-attributed it). It
  remains an exact partition of the run's actual tax-netted CFADS (tax is project-level, not
  per-tech), and falls back to the AEP split (byte-identical) for single-tech or when
  FX/tariff do not resolve — so committed economics are unchanged (additive view).
  **ARCH-6:** `validate_config_for_v14` now rejects an unrecognised
  `generation.technologies.<name>.type` at pre-flight (against `finance.tech_types`), so a
  typo (`wnid`) or unsupported class (`battery`) fails fast (CESSPIT) rather than slipping
  downstream; untyped blocks remain the backward-compatible key-sniff path. KPI-neutral.
- **Per-technology cost/return work-breakdown (#475, ARCH-3).** New
  `analytics.portfolio.tech_wbs.build_multi_tech_wbs` + `MultiTechWBS` /
  `TechnologyCostReturn` contracts attribute a hybrid's reporting CAPEX/OPEX and per-tech
  cost-of-equity to each technology and **reconcile** the per-tech allocations against the
  financed totals: CAPEX against the debt engine's resolved total
  (`finance.debt_v14._extract_capex_usd`, so `derive_from_breakdown`/QRA scenarios
  reconcile honestly), OPEX against the project OPEX. A positive `capex_residual_usd` is
  the legitimate shared/balance-of-plant bucket; an allocation exceeding the financed
  total beyond tolerance fails loud (CESSPIT). The reconciliation #448 deferred. Per-tech
  WACC is **disclosure-only** (it does not feed financed economics); the blended
  `project_wacc_nominal` is supplied from the run's resolved WACC (build-up scenarios
  compute it in-pipeline from sized debt). Surfaced on `CasperResult.multi_tech_wbs` and
  in the CASPER JSON payload. Additive, read-only, **KPI-neutral** (the intentional
  phantom-capex decoupling is preserved; finance still reads one financed total).
  Financing a per-tech WACC into the blended cost of capital is a separate, KPI-moving,
  explicitly-authorized step (a decision point, not done here).
- **Solar yield cross-validation + audit dispositions (#485, SOLAR-4/7/8/9/10; SOLAR-6/12 deferred).**
  Added a SOLAR-10 cross-validation test pinning the pvlib producer's specific yield against the
  independent SolarGIS PVOUT reference for the site (1524 kWh/kWp, within ±10%) plus the
  SAM/PVsyst tropical fixed-tilt envelope (1450–1700) — KPI-neutral (reads the computed yield; no
  scenario/AEP mutation; solar P50/P75/P90 already shipped in #469). Re-verified the other
  findings against the code and documented their dispositions in `pv_producer`: **SOLAR-4**
  (producer is year-1 by design; multi-year degradation is the finance schedule's job — a
  producer curve would double-count), **SOLAR-7** (`pvlib.disc` is documented to take TRUE
  zenith, which it's given; Hay-Davies correctly uses apparent — the mixed convention is
  correct), **SOLAR-8** (`pdc0 = ac_nameplate/eta` saturates the inverter at the AC nameplate
  and the clip DOES engage at DC 50 MWp / ILR 1.2), and **SOLAR-9** (bifacial is a report-stage
  `cf_mono`/`cf_bifacial` disclosure only; the financed yield is monofacial) are all correct
  as-is. **SOLAR-6 (TMY ingest) + SOLAR-12 (hourly thermal) were deferred here and are now
  IMPLEMENTED in #529 (the "Changed (KPI-moving)" entry above)** — a frozen PVGIS TMY moved the
  committed hybrid solar P50 0.179 -> 0.1685. KPI-neutral (this #485 slice itself).
- **Wake-source disclosure + opt-in live PyWake at the headline (#478, WIND-2).** The headline
  AEP build now resolves the wake loss through `_resolve_wake_loss` and stamps a `wake_source`
  into the AEP summary. Default = the documented FROZEN `resource.losses.wake_loss_pct` — which
  for the lender case IS the granular PyWake Bastankhah result, computed offline with the real
  15-turbine layout and the SW-dominant wind rose, then frozen (the dependency-light
  frozen-export pattern; py_wake, like pvlib, is in zero CI lanes). A scenario can drive the
  wake LIVE by setting `resource.wake.model_live: true` and supplying the complete faithful
  inputs (`coordinates.x_m`/`y_m`, `wind_rose_freq`, a Ct-carrying curve); the live path FAILS
  LOUD on any missing input rather than silently degrading to a uniform-rose computation that
  would be *less* faithful than the frozen value. Verified the audit's premise was wrong — the
  headline already reflects the granular wake model, so this is **KPI-neutral**: the committed
  lender supplies no live spec → frozen path → headline byte-identical (still 464.3 GWh), now
  with `wake_source: "frozen_config_pct"` disclosed.
- **Spatial-representativeness diagnostic + single-cell disclosure (#484, WIND-10/3).** The
  resource assessment uses a single ERA5 cell, implicitly assuming it typifies the site
  neighbourhood — which can bias AEP on a coastal/ridge gradient. Added
  `wind_resource.era5_grid.spatial_representativeness(cells, n)`: given an n×n (odd) cell
  neighbourhood it computes the hub-height wind-speed spread `(max-min)/mean` and the centre
  cell's deviation from the neighbourhood mean, and flags `representative` when both are within
  tolerance (read-only — it never alters AEP). The single-cell `era5_retrieval.run()` output now
  carries an honest `spatial_representativeness: {assessed: false, reason: …}` block instead of
  leaving the limitation unstated, pointing to the n×n grid path that can populate it. WIND-3:
  documented (in `aep_tornado.gross_aep_farm_gwh`) that its implicit cut-out handling
  (`np.interp(right=0.0)`) and `bankable_aep`'s explicit cut-out zeroing are a bounded,
  verified <0.1% modelling-style difference — not a bug — and the committed 464.3 GWh is the
  frozen summary value regardless. Closes #484; KPI-neutral.
- **Interannual-variability validation: computed-vs-assumed (#484, WIND-6).** The bankable P90
  build-up uses an `UncertaintyBudget.interannual_variability_pct` (IEC default 4.0%) while
  `wind_analyzer.calculate_interannual_variability` independently computes the site's IAV
  (`cov_annual_ws`) from the ERA5 annual means — but the two were never compared, so the
  assumed 4.0% was asserted blind. Added `interannual_variability_drift(computed, assumed)`
  (mirroring the Weibull-drift check): it reports the percentage-point drift, a
  `within_tolerance` flag, and whether the assumed sigma is conservative vs the data, and the
  `wind_pipeline` summary now surfaces it as `interannual_variability_check`. Validate-mode
  only — it never mutates the budget or the committed P90 (404.4 GWh); adopting the measured
  IAV stays a deliberate, dated config edit. Also corrected the audit's "all hardcoded"
  premise: every category sigma is already config-drivable via `resource.uncertainty.*` — the
  values in `UncertaintyBudget` are IEC defaults, documented as such. KPI-neutral.
- **Energy-weighted Weibull goodness-of-fit + wind methodology honesty (#484, WIND-4/5/8/9).**
  The headline Weibull fit reported only a CDF `r_squared`, which is bulk-dominated and masks
  misfit in the high-wind TAIL — exactly where energy concentrates (power ∝ v³). Added
  `energy_moment_gof_pct` (and an `energy_gof_pct` field on `WeibullFit`/`as_dict`): the
  relative error of the fitted third moment `A³·Γ(1+3/k)` vs the empirical `mean(v³)` — a
  curve-independent, tail-sensitive diagnostic that flags an energy-relevant tail misfit a high
  R² would hide (WIND-9). The fit docstring now documents the pooled-all-hours temporal-
  invariance assumption and when a time-stratified fit would be needed (WIND-8). The lender
  scenario's P50 over-prediction haircut justification was **de-circularised** (WIND-5): the
  2.0% is now grounded in the site-independent pre-construction over-prediction literature
  (~0–7% range) as a conservative policy choice, with the project's own EIA demoted to an
  ex-post consistency check rather than the basis; the value was already parameterised. And the
  `EnergyCalculator` docstring records the verified disposition (WIND-4): the audit's
  "double-counts wake / mislabels gross" claim is **unfounded** — the module applies the loss
  stack exactly once and labels gross correctly, and it is off the finance path (a diagnostic
  timeseries integrator), so no fix was warranted. All KPI-neutral (diagnostic + docs; the
  frozen headline 464.3 GWh is untouched).
- **Default inter-driver correlation on the lender Monte-Carlo (#487, MC-7).** The Iman-Conover
  rank-correlation machinery (`analytics.mc.correlation`) was wired but DORMANT — no scenario
  declared a matrix, so the six lender MC drivers sampled independently, understating joint
  tail structure. The canonical `dutchbay_lendercase_2025Q4.yaml` now ships a documented 6×6
  default correlation: **capex↔opex +0.35** (capital and operating costs co-move → fattens the
  cost-overrun tail) and **capacity_factor↔curtailment +0.20** (on a constrained grid, windy
  high-output periods are exactly when congestion forces curtailment, so the two rise together).
  FX is left **uncorrelated on purpose** — unlike a USD-indexed PPA, the flat-LKR CEB PPA has no
  revenue/FX link — and the administered tariff is independent. A new
  `align_correlation_to_params` re-indexes the matrix onto the engine's ACTIVE parameters via
  the spec's `param_names`, so a consumer that overrides `monte_carlo.parameters` (e.g. the
  fx-calibration mode's single driver) subsets gracefully instead of hitting a shape mismatch.
  **KPI impact: MC-band stats only** — the deterministic lender case and every `expected_results`
  pin are unchanged. The correlation modestly *narrows* the band (the CF↔curtailment hedge
  dominates the cost-clustering in IRR leverage): at n=2000/seed 42, project-IRR VaR(95%)
  −0.0158→−0.0139, equity-IRR CVaR −0.1246→−0.1210, std 0.0207→0.0202.
- **Monte-Carlo fail-loud on toy fallback, opt-in (#473, MC-9).** The MC engine substitutes
  deterministic *toy* KPIs when a trial's full v14 evaluation raises (so a smoke run on a
  minimal config still yields an array). On a real run that means evaluation FAILED for that
  trial — the toy KPIs are fabricated. A scenario can now refuse the fallback with
  `monte_carlo.allow_toy_fallback: false`, which RAISES on the first failed trial instead of
  silently reporting fabricated KPIs; the resolved value is echoed in
  `result.metadata["allow_toy_fallback"]`. Default `true` keeps smoke tests and existing runs
  byte-identical. The engine docstring also now documents the common-random-numbers scope
  (CRN applies *within* a run; pairing two runs/variants on shared draws is done externally by
  passing the same seed + param set — by design, not a defect). KPI-neutral.
- **BESS availability liquidated-damages derate, opt-in (#486, BESS-2).** A standalone-BESS
  scenario that has a measured or projected monthly availability can now opt into the CEB
  tender's liquidated-damages formula — `derate = clip(1 - 2*(0.97 - MA), 0, 1)` (a month at/
  above the 97% guarantee = no penalty; 94% = 0.94) — by supplying
  `generation.technologies.<bess>.revenue.monthly_availability_pct` in place of the static
  `availability_factor`. Absent the new key the static factor is used, so every committed
  scenario is byte-identical. The module docstring also now documents BESS-6: the energy-tariff
  charging energy is uncosted on purpose (the BESS charges from a separate co-located solar PV
  plant the EPC owns; `round_trip_efficiency` already books the dispatch loss, so a
  charging-cost line would double-count).
- **Solar PV P50/P75/P90 uncertainty + itemised loss chain (#469, SOLAR-2).** The solar
  producer gained a real bankable uncertainty model mirroring the wind IEC 61400-15-2
  build-up: a config-first `SolarUncertaintyBudget` (IEA-PVPS Task 13 / IEC 61724-1
  categories) and `exceedance_levels_solar` (`solar_resource/exceedance.py`), sharing the
  one normal-distribution z-table now in `analytics/core/exceedance.py` (wind re-imports it —
  parity-tested, no fork). `compute_solar_aep` gained an optional `emit_exceedance` build-up
  and an itemised, config-first loss taxonomy (`defaults.solar_resource.loss_taxonomy` +
  `solar_resource/loss_model.py`, reusing the generic wind retention engine) that decomposes
  the flat `system_loss_pct`. `build_solar_cashflow_export` can now emit P75/P90. All of this
  is pvlib-free and additive (existing P50-only calls byte-identical). The hybrid scenario's
  `net_aep_p90` is now MODELLED (475.1 GWh = wind 404.4 + solar 70.7-1yr) rather than a
  ratio-preserved placeholder; this is reporting-only (`bind_downside` is false, so P90 does
  not bind debt/IRR — financed KPIs unchanged). The financing-policy switch to bind P90 to
  gearing is deliberately NOT included (a separate, KPI-moving decision).
- **GWTF governance rule `DELIVERY-01` ("Dolphins, not whales").** Codified the
  delivery-cadence principle as a new "Delivery Cadence" theme in
  `go_with_the_flow_rules_v3_0_clean.csv`: manage and ship all work as small,
  complete, frequently-surfacing increments (SMACs) rather than one large,
  long-submerged "whale" effort. It is the overarching philosophy that the
  code-level Dolphin Strategy (`REFACTOR-01..04`) implements for refactoring,
  generalised to all work (features, audits, docs, migrations). Inserted ahead of
  `REFACTOR-01`; ruleset now 62 rules (README count updated). Governance/docs-only,
  KPI-neutral.

### Changed
- **Honest label on the AEP Monte-Carlo loop (#487, MC-6).** The per-scenario AEP loop in
  `analytics/simulation/monte_carlo_aep.py` was commented "vectorized for speed" but is a
  genuine Python `for` loop — each scenario draws its own 8760-hour wind series and runs the
  power curve. (The five loss-factor *samplings* above it ARE vectorised.) Full vectorisation
  is infeasible — an `n×8760` wind array is ~7 GB of float64 at the production n=100k — so the
  comment was corrected to describe the per-scenario loop honestly rather than relabelling work
  that cannot be done. KPI-neutral (comment-only).
- **Monte-Carlo RNG isolation + modern Generator (#473, MC-5).** Migrated the three legacy
  `np.random` call sites to an isolated `numpy.random.default_rng` (PCG64). The genuine defect
  was `analytics/simulation/monte_carlo_aep.py`, which seeded the **process-global**
  `np.random` state (`np.random.seed`) and drew from module-global `np.random.normal/weibull`
  — non-isolated and not thread-safe (any other code touching `np.random` could perturb it,
  and vice-versa). `analytics/wind/mc_aep_weibull.py` and `analytics/capital_risk_layer_v14.py`
  were already isolated (`RandomState(seed)`) but on the legacy API; both moved to
  `default_rng` for consistency. Same seed still reproduces (MRM-01). **KPI impact:
  MC-band sidecar stats only — NOT the lender case or any committed scenario KPI.** The
  bankable AEP (deterministic Weibull integration) and the IEC exceedance P90 are untouched;
  only the uncertainty-simulation band values shift, by Monte-Carlo sampling noise between the
  two bit streams (on the test mock at n=2000, seed 42: p50 290.2→283.8, p90 204.8→196.3 GWh),
  which shrinks ~1/√n at production scale. Every affected test is structural/tolerance/
  reproducibility-based (e.g. `p50 ≈ 402.6 ±10`, exceedance ordering, same-seed equality) and
  stays green. Test fixtures that use `RandomState` to generate *synthetic input data* were
  left as-is (they are test inputs, not the production RNG).
- **Quarantined the built-but-unwired stress-test engine (#473, MC-2/3/4).** `StressTestEngine`
  (`stress_tests_v14`) was implemented and tested but reachable from NO production path — no
  Hydra CLI, pipeline, report, or app imports it (the only "use" was a commented-out stub in
  `scripts/run_full_pipeline_sprint12.py`). Moved it `analytics/ → legacy/` (now an importable
  quarantine package) so the production tree honestly reflects what runs; its test moved to
  `tests/legacy/` (still exercised so the code keeps working if reactivated, but out of the
  analytics coverage gate), and its now-stale CCCDIR import-allowlist entry was dropped. A
  banner on the module + a `legacy/README.md` note record why it was quarantined and how to
  reactivate it. The audit's other MC-2/3 targets were **verified wired/shimmed and left as-is**
  (`optimization_v14` via the solar-assessment script, `capital_risk_layer_v14` via its CLI
  runner, `sensitivity_v14`/`sensitivity_pareto` are deprecation shims). MC-4: the module's
  `var_95_usd`/`cvar_95_usd` are documented as **deterministic stress losses, not statistical
  VaR/CVaR** (the only mislabel — now in frozen legacy); the genuinely-empirical VaR/CVaR in
  `analytics/core/risk_metrics` + `analytics/sensitivity/tail_risk` were verified honest and
  unchanged, and the `capital_risk_layer` `p90 = percentile(aep, 10)` flagged by review is the
  **correct exceedance convention** (P90 = 10th pct), not a bug — left untouched. KPI-neutral.
- **Storage-only scenarios declare `capacity_factor: 0.0` honestly (#486, BESS-5).** The
  cashflow capacity-factor validator (all three guard surfaces: the `RequiredFieldSpec` in
  `cashflow_v14.py` and both checks in `cashflow_v14_params.py`) now admits a literal `0.0`
  for a storage-only scenario whose revenue is the BESS capacity charge, not generation —
  retiring the `0.0001` placeholder that the two CEB BESS scenarios carried to slip past the
  former strict-positive bound. Negatives and values `> 1`/`> 100%` remain config errors.
  `resolve_bess_specs` additionally guards `revenue.contract_years` against the resolved
  project life and **raises** when the BESS contract would run past the project horizon.
  KPI-neutral: both CEB scenarios (capacity-charge `projIRR 0.00615 / eqIRR -0.03840 / NPV
  -$2.33M`; night-peak `projIRR 0.09719`) are byte-identical with `0.0` vs `0.0001`. The
  API wizard's `WindFarmInputs` still rejects `capacity_factor: 0.0` (a wind farm needs a
  positive CF) — that surface is deliberately unchanged.
- **Hybrid lender case: the bankable P90 now binds the gearing (D4.6).**
  `scenarios/dutchbay_hybrid_windsolar_2025Q4.yaml` sets `Financing_Terms.bind_downside: true`
  + `downside_aep_source: p90`, so the MODELLED net P90 (475.1 GWh, #469 dolphin 4c) — which
  was previously reporting-only — now constrains debt. The engine sizes a second gearing
  against a P90 cashflow (annual CFADS x the real P90/P50 ratio 475.1/542.7 = 0.8754) at the
  same 1.30 DSCR floor (`target_dscr_p90` defaults to `target_dscr`) and binds `min(P50, P90)`.
  P90 binds (`binding_production_case: P90`), shrinking the gearing 0.4225 -> 0.3675 (-13.8%
  debt). **KPI impact** (hybrid scenario only; wind-only lender case and the CEB BESS scenarios
  untouched): equity IRR -0.06115 -> **-0.02722 (+339 bps)**, LLCR 1.302 -> **1.497**, PLCR
  1.348 -> **1.550**, avg DSCR 1.387 -> 1.443, and — notably — the maturity **balloon collapses
  from 39.8% to 0%** (the smaller debt fully amortises over the 15-year tenor, resolving the
  long-flagged ~40-57% balloon). project IRR is unlevered and **unchanged** (0.019578); min DSCR
  holds 1.30; total CFADS is debt-independent and unchanged. project NPV edges down -$89.78M ->
  **-$91.65M** (the larger equity slice raises the build-up WACC). This is the lender-prudent
  reading — debt that services even at P90 — and it de-risks a structure whose 13.39% LKR debt
  was destroying equity value at the ~2% project return. `tests/finance/test_hybrid_scenario.py`
  and the hybrid tornado tests (`tests/analytics/test_multi_tech_tornado.py`: balloon_pct now
  joins min_dscr as structurally flat) re-pinned.
- **CEB BESS scenarios opted into MDSC state-of-health fade + augmentation (#470d, BESS-1/4).**
  The two committed CEB battery scenarios now exercise the year-indexed degradation and
  augmentation levers shipped KPI-neutral in #501/#502 (they previously booked a perfectly
  FLAT charge). `scenarios/ceb_bess_10mw_capacity_charge.yaml` gains
  `revenue.mdsc_fade_pct_annual: 0.011` (conservative-low LFP; field average is 2-3%/yr, so a
  2-3%/yr downside sensitivity is recommended) and a year-10 cell `augmentation_schedule`
  restoring SoH to nameplate. The augmentation capex is the HONEST SoH-gap cost, **not** a full
  replacement: by operating year 10 SoH has faded to `(1-0.011)^9 = 0.9052` (a 9.475% / 3.79 MWh
  shortfall), so replacing only the lost cells at a year-10 LFP unit price (~$120/kWh; NREL ATB
  2024 / Lazard LCOS) is `0.09475 x 40,000 kWh x $120/kWh = $455,000` (the directional unit test
  uses a deliberately-oversized $5M full-replacement stress amplitude, ~11x the honest top-up).
  `scenarios/ceb_solar_bess_nightpeak_10mw.yaml` gains `revenue.mdsc_fade_pct_annual: 0.005`
  (an optimistic / calendar-dominated bound for its shallow-DoD daily cycle; no augmentation over
  the shorter 10-year term). **KPI impact** (these two illustrative scenarios only; the wind-only
  lender case and the hybrid are untouched):
  - CEB capacity-charge: project IRR 0.02098 -> 0.00615 (-148 bps), equity IRR -0.04182 ->
    -0.03840 (+34 bps, *up* — the lower CFADS profile resizes the dual-DSCR debt down, de-levering
    a structure whose 13.4% LKR debt was destroying equity value), min DSCR holds 1.30, LLCR
    1.269 -> 1.345, project NPV -$2.05M -> -$2.33M. The year-10 augmentation costs ~254M LKR
    (= $455k after ~10 years of 5.89%/yr LKR depreciation on the USD-priced cells — honest FX
    erosion of an imported-cell cost).
  - CEB night-peak: project IRR 0.09995 -> 0.09719 (-28 bps), equity IRR 0.09029 -> 0.08438
    (-59 bps), min DSCR holds 1.30, project NPV +$0.395M -> +$0.312M.

  `tests/finance/test_bess_scenario.py` re-pinned from flat-revenue to the fade-then-augment
  shape (RUN+SHAPE pinned, not the illustrative bid economics, per the file's convention).
- **Solar P50 re-baselined to the pvlib-modelled CF for the hybrid lender case (#469).**
  `scenarios/dutchbay_hybrid_windsolar_2025Q4.yaml` now bills solar off the pvlib-MODELLED
  P50 capacity factor (`generation.technologies.solar.capacity_factor` 0.20 -> 0.179, -10.5%)
  produced by `solar_resource.pv_producer`, replacing the prior declared 0.20. The blended
  headline `project.capacity_factor` re-blends to 0.295502, the bankable references
  (`expected_results`, `scenarios/aep_summary_dutchbay_hybrid.json`) drop solar to 78.4 GWh
  net P50 (combined 542.7 GWh), and the Monte-Carlo capacity-factor band recenters on the
  new base. **KPI impact** (hybrid scenario only): project IRR 0.02162 -> 0.01958 (-20 bps),
  equity IRR -0.0576 -> -0.0612, project NPV -$87.60M -> -$89.78M, CFADS $242.00M -> $237.78M
  (-1.7%); min DSCR holds at 1.30 (debt sculpted to the target). Solar AEP share 15.9% ->
  14.4%. `tests/finance/test_hybrid_scenario.py` re-pinned. The solar P90 preserves the prior
  P90/P50 ratio pending the dedicated PV P50/P90 step (#469 dolphin 4); the wind-only
  lendercase is unaffected. Delivered behind the frozen-export adapter from #494 (dolphin 1).
- **Coverage-hardening + `pipeline_v14` consolidation (#456, audit finding `QUAL-9`).**
  Added `solar_resource` to the coverage gate (`.coveragerc` source + the CI `--cov`
  flags + `make` `COV`); the floor still holds at ~97% (`solar_resource` measures 100%
  after marking its two physically-unreachable defensive guards `# pragma: no cover`).
  Resolved the half-retired `analytics/pipeline_v14.py` (a legacy wind-only pipeline
  excluded from coverage yet still imported): both of its script consumers
  (`scripts/export_to_excel.py`, `scripts/legacy_runners/run_complete_analysis_fixed.py`)
  were already reading the *enhanced* finance contract (`annual_rows`/`debt_result`/`kpis`),
  so they were folded onto the canonical `analytics/pipeline_v14_enhanced.py` and the
  legacy module + its base-specific strict-validation regression test were deleted.
  Removed the now-dangling `--cov=analytics.pipeline_v14` from `fx-tests.yml`, the stale
  `.coveragerc` omit entry, and the stale lint exemption. KPI-neutral (no `finance/` change).

### Security
- **Web-surface authentication + per-client job isolation (#449, audit finding
  `RPT-3`).** `/cases`, `/cases/report.{html,pdf}`, and all `/jobs*` routes now
  require a bearer token (`get_current_subject`); each `JobRecord` is bound to its
  JWT subject, and a non-owner (or unknown id) gets a non-leaking 404 on both the
  record and its SSE event stream. Tokens are stdlib-only **HMAC-SHA256 JWTs** with
  **PBKDF2-SHA256** password hashing (`app/api/auth.py`) — no new dependency, so the
  pinned `requirements.txt` and the `pip-audit` gate are untouched. Config is
  fail-closed: `DUTCHBAY_JWT_SECRET` (required; a missing secret is a 500, never a
  default) and `DUTCHBAY_API_USERS`. `POST /token` accepts a JSON body (not an
  OAuth2 form) to avoid pulling in `python-multipart`. Out of scope (noted
  follow-ups): the lower-level `/run-pipeline` and the mounted `/sensitivity` app
  remain unguarded; username-enumeration timing is not hardened.

## v15.0.0 - 2026-06-29

Consolidates all work merged since the v14.15.0 tag (the prior `[Unreleased]` range
"#220–#264" was stale — this also includes the audit-remediation cluster #439–#445).
Grouped by theme; see `git log` / `gh pr view <n>` for per-PR detail.

### Engineering & audit remediation (2026-06)
- Finance correctness cluster (#482, FIN-3/5/7/8/10/12; KPI-neutral): FIN-3 — the reported
  `effective_tax_rate` now divides tax by TAXABLE INCOME, not EBIT (reporting-only, lender-
  audit honesty). FIN-10 — `approx_project_irr` returns `None` on non-convergence instead of
  an unverified final-bracket midpoint (FIN-01; converged cases unchanged). FIN-5 (reviewed):
  sculpted principal is shared PRO-RATA BY BALANCE across tranches — documented as the
  deliberate pari-passu inter-creditor convention; cost-weighted ("retire the dearest debt
  first") allocation is non-standard and KPI-moving, so NOT adopted. FIN-7 (reviewed):
  depreciation tail-forfeiture past project life is the intentional, correct SL-tax treatment
  (the warning is the right response; committed scenarios use `start_year=1` so nothing is
  forfeited) — documented. FIN-8 (reviewed): the loss-vintages params-dict threading is a
  deliberate, byte-identical, contained side-effect (the vintages tuple cannot ride in the
  float-typed row) — documented; a return-tuple refactor is deferred as risk-disproportionate.
  No committed KPI moves (full finance+analytics suite green). FIN-12 (equity-WHT under-charge
  guard) is tracked as a follow-up on #482 — a distinct module needing its own careful guard.
  FIN-12 now CLOSED: `equity_distribution_v14_hydra` fails loud on an ENABLED-but-rate/data-
  ABSENT WHT inconsistency — interest/dividend WHT enabled without its rate, or `wht_gross_up`
  enabled while a row lacks `interest_usd` — which the gated idiom would otherwise resolve to
  0 and OVERSTATE equity IRR/NPV on a raw public-API config. Fire-on-inconsistency only (an
  explicit 0.0 rate is legitimate; absence-while-enabled raises); KPI-neutral — every
  committed scenario declares its rate and none set `wht_gross_up: true`.
- Money precision decision: keep float64 (#480, ADR): added
  `docs/MONEY_PRECISION_DECISION.md` recording the keep-`float` decision for the money path,
  backed by a measurement on the real lender cashflow — the float64-vs-exact-`Decimal` NPV
  error over the 20-year schedule is 1.31e-5 LKR (~4e-8 USD; relative error 2.4e-16, i.e.
  machine epsilon), ~10 orders of magnitude below lender precision. A `Decimal` migration
  would be a large, KPI-moving change interacting badly with the numpy/scipy numerics for
  zero material benefit. Documents the existing compute-in-float / present-rounded policy.
  Docs-only, KPI-neutral.
- Gate the enum-only generation technologies (#474, ARCH-1): `tidal` / `hydro` /
  `geothermal` / `run_of_river` are recognised generation types for classification and
  aggregation but are backed by no resource model, so billing one previously produced a
  SILENT, unvalidated flat `capacity_factor x tariff`. `resolve_tech_generation_specs` now
  fails loud on an explicitly-typed unmodelled generation tech unless the block sets
  `allow_unvalidated_flat_cf: true` (the explicit experimental-proxy opt-in) — so a user can
  never silently get a fake result. Added `MODELLED_GENERATION_TYPES = {wind, solar}` +
  `is_modelled_generation_type()` and the supported-tech matrix to `finance/tech_types.py`.
  KPI-neutral: no committed scenario uses a typed enum-only tech; wind/solar/BESS and
  untyped (key-sniffed) generation blocks are unaffected.
- Code-quality cleanup (#490, QUAL-6/7/8/10/11): archived 16 verified-unreferenced one-off
  developer shell scripts (fix/cleanup/phase/rollback/deploy/sprint-validation helpers) +
  the stray root "AAA - instructions" file to `legacy/dev_scripts/`, and the drifted
  sprint-snapshot docs (`SPRINT15_SECOND_ITERATION_FIXES.md`, `sprint_16/REGRESSION_TEST_SUITE.md`
  — the latter referenced the validator deleted in #472) to `legacy/sprint_snapshots/`
  (QUAL-7/8/10; GWTF R12 legacy isolation; live tooling such as the venv/setup, `gwtf-*`,
  release and sensitivity-validation scripts was left in place). QUAL-6 (repo-wide `black`):
  the `black --check .` CI step is deliberately advisory (`|| true`) so legacy/excluded code
  need not be reformatted — the engine packages are already black-clean (enforced by
  pre-commit + the scoped `analytics/fx/` gate), and a 243-file repo-wide reformat is
  intentionally NOT performed. QUAL-11: the full 3.11+3.12 matrix runs on push + nightly, the
  accepted safety net for the PR-time 3.12-only leg. Cleanup only, KPI-neutral.
- Property-based finance invariants (#491, audit §4.10): added the repo's first Hypothesis
  property tests (`tests/finance/test_finance_invariants_property.py`) asserting structural
  invariants across input ranges that pinned examples can't — NPV at 0% equals the
  undiscounted sum, NPV is additive in cashflows and monotone-decreasing in the discount
  rate for conventional series, a converged IRR is a numerical root of NPV, and the BESS
  state-of-health curve stays in `[floor, 1]` and is non-increasing without augmentation.
  Deterministic (`derandomize=True`, no deadline) for reproducible CI (MRM-01). Hypothesis
  is already a dev dependency. Test-only, KPI-neutral.
- Release workflow now publishes a GitHub Release (#457): `release-run.yml` (which fires
  only on a pushed `v*` tag) gained a step that packages the lendercase artifacts as
  `DutchBay_Model_V<version>.zip` (version from the `VERSION` file) and creates/updates the
  GitHub Release for the tag via the built-in `gh` CLI (no new action dependency; idempotent
  on re-tag; hyphenated tags marked pre-release). Previously it only kept a workflow-run
  artifact, so RELEASING.md §7's "creates a Release" claim was inaccurate and the v15.0.0
  Release had to be made by hand — §7 is now accurate. Added `contents: write` to the job.
  CI/docs only, KPI-neutral.
- Finance tax-scope + dead-code (#483, FIN-1/2/4): (FIN-1) deleted the parallel
  `finance/tax_v14.py` engine (a legacy `TaxCalculatorV14` wrapper with contradictory
  silent defaults — corporate rate 0.30 / 15-yr SL depreciation — that contradicted the
  canonical schema-strict `finance/cashflow_v14_tax.py`) plus the dead `finance/tax/`
  re-export package and its smoke test; nothing in production imported any of it.
  (FIN-2) removed the unused, unexported, self-contradictory `DEFAULT_TAX_CONFIG`
  (its `loss_carryforward_years=25` disagreed with the real `TaxProfile` default of 0).
  (FIN-4) documented the tax scope in the canonical engine's docstring: SSCL (2.5%) is
  modelled as a revenue deduction; VAT (18%) is deliberately excluded as a recoverable
  pass-through (cashflow-neutral to a BOO SPV), not a project P&L cost. KPI-neutral
  (no live consumer; no cashflow/debt path touched).
- Pipeline residuals (#489, PIPE-3/6): (PIPE-3) the FX spot cross-assert
  (`_assert_fx_spot_consistency`) — the one load-time integrity guard the in-memory
  service seam (`app.services.run_finance_case`, the web `/cases` + hybrid path) still
  skipped — now runs there too, so a caller cannot submit a scenario whose FX spot keys
  disagree and get a self-inconsistent lender pack (the #236 stale-FX class) silently; it
  is a no-op for consistent scenarios (KPI-neutral) and MC paths do not route through this
  seam. (PIPE-6) removed the dead `enable_sensitivity` / `enable_monte_carlo` /
  `enable_scenario_comparison` toggles from `analytics.pipeline_analytics_v14` (their
  helpers were stubs that silently returned `None`; real sensitivity lives in
  `analytics.sensitivity` + the report tornado, real MC in `analytics.mc`) along with the
  now-orphaned local result contracts and the `SCENARIO_COMPARISON_AVAILABLE` flag. The
  live `enable_returns` / `enable_risk` path is unchanged. KPI-neutral.
- Pipeline convergence + dead-validator removal (#472, PIPE-1/2): deleted the orphaned
  `analytics/contracts_v14_validators.py` (a post-execution result-bounds validator wired
  into no production path, duplicating the live `schema_guard` pre-flight; its `IRR_MIN`
  bound would in fact false-positive on this project's legitimately-negative IRRs) and its
  two test modules + the now-empty WACC-fence allowlist entry. Clearly marked
  `run_scenario_analytics_v14.py` as the deliberately LIGHTER batch-comparison path (it is
  NOT the canonical engine — informational WACC, no equity waterfall) vs the canonical
  `run_full_pipeline_v14.py` (→ `pipeline_v14_enhanced`), in both the CLI docstring and
  `docs/ARCHITECTURE.md`. KPI-neutral (dead-code removal + documentation only).
- Coverage-gate honesty (#439): retired `pytest.ini` / `pytest.ci.ini` / `tox.ini`;
  `pyproject.toml` is now the single pytest config and `.coveragerc` the single
  coverage config; `--cov-fail-under=95` is enforced in CI and `make test`.
- Documentation honesty (#440, #441, #442, #444, #445): corrected the stale
  coverage / package-count / test-count figures in `ARCHITECTURE.md`; documented
  `contracts_v14` as frozen dataclasses (not "Pydantic V2"); removed
  "skeleton/placeholder" wording from the live MC sampler/correlation and the DSCR
  sensitivity module; stripped migration-narration comments from the engine imports;
  annotated the pipeline-sequence diagram's load-time-only guards.

### Wind resource & bankable AEP
- **Bankable AEP engine** (#220): IEC 61400-12-1 air-density correction, PyWake
  Bastankhah–Porté-Agel granular wake (TurbOPark cross-check), IEC 61400-15-2 P50/P75/P90
  uncertainty build-up. Adopted **15 × IEA-10MW** as the canonical lender case (#221, #223).
- **ARCO single-point ERA5 → fitted Weibull** wiring in VALIDATE mode (#224); config-driven
  ERA5-fitted Kalpitiya 160 m scenario (#234).
- **Canonical Weibull re-baseline** to the ERA5-fitted shape (k 2.1→2.665), net AEP
  483.6→473.8 GWh (#237). Configurable P50 bankability haircut + correlation-aware
  uncertainty (#244); IEC 61400-15-1 vs -2 doc clarification (#245).

### FX & currency
- **Corrected the hardcoded USD/LKR 300→333.79** and added a config-driven FX routine
  (`analytics/fx/fx_fetch.py`, FIXED/LATEST/VALIDATE) with a no-magic-FX lint guard (#236).
- Currency numéraire settled as **LKR-primary by design** (soft lock documented; #264).

### Global reusability (ARCH-01 hardening)
- Removed DutchBay/Kalpitiya site & turbine defaults from `WindPipeline`,
  `ERA5RequestConfig`, the AEP tornado/MC engines and GIS export — identity is now
  config-required, enforced by lint (#225–#231). Added the **WORKTREE-01** governance rule
  (worktree-per-concurrent-agent) and a gis_export fence scan (#232).

### Cost engine (AACE / LandBOSSE roadmap)
- Single cost-basis-year anchor (#246), QRA-driven contingency per AACE RP 119R-21 (#247),
  canonical bottom-up cost WBS + IRENA $/kW sanity banner (#248), probabilistic CAPEX
  Monte Carlo → P-level economics (#249), AACE estimate-class attribute + LandBOSSE
  balance-of-plant WBS split (#260). Granular bottom-up CAPEX/OPEX + OPEX escalation (#241).

### Finance & debt
- Bankable **P90 downside case can bind debt sizing** (#259); **DSRA funded at financial
  close** + a Sources-and-Uses statement (#261); config-/data-driven refinancing coupon
  (#230).

### Governance, API & correctness
- Auditable **run manifest** (config sha256 + engine version + git sha) stamped on pipeline
  and API outputs (#256). Config-driven IEC 61400-15-2 loss taxonomy that fails loud on
  unknown loss keys (#254). `POST /run-pipeline` full-report endpoint (#243). Fixed an
  `analytics.wind ↔ monte_carlo_aep` circular import (#233).

### Scenarios
- New config-driven **Mullikulam 2×50MW (Mannar)** scenario (#235); Kalpitiya lender case
  at a 5 US-cent/kWh fixed-LKR tariff (#240); scenario config hygiene + sibling re-baseline
  (#239); **honest Mullikulam Lot-1 re-baseline** correcting a 3×-inflated capacity_mw and a
  stale opex, plus capex-breakdown reconciliation (#263).

### Architecture & repo hygiene
- Removed dead revenue modules (#238), expired Sprint-18 compat shims (#257), the
  `_quarantine` test tier + parked-tests workflow (#258), and untracked generated artifacts
  (#253). Refreshed stale `pyproject` package metadata; version-agnostic `RELEASING.md`.

### CI & dependencies
- Parallelised the suite with `pytest-xdist -n auto` (#250); 3.12-only on PRs with the full
  3.11+3.12 matrix on merge/nightly (#251); consolidated redundant workflows off the PR
  critical path (#252). Curated security/maintenance pip bumps (#262).

## v14.15.0 - 2026-05-27

### Sprint 19 — Wind→Finance Integration Bridge

This release closes the long-standing gap between the `wind_resource`
package (ERA5 ingestion, Weibull fit, Wake/Pcurve modelling, P50/P75/P90
computation) and the `run_full_pipeline_v14` finance CLI. Prior to
v14.15.0, the wind capability existed in the repo but was not packaged,
not wired, and not testable end-to-end; the v14 pipeline docstring
over-claimed integration that did not exist. This release introduces a
pure-function adapter and an opt-in CLI wiring so frozen wind exports
flow into the lender-grade cashflow model with deterministic,
auditable provenance — and zero behaviour change for callers who do
not opt in.

#### Added
- **`wind_resource/cashflow_adapter.py`** (+394 LOC) — pure function
  `wind_export_to_scenario_patch()` that consumes a frozen
  `WindPipeline.export_for_cashflow_model()` payload and returns a
  patched v14 scenario dict. Highlights:
  - Pydantic `WindCashflowExport` model enforces the 11-key producer
    contract (`scenario`, `annual_generation_mwh`,
    `capacity_factor_percent`, `revenue_annual_usd`,
    `revenue_cumulative_usd`, `project_capacity_mw`, `num_turbines`,
    `rated_capacity_per_turbine_kw`, `ppa_years`, `tariff_lkr_per_kwh`,
    `exchange_rate_lkr_usd`) with `extra="allow", frozen=True` for
    forward compatibility.
  - Three merge modes selectable per-run: `overwrite` (wind wins),
    `fill_if_absent` (default — wind fills only missing/zero slots and
    validates drift on populated ones), and `validate_only` (no writes
    to economic fields; provenance metadata still recorded).
  - Symmetric relative drift detection `100 * |a-b| / max(|a|,|b|)`
    (zero-safe). Default tolerance ±0.5%. Drift breaches raise
    `WindAdapterDriftError` with structured fields (`field`,
    `wind_value`, `scenario_value`, `drift_pct`, `tolerance_pct`,
    `mode`).
  - Normalisation: producer emits capacity factor as percent (e.g.
    42.8); adapter converts to decimal (0.428) before writing to the
    canonical `project.capacity_factor` slot (priority-2 in the v14
    cashflow resolution order — lower slots would have silently
    shadowed the wind value).
  - Provenance metadata written under `wind_resource.*` in the
    patched scenario in **all** modes (including `validate_only`).
  - **Leaf module** — does NOT import `cdsapi`/`xarray`/`netcdf4`, so
    consumers (notably `run_full_pipeline_v14`) can import it without
    the `[wind]` extra installed.
- **`tests/wind/test_cashflow_adapter.py`** (+32 tests, all green) —
  30 contract tests covering the 11-key validation surface,
  PERCENT→DECIMAL conversion, all three merge modes, drift
  computation edge cases, and provenance metadata; plus 2 round-trip
  integration tests gated by `pytest.importorskip('numpy_financial')`
  that drive a synthetic export through the full v14 cashflow path
  and assert IRR/NPV/DSCR stability within ±0.5%.
- **`pyproject.toml [project.optional-dependencies] wind`** — declares
  `cdsapi>=0.6`, `xarray>=2023.6`, `netcdf4>=1.6` as the `[wind]`
  extra. Wind producer (`scripts/run_wind_analysis_v14.py`) needs
  this; the finance consumer does not (unless
  `wind_auto_orchestrate=true` — see below).
- **`pyproject.toml [tool.setuptools.packages.find]`** — added
  `wind_resource*` to the include list. Prior to this release the
  wind package would not have shipped in a wheel build.
- **`run_full_pipeline_v14.py` — five new Hydra parameters** (all
  optional, all OFF by default):
  - `wind_assessment_json`: Path to a frozen wind export. When set,
    the finance run consumes this export via the adapter.
  - `wind_auto_orchestrate`: If `true` AND `wind_assessment_json` is
    null, subprocess the wind producer to mint a fresh export before
    the finance run. Requires the `[wind]` extra. Default `false` —
    lender-grade runs should consume an audited frozen export.
  - `adapter_mode`: `overwrite` | `fill_if_absent` | `validate_only`.
    Default `fill_if_absent`.
  - `wind_tolerance_pct`: Drift tolerance (percent). Default `0.5`.
  - `wind_export_scenario`: P-level selector (`P50` | `P75` | `P90`).
    Default `P75`.
  - When wind ingestion is active, the original scenario YAML is
    **never mutated** — a temp `.patched.yaml` is written alongside
    the original (so relative paths still resolve), the pipeline
    reads from that, and a `finally`-block cleans it up on every
    exit path. Structured `status="error"` JSON is emitted on any of
    four failure modes: missing export file, `[wind]` extra not
    installed in auto-orchestrate, producer subprocess failure, or
    adapter drift breach.

#### Changed
- **`run_full_pipeline_v14.py` docstring** — rewritten to match the
  implementation. Pre-Sprint-19 docstring claimed wind-resource
  integration that did not exist (Sprint 19 defect W4). Now
  documents the OFF-by-default contract, the two-CLI topology
  (producer vs. consumer), the three adapter modes, the structured
  error JSON shape, and all five Hydra params with their defaults
  and semantics. Module version header bumped 2.2.2 → 2.3.0.
- **`scripts/legacy_runners/run_wind_analysis_v14.py` →
  `scripts/run_wind_analysis_v14.py`** (`git mv`). The wind
  producer had been parked in `legacy_runners/` despite being the
  canonical wind CLI. Hydra `config_path="conf"` was also broken
  in the legacy location — it resolved to a non-existent
  `scripts/legacy_runners/conf/`. Promotion + `config_path="../conf"`
  fixes both issues. `scripts/legacy_runners/README.md` added to
  document the (now correctly populated) deprecated-runners folder.

#### Fixed
- **`pyproject.toml [project] version`**: stale `14.14.0` → `14.15.0`.
  pyproject was one patch behind `VERSION` on main pre-Sprint-19
  (14.14.0 vs. 14.14.1); this release re-aligns both files.
- **Wind producer Hydra config resolution** (latent bug uncovered
  during W.5 promotion): the producer at
  `scripts/legacy_runners/run_wind_analysis_v14.py` declared
  `config_path="conf"`, which Hydra resolved relative to the script
  file as `scripts/legacy_runners/conf/` — a directory that does not
  and never did exist. The promotion + `config_path="../conf"`
  correction makes the producer actually loadable.

#### Defects deferred
- **`enrich_tornado_with_tail_risk` / `build_tail_risk_snapshots_for_metrics`**
  signature compatibility (carried from Sprint 18D Defect #2): the
  symbol names referenced in `analytics/evaluation_v14.py:454-461`
  exist under a different identifier (`enrich_suite_with_tail_risk`
  in `analytics/sensitivity/tail_risk.py`); the production caller is
  `try/except ImportError`-guarded so the path is silently inactive.
  A signature-compat audit is scheduled for a follow-on sprint —
  out of scope for the Sprint 19 wind→finance bridge.

#### Commit ledger (this release)

| SHA      | Phase | Purpose                                                                |
| -------- | ----- | ---------------------------------------------------------------------- |
| 99913a5  | W.1   | pyproject: declare `[wind]` optional extra                             |
| da278ef  | W.2   | pyproject: include `wind_resource*` in setuptools package discovery    |
| e3250ab  | W.3   | NEW `wind_resource/cashflow_adapter.py` (394 LOC, pure function)       |
| a0ccbd0  | W.4   | NEW 32 adapter tests (contract + round-trip)                           |
| e79b9d1  | W.5   | promote `run_wind_analysis_v14.py` out of `legacy_runners`             |
| 4efe80d  | W.6   | wire wind ingestion into `run_full_pipeline_v14` (additive, OFF-default) |
| 5b8a718  | W.7   | docstring alignment with W.6 wiring                                    |
| _(this)_ | W.X   | VERSION 14.14.1 → 14.15.0, CHANGELOG, pyproject realignment            |

## v14.14.1 - 2026-05-26

### Sprint 18D — CASPER Contract Alignment (Patch)

#### Fixed
- **CASPER payload ↔ canonical EquityPerformance contract alignment**
  (`analytics/casper/casper_payload.py`, +31/-15). Sprint 18B rewrote
  `EquityPerformance` to expose only `equity_irr`, `equity_npv`,
  `equity_multiple` and `metadata`. The payload's
  `_scenario_summary_to_dict` was still reading the pre-Sprint-18B
  attribute surface (`ep.downside`, `.moic`, `.dpi`, `.rvpi`, `.tvpi`,
  `.average_coc`, `.payback_period_years`), which would raise
  `AttributeError` on every real CASPER run
  (`analytics/pipeline_v14_enhanced.py:535-585` populates
  `scenario.equity_performance` on every CASPER call). CI did not
  detect the bug because canonical CASPER test paths are 4-line stubs
  and the real tests sat in `tests/_quarantine/`. The fix:
  - reads legacy PE metrics (`moic`, `dpi`, `rvpi`, `tvpi`,
    `average_coc`, `payback_period_years`) from `ep.metadata` with
    `.get()` guards (graceful `None` for leaner producers);
  - adds the canonical `equity_multiple` field to the payload (net
    additive);
  - synthesises the `downside` dict from `MonteCarloResult` percentile
    fields (`project_irr_p10`, `project_npv_p10`, `dscr_min_p10`) when
    `monte_carlo` is provided, since `DownsideMetrics` is declared in
    `contracts_v14` but never attached to any `ScenarioResult`.
  - The `downside` dict's keys therefore change from
    `{prob_negative_npv, prob_below_hurdle, worst_case_irr, max_drawdown}`
    (no producer existed) to `{project_irr_p10, project_npv_p10,
    dscr_min_p10}`. Top-level payload keys are unchanged.
- **Re-instated `MultiTechGenerationResult`, `TechnologyBreakdown`, and
  `GenerationProfile` in `analytics/contracts_v14.py`** (+84 LOC). These
  three dataclasses were originally introduced in Sprint 9 (commit
  `260fc3b`) and consumed by `analytics/casper/casper_payload.py`. They
  were inadvertently deleted from `contracts_v14.py` during the Palette
  refactor (commit `979520b`, Feb 24 2026) while their import sites in
  `casper_payload.py:7-14` were left untouched. The defect was latent
  because no test imported `analytics.casper.casper_payload` at module
  level (canonical CASPER tests were stubs); Sprint 18D's revived
  contract-freeze test (D.5) exposed it at pytest collection.
  Consequences on main pre-fix:
  - `import analytics.casper.casper_payload` raised `ImportError:
    cannot import name 'MultiTechGenerationResult'`.
  - `analytics.casper.__init__` (which re-exports `build_casper_payload`)
    therefore also failed to import, breaking the entire `analytics.casper`
    package.
  - `analytics/casper/casper_v14.py:97` calls `build_casper_payload(...)`
    in the production tail-risk evaluation path — that path has been
    silently unreachable since Feb 24 2026.
  Restoration matches the original Sprint 9 surface exactly, adapted to
  the current `dataclass(frozen=True) + ContractMixin` style. Field
  surfaces precisely match the live consumer expectations in
  `_generation_to_dict` and `_technology_breakdown_to_list`.
  Naming note: `TechnologyBreakdown` is *intentionally distinct* from
  `finance.contracts.TechnologyBreakdown` which carries a different
  field surface (`capacity_mw`, `capex_usd`, `opex_annual_usd`) for a
  different consumer. The name collision is historical and documented
  inline in both modules.

#### Added
- **Eight regression tests pinning the bug class**
  (`tests/analytics/test_casper_payload_equity_contract.py`, +231 new):
  no-AttributeError guard, metadata surfacing, lean-metadata graceful
  `None`, `equity_multiple` presence, downside synthesis on/off, JSON
  round-trip, contract version pin.
- **Revived CASPER tail-risk smoke test from quarantine**
  (`tests/analytics_layer/test_evaluation_casper_tail_risk.py`, +196
  rewritten; `tests/analytics_layer/_casper_fakes.py`, +141 restored
  from commit `3f0297f`). Adapted to today's `TornadoResult` /
  `SensitivitySuite` contract surfaces and to the canonical
  `enrich_tornado_with_tail_risk` consumer.
- **Revived CASPER contract freeze test from quarantine**
  (`tests/api/test_casper_contract_freeze.py`, +94 rewritten). Pins
  payload contract-version string, contracts_v14 contract-version
  string, canonical `CasperResult` field set, and method-form contract
  version.

#### Changed
- Bumped project version 14.14.0 → **14.14.1** (bug-fix patch).
- CASPER JSON contract version unchanged at `casper_result_v1` (silent
  fix; payload structure realigned to documented surface).

#### Disclosures (pre-existing follow-ups; NOT introduced by this PR)
- **`MonteCarloResult.success_rate()` is called but not defined**
  (`analytics/casper/casper_payload.py:269`). The regression test
  exercises `_scenario_summary_to_dict` directly rather than
  `build_casper_payload` for the MC-present case to avoid coupling to
  this unrelated defect. Recorded as a follow-up.
- **`enrich_tornado_with_tail_risk` and
  `build_tail_risk_snapshots_for_metrics` are imported by
  `analytics/evaluation_v14.py:457-458` but do not exist on the shim or
  canonical `analytics.sensitivity.tail_risk` module**. In production
  this raises `ImportError`, which is silently swallowed; the
  `tail_risk_block` therefore stays `None` and `metadata["tail_risk"]`
  is never populated. The revived tail-risk smoke test injects both
  missing symbols via `monkeypatch.setattr(raising=False)` so the
  assembly path can be exercised. Recorded as a follow-up.
- **Two divergent `CASPER_CONTRACT_VERSION` constants**:
  `analytics.casper.casper_payload.CASPER_CONTRACT_VERSION =
  "casper_result_v1"` (emitted into every payload) vs
  `analytics.contracts_v14.CASPER_CONTRACT_VERSION = "v1.0"` (returned
  by `CasperResult.contract_version()`). These have silently disagreed
  since at least Sprint 14. The freeze test pins each in its own module
  so the drift cannot widen. Reconciliation is a follow-up.
- **`CasperResult.contract_version` is a no-args method, not an
  attribute** (likely refactor regression). Tests call it as a method.
  Follow-up.
- **Stale `tests/legacy_v14/README.md`** previously claimed an
  `IndentationError at line 71` in `analytics/casper/casper_payload.py`.
  That claim was inaccurate — the file parses cleanly via `ast.parse`.
  The README is corrected in this PR.
- **`analytics.casper.casper_payload` was unimportable on `main`**
  due to `from analytics.contracts_v14 import MultiTechGenerationResult,
  TechnologyBreakdown` referencing names deleted in the Palette refactor
  (`979520b`, Feb 24 2026). This was a latent production-blocker: the
  entire `analytics.casper` package failed to load, silently disabling
  the tail-risk evaluation path at `analytics/casper/casper_v14.py:97`.
  **Resolved in this PR (commit `92f514b`)** by re-instating the three
  missing contracts in `analytics/contracts_v14.py` (see Fixed section
  above). Discovered when the revived D.5 freeze test triggered pytest
  collection on the import chain.
- **`analytics.casper.kpi_normalizer` was unimportable on `main`** due to
  `NormalizedKPIs.capacity_mw` (non-default, declared with
  `field(repr=False)` which suppresses repr but does NOT supply a default)
  being declared *after* the defaulted `llcr_min: Optional[float] = None`.
  This violated Python's dataclass field-ordering rule and raised
  `TypeError: non-default argument 'capacity_mw' follows default argument`
  at class-creation time. Same Palette-era lineage as the
  `MultiTechGenerationResult` defect above — a module that no test or
  call site imported until Sprint 18D's revived freeze test triggered
  package-level loading. **Resolved in this PR (commit `0139469`)** by
  reordering the fields so `capacity_mw` precedes the two optional
  fields; `field(repr=False)` semantics preserved and `capacity_mw`
  remains required (smoke test verifies omitting it still raises
  TypeError — no silent default was introduced).
- **`MonteCarloResult.success_rate()` was called but not defined**
  (`analytics/casper/casper_payload.py:269` writes
  `"success_rate_pct": mc.success_rate()` into every CASPER JSON payload).
  Any payload that included Monte Carlo results raised `AttributeError`
  at runtime. **Resolved in this PR (commit `ba25a54`)** by adding the
  method to `MonteCarloResult` in `contracts_v14.py`. Computed from
  existing `iterations` and `failed_iterations` fields as
  `(iterations - failed_iterations) / iterations * 100`. Returns `0.0`
  when `iterations == 0` to avoid division-by-zero. Smoke verified for
  99.5% / zero-iter guard / all-failed / perfect-run cases.
- **Two divergent `CASPER_CONTRACT_VERSION` constants** existed:
  `analytics.contracts_v14.CASPER_CONTRACT_VERSION = "v1.0"` (internal
  Python constant) and
  `analytics.casper.casper_payload.CASPER_CONTRACT_VERSION = "casper_result_v1"`
  (customer-visible JSON payload key). Both were re-exported via package
  `__init__.py` files — consumers received different strings depending on
  import path. **Resolved in this PR (commit `ba25a54`)** by unifying
  the `contracts_v14` constant to `"casper_result_v1"` (the value already
  shipping in the JSON payload). The freeze test
  (`tests/api/test_casper_contract_freeze.py`) was updated to pin the
  unification rather than the prior drift: both constants MUST now be
  equal AND equal `"casper_result_v1"`. Companion test update
  (`tests/contracts/test_contracts_v14_import_surface.py:137`) committed
  separately as `d82a2f6`.
- **`CasperResult.contract_version` was a method, not an attribute.**
  Defined as `def contract_version(self) -> str`, this silently became
  a bound-method object whenever callers used attribute access
  (`result.contract_version` rather than `result.contract_version()`).
  Consequences: (a) any serializer using attribute access embedded a
  method-repr string into the output, (b) the sibling
  `RefinancingResult.contract_version` is a real string attribute, so
  the API was inconsistent within the same module, (c) the quarantined
  test already asserted attribute access and would have caught this
  immediately if not excluded from collection. **Resolved in this PR
  (commit `889381f`)** by converting to a class-level frozen attribute:
  `contract_version: str = field(default=CASPER_CONTRACT_VERSION, init=False)`.
  Properties (smoke-verified): attribute access returns string, not
  method; `init=False` rejects constructor override; frozen dataclass
  semantics preserved; `ContractMixin.model_dump()` includes it.
  Test assertions updated from method-call to attribute-access form.

#### Sprint 18D Provenance
- Branch cut from `b4a2498` (Sprint 18B merge on `main`).
- Thirteen surgical commits, all reversible:
  1. `4d65575` — D.2: payload fix
  2. `2ac6e06` — D.3: regression tests
  3. `7ca6d68` — D.4: tail-risk smoke test revived
  4. `a10f99d` — D.5: contract freeze test revived
  5. `f6def23` — D.6: legacy_v14 README corrected
  6. `4bbe31d` — D.X: VERSION bump 14.14.0 → 14.14.1 + initial CHANGELOG
  7. `92f514b` — D.X+2: re-instate MultiTechGenerationResult /
     TechnologyBreakdown / GenerationProfile (resolves 1st CI
     collection failure exposed by D.5)
  8. `25c4707` — docs: CHANGELOG records D.X+2
  9. `0139469` — D.X+3: reorder NormalizedKPIs fields so required
     `capacity_mw` precedes defaults (resolves 2nd CI collection
     failure exposed beneath D.X+2)
  10. `218555c` — docs: CHANGELOG records D.X+3
  11. `ba25a54` — D.X+4 + D.X+5: add MonteCarloResult.success_rate()
      and unify CASPER_CONTRACT_VERSION to `"casper_result_v1"`
      (Defects #1 and #3)
  12. `d82a2f6` — test adaptations for D.X+5 (freeze + import-surface)
  13. `889381f` — D.X+6: CasperResult.contract_version converted from
      method to class-level frozen attribute (Defect #4)
- Defect #2 (`enrich_tornado_with_tail_risk` /
  `build_tail_risk_snapshots_for_metrics` referenced by
  `analytics/evaluation_v14.py:457-458` but not exported by
  `analytics.sensitivity.tail_risk` under those names) deferred to
  Sprint 19 — the actual public name is `enrich_suite_with_tail_risk`
  and resolving the call sites requires signature-compatibility
  investigation that exceeds Sprint 18D's scope. The production call
  site is currently guarded by a `try/except ImportError` block that
  silently swallows the failure, so no runtime crash is exposed; the
  tail-risk enrichment is simply unreachable. Original disclosure
  text was imprecise ("not defined anywhere") and is corrected here.
- Investigation artefact retained as a workspace-only deliverable:
  `CASPER_INVESTIGATION_REPORT.md`.

#### Compliance
- GWTF: R23/R25 (feature branch + PR + CI), ARCH-04 (single canonical
  contract surface), TYPE-01 (mypy --strict clean), TEST-01
  (regression pins), DOC-02 (VERSION + CHANGELOG together), no edits
  on `main` until investigation was complete.

## v14.14.0 - 2026-05-26

### Sprint 18B — Equity Distribution Productionisation

#### Added
- **Equity distribution pipeline-ready API** (`finance/equity_distribution_v14_hydra.py`, +559/-87): Hydra/OmegaConf-driven config surface and pipeline-ready entry points.
- **Pipeline wiring** (`analytics/pipeline_v14_enhanced.py`, +68/-6): equity distribution integrated into the v14 enhanced pipeline.
- **CLI artifact exposure** (`run_full_pipeline_v14.py`, +26/-84): equity distribution result exposed through the full-pipeline CLI.
- **Production API re-exports** (`finance/equity/__init__.py`, +55/-32): canonical equity distribution surface re-exported.
- **Regression suite** (`tests/api/test_equity_distribution_pipeline_integration.py`, +98 new): equity distribution pipeline regression tests.
- **Runtime dependency:** `omegaconf` added to `pyproject.toml` (required by the Hydra-style config surface).

#### Changed
- **ARCH-04 alignment in `finance/equity_v14.py`** (+43/-232): `calculate_equity_performance` now returns the canonical `analytics.contracts_v14.EquityPerformance` (fields: `equity_irr`, `equity_npv`, `equity_multiple`, `metadata`). Auxiliary statistics (`moic`, `dpi`, `rvpi`, `tvpi`, `downside`, `average_coc`, `payback_period_years`) are now nested inside `metadata`. Import-safe fallback repaired. Private helper `_calculate_downside_proxy` removed (no external importers).
- **Equity compliance guard** (`tests/lint/test_equity_distribution_compliance.py`, +60/-80): narrowly relaxed to permit `__all__` metadata exports. No global-state policy changed.
- Bumped project version 14.13.0 → **14.14.0** (additive feature surface + ARCH-04 canonicalisation of `EquityPerformance` consumers).

#### Skipped (intentional)
- Sprint 18B commit `0bff333` ("derive debt timeline from tenor and CFADS") **superseded upstream**: main's PR #107 (`fde8dec`) achieves the same via a cleaner `_build_cfads_timeline()` helper extraction in `finance/debt_v14.py`. The feature branch's `finance/debt_v14.py` is byte-identical to main.

#### Disclosures
- **Pre-existing latent break — NOT introduced by this PR:** `analytics/casper/casper_payload.py` (lines 185-186) reads legacy `EquityPerformance` attributes (`.downside`, `.moic`, `.dpi`, `.rvpi`, `.tvpi`, `.average_coc`, `.payback_period_years`) that no longer exist on the canonical shape. The file is already broken on `main` (IndentationError at line 71, documented in `tests/legacy_v14/README.md`); CASPER tests are already quarantined. Follow-up issue to be filed for a separate sprint.
- **`EquityPerformance` shape change is a soft public-API shift** for any external caller reading `.moic/.dpi/.rvpi/.tvpi/.downside` top-level — those values now live under `metadata`. No in-repo callers affected.

#### Sprint 18B Provenance
- All 9 sprint-18b commits accounted for: **8 cherry-picked** (each with `-x` provenance recorded), **1 skipped** (subsumed upstream — see above).
- Net diff vs main: **+951 / -523 across 10 files** (8 code/test files + `VERSION`, `pyproject.toml`, `CHANGELOG.md`).
- Cherry-pick order (new → old SHA): `9aa3d1c←d725187`, `4220861←94bd03d`, `daf7501←995eea1`, `b82f023←bbd0c8d`, `1bba038←25f93e8`, `fc465b0←c37db4e`, `d98243f←55ce7eb`, `2bd40dc←ab6033c`.
- Read-only audit and disclosures retained as workspace-only artefacts (`SPRINT_18B_DOLPHIN_AUDIT.md`, `SPRINT_18B_DOLPHIN_DISCLOSURES.md`).

#### Compliance
- GWTF v3.0 R23/R25 (feature branch + PR + CI gate; zero direct-to-main commits — surgical cherry-picks only)
- ARCH-04 (single canonical contract surface in `contracts_v14` — equity_v14 now consumes canonical `EquityPerformance`)
- TYPE-01 (mypy --strict — verified via CI on Draft PR)
- TEST-01/R11 (9 canonical v14 tests green; new equity distribution regression suite added)
- FIN-01/02 (additive changes only; IRR/DSCR/NPV pins unchanged — sprint 18B is equity-distribution work, not core math)
- DOC-02 (this CHANGELOG entry + VERSION bump in same PR)
- MRM-02 (junit artefacts retained via standard CI)

## v14.13.0 - 2026-05-26

### Sprint 18C — ARCH-04 SensitivitySuite Unification

#### Added
- `SensitivitySuite` audit fields: `base_kpis`, `scenario_name`, `analysis_timestamp` (all optional, backward compatible)
- Parked-tests observability workflow (`.github/workflows/parked-tests-observability.yml`) — non-blocking junit-xml + html artefact pipeline for the test surface outside the canonical v14 nine; 30-day retention; runs on push/PR/manual/daily 07:00 UTC
- Pin test `test_sensitivity_suite_audit_fields_are_optional_and_serializable` in `tests/contracts/`

#### Changed
- Bumped project version from 14.12.2 → **14.13.0** (additive contract surface change)
- Aligned `pyproject.toml` version (was 14.0.1) with `VERSION` file

#### Removed
- **Phase 3 dead-code island** (1,423 lines): `analytics/contracts/_phase_3_sensitivity.py`, `analytics/contracts/_phase_3_sensitivity_loaders.py`, `analytics/contracts/_phase_3_visualization.py` — zero external importers; closed self-referential island
- **Definition C stubs** in `finance/contracts.py`: `SensitivitySuite` and `MultiMetricSensitivitySuite` (54 lines) — zero external importers
- Dead Phase 3 integration test `tests/integration/test_phase3_sensitivity_contracts.py` (419 lines, 24 funcs, 0% coverage)

#### Fixed
- `tests/_quarantine/test_sensitivity_v14_all.py` — imported `SensitivityRequest` from canonical `analytics.contracts_v14` (the `analytics.sensitivity_v14` shim does not re-export it)

#### Architecture (ARCH-04)
- **Three-way SensitivitySuite contention resolved.** The codebase now has a single canonical class at `analytics/contracts_v14.py:209`. Definitions B (`analytics/contracts/_phase_3_sensitivity.py`) and C (`finance/contracts.py`) deleted. Closes #52.
- Parked-tests observability drift inventory tracked in #115 (7 fronts catalogued).
- Sprint 18C follow-ups:
  - #117 — PR-10 follow-up: v14 SensitivityRunner end-to-end test
  - #118 — ARCH-04 follow-up: retire `analytics.contracts_v14_compat.MultiMetricSensitivitySuite` stub (Sprint 19 candidate)

#### Observability needle (parked-tests, pre→post)
| Metric | Main baseline | After PR #116 | Δ |
|---|---|---|---|
| Collected | 155 | 154 | −1 (Phase 3 test deleted) |
| Passed | 37 | 37 | 0 |
| Failed | 109 | 109 | 0 |
| Errors | 6 | 5 | −1 (TaxShockLibrary ImportError gone) |
| Skipped | 3 | 3 | 0 |
| `base_kpis` TypeError class | many | **0** | extinguished |
| `TaxShockLibrary` ImportError class | present | **0** | extinguished |
| `SensitivityRequest` ImportError class | masked | **0** | exposed & fixed |
| `_phase_3_sensitivity` references | present | **0** | extinguished |
| `finance.contracts.SensitivitySuite` references | present | **0** | extinguished |

#### Compliance
- GWTF v3.0 R23/R25 (feature branch + PR + CI gate; zero direct-to-main commits)
- ARCH-04 (single canonical contract surface in `contracts_v14`)
- TYPE-01 (mypy --strict clean)
- TEST-01/R11 (9 canonical v14 tests green; pin tests added)
- FIN-01/02 (additive changes only; IRR/DSCR/NPV pins unchanged)
- DOC-02 (this CHANGELOG entry + VERSION bump in same PR)
- MRM-02 (junit artefacts retained; `scenario_name` + `analysis_timestamp` now in audit trail)



## v0.3.1 - 2025-12-11

- Sprint 10 – evaluation_v14 + Monte Carlo gateway hardened (CASPER & tail-risk green)



## v14.2.1 - 2025-12-11

- Fix Sprint 9 CASPER tail-risk integration

- Add scenario_config_path parameter to fake_run_monte_carlo_analysis
- Remove invalid success_rate constructor argument
- Add raw_results with Monte Carlo samples for tail-risk analysis
- Fix Monte Carlo config path in test_casper_v14_smoke_iteration1
- All CASPER tail-risk tests now passing (335/345 total)
- Coverage: 66.51% (above 55% threshold)



## v0.3.x - 2025-12-10

- Sprint 9 – CASPER v1 contract freeze + sensitivity_v14.run façade



## v0.3.1 - 2025-12-10

- Sprint 9 – CASPER tail-risk wiring (v14 MC snapshots + payload)



## v0.3.0 - 2025-12-09

- Sprint 9: Complete Integration Analysis & Design (CASPER/GWTF Compliant)



## v0.3.x - 2025-12-08

- Sprint 9 – v14 Monte Carlo front door + regression guard



## v0.3.0 - 2025-12-07

- Sprint 8 – v14 lender pipeline hardened (tests green, coverage 59.82%)



## v0.3.0 - 2025-12-05

- feat: add PySAM sandbox module (isolated, optional, validation-first)

- analytics/pysam_sandbox: Optional PySAM wrapper (mypy+ruff clean)
- scripts/validate_pysam_offline.py: Validation script (<5% deviation gate)
- Uses importlib.util.find_spec for PySAM availability (ruff-compliant)
- Compliance: ARCH-01, TYPE-01, FIN-01, FIN-02, R10, R17

Pre-commit: black/ruff/isort auto-formatted 36 files
Status: Day 1 complete - ready for Day 2-3 validation phase



## v0.3.0 - 2025-12-05

- feat: add PySAM sandbox module (isolated, optional, validation-first)

- analytics/pysam_sandbox: Optional PySAM wrapper (mypy+ruff clean)
- scripts/validate_pysam_offline.py: Validation script (<5% deviation gate)
- Uses importlib.util.find_spec for PySAM availability (ruff-compliant)
- Compliance: ARCH-01, TYPE-01, FIN-01, FIN-02, R10, R17

Status: Day 1 complete - ready for Day 2-3 validation phase



## v2.6.0 - 2025-12-04

- Sprint 8 - IRR ring-fence + v14 sensitivity API (mypy-clean core)



## v2.5.2 - 2025-12-04

- Sprint 8 – v14 equity + cashflow contracts + run_full_pipeline_v14 wiring



## v2.5.0 - 2025-12-04

- Sprint 7 – v14 pipeline + sensitivity + metrics typing



## v0.2.3 - 2025-11-26

- v14 pipeline surface frozen; CLI shim wired



## v0.2.3.1 - 2025-11-24

- docs: Add Thread Migration Package suite for seamless AI context restoration



## v1.0.0 - 2025-11-24

- docs: Add comprehensive Thread Migration Package



## v0.2.3.1 - 2025-11-24

- docs: Add Thread Migration Package suite for seamless AI context restoration



## v0.2.3 - 2025-11-23

- ScenarioAnalytics batch + Excel export helpers hardening



## v0.2.2 - 2025-11-23

- IRR engine hardening + v14 KPI refactor (project NPV/IRR, DSCR sanitiser)



## v0.2.2 - 2025-11-22

- v14 cashflow & metrics mypy-clean spine



## v0.2.2 - 2025-11-22

- Promote v14 finance modules + schema guard for bad_missing_tax



## v0.2.8 - 2025-11-22

- Document v14 analytics, architecture, and executive workbook



## v0.2.6 - 2025-11-22

- Top-up coverage with finance.utils tests



## v0.2.6 - 2025-11-21

- Docs: add v14 dev workflow



## v0.2.6 - 2025-11-21

- Docs: analytics + architecture + executive workbook



## v0.2.5 - 2025-11-21

- Lock FX schema to structured mapping + scenario guard tests



## v0.2.5 - 2025-11-21

- Tighten v14 coverage gates; CI + local green



## v0.2.5 - 2025-11-21

- CI v14chat green; v14 stack stabilized



## v0.2.4 - 2025-11-21

- CI v14chat: add .venv reset step



## v0.2.3 - 2025-11-21

- Wire CI v14chat workflow



## v0.2.2 - 2025-11-21

- Fix regression_smoke date for macOS; v14-only smoke



## v0.2.1 - 2025-11-21

- Analytics exports + ScenarioAnalytics DF unit tests



## v0.2.1 - 2025-11-21

- v14 CI baseline – upstream auto




## [0.1.6] – 2025-11-20

### Added
- ExcelExporter: new `add_dataframe_sheet`, `add_conditional_formatting`, and
  `add_chart_image` helpers for richer, board-pack-friendly workbooks.
- Board-focused export: `export_summary_and_timeseries` now writes Summary/Timeseries
  plus optional DSCR/IRR views and auto-fits all sheets.
- ChartExporter: PNG chart helpers for DSCR time series and IRR histograms, safe to
  call in CLI/CI environments (no Excel dependency).
- ChartGenerator: lightweight KPI/NPV/DSCR/debt chart generator for Monte Carlo and
  sensitivity runs, returning file paths for downstream use.

### Fixed
- Tightened FX configuration validation in `scenario_loader`: scalar `fx` is now
  rejected with a clear error, enforcing the structured `fx` mapping policy in v14
  configs.
- Expanded export/analytics tests, raising coverage over the analytics and helper
  modules while keeping CLI and pipeline smokes green.

- TBD

## v0.2.0 - 2025-11-21
- v14 CI baseline

## [1.0.0] - Initial public baseline
- CI: matrix (Ubuntu/Windows/macOS) + Python 3.10–3.12, workflow_dispatch, nightly, concurrency guard
- Pre-commit: black/flake8/isort/mypy + hygiene hooks
- Strict configs: .flake8, mypy.ini, pytest.ini (coverage ≥90% gate)
- Scenario runner: YAML → JSONL/CSV, multi-path `--scenarios`
- CLI: modes mapped (baseline/sensitivity/optimize/report/scenarios/api) + finance handlers + EPC
- Schema/docs: EPC parameters (ranges + units) in `schema.py`/`schema.md`
- Packaging: `python -m build`, smoke-install, artifact upload with versioned names
- Security/hygiene: CODEOWNERS, SECURITY.md, CONTRIBUTING.md
