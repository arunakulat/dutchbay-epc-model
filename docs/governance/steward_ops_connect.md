# Connected STEWARD synchronization and inbox pilot

The pilot refreshes detached STEWARD exports into two private registry lanes.
It can replay a pinned delivery-router observation into a local inbox. Live
activation, authenticated transport, automated ACK or dispatch, active generation
selection, and historical journal repair are outside pilot scope. Existing role
channels, GitHub engineering receipts, HOLDs, and TEST-02 NOT_READY still apply.

## Detached source contract

The coordinator obtains two private, stable SQLite exports without WAL, SHM,
or rollback-journal sidecars. The authorized custodian supplies a separate
SHA-256 pin for the canonical source-evidence JSON. Use UTF-8 with sorted keys,
compact separators, and unescaped non-ASCII text for canonical JSON digests.

Include the following fields in the source-evidence object.

- `format` set to `steward-pilot-source-v2` and `source_mode` set to
  `DETACHED_EXPORTS`.
- `journal_repository`, `journal_epoch`, and a positive `journal_tip` for the
  recorded source epoch. The pilot requires a contiguous retained replay from
  sequence one and a nonempty census.
- `journal_snapshot_sha256`, `history_snapshot_sha256`, and
  `history_schema_sha256`. The snapshot pins identify the bytes produced by
  SQLite backup of each detached export. The history schema pin identifies the
  ordered SQLite catalog rows `type,name,tbl_name,sql`, including autoindexes.
- `history_repositories`, the custodian's exact tracker-to-repository map.
- `history_current_observed_through_utc`, an independently evidenced upper bound
  on when the history export's public current rows were observed. An export time
  can serve as a conservative upper bound when custody establishes it. A source's
  comment update timestamp alone gives no such bound.
- `census` containing `coverage=COMPLETE_TRACKER_COMMENT_CENSUS`, independent
  `observed_utc`, the same `epoch` and `tip`, and `trackers`. The latter has
  exactly one key per tracker in `config/trackers.json`, predecessors and
  successors alike (`1353`, `1713`, `1714`, `2541`, `2666`, `2667` and `3061`; an export
  that lacks any of them is refused). Each entry has `count`, `anchor_id`,
  `anchor_updated`, and `comments_sha256`. The digest covers the complete
  landed producer comment objects in ascending numeric comment ID order. An
  empty individual tracker has count zero, null anchors, and the digest of
  `[]`. For other trackers the anchor is the last comment by creation time and ID.

The independent census must agree with the replayed event keys, current
comments, and producer anchors. The custodian establishes census completeness
and observation time from independent evidence. Repeating the SQLite export's
own claims cannot establish either. Missing, stale, empty, or conflicting
census evidence refuses the refresh. Demotion requires the history observation
upper bound and the absent key's retained update timestamps to precede both
census observations. Older entries and dispositions are retained as history.

## Refresh and recovery

Run with the governed environment and Hydra overrides.

```bash
/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv/bin/python -m scripts.steward_ops_connect \
  history=/private/history.sqlite3 journal=/private/journal.sqlite3 \
  root=/private/pilot evidence=/private/source.json evidence_sha256=INDEPENDENT_PIN
```

The destination is private and outside Git. Source sizes, row limits, staging
space, SQLite heap, output file growth, and the build worker's elapsed time are
bounded. Parent-side filesystem operations and final worker reaping are outside
the worker timeout. Separate source exports have independent observation times.

Retain the returned `receipt_sha256` independently of the generation directory.
To retry an existing publication, supply `prior_receipt_sha256` with that
recorded value. The pilot verifies both lane files and their logical identities
against the pinned receipt and checks the general census before syncing the
parent directory. The SQLite verification and the relationship counts use the
same private image of the exact hashed bytes. Sidecars and observed mutation
cause refusal. If the pin was lost, the existing publication is ineligible for
retry. A separately authorized coordinator must establish custody and rebuild
from pinned sources in a fresh private root if needed.

The CLI reports `VISIBLE_DURABILITY_UNCONFIRMED` if directory fsync fails after
visibility and `VISIBLE_CLEANUP_UNCONFIRMED` if removal of the staging wrapper
fails after publication. Both outcomes include the receipt pin. A dot-prefixed
stage is ineligible for consumption. The complete receipt and CLI output contain
both lanes' metadata and require restricted custody. Hydra logging and output
subdirectories are disabled for normal pilot invocations.

## Router and inbox evidence

The coordinator provides the exact generation receipt pin and the register with
its independent pin. General routing also requires an independently pinned
`steward-pilot-router-observation-v1` envelope with `repository`, `lane=general`,
`register_sha256`, `parent_refs`, `pr_refs`, and `live`. The collector must
attest that it queried those exact subjects from the same register. The pin
covers the entire envelope, including the landed observer's result under
`live`. Reference lists are sorted, with `pr_refs` including the complete open
PR census. The pilot checks the exact query sets, returned parent and PR keys,
and PR subjects and statuses. A missing result or incomplete query proof
refuses the import. The raw landed observer output alone lacks the register
binding. Restricted routing uses the exact register scope and requires only
the generation and register pins.

The inbox compares the proposed queue with the reconstructed landed output.
New messages carry a closed v2 projection and binding to the generation and
router observation. Read and explicit recipient-bound ACK validate that
projection again, including package actions, lane, nested context, and Role C
integration obligation membership in the bound general register (via both the
inbox's verified general work-package cohort for that exact observation and any
caller-supplied pinned register). Generation receipt consumption requires the
complete closed source-evidence receipt schema, a nonempty general census, and
the landed registry FTS integrity check across both lanes. Reappearance of a
retained comment body advances its stored update timestamp and refuses backward
currentness on any conflicting, demoted, or absent key when the independent
history observation bound postdates the incoming census (or postdates a
previously tracked key's update timestamp). Legacy records and ACKs remain
stored. Legacy messages are withheld from the verified pending and ACK APIs.
The pilot checks evidence bindings supplied by the custodian and does not
authenticate callers or a same-UID process with write access to the inbox.
Production adoption and power-loss recovery qualification require separate
evidence.

Run the synthetic producer suite in a separate process with an initial
`umask 022`. Its permission test needs to create a mode-0755 directory.
The landed registry CLI sets the process umask to 077, so when sharing a
process, run the producer tests first.
