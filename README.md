# DutchBay EPC Model

[![Test Suite](https://github.com/arunakulat/dutchbay-epc-model/actions/workflows/test-suite.yml/badge.svg)](https://github.com/arunakulat/dutchbay-epc-model/actions/workflows/test-suite.yml)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)

A project-finance model for utility-scale onshore wind in Sri Lanka, with optional
battery storage and hybrid solar. Each run takes its project facts from a scenario
YAML file. The model computes a cashflow waterfall, sizes multi-tranche debt against
DSCR covenants, applies the Sri Lanka tax regime, runs Monte Carlo and global
sensitivity analysis, and can drive an ERA5 to Weibull to AEP to finance pipeline.
It emits CSV, Excel and JSON artifacts and an HTML or PDF report.

Dutch Bay and Blue Whale are separate projects. One project's figures are never the
default for another. Installed capacity, turbine count, tariff and capital cost live
in the chosen scenario file.

## Screening status

Outputs from `main` are screening material. They are not cleared for Board or lender
circulation.

- The latest **published release** is the `v15.6.1` tag of 4 October 2026. Issue
  [#1110](https://github.com/arunakulat/dutchbay-epc-model/issues/1110) keeps the
  Board and lender circulation `HOLD` on that release and on every later version on
  `main`. The `v15.6.1` reliance boundary still applies.
- The owner lifted the `F-5` hold on 21 December 2026. That lift does not clear
  `#1110`, `v15.6.1`, or any other surviving hold.
- `TEST-02` remains `NOT_READY`.
- A successful local run, a green continuous-integration check, or a merged pull
  request does not authorise reliance, release, or circulation.

## Quick start

```bash
git clone https://github.com/arunakulat/dutchbay-epc-model.git
cd dutchbay-epc-model

# Persistent local environment (recommended): choose one absolute host path.
export DUTCHBAY_VENV=/absolute/path/to/Dutchbay_EPC_Model/.venv
make setup                           # creates or validates the selected Python 3.12 venv
source scripts/venv_up.sh            # activates it and binds imports to this checkout

# On an unconfigured/ephemeral host, leave DUTCHBAY_VENV unset; the same
# commands use this checkout's isolated .venv fallback.

# Run one scenario through the canonical pipeline (Hydra CLI: key=value, not --flags).
# The 2025Q4 lender-case file is one committed example, not the identity of the model.
python run_full_pipeline_v14.py config=scenarios/dutchbay_lendercase_2025Q4.yaml
```

See [QUICK_START.md](QUICK_START.md) for the four routines and
[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) for the full development guide.

### Local task context

Every new local task, regardless of subject, needs independently checkable
association with the `DutchBay_EPC_Model` project on an owner-authorized host.
Codex remains a supported host. The durable project folder is
`/Users/aruna/Downloads/Dutchbay_EPC_Model`, and local work uses the persistent
Python 3.12 environment at `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv`.
Set `DUTCHBAY_VENV` to that exact path. Repository commands still run from this
checkout or the task's dedicated worktree, with that checkout first on
`PYTHONPATH`. The checkout-local `.venv` fallback is only for unconfigured or
ephemeral hosts. See GWTF rules `THREAD-01` and `ENV-01` and [AGENTS.md](AGENTS.md).

## Architecture overview

### Versions: product 15.x and the v14 contracts

`VERSION` holds the **product version** of `main` (15.x). The latest **published
release** remains `v15.6.1`. A product version on `main` is not a published
release, and it is not cleared for circulation. The `v14` in names such as
`run_full_pipeline_v14.py` and `run_v14_pipeline` is the **contract and pipeline
generation**, not a release number: the 15.x product runs on the v14 contracts,
and those names are not renamed without a migration case.
[docs/VERSIONS_AND_ENTRYPOINTS.md](docs/VERSIONS_AND_ENTRYPOINTS.md) explains both
numbers and lists the supported entrypoints.

The canonical, hardened execution path is v14. It provides:

- A validated scenario loader with strict YAML/JSON parsing and a schema guard.
- An annual cashflow engine (CFADS, opex, capex, statutory charges, tax, debt service).
- Debt modelling: multi-tranche (USD DFI, USD commercial, LKR local), dual-DSCR sizing,
  DSCR/LLCR/PLCR covenants, interest during construction, and balloon treatment.
- Isolated IRR/NPV (`finance/irr.py`) and build-up WACC (`finance/wacc_v14.py`).
- Analytics: sensitivity tornado, global sensitivity (Sobol/Morris/PAWN), Monte Carlo
  (`analytics/mc/`), and optimization.
- Multi-technology generation: wind, solar, and BESS producers plus enum-recognised
  generation types via a config `type` discriminator (`finance/tech_types.py`).
- Wind resource: ERA5 to Weibull to PyWake AEP (P50/P75/P90), wind rose, and
  micro-siting (opt-in `[wind]`/`[micrositing]`).
- GIS-for-wind siting (opt-in `[gis]`) and grid interconnection screening (opt-in `[grid]`,
  advisory, default-off).
- Export infrastructure (CSV, Excel, JSON) and an HTML/PDF report (`app/reports/`).

### Repository layout

```
run_full_pipeline_v14.py       Canonical single-scenario Hydra CLI (wind-to-finance)
run_scenario_analytics_v14.py  Batch scenario-comparison CLI (lighter, snapshot basis)
constants.py                   Immutable physical constants and unit conversions only

analytics/                     Analytics, evaluation gateway, and scenario orchestration
  evaluation_v14.py            The single evaluation gateway (evaluate_with_overrides)
  contracts_v14.py             Centralized result contracts (the CCCDIR single source)
  pipeline_v14_enhanced.py     Pipeline orchestration (run_v14_pipeline)
  scenario_loader.py           YAML/JSON config parser
  schema_guard.py              Strict pre-flight config validation
  core/                        Canonical KPI, return, and risk primitives
  mc/                          Monte Carlo engine (the actual MC code)
  sensitivity/                 Tornado, global SA (Sobol/Morris/PAWN), optimizer
  casper/                      Risk-block orchestration (P50/P90/P95, breach prob)
  fx/                          FX calibration (BIS/CBSL) and Monte Carlo FX drift
  wind/  gis/  grid/           Wind analytics bridge, GIS siting, grid screening
  cost/  portfolio/            Bottom-up cost engine and hybrid multi-tech aggregation

finance/                       Deterministic financial calculation engine
  irr.py                       Isolated IRR/NPV (ARCH-02 canonical source)
  wacc_v14.py                  Build-up WACC (ARCH-02 canonical source)
  cashflow_v14.py              Core annual cashflow engine (+ tax/fx/production helpers)
  debt_v14.py                  Debt modelling, tranche sizing, and DSCR

wind_resource/                 ERA5 to Weibull to PyWake AEP pipeline (opt-in [wind])
solar_resource/                pvlib solar producer for hybrid multi-tech (opt-in [solar])
app/                           Web service (FastAPI), async jobs (arq/Redis), report layer
api/                           FastAPI routers mounted by the web service
scripts/                       Operational, CI, build, and analysis tooling
scenarios/  conf/  config/     Scenario configs, Hydra defaults, and default parameters
changelog.d/                   Per-change changelog fragments, compiled later into CHANGELOG.md
tests/                         Test suite (unit, contract, integration, lint/architecture)
docs/                          Documentation (see the index below)
```

Notes on the layout:

- The top-level `monte_carlo/` directory holds Monte Carlo scenario YAML files, not engine
  code; the engine is `analytics/mc/`.
- Generated outputs (CSV, Excel, PNG, JSON) are written to a git-ignored `exports/`- or
  `_out/`-style directory; those are runtime artifacts, not source.
- There are two FastAPI surfaces: the current web service under `app/api/`, and a
  standalone `api/` package retained for backward compatibility.

For a complete, per-module reference (purpose, design reasoning, and academic grounding for
every package), see [docs/MODULE_REFERENCE.md](docs/MODULE_REFERENCE.md).

## Key features

### Financial modelling

- Multi-tranche debt (USD DFI, USD commercial, LKR local) with grace periods and interest
  during construction.
- Cash flow analysis: CFADS, debt service coverage, and operating cash flows.
- Returns: project IRR, equity IRR, and project and equity NPV, with an IRR solver that
  returns no value rather than a fabricated one on non-convergence.
- Risk metrics: DSCR (minimum, average), LLCR, PLCR, and break-even analysis.
- Sri Lanka tax: 30% corporate income tax, plant/civil split depreciation, tax-loss
  carry-forward, and interest and dividend withholding.

### Analytics

- Scenario analysis across the committed cases in `scenarios/`.
- Sensitivity: single-factor tornado and variance-based global sensitivity (Sobol first-order
  and total, Morris elementary effects, PAWN) via SALib.
- Monte Carlo: Latin Hypercube baseline with optional Sobol QMC, optional rank correlation
  (Iman-Conover) and Gaussian copula, and CASPER risk blocks (P50/P90/P95, CVaR,
  breach probability).

### Wind and solar resource

- Wind: ERA5/Copernicus ingestion to Weibull (k, A) fit to gross AEP to PyWake wake loss to an
  IEC 61400-15-2 uncertainty budget yielding P50/P75/P90 energy. The finance stack consumes a
  frozen wind-export JSON, so finance runs need no Copernicus credentials.
- Solar: a pvlib chain (clear-sky, transposition, cell temperature) with an
  IEC 61724-1 / IEA-PVPS Task 13 P50/P75/P90 build-up, at parity with the wind side.

### GIS-for-wind siting (opt-in `[gis]`)

A raster/vector siting toolchain under `analytics/gis/` (GeoTIFF export, Global Wind Atlas
and DEM ingest, land-cover roughness, exclusion masks, RIX terrain diagnostic, and an
AHP-weighted MCDM suitability surface). All imports are guarded, so the base install needs no
GIS stack. See [docs/GIS_GEOTIFF_EXPORT.md](docs/GIS_GEOTIFF_EXPORT.md).

### Grid interconnection screening (opt-in `[grid]`, advisory)

An in-house design-stage grid study under `analytics/grid/` (short-circuit ratio at the point
of connection via pandapower, ANDES ride-through, reactive/voltage and harmonics screens).
Default-off and additive, so committed scenarios stay result-identical.

This is a screening/design-stage study only, not the utility-accepted grid-connection
study. CEB/NSCC require PSS/E or PowerFactory run against their confidential grid base case,
and the OEM binaries feed that study. Cases the model cannot assert are reported as an explicit
"not run". See [docs/GRID_INTERFACE_SCHEMA.md](docs/GRID_INTERFACE_SCHEMA.md).

### Export and reporting

- Timestamped CSV/Excel exports and machine-readable JSON/JSONL.
- Executive workbooks (`analytics/executive_workbook.py`).
- An HTML report (Jinja2, a core dependency) with an optional PDF backend (WeasyPrint,
  opt-in `[report]`). The HTML report always renders; the PDF raises a clear dependency error
  when WeasyPrint is absent.
- Report wording remains subject to the screening holds above.

## Development

The [Development Guide](docs/DEVELOPMENT.md) covers setup, the quality gates, the contribution
workflow, and governance in full. In brief:

```bash
make lint        # ruff (mandatory) + black/isort (advisory locally)
make type        # strict, complete-annotation mypy over the engine surface
make security    # bandit SAST + pip-audit of the pinned lock
make test        # pytest -n auto with the 95% coverage floor
```

All parameters live in YAML with strict validation; IRR/NPV/WACC are isolated to
`finance/`; analytics evaluate only through the contract gateway; and every change flows
through a branch, a pull request, and green required checks. Direct commits to `main` are
forbidden. Landing is a Role C function under `MERGE-01`. See
[go_with_the_flow_rules_v3_0_clean.csv](go_with_the_flow_rules_v3_0_clean.csv) (GWTF v3.0,
82 active rules) for the complete standards, and [AGENTS.md](AGENTS.md) for the agent
gateway.

### Changelog

Do not edit [CHANGELOG.md](CHANGELOG.md) for a routine change. Add a fragment under
[`changelog.d/`](changelog.d/README.md). A later compile folds those fragments into
`CHANGELOG.md` `[Unreleased]`. The last published heading in `CHANGELOG.md` is
`v15.6.1` of 4 October 2026. Product versions on `main` after that date are recorded
in pending fragments until a compile runs. Read both `CHANGELOG.md` and `changelog.d/`
before treating the compiled file as a complete history of `main`.

A change that can affect IRR, DSCR, NPV or covenant logic also bumps `VERSION` in the
same pull request (`DOC-02`).

### Trackers

Public coordination lives on GitHub issues listed in
[config/trackers.json](config/trackers.json). New capability and intake records go on
[#2541](https://github.com/arunakulat/dutchbay-epc-model/issues/2541), which continues
#1353. Landing records go on
[#2666](https://github.com/arunakulat/dutchbay-epc-model/issues/2666). Agent messages go
on [#2667](https://github.com/arunakulat/dutchbay-epc-model/issues/2667). Semantic
dispositions of those comments sit under
[docs/governance/dispositions/](docs/governance/dispositions/). A disposition sorts a
comment. It accepts no work, closes no issue, and changes no hold.

## Deployment

The web service is a FastAPI application (`app.api.main:app`) with an optional durable async
job worker (arq + Redis) and an HTML/PDF report layer. The operator runbook for a local Docker
Compose stack and a production Fly.io deployment is [docs/deploy/DEPLOY.md](docs/deploy/DEPLOY.md).

The production deployment runs the durable async path: the `web` process plus an `arq`
worker backed by managed Redis (`DUTCHBAY_JOBS_BACKEND=redis`), per the runbook (restored in
#943 after a brief interim in-process posture). The image is built and boot-checked by the
`docker-build` CI workflow; deployment itself is a manual `fly deploy`.

## Optional install extras

The base install runs the finance engine and Hydra CLI with no heavy scientific stack. Each
extra below is opt-in and its imports fail at call time (not import time) with an actionable
message when the extra is absent.

| Extra | Installs | Powers |
| --- | --- | --- |
| `[dev]` | ruff/black/isort, mypy + stubs, bandit, pip-audit, pytest stack, hypothesis, libcst, build | The full CI gate |
| `[test]` | pytest, pytest-cov, pytest-xdist, pytest-split | The test runner without the rest of `[dev]` |
| `[api]` | fastapi, uvicorn | The HTTP API (`api/`, `app/`) |
| `[dashboard]` | streamlit | The sensitivity dashboard |
| `[wind]` | cdsapi, xarray, netcdf4, windpowerlib, turbine-models, py-wake | The ERA5 to AEP wind pipeline |
| `[micrositing]` | topfarm | The micro-siting layout optimizer |
| `[solar]` | pvlib | The solar producer for hybrid multi-tech |
| `[pareto]` | pymoo | NSGA-II multi-objective search |
| `[gis]` | rasterio, shapely | The GIS-for-wind siting toolchain |
| `[ingestion]` | markitdown[pdf], pdfplumber, pymupdf | Governed PDF conversion, extraction, inspection, and rendering |
| `[report]` | weasyprint, reportlab, geopandas, contextily | The PDF report and location/context maps |
| `[jobs]` | arq, redis | The durable cross-process async job worker |
| `[grid]` | pandapower, andes, opendssdirect.py | The grid interconnection screening study (advisory) |
| `[feasibility]` | wind, micrositing, gis, report, grid, mistune, SALib | The offline feasibility reproduce kit |

Install `[grid]` under the constraints file to protect the core numeric pins:
`PIP_CONSTRAINT=constraints.txt pip install -e ".[grid]"`.

## Documentation

- [Development Guide](docs/DEVELOPMENT.md) — setup, gates, workflow, governance
- [Agent gateway](AGENTS.md) — runtime, intake, delivery, and corpus rules
- [Rules to follow](Rules to follow.md) — governance index; the CSV remains canonical
- [Module Reference](docs/MODULE_REFERENCE.md) — per-module purpose, reasoning, and grounding
- [Changelog](CHANGELOG.md) and [changelog fragments](changelog.d/README.md)
- [Global Feasibility Report Contract v1](docs/FEASIBILITY_REPORT_CONTRACT.md) and its
  [primary-source ledger](docs/FEASIBILITY_REPORT_CONTRACT_SOURCES.md) — normative output,
  assurance, provenance and cross-delivery target (implementation conformance is explicitly
  incomplete)
- [Global Feasibility Report Master Template v1](docs/GLOBAL_FEASIBILITY_REPORT_MASTER_TEMPLATE.md)
  — prose-first, controlled authoring architecture for the exact 20-section global report
  skeleton; contains no project facts or assurance claim
- [Deployment Runbook](docs/deploy/DEPLOY.md) — Docker Compose and Fly.io
- [Versions and Entrypoints](docs/VERSIONS_AND_ENTRYPOINTS.md) — product 15.x versus the v14
  contracts, and the supported entrypoints
- [Architecture](docs/PIPELINE_ARCHITECTURE.md) — pipeline and technical design
- [Analytics Integration](docs/ANALYTICS_INTEGRATION.md) — analytics module details
- [CASPER / Monte Carlo](docs/CASPER_MC_INTEGRATION.md) — tail-risk and MC integration
- [FX / WACC / Equity](docs/FX_WACC_EQUITY_INTEGRATION_v14.md) — multi-currency and discounting
- [Wind Interface Schema](docs/WIND_INTERFACE_SCHEMA.md) and [AEP Provenance](docs/AEP_PROVENANCE.md)
- [Grid Interface Schema](docs/GRID_INTERFACE_SCHEMA.md) — grid-screening config (advisory)
- [Release Process](RELEASING.md) and [Security Policy](SECURITY.md)

## Project information

- Projects: Dutch Bay wind, with Blue Whale as a separate project on the same site
- Location: Dutch Bay, Kalpitiya, Sri Lanka
- Technology: onshore wind, with optional BESS and hybrid solar, as each scenario declares
- Status: screening model under the holds above; not cleared for Board or lender circulation
- Repository: [arunakulat/dutchbay-epc-model](https://github.com/arunakulat/dutchbay-epc-model)

## License

Proprietary — with an explicit **evaluation and audit grant**. See [LICENSE](LICENSE).

In short: you may read, run, test, and modify the model locally in order to evaluate,
audit, benchmark, or conduct due diligence on it, and you may **publish what you find**,
including criticism. You may not deploy it, redistribute it, or build a product on it
without a separate written licence.

The grant exists because this model asks to be checked. Its documentation standard is
lender-due-diligence grade and its verification rule requires evidence rather than
assertion; a licence that forbade independent evaluation would contradict both.

Version: see the `VERSION` file — the single source of truth.
