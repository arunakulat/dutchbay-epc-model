# Session handover — 24 December 2026: all scenarios and the merge trains

> **Superseded on 26 December 2026** by [`SESSION_HANDOVER_2026-12-26_GROK_REMEDIAL_COMPLETE.md`](SESSION_HANDOVER_2026-12-26_GROK_REMEDIAL_COMPLETE.md). Read that record first.

## Continuity and scope

This record's predecessor is
[`SESSION_HANDOVER_2026-12-03_RUNTIME_ADOPTED_AND_CAMP_QUEUE.md`](SESSION_HANDOVER_2026-12-03_RUNTIME_ADOPTED_AND_CAMP_QUEUE.md).
It replaces that record's rule count, version, trackers, F-5 statement and list of open drafts.
Its runtime adoption receipts, its account of the CAMP gates and every source, review and
owner-approval boundary still stand. The **v15.6.1 startup record**,
`docs/SESSION_HANDOVER_2026-10-05_RELEASE_15_6_1.md`, is carried forward as the startup record.

Work item: #2673. Written by the cloud writer of the owner's request of 23 December 2026,
"Remedy and resolve all issues that needs no outside evidence". This is a snapshot of
24 December, 23:55 UTC. Where it differs from the live trackers, the trackers are right.

It releases nothing. It withdraws no HOLD, admits no source and approves no design.

## State on 24 December 2026

| Item | Value | Where to check it |
|---|---|---|
| `origin/main` | `629a7c39` (train 8 landed: #2741, #2725) | `git log origin/main` |
| Version | 15.39.2. #2726 takes 15.39.3 | `VERSION` |
| Rules | 82 active v3.0 rules | `dutchbay_bootstrap_rules.py` |
| Roadmap and intake | #2541 (continues #1353) | |
| Merge queue and landings | #2666 (continues #1713) | |
| Agent messages | #2667 (continues #1714) | |
| Runtime on the owner's Mac | `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv`, not checked from this cloud session | `check_venv.sh` on the Mac |

## Holds

- **In force:** #1110 (Board and lender release), v15.6.1 (reliance boundary), HOLD-79-80 and
  HOLD-1110 of the ruleset. TEST-02 remains NOT_READY.
- **Lifted:** F-5, by the owner on 21 December 2026 (comment 7913946984 on #2541; #1893, #2646). The
  notice on outputs still states #1110 and v15.6.1.
- **Closed since the predecessor:** #2086, by the owner's decision of 23 December (comment
  7990459944 on that issue). Do not repeat that upgrade.

## Owner's directions that shape the work

- **Every change works for all scenarios** (24 December, comment 8015413433 on #2541). Blue Whale is
  one scenario among others. No project's figures are the default for another, and tests cover
  at least two projects.
- **No hard-coded values** (`ARCH-01`). Every value comes from the scenario or a settings file.
- **Placeholders:** where outside evidence is missing, the questionnaire asks for it and the
  model uses a labelled placeholder. The three specialist reviews of #1991 are not covered.
- **Merge trains** of up to five cars, for this batch only.
- **The battery analysis** starts once the present software work is done. The last line of
  #2698 (items 14, 16 and 18 to 21) may follow it.

## Open work

The landing order is on #2666. Read it and each pull request's live head before you act.

| Work | State |
|---|---|
| Evidence guards (#2679) | #2720 landed; #2721 to #2724 are in the queue |
| Hard-coded values (#2697) | One pull request per group: #2705, #2707, #2709, #2742, #2758, #2766. Regenerate `config/arch01/baseline.json` and `docs/governance/arch01_inventory.md` after the groups land |
| Single-project scripts (#2698) | Every item that comes before the battery analysis has a pull request; the list is in the issue. #2703 extends the check that keeps them from returning, and lands late |
| CFADS remediation (#1991) | #2751 and #2765 are its last software parts. The three specialist reviews need people |
| Lender terms (#2295, #1399) | #2694 is in the queue. The remaining slices need a term sheet |
| Project life (#2712) | #2726, with the owner's choice of the stated 20 years |
| Hub height (#2674), semantic dispositions (#2670) | See the issues |
| Audit gates (#1158 to #1162), feeder evidence (#1075, #1076, #1078) | Need outside evidence or named reviewers |

Points that catch a new writer:

- #2728, #2729, #2731, #2733 and #2736 edit the same hybrid scenario: one per train.
- `docs/finance/f5_exit_evidence_1893.json` holds hashes of source files. After a change to one
  of them, refresh the hash line only.
- These files are pinned byte for byte by committed evidence:
  `scenarios/blue_whale_wind_lot5b_2026.yaml`, `scenarios/blue_whale_solar_bess_lot5b_2026.yaml`
  and `scenarios/dutchbay_lendercase_2025Q4.yaml`.
- The test shards of a draft pull request run no tests. Run every test that names a changed
  file before you ask for review.

## Startup

1. Run the resolver, then read this record and the startup record. Read `AGENTS.md` and the
   ruleset.
2. Read #2541, #2666 and #2667 and the open pull requests. Confirm who holds each branch.
3. In a cloud session, build the environment with `.claude/hooks/session-start.sh`. On the Mac,
   use the persistent runtime and do not change it.
4. Record the work item on #2541 before you open a pull request.

## Receipts kept with this record

Four receipts of the 3 December session existed only on the branch
`reviews/runtime-continuity-20261203`, commit `bf53f82eeac85b778c81ba0efe7a0eb6448510f1`. They
are now in [`docs/reviews/runtime-continuity-20261203/`](reviews/runtime-continuity-20261203/),
byte for byte. They are historical and qualify nothing on today's main. The branch also holds
four review records, which are posted in full on #2116 and #2117.

| File | SHA-256 |
|---|---|
| `bootstrap-runtime-receipt.json` | `01f50a09a7f9d26daab311db78d44062f3f7e329fd80c9626470a2e0fc1082c2` |
| `bootstrap-type-receipt.json` | `a631e52cbd540bf326840a8ab2ef22d0e7c92892cffa4f3c681ae639d8796a1a` |
| `r25-host-receipt.json` | `6b88ecc29c0e41f4b13dc6a4b2336487c79f15afa27629e7d54a9ce0c29cd829` |
| `two-worktree-published-receipt.json` | `29af4c5fb7456ea76b827d7235196a6d8af650b755ab7c352b672cd728aa2d47` |
