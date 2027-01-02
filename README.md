# DutchBay EPC Model

[![Test Suite](https://github.com/arunakulat/dutchbay-epc-model/actions/workflows/test-suite.yml/badge.svg)](https://github.com/arunakulat/dutchbay-epc-model/actions/workflows/test-suite.yml)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)

A **multi-location, multi-technology, multi-country** renewable energy project-finance,
resource-engineering, and bankability modelling platform. The engine supports utility-scale
**onshore wind, solar PV, standalone and hybrid battery energy storage systems (BESS),
run-of-river / pondage mini-hydro, and EPC construction** portfolios across distinct project
geographies and special-purpose vehicles.

Every run takes its project facts strictly from a scenario YAML or JSON specification—no single
project or site serves as a hidden baseline for another. Installed capacity, technology mix,
resource profile, tariff structure, capital cost, debt terms, and jurisdiction binding live in
the chosen scenario file. The platform computes a full annual and intra-year cashflow waterfall,
sizes multi-tranche debt against DSCR covenants, resolves jurisdiction-bound statutory tax and
optional OECD Pillar Two overlays, executes seeded Monte Carlo and global sensitivity analysis,
orchestrates frozen resource-to-finance and advisory grid/GIS pipelines, and emits reproducible
JSON, CSV, Excel (executive and 3-sheet DFI), HTML, and DBPL-01/DBPL-02 PDF deliverables.

## Country-pack scope, roadmap & VC partner callout

> [!IMPORTANT]
> **Current Jurisdiction Coverage, Near-Term Roadmap & Venture Capital Partnership**
>
> - **Current live scenario binding (`LK` only):** Today, **only the Sri Lanka (`LK`) scenario-bound jurisdiction pack ([`conf/jurisdiction_packs/lk/1.0.0.yaml`](conf/jurisdiction_packs/lk/1.0.0.yaml))** is available for live scenario direct-tax resolution via `analytics/jurisdiction_packs/` (`conf/jurisdiction_packs/lk/1.1.0.yaml` is retained strictly as an `unsupported` research reconciliation candidate and is never bound to scenarios). Alongside live scenario binding, five pluggable exact-rational `TaxRegime` packs live under [`config/tax_regimes/`](config/tax_regimes/) covering **Sri Lanka (`LK`), Gulf Cooperation Council (`GCC`), Latin America (`LATAM`), United Kingdom / European Union ATAD (`UK_EU`), and United States IRC / IRA (`US`)** for standalone tax-schedule evaluation (`scripts/run_tax_regime_hydra.py`) and bankability-pack overlays.
> - **Two-week South Asia expansion:** **We plan to add all South Asian country packs within the next two weeks**, followed by gradual expansion to additional country packs globally.
> - **VC partner callout:** **We are actively looking for VC partners** to accelerate and expand this international multi-country reach across emerging and developed renewable-infrastructure markets.

## Screening status & active reliance holds

Outputs from `main`—and from the `v16.3.0` (`v16.x`) product line—are screening material. They are
**not** cleared for Board, lender, credit-committee, or external transaction circulation.

- **Published release baseline & `HOLD_UNION`:** The latest **published release** on GitHub prior
  to the `v16.x` (`VERSION` `16.3.0`) release line is `v15.6.1` (4 October 2026). Issue
  [#1110](https://github.com/arunakulat/dutchbay-epc-model/issues/1110) and the `v15.6.1`
  reliance boundary (`analytics.run_identity.HOLD_UNION == ("#1110", "v15.6.1")`) keep the Board
  and lender circulation `HOLD` in force across `main` (see also the additive software/math
  sub-gate retirement overlay at
  [`docs/governance/software_math_subgate_retirement_2027_01_02.md`](docs/governance/software_math_subgate_retirement_2027_01_02.md),
  which lifts zero programme holds).
- **Surviving deal, evidence, and qualification holds:** Active holds remain candidly preserved in
  full: **`#1110`**, **`v15.6.1`**, **`HOLD-79-80`** (unauthenticated lender term-sheet / tariff
  inputs), **`TEST-02 NOT_READY`** (`MANDATORY_HOLD_GATES = ("HOLD-79-80", "HOLD-1110", "TEST-02")`
  in [`docs/governance/p01_completion_guard.md`](docs/governance/p01_completion_guard.md)),
  **`#924`** (CFADS completeness and feasibility qualification, tracked via `#1991`), and
  **Met Mast `617725`** (raw 10-minute observations not admitted).
- **Lifted hold (`F-5`):** The owner lifted the `F-5` hold by directive on 21 December 2026
  (`#2541#issuecomment-7913946984`). That lift does not clear `#1110`, `v15.6.1`, `HOLD-79-80`,
  `TEST-02 NOT_READY`, `#924`, Met Mast `617725`, or any other surviving hold, and no quarterly
  CFADS or intra-year DSCR figure carries covenant reliance while the surviving holds stand.
- **No implied release authority:** A successful local run, a green continuous-integration check,
  or a merged pull request confers engineering delivery status only—never reliance, audit, Board,
  or lender release authority.

## Quick start

```bash
git clone https://github.com/arunakulat/dutchbay-epc-model.git
cd dutchbay-epc-model

# 1) Persistent local governed Python 3.12 environment (recommended):
export DUTCHBAY_VENV=/absolute/path/to/Dutchbay_EPC_Model/.venv
make setup                           # creates or validates the selected Python 3.12 venv
source scripts/venv_up.sh            # activates it and binds imports to this checkout

# Portable fallback: on an unconfigured developer host or ephemeral CI/container host,
# leave DUTCHBAY_VENV unset; `make setup && source scripts/venv_up.sh` provisions and
# activates an isolated checkout-local `.venv`.

# 2) Run multi-location, multi-technology scenarios through the canonical Hydra CLI
#    (key=value overrides, never --flags; emit_all=true and write_artifacts=true by default):
python run_full_pipeline_v14.py config=scenarios/dutchbay_lendercase_2025Q4.yaml
python run_full_pipeline_v14.py config=scenarios/mullikulam_2x50mw_mannar.yaml emit_all=false
python run_full_pipeline_v14.py config=scenarios/dutchbay_wind_bess_2026.yaml emit_all=false
python run_full_pipeline_v14.py config=scenarios/blue_whale_hybrid_lot5b_2026.yaml emit_all=false
python run_full_pipeline_v14.py config=scenarios/ceb_bess_10mw_capacity_charge.yaml emit_all=false

# 3) Seeded Monte Carlo & sensitivity tornado CLIs (scenario-neutral MC baseline in monte_carlo/default.yaml):
python -m analytics.cli.cli_monte_carlo_hydra \
  config=scenarios/dutchbay_lendercase_2025Q4.yaml n_trials=200 seed=42
python -m analytics.cli.cli_sensitivity_hydra \
  config=scenarios/dutchbay_lendercase_2025Q4.yaml output_dir=_out/sensitivity
```

See [QUICK_START.md](QUICK_START.md) for runnable workflows across CLI, Python gateway, and FastAPI
serving, and [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) for the complete contributor guide.

### AI agent task context (`THREAD-01`, `ENV-01`)

Every new local task on any supported AI coding agent or assistant host—including **OpenAI Codex,
Claude Code, Google Antigravity / Gemini, native ChatGPT, and other owner-authorized agent
hosts**—requires independently checkable association with the `DutchBay_EPC_Model` project
(`THREAD-01`, `ENV-01`). **Codex remains a supported host, not a mandatory operational dependency.**

- **Authority & session binding:** A named project or agent-authored receipt alone does not prove
  authority: verify owner appointment, unique session binding, actual host/runtime/repository
  evidence, and invalidation with fresh preflight on reset, host change, or interruption.
- **Persistent governed Python 3.12 runtime:** The durable project folder on the owner's Mac is
  `/Users/aruna/Downloads/Dutchbay_EPC_Model`, and local sessions use its persistent Python 3.12
  environment at `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv`. Set `DUTCHBAY_VENV` to that
  exact path and validate at startup with:
  ```bash
  DUTCHBAY_VENV=/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv ./check_venv.sh
  ```
- **Checkout isolation & `PYTHONPATH`:** Run Git and repository operations from the active
  checkout (`/Users/aruna/Downloads/dutchbay-epc-model`) or the task's dedicated worktree, placing
  that active checkout first on `PYTHONPATH`. Never import from another checkout, and never
  replace the persistent environment with a per-task, temporary, `.venv311`, system, or
  checkout-local environment. The portable `.venv` fallback applies only when `DUTCHBAY_VENV` is
  unset on an unconfigured developer or ephemeral CI/container host.
- **Routing & governance gateways:** Start from [AGENTS.md](AGENTS.md),
  [CLAUDE.md](CLAUDE.md), and
  [docs/governance/agent_session_routing.md](docs/governance/agent_session_routing.md), backed by
  the canonical 82-rule table in
  [go_with_the_flow_rules_v3_0_clean.csv](go_with_the_flow_rules_v3_0_clean.csv).

## Architecture overview (`v16.3.0` on `v14` contracts)

### Product version (`v16.3.0`) versus contract generation (`v14`)

[`VERSION`](VERSION) holds the **product version** of the repository (advancing from the October
`v15.6.1` published release across the **`v16.x`** (`16.3.0`) major
upgrade programme). By contrast, `v14` in identifiers such as `run_full_pipeline_v14.py`,
`run_v14_pipeline`, `evaluate_with_overrides`, and `analytics.contracts_v14` denotes the
**hardened contract and pipeline generation**, not a release number. The `v16.3.0` product runs on
the stable `v14` evaluation and contract core so manifests, downstream consumers, and audit
records remain backward-interpretable without breaking renames. See
[docs/VERSIONS_AND_ENTRYPOINTS.md](docs/VERSIONS_AND_ENTRYPOINTS.md) and
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

### What's new from `v15.6.1` through `v16.3.0`

1. **Jurisdiction Packs, Pluggable `TaxRegime` Registry & OECD Pillar Two:**
   Scenario-bound jurisdiction resolution (`analytics/jurisdiction_packs/` ->
   `conf/jurisdiction_packs/lk/1.0.0.yaml`), exact-rational `fractions.Fraction` `TaxRegime`
   protocol (`finance/tax_regime_registry.py`) with five YAML packs (`LK`, `GCC`, `LATAM`,
   `UK_EU`, `US` in `config/tax_regimes/`), and a default-off 15% OECD BEPS Pillar Two
   (GloBE / QDMTT) top-up tax overlay (`finance/pillar_two_globe.py`).
2. **Multi-Site, Multi-Technology & `hydro_resource/` Stack:**
   7-package architecture adding `hydro_resource/` (frozen-export mini-hydro physics producer and
   cashflow adapter, gated in 95% CI coverage and strict `mypy`) alongside onshore wind, solar PV,
   standalone/hybrid BESS, and EPC scenarios across Kalpitiya, Lot 5B Mutuwal, Mannar/Mullikulam,
   Kolonnawa, 16 CEB 33 kV sites, and 19 NSO 33 kV grid substations. Includes HiGHS LP/MILP BESS
   dispatch (`analytics/wind/commercial_bess_lp.py`), SimSES/BLAST-Lite physics guardrails
   (`analytics/storage_simses_adapter.py`), monthly physical-commercial reconciliation
   (`finance/bess_monthly_reconciliation.py`), shared-BESS ledgers, and SPV land-lease waterfalls.
3. **Grid Interconnection Screening (QSTS / OpenDSS / pandapower / ANDES):**
   Subprocess-isolated `pandapower` (`>=3.5,<4`) IEC 60909 short-circuit and AC load-flow/reactive
   screening, `ANDES` LVRT/HVRT/frequency ride-through, `OpenDSSDirect` chronological QSTS
   curtailment with deemed-vs-self split and BESS absorption ledgers, hybrid POC droop
   aggregation, and POC feeder evidence guards (`analytics/grid/`).
4. **DFI Workbooks, DBPL-01/DBPL-02 Print Core & 17 `emit_all` Pipeline Emitters:**
   Macro-free byte-reproducible 3-sheet DFI workbook foundation (`analytics/dfi_workbook/`),
   DBPL-01/DBPL-02 (`institutional_clean` / `diagnostic_forensic`) PDF print core
   (`app/reports/dbpl/`), 17 `emit_all`-governed pipeline emitters (`analytics/emit_selection.py`),
   14-annexure feasibility bundle emitter, 7-surface bankability pack emitter, Dolphin 3C/3D
   contract projection + quarantined LiteParse shadow checks, and DBPL-02 GIS visual plates.
5. **FastAPI `/v1`, HTMX Wizard, Redis/`arq` & Owner-Isolated `JobAuditLedger`:**
   Unified `/v1` HTTP API (`app/api/` mounting active `api/` routers), HTMX scenario wizard
   (`app/web/`), durable `arq` + Redis worker (`app/jobs/`), append-only `JobAuditLedger` with
   exclusive-`flock` size rotation and authenticated owner-isolated `GET /v1/jobs/audit` and
   `GET /v1/jobs/audit/{job_id}` endpoints, loopback RFC-8252 run-intake server, and CWE-307 rate
   limiting / compute quotas.
6. **ANN-C 15-Package WBS, Trade Finance, ACC-01..12 Accounting & Carbon Credits:**
   Full 15-package WBS contracts and fail-closed real-register ingestion lane
   (`analytics/contracts/ann_c_*.py`), advisory two-leg LC/funded trade-finance and post-COD stress
   (`finance/trade_finance*.py`), ACC-01..12 statutory/shared-infrastructure/group accounting
   schedules (`finance/lk_statutory_ledger.py`, `finance/project_accounting_*.py`), and
   jurisdiction-gated advisory carbon-credit evaluation (`analytics/carbon_credits.py`).
7. **Debt Payment Support (`T4`), Reserve Consistency (`DOM-1`), Global SA & Correlated MC:**
   Default-off `Financing_Terms.payment_support` (`finance/debt/payment_support.py`) advisory
   exposure contract distinguishing borrower-funded credit support from offtaker PPA security,
   strict pre-flight guard against silent DSRA versus `equity.min_reserve_months` divergence,
   Sobol/Morris/PAWN global sensitivity (`analytics/sensitivity/global_sa.py`), Iman-Conover /
   Gaussian-copula correlated Monte Carlo (`analytics/mc/correlation.py`), and exact-rational
   multi-currency FX hedging/calibration (`analytics/fx/`, `finance/multi_currency_ledger.py`).
8. **100% Module Coverage Map & Config-First Hygiene (`ARCH-01` & Site Literals):**
   [`docs/MODULE_COVERAGE_MAP.md`](docs/MODULE_COVERAGE_MAP.md) tracks **`0` `unreached` modules**
   across `530` mapped rows spanning all **7 packages** (`config/module_roles.yaml` catalogs `516`
   module roles across `9` pipeline stages); [`config/arch01/baseline.json`](config/arch01/baseline.json)
   has been ratcheted down to **`512` legacy numeric literals** across `182` entries (monotonically
   non-increasing); and [`tests/lint/site_literals_baseline.json`](tests/lint/site_literals_baseline.json)
   has burned down all `#2698` single-project ties to **`0`** (leaving only **`2` `#1075` frozen
   labelled synthetic-feeder placeholder files**).

### Repository layout

At commit `0fd7415a` (`3,217` tracked files), the repository is organized across **seven active
Python packages** plus configuration, scenarios, tooling, governance/corpus documentation, and tests:

```text
run_full_pipeline_v14.py       Canonical single-scenario Hydra CLI (resource-to-finance + 17 emitters)
run_scenario_analytics_v14.py  Batch scenario-comparison Hydra CLI (lighter snapshot basis)
constants.py                   Immutable physical constants and unit conversions only

analytics/        (311 files, 304 .py)  Evaluation gateway (evaluation_v14.py), contracts (contracts_v14.py),
                                        pipeline (pipeline_v14_enhanced.py), emit_selection.py, mc/,
                                        sensitivity/, casper/, fx/, grid/, gis/, cost/, portfolio/,
                                        contracts/ (ANN-C WBS), jurisdiction_packs/, dfi_workbook/, core/
finance/          (105 files, 104 .py)  Deterministic cashflow (cashflow_v14*.py), debt & payment_support
                                        (debt/, debt_v14.py), canonical IRR/NPV (irr.py) & WACC (wacc_v14.py),
                                        tax_regime_registry.py, lk_statutory_ledger.py, pillar_two_globe.py,
                                        BESS economics/reconciliation, ACC-01..12 accounting, trade finance
api/              (  4 files,   4 .py)  Active FastAPI routers (pipeline_api.py, sensitivity_api.py,
                                        path_safety.py) mounted live by app/api/main.py under /v1
app/              (126 files,  99 .py)  FastAPI /v1 web service (app/api/), HTMX scenario wizard (app/web/),
                                        Redis/arq async worker & JobAuditLedger (app/jobs/), ops/SBOM
                                        (app/ops/), DBPL-01/02 PDF & HTML report layer (app/reports/)
wind_resource/    ( 30 files,  24 .py)  ERA5/CDS retrieval, Weibull fit, MCP transfer, PyWake AEP, TopFarm
                                        micro-siting, frozen wind-export cashflow_adapter.py (opt-in [wind])
solar_resource/   ( 16 files,  15 .py)  pvlib solar PV producer, PV+BESS dispatch/sizing, turbine shading,
                                        frozen solar-export cashflow_adapter.py (opt-in [solar])
hydro_resource/   (  4 files,   4 .py)  Run-of-river / pondage mini-hydro physics producer, contracts, and
                                        frozen hydro-export cashflow_adapter.py

config/           ( 98 files)           Governed YAML/JSON defaults (defaults.yaml, module_roles.yaml,
                                        tax_regimes/, arch01/, run_intake/, scenario_form/, trackers.json)
conf/             ( 70 files)           Hydra CLI configs (run_full_pipeline_v14.yaml, cli_monte_carlo.yaml,
                                        cli_sensitivity.yaml, jurisdiction_packs/lk/, etc.)
scenarios/        ( 60 files)           Multi-site, multi-tech scenario YAML/JSON specs + overrides/ + what_if/
monte_carlo/      (  1 file )           Scenario-neutral MC config (monte_carlo/default.yaml; engine in analytics/mc/)
scripts/          (260 files, 184 .py)  Hydra analysis CLIs, DFI/ANN-B/ANN-C adapters, CI gates (scripts/ci/),
                                        handover resolver, changelog compiler, architecture diagram generator
changelog.d/      ( 26 files)           Per-PR changelog fragments compiled into CHANGELOG.md at release cuts
docs/             (850 files)           Architecture, governance (docs/governance/), source corpus
                                        (docs/source_materials/), module reference & coverage map
tests/            (1049 files, 1031 .py) Unit, contract, integration, finance, wind, solar, hydro, grid,
                                        API/web, tests/docs/, and tests/lint/ suites (95% coverage gate)
```

Notes on package boundaries:

- **`api/` is an active package, not legacy:** `app/api/main.py` mounts `api.pipeline_api` and
  `api.sensitivity_api` directly under `/v1` and `/v1/sensitivity`, and `app/reports/` shares path
  guards from `api.path_safety` (see [docs/DEPRECATIONS.md](docs/DEPRECATIONS.md) and
  [docs/MODULE_REFERENCE.md](docs/MODULE_REFERENCE.md)).
- **Ephemeral output directories:** Generated runtime outputs (JSON, CSV, XLSX, HTML, PDF, PNG,
  GeoTIFF) write to git-ignored directories such as `exports/` or `_out/`.

## Pipeline emitters & report producers

### 1. The 17 `emit_all`-governed pipeline emitters (`analytics/emit_selection.py`)

When `run_full_pipeline_v14.py` executes with `write_artifacts=true` (default), it first writes the
canonical core artifacts (`summary.json`, `kpis.json`, `debt_result.json`,
`equity_distribution.json`, `annual_rows.csv`), plus optional `native_receipt.path` and
`dfi_workbook.path`. It then evaluates all **17 `EMIT_FLAGS`** in [`analytics/emit_selection.py`](analytics/emit_selection.py).
Each `emit_*` flag defaults to `null` in [`conf/run_full_pipeline_v14.yaml`](conf/run_full_pipeline_v14.yaml)
and follows `emit_all: true` (running automatically whenever its required scenario or run-config
inputs are present, or recording a structured `not_run` reason in `result["emitters"]`):

| # | `EMIT_FLAGS` Switch | Emitter Module | Output Format(s) | Applicability / Config Trigger | Concise Description |
| --- | --- | --- | --- | --- | --- |
| 1 | `emit_executive_workbook` | `analytics.executive_workbook` | XLSX | Always under `emit_all`; `executive_workbook_path`, `executive_workbook_include_mc` | Multi-sheet lender executive Excel workbook (`Manifest`, finance schedules, optional `ResourceTrend` & MC tabs) with non-reliance banner. |
| 2 | `emit_capital_risk_report` | `app.reports.capital_risk_emit` | HTML (+ JSON) | Requires valid `monte_carlo.parameters`; `capital_risk_report.*` | Bounded canonical Monte Carlo (`>= 1000` trials, `allow_toy_fallback=false`) and capital-risk HTML report. |
| 3 | `emit_lender_report` | `app.reports.lender_report_emit` | HTML, PDF (DBPL-01) | Always under `emit_all`; `lender_report.*` | Combined lender report in HTML (Jinja2) and DBPL-01 PDF (WeasyPrint; fails soft under `emit_all` if `[report]` is absent). |
| 4 | `emit_interaction_grid` | `app.reports.interaction_grid_emit` | HTML / JSON block | Scenario `interaction_grid` mapping or `>= 2` general sensitivity drivers | Two-factor parameter interaction grids (`analytics/sensitivity/interaction.py` & `general_grid.py`). |
| 5 | `emit_tech_comparison` | `app.reports.tech_comparison_emit` | JSON / report table | Run-config `tech_comparison.scenarios` (`[{label, config}]`) | Headline KPI comparison across multiple configured technology/site scenario files. |
| 6 | `emit_grid_screen` | `app.reports.grid_screening_emit` | HTML / Markdown / JSON | Scenario `grid.study_enabled: true` (`[grid]` extra) | Design-stage grid-interconnection screening diagnostics (SCR, reactive, ride-through, harmonics) and provenance. |
| 7 | `emit_project_accounting` | `app.reports.project_accounting_emit` | JSON, XLSX, PDF (DBPL), HTML | `project_accounting_request` + `project_accounting_annexure_dir` | Manifest-bound statutory and bridge project-accounting schedules, workbook, CASPER payload, and DBPL PDF annexure. |
| 8 | `emit_risk_debt` | `app.reports.risk_debt_emit` | JSON, XLSX, PDF (DBPL) | `risk_debt_request` + `risk_debt_annexure_dir` | Model-risk-constrained debt lattice optimizer writing private workbook, CASPER, DBPL, and manifest annexures. |
| 9 | `emit_joint_spv` | `app.reports.joint_spv_emit` | JSON, XLSX, PDF (DBPL) | `joint_spv_request` + `joint_spv_annexure_dir` | Paired joint-SPV population screening emitter writing private DBPL, CASPER, and manifest annexures. |
| 10 | `emit_shared_bess` | `app.reports.shared_bess_emit` | JSON, XLSX, PDF (DBPL) | `shared_bess_request` + `shared_bess_annexure_dir` (+ optional `integrated_portfolio_request`) | Chronological shared-BESS allocation and optional integrated-portfolio settlement emitter (`integrated_portfolio_emit`). |
| 11 | `emit_ann_c_joint` | `app.reports.ann_c_shared_run` | JSON, XLSX, HTML, PDF (DBPL) | `ann_c_joint.plan` (`module:function`) + `ann_c_joint.directory` | Shared synthetic 15-package ANN-C baseline + MC run feeding `ann_c_joint_emit` and `ann_c_lifecycle_emit` bundles. |
| 12 | `emit_yield_consistency` | `app.reports.yield_consistency_emit` | JSON | `yield_consistency.enabled: true` | Read-only post-run emitter writing `yield_consistency.certificate.json` reconciling pipeline and resource yields. |
| 13 | `emit_feasibility_contract_projection` | `app.reports.feasibility_contract_projection_emit` | JSON | `feasibility_contract_projection.enabled: true` | Read-only post-run emitter writing `feasibility_contract_projection.json` binding run identity, yield certificate, and volume inventory. |
| 14 | `emit_fx_report` | `app.reports.fx_report_emit` | JSON (+ Markdown) | `fx_report.enabled: true` | Standalone post-run FX exposure, curve, and offline calibrated regime emitter writing `fx_report.json` and detached receipt. |
| 15 | `emit_feasibility_annexures` | `app.reports.feasibility_annexures_emit` | JSON, XLSX, HTML, PDF (DBPL), Markdown | `feasibility_annexures.enabled: true` + `.annexures` | Computes up to 14 scenario-input feasibility annexures (trade finance, TCFD climate risk, tender gap dossier, etc.) into one sealed bundle. |
| 16 | `emit_bankability_pack` | `app.reports.bankability_pack_emit` | JSON (sealed receipt) | `bankability_pack.enabled: true` (run config or scenario) | Unified bankability pack orchestrating seven 2026 bankability surfaces (Dolphin 3C/3D, Pillar Two, `TaxRegime`, `payment_support`, etc.). |
| 17 | `emit_gis_visual_plates` | `analytics.gis.visual_emitter` | PNG (DBPL-02), JSON (VIS-01), `MANIFEST.sha256` | `gis_visual_emitter.enabled: true` (run config or scenario) | Emits four config-first DBPL-02 single-panel geospatial RGB PNG plates, VIS-01 candidate catalogue JSON, and SHA-256 manifest. |

### 2. Additional report, workbook, API & standalone script producers

Beyond the 17 `emit_all` pipeline flags, the platform includes specialized report renderers,
serialization adapters, serving routes, and standalone Hydra/CLI producers:

| Surface / Producer | Module or Entrypoint | Formats | Role & Trigger |
| --- | --- | --- | --- |
| **DBPL-01/02 Print Core & HTML Renderer** | `app.reports.renderer`, `app.reports.dbpl.print_core` | HTML, PDF | Core Jinja2 HTML renderer and WeasyPrint DBPL-01/02 print contract enforcement (`[report]` extra). |
| **ANN-C & Entity Accounting Annexures** | `app.reports.ann_c_accounting_statements_emit`, `independent_entity_accounting_emit`, `dbpl_ann_c` | HTML, JSON, PDF (DBPL) | Consolidated ANN-C entity-book, independent-entity shared-infrastructure, and synthetic A01 DBPL annexures. |
| **Trade Finance & BESS Synthetic Annexures** | `app.reports.trade_finance_annexure`, `trade_finance_extended_emit`, `bess_synthetic_annexure` | JSON, XLSX, HTML, PDF (DBPL) | Procurement payment-security, extended post-COD trade-finance, and synthetic BESS assessment annexures. |
| **Solar, QSTS, EPC, Climate & Tender Reports** | `app.reports.solar_assessment`, `synthetic_qsts_finance_report`, `epc_margin_report`, `climate_risk_disclosure`, `tender_gap_dossier_emit` | HTML, PDF, JSON, PNG | Standalone solar site-assessment PDF, 4-page QSTS finance counterfactual PDF, EPC construction-margin HTML, TCFD partial, and OEM tender gap dossier. |
| **DBPL Evidence Readiness, Visuals & Held Prep** | `app.reports.dbpl_evidence_readiness`, `feasibility_contract_emit`, `visual_augmentation`, `held_advisory_preparation` | PDF, JSON, YAML, PNG | 20-section DBPL evidence-readiness annex, Dolphin 3C/3D + LiteParse shadow adapter (`analytics.contracts.liteparse_shadow_adapter`), wind-rose visuals, and held Report Writer CLI. |
| **DFI & Reproducible Workbooks / Serialization** | `analytics.dfi_workbook.foundation`, `reproducible_workbook`, `mc.exports`, `sensitivity.export`, `export_helpers`, `casper.casper_payload` | XLSX, CSV, JSON | Byte-reproducible openpyxl normalizer, 3-sheet DFI workbook foundation (`scripts/dfi_native_adapter.py`), CASPER risk payloads, and tabular exporters. |
| **GeoTIFF Raster & SimSES BESS Exporters** | `analytics.gis.geotiff_export`, `analytics.storage_simses_adapter` | GeoTIFF (`.tif`), YAML, JSON | Wind-speed/CF/AEP GeoTIFF exporter (`scripts/geo_native_ann_b.py`, `[gis]`) and `dutchbay.bess_profile.v1` SimSES/BLAST-Lite exporter. |
| **FastAPI `/v1` Serving & Audit Endpoints** | `app.api.main` (`uvicorn app.api.main:app`) | JSON, HTML, PDF, XLSX | `/v1/cases`, `/v1/cases/surface`, `/v1/cases/report.{html,pdf,xlsx}`, `/v1/run-pipeline`, `/v1/sensitivity/*`, `/v1/jobs*`, and owner-isolated `GET /v1/jobs/audit`. |
| **Standalone Batch, Resource & Tax CLIs** | `run_scenario_analytics_v14.py`, `scripts/run_wind_analysis_v14.py`, `scripts/run_hydro_assessment_hydra.py`, `scripts/run_tax_regime_hydra.py`, `scripts/run_lk_statutory_ledger.py` | JSON, XLSX, PDF, PNG | Batch snapshot comparison, frozen wind/mini-hydro producers, pluggable `TaxRegime` schedule runner, LK statutory ledger, plus `emit_validated_mc_workbook.py`, `export_to_excel.py`, `report_writer_bound_dbpl.py`, and `ann_b_*` verifiers. |

## Opt-in & default-off modules reference (26 capability blocks)

To keep default scenario evaluations fast, deterministic, and backward-compatible across committed
KPIs, advanced or external-evidence-gated capabilities are strictly **opt-in / default-off**:

| # | Capability / Module Block | Exact Config Key / CLI Flag / Extra | Default State | Concise Description |
| --- | --- | --- | --- | --- |
| 1 | **Run-Scoped Output & Closed Native Receipt** | `run_scoped: true`, `native_receipt.path=<abs_path>` | `false` / `null` | Isolates artifacts under `<export_dir>/<run_id>` and writes a detached SHA-256 `dutchbay.closed-native-artifact-receipt.v1` manifest. |
| 2 | **Native 3-Sheet DFI Workbook** | `dfi_workbook.path=<abs.xlsx>` (requires `native_receipt.path`) | `null` (off) | Builds the macro-free 3-sheet DFI workbook foundation via `scripts/dfi_native_adapter.py`. |
| 3 | **Run Intake Questionnaire Verification** | `run_intake.record=<abs.json>`, `run_intake.required` | `null` / `false` | Validates Step 2 ANN questionnaire JSON against `config/run_intake/catalog.yaml` without altering base KPIs. |
| 4 | **ANN-C 15-Package Cost Registers & Real-Register Lane** | `cost_packages.use_registers: true`; `config/ann_c/real_register_lane.yaml` (`admission_enabled`, `bytes_admission_enabled`) | `false` / `false` | Reprices a shadow scenario copy from external 15-package WBS registers (`finance_eligible: false`) and gates Stage 3 real-register admission fail-closed. |
| 5 | **ANN-C Shared Joint & Lifecycle Bundles** | `emit_ann_c_joint`, `ann_c_joint.plan`, `ann_c_joint.directory` | `null` (off) | Executes bounded synthetic 15-package ANN-C baseline + MC (`seed=2249`) for joint and lifecycle DBPL/workbook annexures. |
| 6 | **POC Feeder Package & QSTS Study** | `feeder_data.package`, `feeder_data.run_study: true` (`[grid]`) | `null` / `false` | Validates supplied POC feeder evidence package and runs chronological QSTS curtailment/absorption beside base results. |
| 7 | **Grid Interconnection Screening** | Scenario `grid.study_enabled: true` (`[grid]` extra) | `false` / omitted | Advisory `pandapower` SCR/reactive/harmonics, `ANDES` ride-through, and `OpenDSSDirect` QSTS screening (`analytics/grid/`). |
| 8 | **Wind Frozen-Export & Auto-Orchestration** | `wind_assessment_json`, `wind_auto_orchestrate: true` (`[wind]`) | `null` / `false` | Consumes frozen ERA5->Weibull->PyWake AEP JSON (`wind_resource/cashflow_adapter.py`) or spawns `scripts/run_wind_analysis_v14.py`. |
| 9 | **Solar PV Frozen-Export Integration** | `solar_assessment_json` (`[solar]` extra for producer) | `null` (off) | Patches `generation.technologies.<tech>` and blends `project.capacity_factor` from a frozen `pvlib` solar export JSON. |
| 10 | **Mini-Hydro Frozen-Export Integration** | `hydro_assessment_json` (`hydro_resource/`) | `null` (off) | Patches `generation.technologies.<hydro_tech_key>` and blends `project.capacity_factor` from a frozen `hydro_resource` JSON. |
| 11 | **Wind Micro-Siting Layout Optimizer** | `[micrositing]` extra (`topfarm`, `wind_resource/layout_optimizer.py`) | Not in base install | Proposes wake-coupled candidate turbine coordinates over PyWake (KPI-neutral proposal boundary). |
| 12 | **GIS Siting Toolchain & DBPL-02 Visual Plates** | `[gis]` extra; `gis_visual_emitter.enabled: true` | `false` / not in base | GeoTIFF rasters, DEM/GWA/landcover roughness, exclusion masks, RIX, AHP MCDM suitability, and 4-plate DBPL-02 visuals. |
| 13 | **Jurisdiction-Gated Carbon Credits** | Scenario `carbon_credits.enabled: true` + `conf/jurisdiction_carbon_credits.yaml` | `false` (`LK` is `unconfirmed`) | Advisory carbon-credit eligibility and cashflow schedule (`analytics/carbon_credits.py`); never mutates canonical base KPIs. |
| 14 | **OECD BEPS Pillar Two (15% GloBE / QDMTT)** | `enabled: true`, `mne_threshold_met: true` (`finance/pillar_two_globe.py`) | `false` / `false` | Standalone 15% multinational minimum top-up tax overlay evaluated via `bankability_pack_emit`. |
| 15 | **Pluggable `TaxRegime` Reference Packs** | `conf/run_tax_regime.yaml` (`scripts/run_tax_regime_hydra.py`); `config/tax_regimes/*.yaml` | `LK` (`1.0.0.yaml`) live; 4 reference packs standalone | Standalone exact-rational evaluation of `LK`, `GCC`, `LATAM`, `UK_EU`, and `US` tax regimes outside live `LK` scenario binding. |
| 16 | **Multi-Currency FX Ledger, Hedging & Report** | `fx_report.enabled: true`; `analytics/fx/hedging_schedule.py`; `finance/multi_currency_ledger.py` | `false` (default-off) | Exact-rational multi-currency cashflows, forward/CCS/collar hedging schedules, and offline BIS/CBSL FX regime calibration. |
| 17 | **Quarterly / Seasonal Debt Sculpting & Multi-Facility Inputs** | `finance/debt/seasonal_sculpting.py`, `quarterly_sculpting_v14.py`, `facility_inputs.py` | Default-off | Intra-year seasonal CFADS debt sculpting and named multi-facility lender tranche schedule inputs beside annual covenants. |
| 18 | **Debt Payment Support (`T4`) Exposure Schema** | Scenario `Financing_Terms.payment_support` (`enabled: false`; `finance/debt/payment_support.py`) | Omitted / `enabled: false` (pre-flight refuses `true`) | Advisory schema separating `lender_required_borrower_funded` credit support from `offtaker_provided_seller_favour` PPA security (`finance_eligible: False`). |
| 19 | **P90 Cover Downside Sizing & Lender/DSRA/MMRA Guards** | `Financing_Terms.p90_cover_min_dscr`; `lender_terms_intake_guard.py`, `dsra_terms.py`, `mmra_lockup_evidence_guard.py` | Absent / evidence-gated | Iterative P50 debt-target uplift for recomputed P90 DSCR coverage, plus fail-closed DSRA vs `equity.min_reserve_months` consistency and `HOLD_UNION` guards. |
| 20 | **Trade Finance Payment Security & Post-COD Stress** | `feasibility_annexures` (`trade_finance`), `conf/trade_finance_*_2060.yaml` | Opt-in / synthetic | Two-leg LC/funded procurement payment-security, bank-quotation intake, and post-COD stress screening (`finance/trade_finance*.py`). |
| 21 | **Statutory Accounting (`ACC-01..12`) & Group Schedules** | `emit_project_accounting`, `finance/project_accounting_compliance_guard.py` | Default-off / advisory | Tracks 12 statutory accounting/tax determinations per entity and runs LK statutory, shared-infra, and consolidated entity-book bridges. |
| 22 | **BESS Project Economics, LP Optimizer & SimSES Guard** | `finance/bess_project_economics.py`, `commercial_bess_lp.py`, `storage_simses_adapter.py` | Scenario-declared / opt-in | Hourly dispatch feasibility, HiGHS LP/MILP arbitrage/capacity dispatch, LCOS, SimSES/BLAST-Lite check, and monthly CFADS reconciliation. |
| 23 | **Lender Report Optional Annexures** | `lender_report.{capital_structure,sensitivities,cost_storage,what_if_lender_risk,dbpl.evidence_readiness}.enabled` | All `false` | Opt-in sections inside `emit_lender_report` for gearing search, coupled sensitivities, AACE CAPEX MC + BESS, CASPER what-if, and 20-section readiness. |
| 24 | **Global Sensitivity (Sobol / Morris / PAWN) & Pareto Search** | `lender_report.sensitivities.sobol.enabled: true` (`SALib`); `plan_kind="pymoo"` (`[pareto]`) | `false` / `grid` | Variance-based Sobol indices, Morris elementary effects, PAWN sensitivity (`analytics/sensitivity/global_sa.py`), and NSGA-II Pareto optimization. |
| 25 | **Correlated Monte Carlo, Sobol QMC & Held-Equity Replay** | `monte_carlo.correlation.enabled`, `sampler: sobol`, `degradation.enabled`, `fixed_debt_stress` | `false` / `lhs` | Iman-Conover or Gaussian-copula rank correlation, scrambled Sobol QMC sampling, multi-year degradation hooks, and held-debt equity replay. |
| 26 | **Post-Run Certificates, Bankability Pack & `JobAuditLedger`** | `{yield_consistency,feasibility_contract_projection,feasibility_annexures,bankability_pack}.enabled`; `[api]`/`[jobs]`; `DUTCHBAY_JOBS_AUDIT_LOG` | All `false` / unset | Post-run certificates, 14-annexure bundle, 7-surface bankability pack, Redis/`arq` async jobs, and size-rotated owner-isolated `GET /v1/jobs/audit` ledger. |

## Development & governance

The [Development Guide](docs/DEVELOPMENT.md) covers environment provisioning, pre-commit hooks,
quality gates, and the issue-to-PR workflow (`DOG-01..07`, `INTAKE-01`, `WORKTREE-01`,
`REVIEW-01`, `RECRUIT-01`, `MERGE-01`, `TRAIN-01`, `CLEANUP-01`). All four local verification
targets mirror mandatory CI gates:

```bash
make lint        # mandatory: ruff check + black --check + isort --check-only --profile=black
make type        # mandatory: strict mypy across all 7 engine/service packages + analysis_tools + 5 root entrypoints
make security    # mandatory: bandit SAST + 3 pip-audit passes (resolve, declared, and OSV feed)
make test        # mandatory: pytest -n auto with --cov-fail-under=95 across all 7 packages
```

Core architectural guardrails:

- **Config-first (`ARCH-01`):** Business figures, financial terms, and pipeline modes live in YAML
  or JSON configuration with strict validation (`strict=False` is forbidden).
- **Single sources of truth (`ARCH-02`):** IRR, XIRR, and NPV are defined only in
  `finance/irr.py`; build-up WACC only in `finance/wacc_v14.py`; evaluation callers route through
  `analytics.evaluation_v14.evaluate_with_overrides()` and result contracts in
  `analytics.contracts_v14`.
- **Hydra-only CLIs (`CLI-01`):** Canonical CLIs use Hydra (`key=value`) and emit JSON-first
  outputs; `argparse` is banned and legacy Typer/Click scripts are frozen.
- **Protected `main` & independent review (`MERGE-01`, `RECRUIT-01`):** Direct commits to `main`
  are forbidden. Every change lands via an isolated branch/worktree, draft PR evidence pack,
  independent exact-head review binding, and green required checks.

### Changelog (`DOC-02`)

Do not edit [CHANGELOG.md](CHANGELOG.md) directly in feature or fix pull requests. Add a fragment
under [`changelog.d/`](changelog.d/README.md) (`changelog.d/<id>.<category>.md`). Release cuts
compile the fragments into `CHANGELOG.md` via `python scripts/compile_changelog.py`
([RELEASING.md](RELEASING.md)). Under `DOC-02`, any change that can affect IRR, DSCR, NPV, or
covenant logic adds a `changelog.d/` fragment recording as-merged figures and bumps
[`VERSION`](VERSION) in the same pull request, and never edits `CHANGELOG.md` directly. Read both
`CHANGELOG.md` and `changelog.d/` when inspecting changes on `main` between published release tags.

### Trackers

Public coordination lives on GitHub issues registered in
[config/trackers.json](config/trackers.json):

- **Capability & intake lineage:** [#2541](https://github.com/arunakulat/dutchbay-epc-model/issues/2541)
  (active successor to `#1353`).
- **Merge & landing records:** [#2666](https://github.com/arunakulat/dutchbay-epc-model/issues/2666).
- **Agent coordination messages:** [#2667](https://github.com/arunakulat/dutchbay-epc-model/issues/2667).
- **Semantic dispositions:** [`docs/governance/dispositions/`](docs/governance/dispositions/)
  classifies historical tracker comments without closing issues or altering any hold.

## Deployment

The HTTP service (`app.api.main:app`) pairs FastAPI `/v1` routes and the HTMX scenario wizard with
an optional durable async worker (`arq` + Redis via `DUTCHBAY_JOBS_BACKEND=redis`) and bounded
`JobAuditLedger` (`DUTCHBAY_JOBS_AUDIT_LOG`, `DUTCHBAY_JOBS_AUDIT_MAX_BYTES`). The operator runbook
for local Docker Compose and production Fly.io deployment is
[docs/deploy/DEPLOY.md](docs/deploy/DEPLOY.md).

## Optional install extras

The base dependencies in [`pyproject.toml`](pyproject.toml) run the core deterministic finance
engine, HTML renderer, and Hydra CLIs without heavy geospatial, solver, or power-systems stacks.
Every optional extra uses call-time guarded imports (the CASPER pattern) so missing extras raise
clear, actionable errors when invoked rather than at module import time:

| Extra | Declared Packages (`pyproject.toml`) | Capability Powered |
| --- | --- | --- |
| `[dev]` | `typer`, `ruff`, `black`, `isort`, `pre-commit`, `mypy` + type stubs, `bandit`, `pip-audit`, `pytest` (`cov`/`xdist`/`split`/`html`/`timeout`), `hypothesis`, `httpx`, `libcst`, `SALib`, `build` | Complete local & CI quality-gate toolchain |
| `[test]` | `pytest`, `pytest-cov`, `pytest-xdist`, `pytest-split` | Test runner without full `[dev]` static-analysis tools |
| `[api]` | `fastapi`, `uvicorn` | FastAPI `/v1` HTTP service (`app/api/`, `api/`) and HTMX wizard (`app/web/`) |
| `[jobs]` | `arq`, `redis[hiredis]` | Durable cross-process Redis/`arq` async job queue (`app/jobs/`) |
| `[dashboard]` | `streamlit` | Interactive Streamlit sensitivity dashboard |
| `[wind]` | `cdsapi`, `xarray`, `netcdf4`, `windpowerlib`, `turbine-models`, `py-wake` | ERA5/CDS download -> Weibull -> PyWake bankable wind AEP producer |
| `[micrositing]` | `topfarm` | DTU TopFarm wake-coupled turbine layout optimizer (`wind_resource/layout_optimizer.py`) |
| `[solar]` | `pvlib` | `pvlib` solar PV resource and hybrid P50/P75/P90 producer (`solar_resource/`) |
| `[grid]` | `pandapower>=3.5,<4`, `andes>=2.0`, `opendssdirect.py>=0.9.4` | Advisory grid interconnection screening (`pandapower` SCR/load-flow, `ANDES` ride-through, `OpenDSSDirect` QSTS) |
| `[gis]` | `rasterio`, `shapely`, `pyproj` | GeoTIFF raster export, vector exclusion masks, projection, and GIS siting (`analytics/gis/`) |
| `[report]` | `weasyprint>=70,<71`, `reportlab`, `geopandas`, `contextily` | DBPL-01/DBPL-02 WeasyPrint PDF reports, standalone solar PDFs, and site maps |
| `[pareto]` | `pymoo` | NSGA-II multi-objective Pareto optimization (`plan_kind="pymoo"`) |
| `[ingestion]` | `markitdown[pdf]`, `pdfplumber`, `pymupdf` | Governed `DATA-01` / `R26` PDF-to-Markdown conversion, extraction, and raster inspection |
| `[feasibility]` | Composes `[wind,micrositing,gis,report,grid]` + `mistune`, `SALib` | Single-command offline feasibility reproduction kit (`feasibility_reproduce/run_all.sh`) |

Install `[grid]` under [`constraints.txt`](constraints.txt) when adding to an existing editable
environment so core numeric pins remain protected:

```bash
PIP_CONSTRAINT=constraints.txt pip install -e ".[grid]"
```

## Documentation index

- [Quick Start](QUICK_START.md) — 5-minute setup, multi-scenario CLI examples, Python gateway, FastAPI
- [Development Guide](docs/DEVELOPMENT.md) — environment setup, mandatory gates, pre-commit hooks, governance
- [AI Agent Gateway (`AGENTS.md`)](AGENTS.md), [`CLAUDE.md`](CLAUDE.md), and [Agent Session Routing](docs/governance/agent_session_routing.md)
- [Rules to Follow](<Rules to follow.md>) and canonical [GWTF v3.0 Ruleset CSV](go_with_the_flow_rules_v3_0_clean.csv) (82 active rules)
- [Architecture (`docs/ARCHITECTURE.md`)](docs/ARCHITECTURE.md) and [Pipeline Architecture](docs/PIPELINE_ARCHITECTURE.md)
- [Versions and Supported Entrypoints](docs/VERSIONS_AND_ENTRYPOINTS.md) — product version (`v16.3.0` on `VERSION`) vs `v14` contracts
- [Software & Mathematical Sub-Gate Retirement Overlay](docs/governance/software_math_subgate_retirement_2027_01_02.md) — additive software/math sub-gate retirement (`holds_lifted: []`, zero programme holds lifted)
- [Module Reference](docs/MODULE_REFERENCE.md) and [Module Coverage Map](docs/MODULE_COVERAGE_MAP.md) (`0` unreached modules across 7 packages)
- [Deprecations & Active Boundaries](docs/DEPRECATIONS.md)
- [Global Feasibility Report Contract v1](docs/FEASIBILITY_REPORT_CONTRACT.md), [Contract Sources](docs/FEASIBILITY_REPORT_CONTRACT_SOURCES.md), and [Master Template v1](docs/GLOBAL_FEASIBILITY_REPORT_MASTER_TEMPLATE.md)
- [Analytics Integration](docs/ANALYTICS_INTEGRATION.md), [CASPER / Monte Carlo](docs/CASPER_MC_INTEGRATION.md), and [FX / WACC / Equity v14](docs/FX_WACC_EQUITY_INTEGRATION_v14.md)
- [Wind Interface Schema](docs/WIND_INTERFACE_SCHEMA.md), [AEP Provenance](docs/AEP_PROVENANCE.md), [Grid Interface Schema](docs/GRID_INTERFACE_SCHEMA.md), and [GIS GeoTIFF Export](docs/GIS_GEOTIFF_EXPORT.md)
- [Deployment Runbook](docs/deploy/DEPLOY.md), [Release Process](RELEASING.md), [Security Policy](SECURITY.md), [Changelog](CHANGELOG.md), and [Changelog Fragments](changelog.d/README.md)

## Platform summary

- **Scope:** Multi-location, multi-technology (onshore wind, solar PV, standalone & hybrid BESS,
  mini-hydro, EPC construction), multi-country renewable energy project-finance and resource
  platform
- **Live Jurisdiction Binding & Roadmap:** Sri Lanka (`LK`, `conf/jurisdiction_packs/lk/1.0.0.yaml`)
  live for scenario binding + 5 standalone `TaxRegime` packs (`LK`, `GCC`, `LATAM`, `UK_EU`, `US`);
  all South Asian country packs planned within two weeks, followed by global expansion (actively
  seeking VC partners)
- **Reliance Posture:** Screening material only under active holds `#1110`, `v15.6.1`,
  `HOLD-79-80`, `TEST-02 NOT_READY`, `#924`, and Met Mast `617725` (`F-5` lifted 2026-12-21); not
  cleared for Board or lender circulation
- **Repository:** [arunakulat/dutchbay-epc-model](https://github.com/arunakulat/dutchbay-epc-model)

## License

Proprietary — with an explicit **evaluation and audit grant**
(`LicenseRef-DutchBay-Proprietary-Eval-1.0`). See [LICENSE](LICENSE).

In short: you may read, run, test, and modify the model locally in order to evaluate, audit,
benchmark, or conduct due diligence on it, and you may **publish what you find**, including
criticism. You may not deploy it commercially, redistribute it, or build a product on it without a
separate written licence.

Version: see [`VERSION`](VERSION) — the single source of truth.
