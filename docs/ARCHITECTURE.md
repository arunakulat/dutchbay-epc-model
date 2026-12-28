# DutchBay EPC Model — Architecture (Authoritative Reference)

The DutchBay EPC Model is an institutional **multi-location, multi-technology (onshore wind,
solar PV, utility-scale BESS, mini-hydro, and EPC construction), multi-country** project-finance
and technical-analytics platform built on the hardened `v14` execution contracts. Pluggable tax
regimes (`config/tax_regimes/`) and jurisdiction-pack resolution (`analytics/jurisdiction_packs/`)
provide the extensible multi-country architecture, while committed scenario bindings in
`conf/jurisdiction_packs/` (`lk/1.0.0.yaml`) and `scenarios/*.yaml` currently cover Sri Lanka
(`LK`) only; all remaining South Asian country packs are planned within two weeks, followed by
gradual global expansion, and the platform is actively seeking VC partners to accelerate
international reach.

> This is the **single authoritative description** of how the model runs.
> Point-in-time sprint retrospectives, handovers, audits, and implementation-status
> reports have been moved to [`docs/archive/`](archive/) — treat them as historical,
> not current. For the planned web-service productization see
> [`docs/WEB_SERVICE_ROADMAP.md`](WEB_SERVICE_ROADMAP.md).

---

## Canonical execution map

```
run_full_pipeline_v14.py            (Hydra CLI; conf/run_full_pipeline_v14.yaml)
   │   wind integration OFF by default (opt in via wind_assessment_json / wind_auto_orchestrate)
   ▼
analytics.pipeline_v14_enhanced.run_v14_pipeline   ← THE canonical pipeline
   (an alias of run_v14_pipeline_enhanced)
```

**`analytics/pipeline_v14_enhanced.py` is the canonical orchestrator** (it exposes
`run_v14_pipeline` as an alias of `run_v14_pipeline_enhanced`). The legacy wind-only
`analytics/pipeline_v14.py` was retired in #456: the engine was routed off it in #286,
and its two remaining script consumers (`scripts/export_to_excel.py`,
`scripts/legacy_runners/run_complete_analysis_fixed.py`, itself retired in #1424) were already reading the
enhanced finance contract (`annual_rows` / `debt_result` / `kpis`), so they were folded
onto `pipeline_v14_enhanced` and the legacy module was deleted.

For sensitivity / Monte-Carlo / programmatic / API callers, the canonical
gateway is **`analytics.evaluate_scenario.evaluate_with_overrides(base_config_path,
overrides, *, validation_mode, validation_modules)`** (and
`analytics.evaluation_v14.evaluate_with_overrides(config_path, overrides, …)`),
which run the same engine on an in-memory config + dotted-key overrides without
file-level re-validation. On a frozen `aep_summary` a full run is ~0.05s.

**Scenario validation cannot be switched off from outside (#2680).** `POST /run-pipeline`
and `app.services.pipeline_service` accept only `validation_mode="strict"`, and no route in
`api/` or `app/` offers another. `analytics.evaluate_scenario.evaluate_with_overrides` returns
bare KPIs and `app.reports.tech_comparison_emit` returns report rows. Neither could show that
a run was not validated, so neither has a weaker mode. The remaining weaker uses are internal:

| Where | Who can reach it | How the output is marked |
|---|---|---|
| `run_full_pipeline_v14.py` with `validation_mode=off` | An operator on the command line | `validation_mode: off` in the result and its run manifest |
| `run_v14_pipeline(validation_mode="off")` and `analytics.pipeline_analytics_v14`, which returns the same result | Python callers; the default is `strict` | The same two fields on the result |
| `analytics.evaluation_v14.evaluate_with_casper_tail_risk` and `analytics.casper.casper_v14` | Python callers; the default is `strict` | `validation_mode: off` on the scenario in the result and in the CASPER payload |
| `run_scenario_analytics_v14.py` with `strict=false` | An operator on the command line | `validation_mode: off` in the run manifest, although the schema check still runs |

**`run_scenario_analytics_v14.py` is a deliberately LIGHTER batch-comparison path, NOT
the canonical engine** (PIPE-1, #472). It runs each discovered scenario through
`ScenarioAnalytics._run_single` (`build_annual_rows` + `apply_debt_layer` +
`calculate_scenario_kpis` with `wacc_is_real=False`) to produce fast, comparable
snapshots. It intentionally omits the canonical pipeline's build-up WACC (it uses the
scenario's configured/global default discount — informational WACC only), two-pass
interest tax shield, equity-distribution waterfall, FX integration, and the full
`contracts_v14.ScenarioResult` surface. For a single scenario's authoritative
lender-grade economics use `run_full_pipeline_v14.py`; use the batch CLI to rank/compare
a directory of scenarios. (Converging the two engines would change the batch's
discount-rate semantics and KPI surface — a deliberate, KPI-moving decision, not done
here.)

---

## Package import graph (generated)

The following diagram is **derived from the actual import graph**, not drawn by hand:
`scripts/gen_architecture_diagram.py` walks every first-party source package, parses
each module with `ast`, and draws an edge `A --> B` whenever a module in package `A`
imports package `B`. Regenerate it with `python scripts/gen_architecture_diagram.py`;
`--check` fails CI if it drifts (`tests/docs/test_architecture_diagram.py`), so the
picture cannot fall out of sync with the code the way a hand-maintained diagram would.

Assumptions and limitations: nodes are top-level importable packages only (module- and
function-level structure is out of scope); relative (intra-package) imports are not
drawn; tooling, tests, examples, and vendored directories are excluded. The canonical
artifact is [`architecture_import_graph.mmd`](architecture_import_graph.mmd); the block
below mirrors it. A cycle in the graph (e.g. `analytics` and `finance` importing each
other at package granularity) reflects call-site lazy imports, not an import-time cycle.

<!-- BEGIN-GENERATED-IMPORT-GRAPH -->
```mermaid
%% AUTO-GENERATED by scripts/gen_architecture_diagram.py — do not edit by hand.
%% Regenerate with: python scripts/gen_architecture_diagram.py
%% Each edge A --> B means a module in package A imports package B.
flowchart LR
    analysis_tools[analysis_tools]
    analytics[analytics]
    api[api]
    app[app]
    finance[finance]
    hydro_resource[hydro_resource]
    solar_resource[solar_resource]
    wind_resource[wind_resource]
    analysis_tools --> analytics
    analytics --> app
    analytics --> finance
    analytics --> hydro_resource
    analytics --> solar_resource
    analytics --> wind_resource
    api --> analytics
    api --> app
    api --> finance
    app --> analytics
    app --> api
    app --> finance
    app --> solar_resource
    app --> wind_resource
    finance --> analytics
    hydro_resource --> analytics
    hydro_resource --> finance
    solar_resource --> analytics
    solar_resource --> finance
    wind_resource --> analytics
    wind_resource --> finance
```
<!-- END-GENERATED-IMPORT-GRAPH -->

---

## Pipeline sequence (`run_v14_pipeline_enhanced`)

```
0. Config normalization        analytics.scenario_loader.load_scenario_config()   [LOAD-TIME ONLY — file-path configs]
1. Pre-flight validation       analytics.schema_guard.validate_config_for_v14()   (strict by default)
2. Cashflow engine (lazy)      finance.cashflow_v14.build_annual_rows()           (+ cashflow_v14_tax)
3. Debt planning               finance.debt_v14.plan_debt()                       (DSCR + bridge-period alignment)
4. WACC / discount resolution  finance.wacc_v14.compute_build_up_wacc() | compute_wacc_from_config()  (build_up vs capm; may drive the discount rate)
5. KPI calculation             analytics.core.metrics.calculate_scenario_kpis()
6. Equity distribution (lazy)  finance.equity_distribution_v14_hydra.calculate_equity_distribution_from_pipeline()
7. Result assembly             ScenarioResult dataclass → dict
```

Steps 2 and 6 use **lazy imports** (deliberate — to break an import-load cycle;
see #294/#298). Strict schema-spec registration is deterministic via
`schema_guard._MODULE_IMPORTS` mapping each logical module to **all** its
registering modules (#301).

> **Load-time vs every-run (#445 / PIPE-8):** step 0 and the load-time integrity
> guards it triggers — the FX spot cross-assert, AEP reconciliation/provenance, and
> the evidence / development-readiness registers — run **only for file-path configs**
> via `scenario_loader`. In-memory `Mapping` configs (the Monte-Carlo, sensitivity,
> and API-inline paths) **skip** them and call `run_v14_pipeline` directly, so a
> derived/inline run does not re-assert those guards. Step 4 resolves `build_up`
> vs `capm` WACC and (when `drives_discount_rate`) sets the discount rate.

### Result contract (top-level keys)

`status`, `scenario_result` (full `ScenarioResult`), `kpis` (flat:
`project_irr`, `equity_irr`, `min_dscr`, `avg_dscr`, `llcr`, `plcr`,
`project_npv`, …), `annual_rows`, `debt_result`, `equity_distribution`,
`metrics` (`PipelineMetrics` timings), `run_manifest` (config hash, engine
version, commit — ICAEW-style reproducibility).

---

## Wind → finance integration (narrow, frozen-export contract)

The finance pipeline **never** calls Copernicus/ERA5 directly. The wind producer
is a separate Hydra CLI; its output is frozen to JSON and bridged through a
schema-validated adapter:

```
wind producer (scripts/run_wind_analysis_v14.py, wind_resource.WindPipeline)
   ↓ produces   wind_export_P75.json
wind_resource/cashflow_adapter.py   (WindCashflowExport — Pydantic v2 contract, drift-checked)
   ↓ patches    the scenario's resource.wind block (temp YAML; original never mutated)
finance consumer (run_full_pipeline_v14.py)
```

The `resource.wind` handoff block: `ws150_mean_ms`, `ws150_std_ms`,
`capacity_factor`, `aep_gwh`, `source_id`, `source_type`. This decouples evolving
wind analytics from the cashflow engine and gives lender-grade reproducibility.

---

## Fully-integrated core modules

| Module | Role |
|---|---|
| `analytics/pipeline_v14_enhanced.py` | canonical orchestrator (`run_v14_pipeline`) |
| `analytics/evaluate_scenario.py`, `analytics/evaluation_v14.py` | override gateways |
| `analytics/contracts_v14.py` | frozen dataclasses w/ a Pydantic-compatible `model_dump()` facade (`ScenarioResult`, `WaccResult`, …); no field-level validation |
| `analytics/scenario_loader.py` | config load + light normalization (authored-AEP reconciliation) |
| `analytics/schema_guard.py` | pre-flight validation (strict) |
| `analytics/core/metrics.py` | `calculate_scenario_kpis()` |
| `analytics/fx/*` | FX overlay (`fx_builder`, `fx_integration`, `fx_contracts`, `fx_fetch`) |
| `finance/cashflow_v14.py` (+ `_tax`, `_params`, `_fx`, `_production`) | cashflow engine |
| `finance/debt_v14.py` | debt structuring, DSCR sculpt |
| `finance/wacc_v14.py` | WACC |
| `finance/equity_distribution_v14_hydra.py`, `finance/equity_v14.py` | equity waterfall / returns |
| `finance/irr.py` | IRR/NPV/MIRR (the canonical numerics) |
| `wind_resource/cashflow_adapter.py` | wind→finance bridge |

---

## AEP analytics cluster — status after #1615

A whole-codebase audit (2026-06-22) found a body of wind-AEP analytics that was
implemented and green-tested but **reachable from no live entrypoint**
(`run_full_pipeline_v14.py`, `run_scenario_analytics_v14.py`,
`scripts/run_wind_analysis_v14.py`, `api/`, `app/`). #1551 deprecated it and froze its
boundary, and #1615 then wired, re-homed or retired each module. One fact still holds:
the financed cashflow ingests a **pre-computed AEP from the scenario YAML** through
`wind_resource/cashflow_adapter.py`, which imports **zero** analytics-AEP modules (the
frozen-export contract above). Nothing in this cluster is on the finance path.

### Module status

| Module | Status | Role |
|---|---|---|
| `analytics/wind/losses_model.py` | **LIVE** | IEC loss taxonomy; reached via `wind_resource/bankable_aep.py` on the live WindPipeline |
| `analytics/loader/aep_loader.py` | **LIVE** (provenance) | AEP-provenance guard (`APPROVED_SOURCES`); the lender control of [`AEP_PROVENANCE.md`](AEP_PROVENANCE.md), wired into the financed run via `analytics/aep_provenance.py` (scenario load, API boundary and service seam). The summary-loading / MC helpers in the module remain off-path. |
| `analytics/wind/wind_interface_schema.py`, `era5_interface_schema.py` | **LIVE** (validation) | GIS→EPC and ERA5 schemas ([`WIND_INTERFACE_SCHEMA.md`](WIND_INTERFACE_SCHEMA.md)). `analytics/schema_guard.py` adds the `'wind'` / `'era5'` modules itself whenever a scenario declares `resource.wind` / `resource.era5`, so every live run validates them although callers pass only `['cashflow','debt']`. Pinned by `tests/analytics/test_interface_schemas_live_validation_1615.py` (#2281), so they cannot fall dormant again. |
| `analytics/capital_risk_layer_v14.py` | **LIVE** (report) | builds the `CapitalRiskReport` from a canonical Monte Carlo result for the lender report (`app/reports/capital_risk_emit.py`, `report_model.py`, `report_orchestration.py`); it no longer imports `mc_aep_weibull` |
| `analytics/wind/aep_summary_builder.py` | **deleted** (#2069) | the AEP summary builder moved to `wind_resource/aep_summary.py` under #1615 (LIVE, used by crossval, ARCO and the report wind rose); the old re-export shim was then deleted, and `tests/lint/test_aep_analytics_cluster_boundary.py` asserts the file is absent |
| `analytics/wind/mc_aep_weibull.py` | report only | Monte-Carlo AEP from ECMWF-derived Weibull; since #1615 step B it feeds the lender report's labelled wind-resource sensitivity through `app/reports/aep_resource_sensitivity.py`, and nothing else on the live path |
| `analytics/wind/aep_tornado.py` | report only | wind/shear/losses/power-curve AEP sensitivities, shown in the lender report's labelled wind-resource sensitivity through `app/reports/aep_resource_sensitivity.py` since #1615 step B; its Weibull integral `gross_aep_farm_gwh` moved to `wind_resource/aep_integral.py` (LIVE) under #1615 and is re-exported here |
| `analytics/wind/pipeline_aep_v14.py` | **retired** (#1615 Phase 1) | the parallel AEP pipeline, its coverage test and its `analytics.wind` re-exports were deleted; it had no callers |
| `analytics/simulation/monte_carlo_aep.py` | **retired** (#1615 Phase 1) | the MC-AEP driver and its `analytics/wind/wind_integration.py` wrappers (`run_aep_monte_carlo`, `compute_aep_p_values`, the `monte_carlo_config` mode) were deleted; no live entrypoint called them |

The **live** wind producer remains `wind_resource/` (`WindPipeline` → `energy_calculator`
→ `bankable_aep` → `losses_model`), which is what makes the frozen export.

**Material gap, closed:** the **AEP-provenance guard** and the **wind-interface schema**
were lender-grade integrity controls **enforced only in tests** (see
[`WIND_AEP_CHAIN_OF_CUSTODY.md`](WIND_AEP_CHAIN_OF_CUSTODY.md)). Both now run on live
paths:

- **Provenance** (2026-06-23): `analytics/aep_provenance.py` folds
  `aep_loader.validate_config_aep_provenance` into the financed path at all three live
  entrypoints: scenario load (`analytics/scenario_loader.py`), the API boundary
  (`api/pipeline_api.py`), and the service seam (`app/services/pipeline_service.py`,
  which passes an in-memory dict that bypasses the load-time guard). It is config-driven
  via `defaults.aep_provenance` and a no-op when a scenario declares no
  `resource.power_curve.source_id`, so a real run refuses an unapproved or placeholder
  turbine-curve source. The sibling `aep_reconciliation` guard is wired at the same seam.
- **Interface schemas**: auto-enforced by `schema_guard` as described in the table,
  and pinned by a live-validation test since #2281.

The modules still in the cluster stay deprecated under
[`AEP_ANALYTICS_CLUSTER_DEPRECATION_DECISION.md`](AEP_ANALYTICS_CLUSTER_DEPRECATION_DECISION.md)
(Issue #1551), with `wind_resource/` affirmed as the single canonical wind AEP producer
and boundary-frozen via `tests/lint/test_aep_analytics_cluster_boundary.py`.

### Multi-tech generation view (live since #1615)

This was the "orphaned multi-tech generation scaffold". The owner chose on 10 Dec 2026
to finish it rather than archive it (#1615), and it is now on the live run.

- **Contracts.** `analytics/contracts_v14.py` holds `GenerationProfile`,
  `MultiTechGenerationResult` and `TechnologyBreakdown`. The field-distinct duplicate
  `TechnologyBreakdown` in `finance/contracts.py` was removed in #299, so there is one.
- **Producers.** Wind AEP comes from `wind_resource/` through the frozen export above.
  Solar AEP comes from `solar_resource/` (`pv_producer`, pvlib behind the optional
  `[solar]` extra), frozen into the scenario by `solar_resource/cashflow_adapter.py`
  and applied at the service seam (`app/services/pipeline_service.py`). Finance reads
  the frozen numbers and never imports either engine.
- **Aggregator.** `analytics/portfolio/generation_aggregator.py`
  (`build_multi_tech_from_run`) builds the view from the run's real KPIs and scenario.
  It discovers generation technologies through `finance.tech_types`, so storage is
  excluded and a third technology is not dropped. It splits the run's combined CFADS by
  operating margin (ARCH-2) only when all of these hold: at least two technologies
  declare an AEP, the project LKR/kWh tariff resolves, `fx.start_lkr_per_usd` resolves to a
  positive value, every technology's margin is finite and non-negative, and the margins
  sum to more than zero. Revenue uses the single project tariff, never a per-technology
  tariff, and per-technology opex defaults to zero. If any condition fails (for example
  one negative margin in a three-technology hybrid, or all margins zero), the whole view
  splits by AEP share. The split is an exact partition, so the view is
  KPI-neutral.
- **Per-technology detail.** Each profile carries availability and a loss stack
  (`losses_breakdown`, #2296), plus `aep_source` (the scenario key that supplied its
  AEP) and `cfads_basis` (`operating_margin` or `aep_share`) (#2298).
- **Consumers.** `analytics/evaluation_v14.py` attaches the view to the CASPER payload
  (`generation`, `technology_breakdown`). `app/reports/report_model.py` renders a
  hybrid's multi-tech block (ARCH-4) beside the cost/return work-breakdown
  (`analytics/portfolio/tech_wbs.py`, ARCH-3). `tech_wbs.py`, `report_model.py` and
  `analytics/portfolio/multi_tech_tornado.py` reuse the same technology discovery
  (`discover_generation_technologies`). `analytics/portfolio/poi_curtailment.py` does not:
  it reads `generation.technologies.<tech>.hourly_profile_mw` directly.

---

## Governance & quality posture

- **GWTF**: branch → PR → green CI → self-merge; never commit to `main`.
- **CESSPIT / CCCDIR / CASPER**: config-first (no hardcoded constants), always-strict
  validation (no `strict=False` bypass in production), clean typed interfaces,
  graceful optional-dep failure.
- **Test coverage**: the seven engine/service packages (`analytics`, `finance`,
  `wind_resource`, `api`, `app`, `solar_resource`, `hydro_resource`) are gated at ≥95% via
  `--cov-fail-under=95` in CI and `make test`. See `.coveragerc`, `Makefile`, and
  `docs/MODULE_COVERAGE_MAP.md` (`#439`, `#2918`, `#2966`) for the exact scope and exclusions.
- **Auditability**: every run is stamped with a `run_manifest` (config hash,
  engine version, commit).

---

## Where things live

- **Current docs**: this file, `README.md`, `QUICK_START.md`, `CHANGELOG.md`,
  `RELEASING.md`, `SECURITY.md`, `schema.md`.
- **Historical** (point-in-time, superseded): [`docs/archive/`](archive/).
- **Productization plan**: [`docs/WEB_SERVICE_ROADMAP.md`](WEB_SERVICE_ROADMAP.md).
