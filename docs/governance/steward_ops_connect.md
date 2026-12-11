# Connected STEWARD synchronization and inbox pilot

This pilot is offline and receipt-pinned. It is not an additional intake gate,
a production transport, or authority to assign, acknowledge, dispatch or merge.
The landed journal producer, registry and delivery router remain authoritative
for their respective contracts. No live source database is modified.

## Detached source contract

Provide private, immutable detached SQLite exports (no WAL/SHM/journal sidecars)
and an independently supplied source-evidence JSON and SHA-256 pin. The evidence
declares `format=steward-pilot-source-v1`, `source_mode=DETACHED_EXPORTS`, the
journal repository, epoch and tip, both snapshot hashes, history schema hash,
and the tracker-to-repository map. The adapter does not authenticate the issuer
of these pins; the coordinator obtains them from the authorized source custodian.
The existing historic epoch loss is not repaired. Unknown, incomplete, stale,
inconsistent or unbound input refuses; no inferred deletion or adjudication.

Use the governed Python and Hydra overrides (not argparse):
```bash
python -m scripts.steward_ops_connect history=/private/history.sqlite3 journal=/private/journal.sqlite3 root=/private/pilot evidence=/private/source.json evidence_sha256=<independent-pin>
```

Private paths must be outside Git worktrees. Bounded source sizes, rows, worker
time and available staging space are checked. Each generation is derived from
the pinned detached inputs, with lane-separated indexes, exact receipt and
registry hashes. Existing generations are verified before reuse; a published
generation with unconfirmed directory durability is explicitly reported and
reverified on retry. Partial dot-prefixed stages must never be consumed.
Separate source exports are not a cross-database atomic observation.

## Inbox contract

The publisher requires the exact generation receipt pin, register and observation
pins, reconstructs the authorized router output for that lane, and refuses
mismatches instead of trusting arbitrary package IDs or action strings.
Durable message identity includes the generation and observation context.
Existing legacy records are preserved but are not treated as verified new
observations. Inbox schema and stored rows are validated before use. ACK is
explicit and recipient-bound; same-UID local isolation is not authentication.
No automatic dispatch, remote transport, live pointer or cutover is implemented.
Keep restricted metadata in its private lane. Existing role channels and
GitHub remain authority; all HOLDs and TEST-02 NOT_READY remain.

Production use requires separate qualified source-export custody, backup/restore,
actual recipient consumption and approved adoption. The older pilot call
signature is not the new pinned contract. Do not migrate or activate live
sources as part of this correction.
