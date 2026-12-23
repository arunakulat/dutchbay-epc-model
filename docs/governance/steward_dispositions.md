# Semantic dispositions: record, repeat, check, undo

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
a ledger that names the restricted tracker.

`2026-12-23/` is the first ledger (#2670): 695 verdicts judged against main
`fdcc7c6fc0bfae792914d794fb974cd4657dfb58`. One agent wrote them; no second reader has
checked them. The nine restricted verdicts of that run are kept privately and are not here.

## Judge the comments

1. Ingest first, so that the newest comments are in the register.
2. Take every current comment without a verdict, and every one marked `REVIEWED_OPEN`.
3. Read the comment. Look up the live state of each issue and pull request it names; a
   closed pull request may still have landed inside a merge train.
4. Write one ledger line. Say why, cite the evidence, and give the next action.
   Keep one record open for each unfinished matter, and point its copies at that record.

## Record them

Check the ledger. This opens no database:

```sh
python -m scripts.steward_dispositions check docs/governance/dispositions/2026-12-23/*.jsonl
```

Apply it. Stop the collector first, and run this in the owner's own terminal:

```sh
python -m scripts.steward_dispositions apply docs/governance/dispositions/2026-12-23/*.jsonl \
  --journal-dir "$STEWARD_PERSIST_DIR" --history-dir "$CAMP_DIR" --backup-root "$BACKUP_DIR"
```

The steps run in this order, and the first failed check stops the run:

1. Back up the journal, the register and the search index, and check each copy.
2. Re-link the register to its journal if only the disk number changed (see below).
3. Collect the trackers once, unless `--no-collect` is given.
4. Record the verdicts with the installed recorder, whose SHA-256 must equal the pin in
   `scripts/camp_runtime/__init__.py`, then read every verdict back.
5. Rebuild and verify the search index, then write `receipt.json` beside the backup.

A second run with the same ledger writes nothing. A verdict that is already closed and
differs from the ledger stops the run unless `--replace` is given, because it may be newer.
If GitHub collection fails, no verdict is written.

## After a Mac restart

The register identifies its journal by device number and inode. macOS can give a disk a new
device number at restart, and ingest then refuses to run. Step 2 accepts the new number only
if the inode and the digest of the last ingested event both still match. Anything else is a
different journal; stop and reconcile it by hand.

## Undo

Each run leaves `before-dispositions-<UTC time>/` with the three databases and a manifest of
their SHA-256 digests. Verdicts live only in the register, so undoing a run needs only that
file. With the collector stopped, check the digest, move the register's `-wal` and `-shm`
files aside if they exist, and copy the backup over `historical-work.sqlite3`. Then run the
tool or the collector once: it replays any later events from the journal and rebuilds the
search index.

## Limits

- The restricted tracker has no ingest route here.
- A comment edited after judgement gets a new version, and that version needs its own verdict.
