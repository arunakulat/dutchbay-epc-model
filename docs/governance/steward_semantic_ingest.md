# STEWARD post-commit semantic-source ingest

The collector remains the durable source of observed GitHub events. This
projector consumes **committed** public comment observations immediately from
the existing SQLite journal into the existing historical-work review queue.
It does not interpret a comment as an instruction, authorize work, create a
semantic disposition, or acknowledge any role. Candidate and flag fields are
retrieval hints derived from public obligation IDs/references and text; actual
semantic review and role ACK remain separate.

## Existing collector integration

Role A's collector integration invokes the trusted
`scripts.steward_semantic_ingest.post_commit` API immediately after each
successful collector transaction, and at startup against the existing
committed journal. No second schedule, polling agent, external dispatcher,
webhook or cross-file SQLite transaction is needed. The caller supplies
explicit canonical paths, every public tracker from the authorized tracker
registry including predecessors, the independently established restricted
tracker ID, and a trusted general-registry rebuild/verify callback. The
collector must catch exceptions from this separate stage, persist sanitized
projection/registry health independently of the raw collector's health, and
retry at startup or the next successful collection without discarding any
committed source events. A startup state whose anchors have not yet been
initialized is refused until a consistent collection commits.

```python
# In the existing collector's controlled post-commit integration, after
# raw collection has committed and with independently validated paths:
result = post_commit(
    journal_path,
    historical_work_path,
    public_trackers=registry.all_trackers(),
    restricted_tracker=restricted_tracker_id,
    refresh_general=refresh_and_verify_general_registry,
)
```

The callback rebuilds and verifies the **general** registry under its usual
private destination controls, never the restricted registry. It must raise
on failure. It is retried even if the next history projection has no delta:
a previous search refresh could have failed after the history transaction
committed. The caller's integration and deployment are separate from this
source-only module, and must be qualified under the actual collector release
before use. Existing history/registry read-only status and alerts must
distinguish collector health, projection lag, search freshness, semantic
review backlog and role-specific ACK backlog.

## Collector wiring (Role A, #2541/7823721351)

`scripts/steward_persist.py run` takes two optional paths, given together or not
at all: `--semantic-history` (the historical-work database) and
`--general-registry` (the general-lane search index). With them, the collector:

- calls `post_commit` once at startup against the committed journal, and again
  after every successful collection (never inside the collection transaction);
- passes every tracker in `config/trackers.json` (all lineages, predecessors
  included) and the restricted tracker from `steward_registry.PRIVATE_TRACKERS`;
- refreshes the general registry with `steward_registry.build` and then
  `verify`s it, so the callback raises on any failure;
- catches every failure of this stage, logs only the exception class, and writes
  `semantic-projection.json` (status `OK` or `RETRY`, times, exception class,
  last success) privately in the state directory. `health` shows it as
  `semantic_projection` beside, never inside, the collector's `stale` flag;
- never acknowledges a consumer and never alters collector health or its retry
  deadline. A failed stage simply runs again on the next cycle.

`source_digest` now also pins `steward_semantic_ingest.py`, `steward_registry.py`,
`steward_volume.py`, `tracker_lineage.py` and `config/trackers.json`. `launch-agent` accepts the same
two options.

### Deployment through the recovery configuration

The private recovery configuration (`scripts/steward_recovery/config.py`) takes
two optional keys, given together or not at all:

- `semantic_history`: CAMP's history database, directly inside `camp_dir`
  (for example `historical-work.sqlite3`);
- `semantic_registry`: a private `.sqlite3` path outside Git, outside every
  state root and different from the dispatch and inbox databases.

With both keys, `scripts/steward_recovery/launch.py` appends
`--semantic-history <history> --general-registry <registry>` to the collector
command, in the same order as `steward_persist launch-agent`.
`scripts/camp_launch_parity.py` accepts either the 13-argument collector command
or this 17-argument form. A configuration without the keys generates the same
LaunchAgent as before. Switching the keys on is an owner-approved Mac step: back up
first, then regenerate and reload the collector.

## Replay and failure semantics

- Uses the existing historical-work lock and schema, never creates/replaces
  the live database, and reads raw journal in one read-only transaction.
- On first invocation, replays all retained source events (including
  intermediate edits, even if the current comment has since changed).
  Subsequent invocations replay only events after the independent
  `semantic_event_cursor_v1` stored in history meta.
- Records the exact observed body version by SHA-256 and preserves earlier
  versions. A deletion or hidden observation withdraws the current marker
  without deleting the retained source. Earlier baseline-only sources
  absent from current journal are not automatically removed.
- Verifies lineage, anchor census, latest event payload versus current
  comment, and the entire visible source census. The checkpoint binds
  journal device/inode, exact last-event digest, public lineage and
  restricted identity. The journal's volume UUID is kept beside it as
  `semantic_event_volume_uuid_v1`, written by the first successful run that can read
  it. After a restart, a changed device number is accepted only if the inode and that
  UUID still match and the last-event digest is unchanged. A replaced journal requires deliberate recovery
  reconciliation; a corrupt cursor is never reset.
- Source versions, current-version markers and checkpoint commit together;
  any source inconsistency or writer-lock conflict leaves the prior
  checkpoint intact. Sequence gaps are not synthesized. A new body version
  stays review-required unless its exact source already has a genuine
  disposition. Existing private sources, obligations, dispositions and raw
  ACKs are untouched. The retained raw event stream separately preserves
  same-body metadata edits.
- First replay may expose historical intermediate versions that need
  semantic review, not only newly visible comments. Current and historical
  review work must remain distinguishable.

## Explicit source-only diagnostic

Use the governed runtime with the approved **existing** private history
database, verified backup and explicit tracker lineage. The diagnostic is
not a persistent service installer. For local candidate qualification use
a backup-derived private copy of history, not the operational database.

```sh
python -m scripts.steward_semantic_ingest \
  --journal /private/events.sqlite3 \
  --history /private/candidate/historical-work.sqlite3 \
  --public-tracker "$FIRST_PUBLIC_TRACKER" \
  --public-tracker "$SUCCESSOR_PUBLIC_TRACKER" \
  --restricted-tracker "$RESTRICTED_TRACKER"
```

Pass *all* public trackers, not just the illustrative two. Successful
output contains bounded counts and the exact source cursor, not raw
comment bodies. Exit 75 indicates a busy writer; exit 2 refuses invalid or
unavailable projection. The CLI does not refresh the registry; the
post-commit API does this through the separately trusted callback.

Qualification requires replay/idempotence, edited/deleted source versions,
invalid lineage/identity/census, lock failure/retry, journal replacement,
corrupt cursor, search-refresh retry and existing-disposition isolation.
No actual independent review or operational deployment is implied.
