# Session handover — 3 December 2026: adopted runtime and CAMP queue

> **Superseded on 24 December 2026** by [`SESSION_HANDOVER_2026-12-24_ALL_SCENARIOS_AND_MERGE_TRAINS.md`](SESSION_HANDOVER_2026-12-24_ALL_SCENARIOS_AND_MERGE_TRAINS.md). Read that record first.

## Continuity and scope

This successor's predecessor is
[`SESSION_HANDOVER_2026-12-03_NETCDF_ABI_DRAFT.md`](SESSION_HANDOVER_2026-12-03_NETCDF_ABI_DRAFT.md).
It supersedes that record's pre-merge runtime, dependency-PR and remaining-gate
snapshot. It carries forward the **v15.6.1 startup record**,
`docs/SESSION_HANDOVER_2026-10-05_RELEASE_15_6_1.md`, the declared work-list
and capability pointers in the 26 November predecessor, and every applicable
source, review, owner-approval, publication and reliance boundary. Historical
test receipts stay historical; their counts are not new qualification results.

Work item: #2114, related #2086 and #2074, capability tracker #1353.
Writer/session label: Codex runtime-continuity-20261203, the owner-directed
chat that received "update handover to new environment and continue tasks".
This label does not assert another session's UUID or transfer its custody.
The PR evidence pack, not this enclosing record, identifies final subject
objects, verification and independent review disposition.

No release, project run, design acceptance, source admission or HOLD withdrawal
is established by this handover. The #1110 Board/lender circulation HOLD,
F-5 intra-year CFADS/DSCR restriction and v15.6.1 reliance boundary stand.
The WHALE-DBBW-IMR-01 PLAN ONLY/HOLD and standalone #79 boundaries remain
unchanged where applicable. No existing owner-specific approval is waived.

## Verified dependency delivery and runtime adoption

The live GitHub API confirmed [PR #2090](https://github.com/arunakulat/dutchbay-epc-model/pull/2090)
merged on 3 December 2026 at 07:13:36 UTC (12:43:36 SLT), at
`61d06080c4c2148fb9285aa739231c75ba141444`. Its final merged head was
`787bd53a9b843c049f0d1262110cb059ae2b79b3`, not the original frozen draft
head `423c88b2`. The [landing receipt](https://github.com/arunakulat/dutchbay-epc-model/issues/1353#issuecomment-7370755795)
records the independent domain/assurance bindings and post-landing check.
That is recorded delivery evidence, not independent review by this writer.

The [separate owner-authorized runtime-adoption receipt](https://github.com/arunakulat/dutchbay-epc-model/issues/2086#issuecomment-7371170628)
records the netCDF4-only update, rollback procedure, successful `pip check`,
environment validation and 16 warning-strict ARCO tests. This session did not
repeat the update or those tests. It independently read installed package
versions and reran `check_venv.sh` against the active checkout.

| Observed item | Current value |
|---|---|
| Governed runtime | `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv` |
| Resolved runtime prefix | `/Volumes/Data backup/MacMini_Downloads/Dutchbay_EPC_Model/.venv` |
| Python | 3.12.16 |
| netCDF4 | 1.7.5.1.post1 |
| NumPy / PyWake | 2.4.6 / 2.6.19 |
| Environment validation | PASS; 316 locked distributions, none absent; no editable install or foreign-checkout imports |
| Rules bootstrap | PASS; 79 active v3.0 rules from the active checkout's canonical CSV |
| Observed main / product version | `5fe6e36501591de711968267f5e114e28f76bcc9` / 15.37.0 (initial snapshot: `4305804b2c2536a4325ecf5a95d5433aa240fd31`) |

**#2086 remains OPEN** in the live tracker. Adoption is recorded, but this
handover neither closes that issue nor declares every acceptance/cleanup gate
complete. Reconcile its acceptance criteria and current authority with the
responsible coordinator before closure. Do not replay the old upgrade or its
rollback command merely because a historical draft names it.

## CAMP continuation: reconcile live objects before acting

The [owner-directed CAMP-02–06 handover](https://github.com/arunakulat/dutchbay-epc-model/issues/1353#issuecomment-7369674625)
remains the scoped programme plan, with the following snapshot corrections.
The GitHub open-PR collection and complete changed-path lists were checked;
there were 44 open PRs at this observation. This table records delivery state,
not engineering acceptance or permission to mutate another writer's branch.

| Work | Observed delivery state | Remaining action |
|---|---|---|
| CAMP-02 / #2086 | #2090 merged; shared runtime adopted as above | Reconcile issue acceptance/closure and retained qualification evidence; do not redo the upgrade |
| CAMP-03A | #2096 landed through train #2108; main now includes the distribution CLI | Read current canonical interfaces before dependent work |
| CAMP-03B1 | #2098 OPEN/DRAFT, head `c5adf3ab93da14f9ec6199fa71d044d0736fc1b5`; car of active train #2112 | Respect merge-queue custody and exact-head review/CI gates |
| CAMP-03B2 / B3 | #2100 and #2101 OPEN/DRAFT | Preserve their current owners; reconcile chronology, wake and uncertainty interfaces |
| CAMP-03C / D / E / F | #2106 / #2109 / #2110 / #2113 OPEN/DRAFT | Drafts already exist: inspect receipts, source bytes and independent review status; do not start duplicates |
| CAMP-03B4 | External mast/OEM/site/source and engineering evidence gate remains | Obtain admissible evidence; synthetic controls cannot establish site suitability |
| CAMP-04 | Integrated exact-head qualification remains outstanding | Reconcile accepted upstream interfaces and custody, then run proportionate integration and independent R3 review; full hosted gates follow REVIEW-01 |
| CAMP-05 | Effective-YAML G0 review and derived-delta G1 approval remain separate gates | Obtain the applicable owner decisions before actual project execution or final project reports |
| CAMP-06 | Bounded preservation and retirement, not blanket cleanup | Retire only eligible owned state under CLEANUP-01; preserve unmerged work and every surviving HOLD |

The live merge coordinator and merge-queue manager retain their recorded
roles. This writer does not acquire merge authority, another worktree's lease,
independent acceptance or runtime-update permission from the table. Refresh
#1353, #1713, #1714, #2074, all open PRs and their heads before the next edit.
The parent issue's old "research and intake only" text and historical handover
snapshots are not substitutes for later delivery receipts and live PR state.

## Startup and next bounded work

1. Resolve the handover chain using the governed interpreter; read its newest
   record and the carried-forward startup record. Read live AGENTS.md and the
   applicable canonical CSV / RECRUIT-01 controls. Verify actual ownership,
   branch, clean state, environment, main and overlapping PRs before editing.
2. Use the persistent governed runtime with the active checkout first on
   PYTHONPATH. Do not create another venv or modify the shared environment.
   A successful `check_venv.sh` is environment evidence; it is not qualification
   of an actual project run or every optional analytical surface.
3. PR `#2115` (`dutchbay_bootstrap.py` governed environment resolution via
   `dutchbay_environment.resolve_environment`, invalid-selection refusal,
   portable-host policy, and focused regression coverage) has now landed on
   `origin/main` (`5fe6e36501591de711968267f5e114e28f76bcc9`), so no
   `dutchbay_bootstrap.py` repair is pending. Do not create a replacement venv.
4. Continue unblocked, nonoverlapping draft implementation or qualification
   within the owner's existing scope. Record genuine blockers and revisit
   triggers. Actual project execution, private publication and owner-gated
   Ready/merge transitions require their own existing decisions.

## Execution limits and evidence location

Desktop Commander terminal execution and file reading succeeded on
Arunas-Mac-mini.local. The separate Codex project/worktree API remained
unavailable; the owner explicitly confirmed DutchBay_EPC_Model association.
The primary checkout was clean and read-only for this task. The writer used
an independent local clone and exclusively owned linked worktree under
`/tmp/dutchbay-continuity-RJAXW3/`, with the same governed external runtime.
The code and record changes are retained by the branch/PR once published;
temporary paths are not durable sole sources.

Shell Git network access could not resolve github.com. Current protected-main
identity was fetched through the GitHub connector and matched to local
HEAD/origin/main. The normal R25 script's network-dependent result must be
reported as unavailable, never relabelled PASS. The final evidence pack
records the exact local/API identity checks and any remaining delivery limits.
No platform restriction was bypassed and no primary Git metadata was changed.
