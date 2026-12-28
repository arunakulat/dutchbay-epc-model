# DutchBay `v16 → v17` Product, Engineering & VC Positioning Plan

**Status:** Owner-Approved Execution Roadmap (28 December 2026; registered at `#2541#issuecomment-8136365482` and `#2667#issuecomment-8136722493`)
**Baseline:** `arunakulat/dutchbay-epc-model` **`v16.0.0`** (tagged at `454f644f`; `#2670` catch-up ledger merged at `7de68152`)
**Live Wave 1 Focused Issues:** `#3014` (Wave SA-1 `IN` / `BD` / `NP` jurisdiction packs), `#3015` (native `hydro_resource/` pipeline & scenario wiring), `#3016` (multi-tech `/wizard` & `/v1/cases`), `#3017` (this roadmap document)

**Owner Strategic Decisions Locked In:**
1. **Zero Solargis dependency or licensing:** Solargis is strictly a **design and lifecycle reference benchmark** — we reproduce its strongest service-design patterns independently on sovereign, commercial-safe open/in-house data feeds and differentiate sharply *above* Solargis on multi-technology physics and emerging-market/DFI project finance.
2. **Immediate 2-Week South Asia Sprint (`v16.1`–`v16.3`):** Build scenario-bound South Asia jurisdiction packs (`IN`, `BD`, `PK`, `NP`, `BT`, `MV`), wire `hydro_resource/` natively into `scenarios/` + `analytics/evaluation_v14.py` + `analytics/evaluate_scenario.py`, and generalize `/wizard` + `/v1/cases` from `WindFarmInputs` to multi-tech `ProjectInputs` for live VC demos.
3. **Park Phase 5 (SCADA / APM / Operational Forecasting) until post-Series A:** Concentrate 100% of pre-Series A engineering on **Origination → Technical Feasibility → Investment Committee → Financial Close**, avoiding capital-intensive OT/hardware battles against Fluence Nispera, Power Factors/Greenbyte, and Yokogawa/BaxEnergy.

**Governance, Active HOLDs & Non-Reliance Posture:**
- All current and Wave 1–2 screening deliverables carry explicit non-reliance notices (`bankable: false`, `release_authorized: false`) and confer no covenant compliance, credit-committee, lender, or Board release authority.
- All surviving HOLDs and qualification gates remain in full force until independently discharged: `#1110`, `v15.6.1`, `HOLD-79-80`, `TEST-02 NOT_READY`, `#924`, and Met Mast `617725`. (Historical `F-5` exit was completed per Owner directive on 21 December 2026, `#2541#issuecomment-7913946984`, while the surviving HOLDs listed above stay active.)

---

## 1. Strategic Positioning: Reproducing Solargis's Lifecycle While Winning Where Solargis Stops

### What We Reproduce Independently (Zero Solargis Licensing)
| Solargis Lifecycle Pattern | DutchBay Sovereign Reproduction (100% Commercial-Safe) | Data & Engine Backbone |
|---|---|---|
| **Prospect** (Map-first screening & site comparison) | Multi-tech site screening across wind, solar PV, BESS, and mini-hydro with explicit **known / modelled / missing** coverage & uncertainty badges | **ARCO-ERA5 Zarr** (AWS Open Data, Copernicus CC-BY) + **PVGIS** (~5 km SARAH, EU JRC commercial-free) + **NSRDB** (~4 km / 30-min, US DOE commercial-free) + **Global Wind Atlas** (250m CC BY 4.0 screening overlay) + **HydroSHEDS / GloFAS** (commercial-free basin screening, *zero* GRDC ingestion) |
| **Evaluate** (Project workspace, detailed yield & reports) | Unified immutable case revisions linking technical producers directly into lender-grade SPV finance & 17 `emit_all` institutional deliverables (`DBPL` PDFs, 3-sheet DFI workbooks) | Native `wind_resource/` (`py-wake` + TopFarm + IEC 61400-15), `solar_resource/` (`pvlib` + rotor shading + PV+BESS sizing), `hydro_resource/` (ROR/pondage + eco-flow + FDC), `analytics/grid/` (pandapower + 8760 QSTS), plus **BYO user-uploaded** met mast, LiDAR, pyranometer, or river-gauge CSVs (SHA-256 verified) |
| **Analyst** (Measurement QC & harmonization) | Automated QA/QC on customer-uploaded site measurements (gap/spike/drift detection, MCP correlation, SHA-256 provenance manifests) | Extending [`wind_resource/mcp.py`](../../wind_resource/mcp.py), [`wind_resource/resource_assurance.py`](../../wind_resource/resource_assurance.py), and [`hydro_resource/contracts.py`](../../hydro_resource/contracts.py) (`authenticated_gauge` verification) |
| **API / Integrate** | Versioned `/v1` REST + async job/SSE + webhook/batch export contracts carrying exact `config_sha256`, `VERSION`, and reliance stamps | Extending [`app/api/main.py`](../../app/api/main.py), [`app/api/surface.py`](../../app/api/surface.py), `app/jobs/`, [`app/jobs/audit_ledger.py`](../../app/jobs/audit_ledger.py), and [`analytics/run_manifest.py`](../../analytics/run_manifest.py) |

### Value Addition Over and Above Solargis (The Unoccupied VC Moat)
1. **True Multi-Technology + Hybrid Physics in One Case:** Onshore wind, solar PV, standalone & hybrid BESS, run-of-river & pondage mini-hydro, and EPC construction — not solar-only with bolt-on wind forecasts.
2. **Lender/DFI Project-Finance Engine (Where Solargis, Glint, PVcase & RatedPower All Stop at LCOE):**
   - Full three-statement P&L / Cash Flow / Balance Sheet with hard accounting tie-outs
   - Multi-tranche debt sculpting (annual & quarterly CFADS), DSRA/MMRA, covenant lockups, refinancing, and 15-package WBS/trade finance
   - Emerging-market statutory tax, import levies (CIF/PAL/CESS/VAT), FX mismatch VaR, and OECD Pillar Two (`GloBE`) overlays
   - Dual P50 / P75 / P90 / P99 exceedance finance cases with stochastic Monte Carlo & Morris/Tornado sensitivity
3. **Cryptographically Auditable Evidence Packs (`HOLD_UNION`, `MANIFEST.sha256`, `DBPL`):** Every chart, table, and workbook cell traces back to a single immutable `config_sha256`, engine `VERSION`, and reliance status — designed specifically for IFC, ADB, AIIB, DEG, FMO, and commercial lender credit committees.
4. **Target ACV & Commercial Model:** Free/low-friction open-data Screening tier (explicitly watermarked non-bankable) driving funnel into **$12k–$30k+/yr Enterprise/Institutional subscriptions + API/pack credits** for EM IPPs, DFIs, lenders' technical advisors, and EPCs.

---

## 2. Immediate 2-Week South Asia VC-Demo Sprint (Weeks 1–2)

Every deliverable follows `INTAKE-01` → `RECRUIT-01` → `TRAIN-01` → `MERGE-01` with zero regression to the 4 canonical `f5_exit` 43-KPI lender vectors and zero edits to byte-pinned Sri Lanka reference scenarios.

### Workstream A — South Asia Scenario-Bound Jurisdiction Packs (`IN`, `BD`, `PK`, `NP`, `BT`, `MV`) [`#3014`]
- **Goal:** Upgrade DutchBay from `LK`-only scenario binding ([`conf/jurisdiction_packs/lk/1.0.0.yaml`](../../conf/jurisdiction_packs/lk/1.0.0.yaml)) to **full South Asia coverage (7 countries)** wired directly through [`analytics/jurisdiction_packs/scenario_binding.py`](../../analytics/jurisdiction_packs/scenario_binding.py) into [`finance/cashflow_v14_tax.py`](../../finance/cashflow_v14_tax.py).
- **Execution in 2 Bounded Waves (3 countries per wave):**
  - **Wave SA-1 (Days 1–5, `#3014`):** **India (`IN`)**, **Bangladesh (`BD`)**, **Nepal (`NP`)**
    - Author `conf/jurisdiction_packs/{in,bd,np}/1.0.0.yaml` + corresponding `config/tax_regimes/{in,bd,np}_reference_v1.yaml` with exact statutory corporate tax rates, renewable holiday/concession rules, depreciation schedules, WHT on interest/dividends, import duty/GST/VAT frameworks, currency/FX basis, primary statute citations, `[effective_from, effective_to)` bounds, and candid `bankable: false` / `release_authorized: false` screening stamps until local legal counsel sign-off.
    - Wire [`finance/tax_regime_registry.py`](../../finance/tax_regime_registry.py) cleanly into `scenario_binding.py` so any scenario declaring `jurisdiction_pack: {country: IN, version: 1.0.0}` binds deterministically with SHA-256 verification and fails closed on missing/ambiguous tax inputs.
    - Add 1 reference screening scenario per country (India wind+solar hybrid, Bangladesh solar+BESS, Nepal mini-hydro).
  - **Wave SA-2 (Days 6–10):** **Pakistan (`PK`)**, **Bhutan (`BT`)**, **Maldives (`MV`)**
    - Same schema, statute citations, `conf/jurisdiction_packs/{pk,bt,mv}/1.0.0.yaml`, exact-rational `TEST-01` closed-form tax oracles, and 1 reference screening scenario per country (Pakistan wind/solar, Bhutan run-of-river hydro, Maldives island solar+BESS hybrid).
- **Acceptance Gate:** `100%` fail-closed resolver coverage, independent closed-form tax oracles (`TEST-01`) for all 6 new packs, `0` drift on Sri Lanka `f5_exit` 43-KPI vectors, `ARCH-01` unchanged/ratcheted.

### Workstream B — Native Mini-Hydro Pipeline & Scenario Wiring (`hydro_resource/`) [`#3015`]
- **Goal:** Close the gap where `hydro_resource/` existed only as an isolated producer (`#2634`) with zero committed scenarios and no direct `evaluate_with_overrides()` / `run_v14_pipeline_enhanced()` invocation.
- **Deliverables (Days 3–7, `#3015`):**
  - Add strict `hydro:` schema block to [`analytics/contracts_v14.py`](../../analytics/contracts_v14.py) and [`analytics/schema_guard.py`](../../analytics/schema_guard.py) (`scheme_type`, `series_mode`, `gross_head_m`, `penstock_head_loss_pct`, `design_flow_m3s`, `min_turbine_flow_m3s`, `ecological_residual_flow_m3s`, `data_mode`, gauge SHA-256).
  - Wire [`hydro_resource/hydro_producer.py`](../../hydro_resource/hydro_producer.py) + [`hydro_resource/cashflow_adapter.py`](../../hydro_resource/cashflow_adapter.py) natively into [`analytics/evaluation_v14.py`](../../analytics/evaluation_v14.py) / [`analytics/pipeline_v14_enhanced.py`](../../analytics/pipeline_v14_enhanced.py) so a hydro YAML runs end-to-end through the full v14 waterfall, debt sculpting, three-statement P&L/CF/BS, and DBPL/XLSX packs.
  - Commit reference screening scenarios for **Nepal (`NP`)** and follow-on **Bhutan (`BT`)** run-of-river / pondage mini-hydro (explicitly stamped `synthetic_screening` flow profiles until user uploads an authenticated river gauge).
- **Acceptance Gate:** End-to-end `evaluate_with_overrides()` + DBPL HTML/report + 3-sheet XLSX run on a mini-hydro scenario; analytical kink-split FDC + mass-balance + ecological-flow conservation `TEST-01` oracles; `>=95%` `sysmon` coverage.

### Workstream C — Multi-Technology Self-Service `/wizard` & `/v1/cases` VC Demo Surface [`#3016`]
- **Goal:** Upgrade [`app/models/inputs.py`](../../app/models/inputs.py) (`WindFarmInputs`), [`app/api/main.py`](../../app/api/main.py), and [`app/web/routes.py`](../../app/web/routes.py) so prospective VC partners and customers can run **Wind, Solar PV, BESS, Mini-Hydro, or Hybrid** across **all 7 South Asian countries** live in the browser and download a full HTML/PDF/XLSX bankability screening pack in <60 seconds.
- **Deliverables (Days 7–14, `#3016`):**
  - Introduce discriminated union `ProjectInputs` (`technology: Literal["wind", "solar", "bess", "mini_hydro", "hybrid"]` + `jurisdiction: Literal["LK", "IN", "BD", "PK", "NP", "BT", "MV"]`) while keeping legacy `WindFarmInputs` payloads 100% backwards-compatible on `/v1/cases`.
  - Update the 4-step HTMX wizard (`/wizard`): Step 1 Country & Technology selector → Step 2 Tech-specific engineering inputs & resource source (open screening vs. BYO CSV upload) → Step 3 Tariff/FX/Debt/Tax review (auto-populated from selected `jurisdiction_pack`) → Step 4 Interactive KPI dashboard + instant HTML / DBPL PDF / XLSX export with visible screening-vs-bankable reliance badge.
  - Update [`README.md`](../../README.md), [`QUICK_START.md`](../../QUICK_START.md), and [`docs/WEB_SERVICE_ROADMAP.md`](../WEB_SERVICE_ROADMAP.md) to reflect all 7 South Asian country packs and the live multi-tech wizard.
- **Acceptance Gate:** Full API & HTMX integration tests covering all 5 technology modes × South Asia packs, `>=95%` coverage, zero `HOLD_UNION` suppression, clean live local demo script for VC meetings.

---

## 3. Near-Term SaaS & Bankability Horizon (`v17.0`, Days 15–90)

Once the 2-week South Asia VC-demo wedge is live, execute four focused productization epics in order:

1. **Multi-Tenant Workspace & Persistent Case Revision Store (Completing Phase 0):**
   - Add Postgres persistence (`organizations`, `users`, `roles`, `projects`, `sites`, `case_revisions` keyed by immutable `config_sha256`, `uploaded_evidence_artifacts`) + OIDC/JWT token revocation & RBAC onto `app/api/` and `app/jobs/` (preserving existing `/v1` contracts and append-only audit ledger).
2. **Zero-Friction Cloud Open-Data Screening Backend (Completing Phase 1 — Zero Solargis Licensing):**
   - Replace per-user `~/.cdsapirc` friction with cloud-native **ARCO-ERA5 Zarr (AWS Open Data)** + **PVGIS / NSRDB** + **GWA 250m** + **HydroSHEDS / GloFAS** adapters, wrapped in a lightweight map-first Leaflet/MapLibre site-selector UI that displays explicit **Source / Resolution / Period / Coverage Mask / Uncertainty Band** on every pin.
   - Add a **BYO Measurement QC (`Analyst`-equivalent)** upload flow for customer met masts, LiDAR, pyranometers, and river gauges with SHA-256 sealing and automated QA/QC reports.
3. **LP/MILP BESS Economic Dispatch Optimizer & Unified Multi-Tech SPV CFADS (Completing Phase 2–3 Gaps):**
   - Add a deterministic LP/MILP chronological dispatch optimizer (`scipy.optimize.milp` / `highs`) supporting ToU peak-shaving, curtailment capture, capacity-charge compliance, and regional ancillary/merchant revenue stacking while preserving exact degradation/SoH physics ([`finance/bess_revenue.py`](../../finance/bess_revenue.py)).
   - Fold [`finance/bess_project_economics.py`](../../finance/bess_project_economics.py) (landed CIF CAPEX + charging cost) cleanly into multi-tech SPV CFADS under explicit config toggle.
4. **Bankability Clearance (`TEST-02` & Evidence Admissions) + Commercial Billing (Completing Phase 4):**
   - Populate [`config/qualification/audit_evidence_admissions.yaml`](../../config/qualification/audit_evidence_admissions.yaml) and advance `TEST-02` qualification milestones so authenticated runs backed by verified site data can graduate from *Screening* to *Independently Reviewed / Bankable*.
   - Add Stripe/invoice organization quotas, project-pack credit metering, and versioned API keys + webhook/batch delivery.
   - Begin **Wave Global-1** country packs (`VN`, `ID`, `PH`, `KE`, `ZA`, `AE`, `SA`, `CL`, `BR`) funded by VC partner capital.

---

## 4. Explicitly Parked Scope (Post-Series A — Do Not Build Now)

- **Phase 5 — Operational SCADA / Telemetry / Asset Performance Management (APM) & 0–14 Day Power Forecasting:** Deferred until post-Series A. Crowded by heavily capitalized specialists (Fluence Nispera, Power Factors/Greenbyte, Yokogawa/BaxEnergy, Meteomatics); heavy OT integration drag would dilute pre-Financial-Close velocity.
- **Proprietary Satellite Irradiance Network / Solargis Reselling:** Zero investment in building a competing geostationary satellite pipeline or paying Solargis SaaS redistribution royalties.
- **Uncalibrated "1-Click Bankable" Global Mini-Hydro or Grid SCR Claims:** Public GloFAS (~5 km), HydroSHEDS (~90m), and OSM grid vectors remain strictly stamped **Screening Only**; bankable hydro and grid require user-supplied local DEM/gauges and utility Thévenin/PSS®E data.

---

## 5. Active Execution Governance & Wave-1 Sequencing

With `#2670` merged at `7de68152`, the tracker lineage rolled cleanly from `#2541` to successor `#2667` (see [`docs/governance/tracker_rollover.md`](../governance/tracker_rollover.md)), and Owner plan approval recorded (`#2541#issuecomment-8136365482`, `#2667#issuecomment-8136722493`):
1. Drive Wave 1 focused issues (`#3014`, `#3015`, `#3016`, `#3017`) through isolated `RECRUIT-01` implementation, Domain + Assurance review, and path-disjoint `TRAIN-01` landing on `origin/main`.
2. Follow immediately with Wave SA-2 (`PK`, `BT`, `MV`) and multi-tech `/wizard` / `/v1/cases` integration (`v16.1`–`v16.3`) while keeping every active HOLD (`#1110`, `v15.6.1`, `HOLD-79-80`, `TEST-02 NOT_READY`, `#924`, Met Mast `617725`) intact and transparent.
