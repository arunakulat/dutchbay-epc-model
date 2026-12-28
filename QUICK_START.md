# Quick Start — DutchBay EPC Model

> A **multi-location, multi-technology (onshore wind, solar PV, standalone & hybrid BESS, mini-hydro, EPC construction), multi-country** renewable energy project-finance, resource-engineering, and bankability modelling platform (`v16.0.0` product release family running on the stable **`v14`** evaluation and contract core; all canonical CLIs use **Hydra** `key=value` syntax, never `--flags`).
>
> **Jurisdiction & Reliance Note:** Currently, **only the Sri Lanka (`LK`) scenario-bound country pack ([`conf/jurisdiction_packs/lk/1.0.0.yaml`](conf/jurisdiction_packs/lk/1.0.0.yaml)) is available** for live scenario direct-tax binding (alongside standalone pluggable `TaxRegime` packs in [`config/tax_regimes/`](config/tax_regimes/) for `LK`, `GCC`, `LATAM`, `UK_EU`, and `US`). **We plan to add all South Asian country packs within the next two weeks**, followed by gradual global expansion, and **we are actively looking for VC partners** to accelerate international multi-country reach. All outputs remain screening-only under active holds `#1110`, `v15.6.1`, `HOLD-79-80`, `TEST-02 NOT_READY`, `#924`, and Met Mast `617725` (`F-5` was lifted 2026-12-21).

## 1. Environment setup

```bash
git clone https://github.com/arunakulat/dutchbay-epc-model.git
cd dutchbay-epc-model

# Recommended: persistent governed Python 3.12 environment outside the checkout
export DUTCHBAY_VENV=/absolute/path/to/Dutchbay_EPC_Model/.venv
make setup                           # creates or validates the selected Python 3.12 venv against requirements.txt
source scripts/venv_up.sh            # activates the venv and places this checkout first on PYTHONPATH

# Portable fallback: on an unconfigured developer machine or ephemeral CI/container host,
# leave DUTCHBAY_VENV unset; `make setup && source scripts/venv_up.sh` provisions and
# activates an isolated checkout-local `.venv`.
```

> **AI coding agents (`THREAD-01`, `ENV-01`):** Local sessions on any authorized AI agent host (OpenAI Codex, Claude Code, Google Antigravity / Gemini, ChatGPT, etc.; Codex remains a supported host, not a mandatory operational dependency) bind `DUTCHBAY_VENV=/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv` and run `./check_venv.sh` before work. See [README.md](README.md#ai-agent-task-context-thread-01-env-01) and [AGENTS.md](AGENTS.md).

### Optional install extras (`pyproject.toml`)

`make setup` installs the full pinned reproducibility lock ([`requirements.txt`](requirements.txt)). If working in a minimal custom environment, install abstract capability extras from [`pyproject.toml`](pyproject.toml) as needed:

- **Core / Dev / Test:** `[dev]` (full CI lint/type/security/test toolchain + `SALib`), `[test]` (`pytest` + `cov`/`xdist`/`split`)
- **Resource & Siting:** `[wind]` (ERA5/CDS + `py-wake`), `[micrositing]` (`topfarm`), `[solar]` (`pvlib`), `[gis]` (`rasterio`, `shapely`, `pyproj`)
- **Grid & Optimization:** `[grid]` (`pandapower>=3.5,<4`, `andes>=2.0`, `opendssdirect.py>=0.9.4` — install with `PIP_CONSTRAINT=constraints.txt pip install -e ".[grid]"`), `[pareto]` (`pymoo`)
- **Reports, Docs & Reproduce Kit:** `[report]` (`weasyprint>=70,<71`, `reportlab`, `geopandas`, `contextily`), `[ingestion]` (`markitdown[pdf]`, `pdfplumber`, `pymupdf`), `[feasibility]` (composes `[wind,micrositing,gis,report,grid]` + `mistune`, `SALib`)
- **Serving & Async Jobs:** `[api]` (`fastapi`, `uvicorn`), `[jobs]` (`arq`, `redis[hiredis]`), `[dashboard]` (`streamlit`)

## 2. Run multi-location, multi-technology scenarios

Every scenario file in [`scenarios/`](scenarios/) is self-contained. By default, [`run_full_pipeline_v14.py`](run_full_pipeline_v14.py) runs with `write_artifacts=true` and `emit_all=true` (evaluating all 17 governed emitters in [`analytics/emit_selection.py`](analytics/emit_selection.py) whose inputs are present); pass `emit_all=false` for fast core-artifact-only runs (`summary.json`, `kpis.json`, `debt_result.json`, `equity_distribution.json`, `annual_rows.csv`):

```bash
# Onshore wind lender case (Kalpitiya, full pipeline + applicable emitters)
python run_full_pipeline_v14.py config=scenarios/dutchbay_lendercase_2025Q4.yaml

# Northern Province onshore wind (Mannar / Mullikulam 2x50 MW corridor)
python run_full_pipeline_v14.py config=scenarios/mullikulam_2x50mw_mannar.yaml emit_all=false

# Wind + BESS coupled dispatch & finance (2026 configuration)
python run_full_pipeline_v14.py config=scenarios/dutchbay_wind_bess_2026.yaml emit_all=false

# Tri-technology hybrid Wind + Solar PV + BESS (Blue Whale Lot 5B, separate SPV/project)
python run_full_pipeline_v14.py config=scenarios/blue_whale_hybrid_lot5b_2026.yaml emit_all=false

# Standalone utility BESS capacity-charge tender case (10 MW)
python run_full_pipeline_v14.py config=scenarios/ceb_bess_10mw_capacity_charge.yaml emit_all=false

# Run-scoped output isolation + closed native SHA-256 receipt + 3-sheet DFI workbook
python run_full_pipeline_v14.py \
  config=scenarios/dutchbay_lendercase_2025Q4.yaml \
  run_scoped=true \
  emit_all=false \
  native_receipt.path="$PWD/_out/native_receipt.json" \
  dfi_workbook.path="$PWD/_out/dfi_foundation.xlsx"

# Lighter batch scenario comparison snapshot
python run_scenario_analytics_v14.py
```

## 3. Monte Carlo, sensitivity, tax regimes & optimization CLIs

> Run `analytics.cli.*` modules with `python -m ...` so package imports resolve cleanly. The scenario-neutral Monte Carlo parameter template lives at [`monte_carlo/default.yaml`](monte_carlo/default.yaml).

```bash
# 1) Seeded Monte Carlo simulation (reads scenario monte_carlo.parameters; deterministic with seed)
python -m analytics.cli.cli_monte_carlo_hydra \
  config=scenarios/dutchbay_lendercase_2025Q4.yaml n_trials=200 seed=42

# 2) Single-factor sensitivity tornado
python -m analytics.cli.cli_sensitivity_hydra \
  config=scenarios/dutchbay_lendercase_2025Q4.yaml output_dir=_out/sensitivity

# 3) Capital-structure gearing optimization CLI
python -m analytics.cli.cli_capital_structure_optimize_hydra \
  config=scenarios/dutchbay_lendercase_2025Q4.yaml

# 4) Standalone pluggable TaxRegime schedule evaluation (LK, GCC, LATAM, UK_EU, US packs in config/tax_regimes/)
python scripts/run_tax_regime_hydra.py

# 5) Constrained parameter sweep via Python optimization API
python -c "from analytics.optimization_v14 import optimize_parameter; \
print(optimize_parameter('scenarios/dutchbay_lendercase_2025Q4.yaml', \
param_path='Financing_Terms.debt_ratio', objective_key='equity_irr', \
lower=0.30, upper=0.70, n_steps=9, constraint_key='min_dscr', constraint_min=1.30).best)"
```

## 4. Python gateway & FastAPI `/v1` service

```python
from analytics.evaluation_v14 import evaluate_with_overrides

# Single canonical evaluation gateway (returns strict KPI & contract dictionary)
kpis = evaluate_with_overrides("scenarios/blue_whale_hybrid_lot5b_2026.yaml")
print(kpis["project_irr"], kpis["equity_irr"], kpis["min_dscr"], kpis["discount_rate_used"])
```

Launch the FastAPI `/v1` HTTP API and HTMX scenario wizard (`[api]` extra; set `DUTCHBAY_JOBS_AUDIT_LOG` to enable the owner-isolated `GET /v1/jobs/audit` ledger):

```bash
uvicorn app.api.main:app --reload
```

## 5. Mandatory quality gates

All formatting, lint, type, security, and coverage gates are **mandatory** in CI (`Makefile`):

```bash
make lint        # mandatory: ruff check . + black --check . + isort --check-only --profile=black .
make type        # mandatory: strict mypy over all 7 packages (finance, analytics, api, app, wind_resource, solar_resource, hydro_resource) + analysis_tools + 5 root entrypoints
make security    # mandatory: bandit SAST + 3 pip-audit lockfile passes
make test        # mandatory: pytest -n auto with --cov-fail-under=95 across all 7 packages

# Focused local test runs (without triggering the full-repo 95% coverage floor):
pytest -q -n auto tests/finance/ tests/integration/
pytest -q -n auto tests/lint/ tests/docs/
```

## 6. Key entrypoints at a glance

| Concern | Canonical Path |
| --- | --- |
| Single-scenario CLI & 17 emitters | [`run_full_pipeline_v14.py`](run_full_pipeline_v14.py) + [`analytics/emit_selection.py`](analytics/emit_selection.py) |
| Evaluation gateway | [`analytics/evaluation_v14.py`](analytics/evaluation_v14.py) (`evaluate_with_overrides`) |
| Pipeline orchestrator & contracts | [`analytics/pipeline_v14_enhanced.py`](analytics/pipeline_v14_enhanced.py) (`run_v14_pipeline`), [`analytics/contracts_v14.py`](analytics/contracts_v14.py) |
| Canonical IRR / NPV & WACC (`ARCH-02`) | [`finance/irr.py`](finance/irr.py), [`finance/wacc_v14.py`](finance/wacc_v14.py) |
| Jurisdiction & `TaxRegime` packs | [`conf/jurisdiction_packs/lk/1.0.0.yaml`](conf/jurisdiction_packs/lk/1.0.0.yaml), [`config/tax_regimes/`](config/tax_regimes/), [`finance/tax_regime_registry.py`](finance/tax_regime_registry.py) |
| Resource producers (wind / solar / hydro) | [`wind_resource/`](wind_resource/), [`solar_resource/`](solar_resource/), [`hydro_resource/`](hydro_resource/) |
| FastAPI `/v1`, wizard, jobs & DBPL reports | [`app/api/main.py`](app/api/main.py), [`api/`](api/), [`app/web/`](app/web/), [`app/jobs/`](app/jobs/), [`app/reports/`](app/reports/) |
| Governance ruleset (GWTF v3.0, 82 rules) | [`go_with_the_flow_rules_v3_0_clean.csv`](go_with_the_flow_rules_v3_0_clean.csv), [`AGENTS.md`](AGENTS.md) |

See [README.md](README.md) for the full emitter and opt-in module inventory, [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) for contributor workflow, and [RELEASING.md](RELEASING.md) for release cuts.
