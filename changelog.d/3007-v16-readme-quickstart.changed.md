- **Comprehensive `v16.0.0` `README.md` and `QUICK_START.md` overhaul (`#3007`)** —
  reframed project positioning from a single-site Sri Lanka wind model to a
  multi-location, multi-technology (onshore wind, solar PV, standalone and hybrid BESS,
  mini-hydro, and EPC construction), multi-country renewable energy project-finance,
  resource-engineering, and bankability platform; added an explicit jurisdiction-pack
  scope, two-week South Asia expansion roadmap, and VC partner callout confirming that
  only Sri Lanka (`conf/jurisdiction_packs/lk/1.0.0.yaml`) is currently live for
  scenario direct-tax binding alongside five standalone pluggable `TaxRegime` reference
  packs (`LK`, `GCC`, `LATAM`, `UK_EU`, `US`); generalized local task setup to a
  host-neutral AI agent task context (`THREAD-01`, `ENV-01`) across all agent hosts
  while preserving governed Python 3.12 `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv`
  controls; updated quick-start commands (`make setup`, `scripts/venv_up.sh`, multi-site
  scenario runs, `monte_carlo/default.yaml`, mandatory `black`/`isort` gates, and all 14
  `pyproject.toml` extras including `pandapower>=3.5,<4`); documented the 7-package
  `v16.0.0` architecture (`958` commits since `v15.6.1`, active `api/` routers,
  `hydro_resource/`, `0` unreached modules, `512` `ARCH-01` baseline literals, and `0`
  `#2698` site-literal ties); added code-verified reference tables covering all 17
  `emit_all`-governed pipeline emitters, additional report/workbook/API/script
  producers, and 26 opt-in capability blocks (including `Financing_Terms.payment_support`
  and owner-isolated `GET /v1/jobs/audit`); and candidly preserved active holds `#1110`,
  `v15.6.1`, `HOLD-79-80`, `TEST-02 NOT_READY`, `#924`, and Met Mast `617725` (`F-5`
  lifted 2026-12-21). No model calculation or committed scenario KPI changes.
