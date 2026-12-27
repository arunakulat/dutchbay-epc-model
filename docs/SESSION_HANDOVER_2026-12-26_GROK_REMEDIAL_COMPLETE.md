# Session handover — 26 December 2026: pipeline wiring and Grok #2 remedial complete

## Continuity and scope

This record's predecessor is
[`SESSION_HANDOVER_2026-12-24_ALL_SCENARIOS_AND_MERGE_TRAINS.md`](SESSION_HANDOVER_2026-12-24_ALL_SCENARIOS_AND_MERGE_TRAINS.md).
It replaces that record's `origin/main` SHA, version, module-coverage/lint/lesson/`ARCH-01`
counts, Grok #2 queue status, and open-work list while carrying forward its active HOLDs,
owner directions (all-scenarios rule, `ARCH-01` config-first discipline, labelled placeholders,
and battery-analysis sequencing), runtime, review and owner-approval boundaries, and historical
receipts (`docs/reviews/runtime-continuity-20261203/`). The **v15.6.1 startup record**,
`docs/SESSION_HANDOVER_2026-10-05_RELEASE_15_6_1.md`, remains the startup record.

Work item: `#2945`. Snapshot of 26 December 2026, 20:55 UTC. Where this snapshot differs from
the live trackers, the live trackers win.

It releases nothing. It withdraws no HOLD, admits no source and approves no design.

## State on 26 December 2026

| Item | Value | Where to check it |
|---|---|---|
| `origin/main` | `7b6dcccb3c0f3f4a9a0cc4ba366ba2eaed95a635` (all 14 Grok #2 Remedial Dolphins `D-01`–`D-14`, `#2906`–`#2919`, landed and closed) | `git log origin/main` |
| Version | `15.39.6` | `VERSION` |
| Rules | `82` active v3.0 rules | `dutchbay_bootstrap_rules.py` |
| Module coverage map | `0` unreached across `517` mapped modules (`320` pipeline, `112` emitter, `47` script, `24` web, `6` retired, plus `8` subsection-labelled rows) | `docs/MODULE_COVERAGE_MAP.md` |
| `ARCH-01` baseline | `707` baselined literals across `235` entries (ratcheted from `732` via `D-14` `#2919`) | `config/arch01/baseline.json` |
| `LESSON-01` register | `122` lessons, `ok: true`, `0` problems | `python scripts/lessons_register.py action=check` |
| Lint and coverage gates | Repo-wide `ruff check .` clean with `tests/` and `scripts/` un-excluded in `ruff.toml`; `hydro_resource` gated in CI coverage (`98.83%`), strict `mypy`, `Makefile`, and `bandit`; `test_script_basename_uniqueness.py` enforces unique script basenames across `184` scripts (`D-13` `#2918`) | `ruff.toml`, `.coveragerc`, `Makefile`, `tests/lint/test_script_basename_uniqueness.py` |
| Roadmap and intake | `#2541` (`428`/`500`, continues `#1353`) | `config/trackers.json` |
| Merge queue and landings | `#2666` (`76`/`500`, continues `#1713`) | `config/trackers.json` |
| Agent messages | `#2667` (`161`/`500`, continues `#1714`) | `config/trackers.json` |
| Governed Python 3.12 runtime on Mac | `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv` (Python `3.12.16`, `317` locked distributions, verified `check_venv.sh` `PASS` — protected, never delete or modify) | `DUTCHBAY_VENV=/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv ./check_venv.sh` |

## Holds

- **In force:** `#1110` (Board and lender release), `v15.6.1` (reliance boundary), `HOLD-79-80`,
  `HOLD-1110`, `TEST-02 NOT_READY`, `#924`, Met Mast `617725`.
- **Lifted:** `F-5`, by Owner directive on 21 December 2026
  (`#2541#issuecomment-7913946984`, `#1893`, `#2646`). Output notices continue to carry
  `#1110` and `v15.6.1` non-reliance (`analytics.run_identity.HOLD_UNION` and
  `F5_NON_RELIANCE_NOTICE`); never emit `F-5` claim prose in live code, config, or HTML
  (`tests/lint/test_active_hold_wording_2541.py`).

## Completed since 24 December 2026

- **Scenario-independence, `ARCH-01` & CI/BESS backlog (Trains 9–35):** Landed the 24 December
  `#2697`/`#2698` batch (`VERSION` `15.39.2` to `15.39.6`), switched CI coverage to Python 3.12
  `sysmon` (`#2810`), refreshed `.hosted_test_timing.json` (`#2803`, `#2866`), consolidated
  Dependabot lockfile bumps (`#2860`), and landed the BESS commercial/physics stack (`#2874`,
  `#2884`, `#2876`, `#2880`).
- **Pipeline Wiring Waves `W0`–`W10`, `W6b`, `W7b`:** Reduced unreached modules in
  `docs/MODULE_COVERAGE_MAP.md` to `0` across `517` mapped modules (`#2875` `W1`, `#2873` `W2`,
  `#2885` `W3`, `#2886` `W4`, `#2881` `W5`, `#2882` `W6`, `#2883` `W7`, `#2897` `W8`,
  `#2898` `W9`, `#2928` `W10` in Train 36, `#2903` `W6b`, `#2904` `W7b`).
- **Full Grok #2 Remedial Programme (`D-01`–`D-14`, `#2906`–`#2919`):** All 14 remedial dolphins
  landed and closed through `7b6dcccb` across solo PRs and Trains 36 (`#2930`), 37 (`#2933`),
  and 38 (`#2944`):

| Dolphin | Issue | Landed PR / Train | Commit | Scope |
|---|---|---|---|---|
| `D-01` | `#2906` | `#2921` | `80c181d4` | Refuse missing FX depreciation in `_fx_curve` across all validation modes |
| `D-02` | `#2907` | `#2923` (Train 37 `#2933`) | `6cc2bc5b` | HOLD-compliant verdict wording, non-reliance notice, strict report gate, `HOLD_UNION` metadata |
| `D-03` | `#2908` | `#2936` | `5405ef1e` | Fail closed on invalid USD `fx_rate`; gate three-statement report block on waterfall tie-out |
| `D-04` | `#2909` | `#2925` (Train 36 `#2930`) | `caef4709` | Boolean readiness posture, HSTS deploy gate, block CLI secret interpolation |
| `D-05` | `#2910` | `#2937` | `227fbdd7` | Align `schema_guard` for `fx.annual_depr_pct`, funded debt tranche rates, explicit `tax.interest_deductibility` |
| `D-06` | `#2911` | `#2926` (Train 36 `#2930`) | `4c209194` | Warp-or-refuse GIS CRS mismatches, bound ERA5 hull/CF, register `LESSON-01` |
| `D-07` | `#2912` | `#2931` (Train 37 `#2933`) | `4073fd2a` | ERA5 nearest-cell selection, path/zip containment, calm-shear inf guard, NetCDF `RuntimeWarning` guard |
| `D-08` | `#2913` | `#2934` | `1c56b6c7` | Fail closed on NaN/negative wind speeds, sub-annual AEP coverage, corrupt CSV cells |
| `D-09` | `#2914` | `#2939` | `a08ca641` | Emit `None` with `kpi_statuses` instead of `0.0`/`dscr_mean` sentinels for uncomputed KPIs |
| `D-10` | `#2915` | `#2938` (Train 38 `#2944`) | `56ce281b` | Harden IRR/NPV helpers and add independent lender oracles |
| `D-11` | `#2916` | `#2935` | `70d3a970` | Bound wizard/pipeline compute, cap physical & job quotas, CWE-307 login limiter, harden intake server |
| `D-12` | `#2917` | `#2941` | `901c1c1f` | Explicit pandapower `f_hz`, OpenDSS `#2761` lint, BESS LP stamps, gateway lint, HOLD tests |
| `D-13` | `#2918` | `#2940` | `7b6dcccb` | Clear `tests/`/`scripts/` Ruff backlog, un-exclude in `ruff.toml`, add `hydro_resource` cov/mypy & script basename guard |
| `D-14` | `#2919` | `#2942` (Train 38 `#2944`) | `96bcdf12` | Retire non-zero lookup defaults (`732` -> `707` `ARCH-01` baseline) and add preflight lesson |

## Operational lessons and traps for successor sessions

- **macOS local preflight:** Prepend `/opt/homebrew/opt/make/libexec/gnubin:/opt/homebrew/bin` so
  GNU Make 4.4.1 runs `tests/lint/test_pip_audit_allowlist.py`, and set `COVERAGE_CORE=sysmon`
  (see `docs/governance/lessons/local-sysmon-xdist-lint-preflight.yaml` and
  `.agents/skills/steward/SKILL.md`).
- **Cross-platform ARM64 vs Linux x86_64 `brentq` precision:** `scipy.optimize.brentq` differs by
  1 ULP in `repr(float)` between ARM64 and Linux x86_64; compare cross-platform numeric KPIs at
  `rel_tol=1e-9, abs_tol=1e-9` (as in `tests/finance/test_f5_exit_evidence_1893.py:326-333`) and
  reserve SHA-256 vector digests for same-host `TRAIN-01` invariance checks.
- **Byte-pinned scenarios and single-hash refreshes:** `scenarios/blue_whale_wind_lot5b_2026.yaml`,
  `scenarios/blue_whale_solar_bess_lot5b_2026.yaml`, and
  `scenarios/dutchbay_lendercase_2025Q4.yaml` are pinned byte for byte by committed evidence.
  After changing a source file listed in `docs/finance/f5_exit_evidence_1893.json`, refresh only
  its recorded hash entry.
- **Handover resolver hygiene:** `scripts/list_session_handover_records.py` fails loudly when
  `HEAD`, the index, and the worktree handover sets differ. Never leave untracked
  `SESSION_HANDOVER_*.md` files in any checkout.

## Open work

Snapshot of live GitHub state as of 26 December 2026, 20:55 UTC (check `#2541`, `#2666`, and open
PRs before acting):

| Work | State |
|---|---|
| README refresh (PR `#2927`) | Sole open PR (Draft): `docs: refresh README from dispositions, changelog, and trackers` |
| Semantic dispositions (`#2670`) | Catch-up pending across `#2541` (`119` undisposed), `#2666` (`48` undisposed), and `#2667` (`145` undisposed); legacy `#1353`/`#1713`/`#1714` at `0` |
| Session handover (`#2945`) | This handover record |
| `ARCH-01` & single-project follow-ups (`#2697`, `#2698`, `#2674`) | `707` baselined literals remain under `#2697`; remaining `#2698` items and `#2674` hub-height follow-ups stay open |
| Lender terms, CFADS & financing (`#2295`, `#1399`, `#1991`, `#1629`, `#2060`, `#2226`) | `#2295`/`#1399` await lender term sheet; `#1991` specialist reviews open; `#1629`, `#2060`, `#2226` open |
| Accounting, BESS & CI rationalisation (`#2052`, `#2062`, `#2041`) | Open for remaining evidence-bound and regression-suite follow-ups |
| Audit & feeder evidence gates (`#1158`–`#1162`, `#1110`, `#1075`, `#1076`, `#1078`, `#924`) | Blocked on outside evidence, authenticated feeder/study packages, or named reviewers |
| Dependency & scheduled gates (`#1169`, `#1848`, `#1428`, `#919`, `#788`, `#925`) | `#1169` (`numpy 2.5`) blocked by `pandapower` `numpy<2.5`; `#1848` scheduled 2027-02-28; `#1428`, `#919`, `#788`/`#925` gated |
| Canonical trackers (`#2541`/`#1353`, `#2666`/`#1713`, `#2667`/`#1714`) | Live intake, landings, and agent-message lineages |

## Startup

1. Run `PYTHONPATH="$PWD" "$DUTCHBAY_VENV/bin/python" scripts/list_session_handover_records.py`,
   then read this record and the startup record (`docs/SESSION_HANDOVER_2026-10-05_RELEASE_15_6_1.md`).
   Read `AGENTS.md` and validate `go_with_the_flow_rules_v3_0_clean.csv` via `dutchbay_bootstrap_rules.py`.
2. Read `#2541`, `#2666`, `#2667`, and open pull requests before editing; confirm branch custody.
3. On Mac, verify `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv` with `check_venv.sh` (never
   delete or modify it) and prepend `/opt/homebrew/opt/make/libexec/gnubin:/opt/homebrew/bin` with
   `COVERAGE_CORE=sysmon` for local `tests/lint/` and xdist runs.
4. Record the `INTAKE-01` work item on `#2541` before editing or opening a pull request.
