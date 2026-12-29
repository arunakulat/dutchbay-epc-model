# Session handover — 29 December 2026: v16.0.0 release, South Asia Sprint, and Pipeline Audit complete

## Continuity and scope

This record's predecessor is
[`SESSION_HANDOVER_2026-12-26_GROK_REMEDIAL_COMPLETE.md`](SESSION_HANDOVER_2026-12-26_GROK_REMEDIAL_COMPLETE.md).
It replaces that record's `origin/main` SHA, version, module-coverage/`ARCH-01`/lesson/tracker
counts, completed milestones, and open-work list while carrying forward its active HOLDs,
owner directions (all-scenarios rule, `ARCH-01` config-first discipline, labelled placeholders,
and battery-analysis sequencing), runtime, review and owner-approval boundaries, and historical
receipts (`docs/reviews/runtime-continuity-20261203/`). The **v15.6.1 startup record**,
`docs/SESSION_HANDOVER_2026-10-05_RELEASE_15_6_1.md`, remains the startup record.

Work item: `#3044`. Snapshot of 29 December 2026, 08:30 UTC (base `origin/main`
`bb048fdfbfd559588f9513e37716962c8c0f133b`). Where this snapshot differs from the live trackers,
the live trackers win.

It releases nothing. It withdraws no HOLD, admits no source and approves no design.

## State on 29 December 2026

| Item | Value | Where to check it |
|---|---|---|
| `origin/main` | `bb048fdfbfd559588f9513e37716962c8c0f133b` (post-`v16.0.0` South Asia Sprint + Pipeline Audit Waves `P1`–`P4c` `#3032`–`#3043` landed and closed) | `git log origin/main` |
| Version & release tag | `16.0.0` (tag `v16.0.0` at `454f644f`) | `VERSION`, `git show v16.0.0` |
| Rules | `82` active v3.0 rules | `dutchbay_bootstrap_rules.py` |
| Module coverage map | `0` unreached across `516` mapped modules (`327` pipeline, `113` emitter, `45` script, `25` web, `6` retired, plus `8` subsection-labelled rows) | `docs/MODULE_COVERAGE_MAP.md` |
| `ARCH-01` baseline | `512` baselined literals across `182` entries (ratcheted from `707` via `#2697` / `#2995` / `#3001`) | `config/arch01/baseline.json` |
| `LESSON-01` register | `126` lessons, `ok: true`, `0` problems (up from `122` with 4 pipeline-audit lessons in `#3044`) | `python scripts/lessons_register.py action=check` |
| Lint and coverage gates | Repo-wide `ruff check .` clean; `sysmon` coverage, strict `mypy`, `Makefile`, `bandit`, `test_active_hold_wording_2541.py`, and `test_steward_dispositions_2670.py` clean | `ruff.toml`, `.coveragerc`, `Makefile` |
| Roadmap and intake | `#2541` (`491`/`500`, approaching 500-comment rollover; continues `#1353`) | `config/trackers.json` |
| Merge queue and landings | `#2666` (`108`/`500`, continues `#1713`) | `config/trackers.json` |
| Agent messages | `#2667` (`195`/`500`, continues `#1714`) | `config/trackers.json` |
| Governed Python 3.12 runtime on Mac | `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv` (Python `3.12.16`, verified `check_venv.sh` `PASS` — protected, never delete or modify) | `DUTCHBAY_VENV=/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv ./check_venv.sh` |

## Holds

- **In force:** `#1110` (Board and lender release), `v15.6.1` (reliance boundary), `HOLD-79-80`,
  `HOLD-1110`, `TEST-02 NOT_READY`, `#924`, Met Mast `617725`.
- **Lifted:** `F-5`, by Owner directive on 21 December 2026
  (`#2541#issuecomment-7913946984`, `#1893`, `#2646`). Output notices continue to carry
  `#1110` and `v15.6.1` non-reliance (`analytics.run_identity.HOLD_UNION` and
  `F5_NON_RELIANCE_NOTICE`); never emit retired `F-5` claim prose in live code, config, HTML,
  PDF, or XLSX (`tests/lint/test_active_hold_wording_2541.py`).

## Completed since 26 December 2026

- **Grok #2 Remedial (`REM-01`–`REM-11`) & `v16.0.0` Release Cut:** Landed `REM-01`–`REM-11`
  (`#2956`–`#2966`), flushed `725` changelog fragments (`0c6de819`), burned `site_literals_baseline`
  to `0` (`#2698` / `#3002`), ratcheted `ARCH-01` (`#2697` / `#3001`), cut and tagged `v16.0.0`
  (`#3007` / `#3008` / `#3009` / `#3012` at `454f644f`), and landed the `2026-12-28` public
  dispositions ledger (`#2670`, PR `#3013` at `7de68152`).
- **`v16 -> v17` South Asia & Global Platform Sprint (`#3014`–`#3017`, `#3028`, `#3029`):**
  - Committed the Owner-approved `v16 -> v17` roadmap in
    `docs/roadmap/v17_south_asia_and_global_platform_plan.md` (`#3017`, PR `#3019` in Train 48C
    `#3027` at `e5ab9682`).
  - Generalized `/wizard` and `/v1/cases` from `WindFarmInputs` to multi-technology `ProjectInputs`
    (`#3016`, PR `#3020` in Train 48C `#3027` at `7aea74ef`) and bound live South Asia packs
    dynamically (`#3029`, PR `#3030` at `d1d87752`).
  - Landed **Wave SA-1** (`IN`/`BD`/`NP` scenario-bound jurisdiction packs and exact-rational tax
    regimes, `#3014`, PR `#3021` at `dd8ce4bf`) and **Wave SA-2** (`PK`/`BT`/`MV`, `#3028`, PR
    `#3031` at `a74dc26d`), making all 7 South Asian countries (`LK`, `IN`, `BD`, `NP`, `PK`, `BT`,
    `MV`) live.
  - Wired `hydro_resource/` natively into v14 evaluation and added
    `scenarios/nepal_mini_hydro_screening.yaml` bound to `NP 1.0.0` (`#3015`, PR `#3018` at
    `cc54f306`).
- **Full Pipeline Audit & Remediation Waves `P1`–`P4c` (`#3032`–`#3043`):** Audited full
  `run_full_pipeline_v14.py` (`emit_all=true`, excluding ANN step 2) on
  `scenarios/dutchbay_wind_bess_2026.yaml` and landed all 6 path-disjoint Dolphins:

| Wave / Dolphin | Issue | Landed PR | Commit | Scope |
|---|---|---|---|---|
| `P1` | `#3032` | `#3037` | `61e69f6b` | `dfi_native_adapter` signed high-precision float `@` text format, MC/Sobol `INFO` log reduction (`-99.66%`), temp hygiene |
| `P2` | `#3033` | `#3036` | `00e86d70` | CASPER/DBPL PDF layout and PyMuPDF font bundling (`0` `Andale-Mono`/`Courier`), `fx_report` split, `bankability_pack` name, GIS clipping |
| `P3` | `#3034` | `#3035` | `aa3b3588` | Wariyapola 220 kV `grid:` reconciliation, COD/phasing metadata, remove retired `F-5` wording from `F5_NON_RELIANCE_NOTICE` |
| `P4a` | `#3038` | `#3041` | `c6c45d8e` | Surface `fixed_debt_stress` in Lender Report PDF, fix Page 45/Page 9/Page 1 layout, Risk Register FX sign, `MC_*`/`Cashflow!AO` formats |
| `P4c` | `#3040` | `#3042` | `df501dc9` | Wind+BESS `wind_rose`, `bess_economics`/cost diagnostics, and Wariyapola/PUCSL what-if cases (`0` byte-pinned scenario edits) |
| `P4b` | `#3039` | `#3043` | `bb048fdf` | Single-binder synthesis wiring `interaction_grid`, `tech_comparison`, `grid_screen`, `ResourceTrend`, GIS plates, and compact `evidence_readiness` annex |

  Post-remediation full pipeline verification (no ANN) passed with `44/44` bit-identical KPIs,
  `-99.66%` log reduction, `0` PDF clipping, `0` LibreOffice formula errors, and `0` `F-5` wording.
- **Public Dispositions, Pipeline-Audit Lessons & Handover (`#3044`):** Added
  `docs/governance/dispositions/2026-12-29/tracker-{2541,2666,2667}.jsonl` (`46` undisposed public
  rows across `#2541`/`#2666`/`#2667`; zero `#84` touches), 4 `LESSON-01` YAML files (`122` ->
  `126` lessons), and this handover record.

## Operational lessons and traps for successor sessions

- **macOS local preflight:** Prepend `/opt/homebrew/opt/make/libexec/gnubin:/opt/homebrew/bin` so
  GNU Make 4.4.1 runs `tests/lint/test_pip_audit_allowlist.py`, and set `COVERAGE_CORE=sysmon`
  (`docs/governance/lessons/local-sysmon-xdist-lint-preflight.yaml`,
  `.agents/skills/steward/SKILL.md`).
- **Cross-platform ARM64 vs Linux x86_64 `brentq` precision:** `scipy.optimize.brentq` differs by
  1 ULP in `repr(float)` between ARM64 and Linux x86_64; compare cross-platform numeric KPIs at
  `rel_tol=1e-9, abs_tol=1e-9` and reserve SHA-256 vector digests for same-host `TRAIN-01` checks.
- **Byte-pinned scenarios and single-hash refreshes:** `scenarios/blue_whale_wind_lot5b_2026.yaml`,
  `scenarios/blue_whale_solar_bess_lot5b_2026.yaml`, and
  `scenarios/dutchbay_lendercase_2025Q4.yaml` are pinned byte for byte; never modify them, and
  refresh only changed file hashes in `docs/finance/f5_exit_evidence_1893.json`.
- **Pipeline-audit `LESSON-01` additions (`2026-12-29`):**
  - Inspect DBPL PDF fonts via PyMuPDF `page.get_fonts(full=True)` rather than poppler
    `pdffonts` (unavailable on Linux CI runners) and assert zero `Andale-Mono`/`Courier` fallback
    (`pymupdf-font-inspection-over-pdffonts-and-dbpl-bundling.yaml`).
  - Keep pinned serializer dict contracts (such as 2-key `serialize_resource_trend`) intact and
    adapt downstream bridges (`preserve-pinned-contract-keys-when-bridging-sidecars.yaml`).
  - Format signed high-precision floats (>15 significant digits, e.g. `fx.annual_depr`) as exact
    `repr(value)` text under Excel `@` format (`dfi-workbook-signed-high-precision-float-under-text-format.yaml`).
  - Derive notices from `HOLD_UNION` (`#1110`, `v15.6.1`) with zero retired `F-5` wording across
    live code/config/HTML/PDF/XLSX (`active-hold-wording-and-byte-pinned-scenario-guards.yaml`).
- **Handover resolver hygiene:** `scripts/list_session_handover_records.py` fails loudly when
  `HEAD`, the index, and the worktree handover sets differ. Never leave untracked
  `SESSION_HANDOVER_*.md` files in any checkout.

## Open work

Snapshot of live GitHub state as of 29 December 2026, 08:30 UTC (check `#2541`, `#2666`, and open
PRs before acting):

| Work | State |
|---|---|
| Governance catch-up (`#3044`) | This deliverable (`2026-12-29` dispositions ledger, 4 `LESSON-01` files, this handover) |
| Minor DBPL PDF cosmetic polish (`#3045`) | Queued sequentially after `#3044`: Page 1 HOLD callout deduplication (preserving `HOLD_UNION`), `dbpl.css` footer hairline fix, `-0.00x` What-If DSCR delta normalization |
| `#2541` tracker rollover (`config/trackers.json`) | `#2541` is at `491/500`; roll via `scripts/tracker_lineage.py roll` before hitting 500 |
| Semantic dispositions local `apply` (`#2670`) | Owner local terminal `steward_dispositions.py apply` for `2026-12-28` and `2026-12-29` public ledgers |
| `v17.0` SaaS & Bankability epics | Multi-tenant Postgres/OIDC workspace, cloud open-data screening (`ARCO-ERA5`, `PVGIS`, `NSRDB`, `GWA`, `HydroSHEDS`/`GloFAS`), BYO measurement QC, and bankable lender-pack graduation (`docs/roadmap/v17_south_asia_and_global_platform_plan.md`) |
| `ARCH-01` & single-project follow-ups (`#2697`, `#2698`, `#2674`) | `512` baselined literals remain under `#2697`; remaining `#2698` items and `#2674` hub-height follow-ups stay open |
| Lender terms, CFADS & financing (`#2295`, `#1399`, `#1991`, `#1629`, `#2060`, `#2226`) | `#2295`/`#1399` await lender term sheet; `#1991` specialist reviews open; `#1629`, `#2060`, `#2226` open |
| Accounting, BESS & CI rationalisation (`#2052`, `#2062`, `#2041`) | Open for remaining evidence-bound and regression-suite follow-ups |
| Audit & feeder evidence gates (`#1158`–`#1162`, `#1110`, `#1075`, `#1076`, `#1078`, `#924`) | Blocked on outside evidence, authenticated feeder/study packages, or named reviewers |
| Dependency & scheduled gates (`#1169`, `#1848`, `#1428`, `#919`, `#788`, `#925`) | `#1169` (`numpy 2.5`) blocked by `pandapower` `numpy<2.5`; `#1848` scheduled 2027-02-28; `#1428`, `#919`, `#788`/`#925` gated |

## Startup

1. Run `PYTHONPATH="$PWD" "$DUTCHBAY_VENV/bin/python" scripts/list_session_handover_records.py`,
   then read this record and the startup record (`docs/SESSION_HANDOVER_2026-10-05_RELEASE_15_6_1.md`).
   Read `AGENTS.md` and validate `go_with_the_flow_rules_v3_0_clean.csv` via `dutchbay_bootstrap_rules.py`.
2. Read `#2541` (checking 500-comment rollover status), `#2666`, `#2667`, and open pull requests
   before editing; confirm branch custody.
3. On Mac, verify `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv` with `check_venv.sh` (never
   delete or modify it) and prepend `/opt/homebrew/opt/make/libexec/gnubin:/opt/homebrew/bin` with
   `COVERAGE_CORE=sysmon` for local `tests/lint/` and xdist runs.
4. Record the `INTAKE-01` work item on the active roadmap tracker (`#2541` or successor) before
   editing or opening a pull request.
