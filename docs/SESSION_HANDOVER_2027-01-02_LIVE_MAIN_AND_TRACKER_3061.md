# Session handover — 2 January 2027: live main after v16.2.3 and tracker #3061

## Continuity and scope

This record's predecessor is
[`SESSION_HANDOVER_2026-12-29_V16_AND_PIPELINE_AUDIT_COMPLETE.md`](SESSION_HANDOVER_2026-12-29_V16_AND_PIPELINE_AUDIT_COMPLETE.md).
It replaces that record's `origin/main` SHA, version, module-coverage and tracker
counts, completed milestones, and open-work list while carrying forward its active HOLDs,
owner directions (all-scenarios rule, `ARCH-01` config-first discipline, labelled placeholders,
and battery-analysis sequencing), runtime, review and owner-approval boundaries, and historical
receipts (`docs/reviews/runtime-continuity-20261203/`). The **v15.6.1 startup record**,
`docs/SESSION_HANDOVER_2026-10-05_RELEASE_15_6_1.md`, remains the startup record.

Work item: `#3061#issuecomment-8309141963`. Snapshot of 2 January 2027 (base `origin/main`
`89ad313a2a85adbfd0733969145a8fe3d50498f4`). Where this snapshot differs from the live trackers,
the live trackers win.

It releases nothing. It withdraws no HOLD, admits no source and approves no design.

## State on 2 January 2027

| Item | Value | Where to check it |
|---|---|---|
| `origin/main` | `89ad313a2a85adbfd0733969145a8fe3d50498f4` | `git log origin/main` |
| Version | `16.2.3` (`pyproject.toml` matches). Tag `v16.0.0` remains the latest v16 tag | `VERSION`, `git tag --list 'v16*'` |
| Rules | `82` active v3.0 rules; CSV SHA-256 `30badb2586dcfeeb39ee29fd1d66676eab781c0408d5500ab347215b344c1bab` | `dutchbay_bootstrap_rules.py` |
| Module coverage map | `0` unreached; `pipeline 331`, `emitter 113`, `script 46`, `web 34`, `retired 6` | `docs/MODULE_COVERAGE_MAP.md` |
| `LESSON-01` register | `126` lessons, `ok: true`, coverage `22` / `72` / `32` | `python scripts/lessons_register.py` |
| Roadmap and intake | `#3061` (`71`/`500`; continues `#2541` and `#1353`) | `config/trackers.json` |
| Merge queue and landings | `#2666` (`136`/`500`; continues `#1713`) | `config/trackers.json` |
| Agent messages | `#2667` (`212`/`500`; continues `#1714`) | `config/trackers.json` |
| Changelog | Last published heading `v16.0.0 - 2026-12-28`; `[Unreleased]` empty; `46` pending fragments | `CHANGELOG.md`, `changelog.d/` |
| Governed Python 3.12 runtime on Mac | `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv` (Python `3.12.16`, `check_venv.sh` `PASS` — protected) | `DUTCHBAY_VENV=/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv ./check_venv.sh` |
| RAG `origin/main` | `8d4a45aecbc40dd6f4ba725ce1c52f592d8491fc` | `DutchBay_RAG` |

## Holds

- **In force:** `#1110` (Board and lender release), `v15.6.1` (reliance boundary), `HOLD-79-80`,
  `HOLD-1110`, `TEST-02 NOT_READY`, `#924`, Met Mast `617725`.
  `analytics.run_identity.HOLD_UNION == ("#1110", "v15.6.1")`.
- **Lifted:** `F-5`, by Owner directive on 21 December 2026
  (`#2541#issuecomment-7913946984`, `#1893`, `#2646`). Output notices continue to carry
  `#1110` and `v15.6.1` non-reliance. Never emit retired `F-5` claim prose in live code,
  config, HTML, PDF, or XLSX (`tests/lint/test_active_hold_wording_2541.py`).

## Completed since 29 December 2026

- Roadmap tracker `#2541` rolled to `#3061` (`#3062`). `#2541` remains open as history.
- Wave Global-1a Southeast Asia packs `VN`/`ID`/`PH` (`#3075`). Scenario bindings now cover
  `LK`, `IN`, `BD`, `NP`, `PK`, `BT`, `MV`, `VN`, `ID`, and `PH`
  (`conf/jurisdiction_scenario_bindings.yaml`).
- Screening registry and BYO measurement QC (`#3050`); `/v1/screening/*` (`#3060`);
  workspace store (`#3048`); JWT `jti` revocation and `/v1/workspaces` (`#3049`);
  commercial quotas, API keys, webhooks (`#3066`); PWA foundation (`#3074`).
- Default-off BESS SPV CFADS toggle (`#3063`); deterministic BESS MILP dispatch (`#3051`).
- Canonical Python code-review skill (`#3068`).
- Finance, API, report, CI, and corpus fail-closed hardening through `#3113`.
- `VERSION` moved from `16.0.0` to `16.2.3` across KPI-material landings. `CHANGELOG.md`
  was not compiled in those PRs (`DOC-02`).

## Stale surfaces that successors must not treat as live

- `AGENTS.md`, `CLAUDE.md`, `README.md`, `Rules to follow.md`, the repository steward
  skill, the pull-request template, and CSV `INTAKE-01` / `CLEANUP-01` still name `#2541`
  as the current intake successor. Live registry tail is `#3061`. Draft PR `#3083` is the
  existing carrier for that rule-file correction; do not open a duplicate.
- `README.md` still describes live scenario binding as `LK` only and a two-week South Asia
  plan. Read `conf/jurisdiction_scenario_bindings.yaml` before repeating that sentence.
- The 29 December handover still names `#2541` at `491/500` and `VERSION 16.0.0`.

## Operational lessons and traps for successor sessions

- Follow `config/trackers.json` for the current intake and cleanup tails. Predecessor
  issues stay readable.
- macOS local preflight: prepend `/opt/homebrew/opt/make/libexec/gnubin:/opt/homebrew/bin`
  and set `COVERAGE_CORE=sysmon`.
- `ruff.toml` lints `tests/` and `scripts/`. Name every changed Python path.
- Byte-pinned scenarios remain pinned; refresh only the hashes a change actually moves.
- Handover resolver hygiene: never leave an untracked `SESSION_HANDOVER_*.md` in a checkout
  that other sessions use. Write successors in a dedicated worktree.
- `LESSON-01`: search `docs/governance/lessons/` before design. After a tracker roll,
  re-read the registry (`follow-live-tracker-registry-after-rollover.yaml`).

## Open work

Snapshot of live GitHub state as of 2 January 2027 (check `#3061`, `#2666`, `#2667`, and
open PRs before acting):

| Work | State |
|---|---|
| Rule files still name `#2541` | Draft `#3083`, behind `main`; existing carrier |
| Open trains | `#3116`, `#3110`, `#3108` |
| Other open PRs | `#3101`; drafts `#3087`, `#3086`, `#3084`, `#3081`, `#3080`, `#3079`, `#3078`, `#3077`, `#3076`; Dependabot `#3073`, `#3072`, `#3071`, `#3070` |
| Pending changelog fragments | `46` files; compile only at a release cut or owner-authorized flush |
| `v17.0` SaaS and bankability epics | `docs/roadmap/v17_south_asia_and_global_platform_plan.md` |
| Surviving evidence and HOLD gates | `#1110`, `#924`, lender-term issues, met-mast `617725` |

## Startup

1. Run `PYTHONPATH="$PWD" "$DUTCHBAY_VENV/bin/python" scripts/list_session_handover_records.py`,
   then read this record and the startup record (`docs/SESSION_HANDOVER_2026-10-05_RELEASE_15_6_1.md`).
   Read `AGENTS.md` and validate `go_with_the_flow_rules_v3_0_clean.csv` via `dutchbay_bootstrap_rules.py`.
2. Read `config/trackers.json`, then `#3061` (or the live roadmap tail), `#2666`, `#2667`,
   and open pull requests before editing; confirm branch custody.
3. On Mac, verify `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv` with `check_venv.sh`
   (never delete or modify it).
4. Record the `INTAKE-01` work item on the active roadmap tracker before editing or opening
   a pull request.
