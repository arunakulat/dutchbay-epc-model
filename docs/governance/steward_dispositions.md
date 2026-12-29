# Semantic dispositions: check, record, repeat, undo

A **disposition** is one verdict on one exact version of a tracker comment. It sorts the
comment. It accepts no work, closes no issue and changes no HOLD.

| Verdict | Meaning |
|---|---|
| `REVIEWED_OPEN` | Something this comment asks for is still owed. |
| `REVIEWED_STANDING_DIRECTIVE` | An owner instruction that still applies. |
| `REVIEWED_SUPERSEDED` | A later record, named as evidence, replaces it. |
| `REVIEWED_SCOPED_RECEIPT` | It proves one finished step and nothing more. |
| `REVIEWED_HISTORICAL` | No action is left in the comment itself. |

## Ledger

`docs/governance/dispositions/<date>/tracker-<number>.jsonl` holds one verdict per line,
bound to the SHA-256 of the comment text it judged. Public trackers only: the tool refuses
a published ledger that names the restricted tracker, also as evidence. `judged` is the UTC time of
the judgement; the tool uses it to tell an older verdict from a newer one, and refuses a
future time.

`2026-12-23/` is the first ledger (#2670): 695 verdicts judged against main
`fdcc7c6fc0bfae792914d794fb974cd4657dfb58`. One agent wrote them; no second reader has
checked them all. The nine restricted verdicts of that run are kept privately and are not
here. Independent review then found faults in it, and 41 records were judged again the same
day; their `judged` time is later than the rest. They are: one hold recorded as standing
that the owner had lifted (`1713/7209027885`), directives that later owner decisions had
narrowed, one missing open record for #788 and #925 (`1353/7601936026`), 27 copies that did
not name the record keeping their point open, and two comments first taken for copies:
`1353/7678897970`, which is open on its own record, and `1714/7687235906`, which is finished.

`2026-12-25/` is the second ledger: 155 verdicts judged against main
`4b3b33dcea0408f754b5545a767ad3e29bcdde1a`. It covers the 146 public comments that had no
verdict and were posted before 09:05 UTC on 25 December, and judges nine earlier ones again:
seven are finished or moved to another record, one was replaced when the owner moved the
roles, and one has less left to do. One agent wrote it. A comment posted later needs the next
ledger.

`2026-12-26/` is the third ledger: 312 verdicts judged against main
`7b6dcccb3c0f3f4a9a0cc4ba366ba2eaed95a635`, covering all 312 public comments that had no
verdict and were posted through `2026-12-26T20:54:34Z` (cutoff `2026-12-26T20:55 UTC`):
`#2541` (119), `#2666` (48) and `#2667` (145). Public trackers only; it contains zero
restricted-tracker references and leaves the 11 open follow targets from `2026-12-25/`
unchanged. The amended version of `1713/7544869659` already carries a closed
`IMPORTED_LEDGER_DISPOSITION` verdict in the register, so it is omitted here rather than
overwritten without an explicit `--replace` decision. One agent wrote it. A comment posted
after the cutoff needs the next ledger.

`2026-12-28/` is the fourth ledger: 115 verdicts judged against main
`454f644f23166b2352496bedfb54484188b7fd98` (`v16.0.0`), covering all 115 undecided public
comment versions posted through `2026-12-28T01:37:17Z` (`#2541` (69), `#2666` (22), and
`#2667` (24): 82 current versions plus 33 pre-edit superseded versions). Public trackers
only; it contains zero restricted-tracker references (`#84` untouched) and carries no
implicit HOLD changes. One agent wrote it. A comment posted after `2026-12-28T01:37:17Z`
needs the next ledger.

`2026-12-29/` is the fifth ledger: 46 verdicts covering the Wave SA-1/SA-2 and Pipeline-Audit
Remediation Wave comments on `#2541` (20), `#2666` (12), and `#2667` (14).

`2026-12-29-refresh/` is the sixth ledger: 60 stale-open refresh verdicts judged at
`2026-12-29T15:15:00Z` against main `50fac9e3b248582801e8848ccb610367eced133d` (`#1353` (11),
`#1714` (6), `#2541` (39), and `#2667` (4)), transitioning 60 previously `REVIEWED_OPEN`
public tracker comments whose engineering deliverables have since landed on `origin/main` or
closed with durable reconciliation receipts (`#3061#issuecomment-8190102428` and
`#2210#issuecomment-8190054198`), including two follow targets from `2026-12-25/`
(`2541/7998980797` and `2667/8061329497`) now settled on `main`. Public trackers only; zero
restricted-tracker references (`#84` untouched) and zero HOLD changes.

## Judge the comments

1. Ingest first, so that the newest comments are in the register.
2. Take every current comment without a verdict, and every one marked `REVIEWED_OPEN`.
3. Read the comment. Look up the live state of each issue and pull request it names; a
   closed pull request may still have landed inside a merge train.
4. Write one ledger line. Say why, cite the evidence, and give the next action.
   Keep one record open for each unfinished matter. Name that record in each copy's reason
   and cite it as evidence.
5. Before calling an owner instruction standing, search the later comments on every tracker
   for a decision that lifts or narrows it.

## Record them

This section is for the public trackers. The restricted tracker has its own section below.

Check the ledger. The first form opens no database. The second also records the ledger on a
throwaway copy of the register, with the recorder's own rules, and changes nothing else:

```sh
python -m scripts.steward_dispositions check docs/governance/dispositions/$DATE/*.jsonl
python -m scripts.steward_dispositions check docs/governance/dispositions/$DATE/*.jsonl \
  --config "$STEWARD_CONFIG"
```

`$DATE` is the folder of the ledger. `$STEWARD_CONFIG` is the settings file that the backup and the watchdog use
(`steward_recovery.md`). It names the journal, the register (`semantic_history`) and the
search index (`semantic_registry`). The tool has no path of its own for any of them, so it
rebuilds the same search index as the collector.

Apply it. Stop the collector first, and run this in the owner's own terminal:

```sh
python -m scripts.steward_dispositions apply docs/governance/dispositions/$DATE/*.jsonl \
  --config "$STEWARD_CONFIG" --backup-root "$BACKUP_DIR"
```

If another program holds the register's lock, the tool waits up to 20 seconds for it.

The steps run in this order, and the first failed check stops the run:

1. Back up the journal, the register and the search index, and check each copy.
2. Re-link the register to its journal if only the disk number changed (see below).
3. Collect the trackers once, unless `--no-collect` is given.
4. Rehearse the whole ledger on a copy of the register, then record it with the installed
   recorder, whose SHA-256 must equal the pin in `scripts/camp_runtime/__init__.py`, and
   read every verdict back.
5. Rebuild and verify the search index, then write `receipt.json` beside the backup.

If GitHub collection fails, or the rehearsal refuses any record, no verdict is written. The
recorder commits 100 verdicts at a time, so a fault of the machine itself, such as a full
disk, can still stop step 4 or 5 part-way. The message then says that verdicts may be in the
register and names the backup to undo.

A second run with the same ledger writes nothing. An open verdict that is older than the
ledger's judgement moves forward. The run stops if a verdict that differs is already closed,
or was recorded after the ledger was judged. The message lists each one. Read them, then
name every verdict that the ledger should overwrite: `--replace 1713/7209027885`.

## The restricted tracker

The collector does not read the restricted tracker, and nothing about it belongs in this
repository. Its ledger is a private file with the same fields. Keep it outside every Git
folder with owner-only access (`chmod 600`); the tool refuses it otherwise. A restricted
verdict cites restricted comments only, and a public verdict public ones only.

1. Read the tracker's comments into the register. This backs up first, gives no verdict and
   prints counts and comment numbers, never text. The collector may keep running.

   ```sh
   python -m scripts.steward_dispositions read-restricted \
     --config "$STEWARD_CONFIG" --backup-root "$BACKUP_DIR"
   ```

   The read must return as many comments as GitHub counts before and after it. If not,
   nothing is stored. An edited comment gets a new version that needs its own verdict. A
   deleted comment stays in the register, but no longer as a current one.
2. Judge every comment that the output lists as undecided, and write the private ledger.
3. Check it, then stop the collector and apply it in the owner's own terminal. The steps,
   the rehearsal, the read-back and `undo` are the same as for a public ledger, except that
   step 3 reads the restricted tracker instead of the public ones.

   ```sh
   python -m scripts.steward_dispositions check "$LEDGER" --lane restricted \
     --config "$STEWARD_CONFIG"
   python -m scripts.steward_dispositions apply "$LEDGER" --lane restricted \
     --config "$STEWARD_CONFIG" --backup-root "$BACKUP_DIR"
   ```

The search index that the collector rebuilds holds public trackers only and stays that way.
A restricted index is a separate private file, built by hand (`steward_registry.md`).

## After a Mac restart

The register identifies its journal by device number and inode. macOS can give a disk a new
device number at restart, and ingest then refuses to run. Step 2 accepts the new number only
if the inode and the digest of the last ingested event both still match. If the register
already holds the disk's permanent ID (`semantic_event_volume_uuid_v1`), that must match too.
If it does not hold one yet, ingest alone refuses with "journal continuity or lineage
mismatch"; step 2 links the register and the next ingest records the ID. Anything else is a
different journal; stop and reconcile it by hand.

## Undo

Each run leaves `before-dispositions-<UTC time>/` with the three databases and a manifest of
their SHA-256 digests. With the collector stopped, give that folder to `undo`:

```sh
python -m scripts.steward_dispositions undo "$BACKUP_DIR/before-dispositions-<UTC time>" \
  --config "$STEWARD_CONFIG" --backup-root "$BACKUP_DIR"
```

It checks the digest, backs up the present state to `before-undo-<UTC time>/`, restores the
whole register, links it to the journal's present disk number, replays the later tracker
events from the journal and rebuilds the search index. It records no verdict.

It refuses if any verdict has changed since that run ended, or if the run left no receipt.
Undo the newer run first, or give `--discard-later` to lose those verdicts. The first run,
`before-dispositions-20261223T105837Z`, used an earlier script and has no such receipt.

## Limits

- The restricted tracker is read only when the owner runs it. Nothing watches it between runs.
- An undo also removes restricted comments read since that run. The next read brings them back.
- A comment edited after judgement gets a new version, and that version needs its own verdict.
- The journal, the register and the search index must have different file names, because one
  backup folder holds all three. The tool stops before it writes anything if two are equal.
- A run killed outright prints no undo message and leaves no receipt. Its backup folder is
  complete; `undo` then needs `--discard-later`.
- A test checks that a copy names an open record. Only a reader can tell whether that record
  is about the same matter.
- The re-link compares the last ingested event only. It does not prove that the whole journal
  is unchanged.
