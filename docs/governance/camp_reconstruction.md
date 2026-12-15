# CAMP clean-room reconstruction (#2402 Gap 4)

This is an explicit private-data producer and detached reconstruction tool,
not an installer, service, production recovery or adoption authority.
The canonical CLI is `python -m scripts.camp_reconstruction COMMAND
--config /private/config.json --config-sha256 PIN`. Supply independently
verified SHA256 pins. Configuration and all generated material remain
outside Git and owner-only. Commands never overwrite existing candidate
files. All paths are absolute, canonical, and non-symlink.

## Commands and configuration

| Command | Configuration fields |
|---|---|
| capture | gh, repo, trackers, destination |
| baseline | public_export, public_sha, restricted_export, restricted_sha, public, restricted, destination |
| stage | local, external, manifest_sha, baseline, baseline_sha, index, index_sha, public, restricted, destination |
| verify | destination, receipt_sha |
| hydrate | reconstruction, reconstruction_sha, runtime, runtime_sha |
| verify-hydrated | runtime, receipt_sha |
| suffix | prior, prior_sha, verified_tip, observed, observed_sha, public, destination |

`public` is a list of three tracker ID strings and `restricted` is one
distinct tracker ID string. Capture calls the authorized GitHub CLI by
explicit absolute path, with GET only. Run it separately for the public
repository and restricted repository, never mix lanes at capture time.
Count-first full pagination is repeated; both complete exact body/version
censuses must match. Same-count edits, wrong issue identity, duplicate
IDs, changing totals and incomplete pages are refused. A stable capture
is not proof of all historical revisions. Current repository authority
and credential scope remain external prerequisites.

Baseline generates the existing CAMP history snapshot and index schema
from the two separately pinned exports. Candidate flags and references
are retrieval hints, not semantic judgments, dispositions or authority.
Legacy baseline/index can instead be retained unchanged if independently
pinned and exact version identities and census reconcile. Historical
classification hint rules are not claimed byte-identical to the old
unlocated producer. The combined snapshot contains restricted material:
owner-private storage only, never a public export or Git asset.

## Detached reconstruction and hydration

Use the dual independently verified offline STEWARD backup snapshots
(Gap 2) and the separately preserved baseline/index. Both manifests and
all ten payloads must match exact pins and file census. Open SQLite only
read-only/immutable without WAL sidecars. Check integrity, source version
hashes, dispositions and evidence boundaries, ACK prefix and event anchor,
source epoch identity, dispatch shape and inbox lanes. Reuse the landed
`steward_ops_connect.validate_inbox` verifier, including legacy-format
classification; the legacy role-display reader is not a new authenticated
consumer. Keep the prior source identity and epoch/reservation records
unchanged; do not infer cross-database transaction consistency from a
snapshot of independently backed-up databases. A checkpoint beyond the
backup is refused, not truncated. Copy exact detached data and the
original manifest, emit final receipt last, then verify via pinned receipt.

Generate a fresh private runtime using Gap 1's explicit scenario
materializer with journal and dispatch paths inside that runtime directory.
The source candidate and its manifest must be pinned separately. Hydrate
copies the detached state into the pristine generated runtime, verifies all
eleven source files, preserves the source identity and refuses collisions,
existing adoption pointers, or drift. It does not run a command, generate
an adoption receipt, rebind journal identity, reset cursors or send an ACK.
Verify-hydrated validates before any separately authorized qualification
command. An interrupted hydration has no completion receipt; preserve it
for diagnosis, then use a fresh candidate. Do not overwrite it.

Use the generated native history utility and matrix producer in the
isolated private candidate to qualify offline consumption. Their outputs
will change private generated state; the pre-execution hydration receipt
remains evidence of initial bytes, not a post-execution digest. A detached
checkpoint retains source inode identity and is not ready for live
STEWARD delta or collector execution. The offline journal staging and
separate authorized cutover/epoch-rebinding procedures from Gap 2 still
apply. Full live recovery, endpoint authority, reboot survival and
unattended execution are not asserted. No production service or new
scheduler is required.

## Missing suffix evidence

Supply independently pinned prior checkpoint and public observed
source-version export. The verified prefix tip is an externally proven
input. Match missing prior source versions by issue, comment ID, update
timestamp and full body hash. Preserve exact recovered bodies in a private
evidence-only file; unresolved versions remain explicit. An observed
comment is not proof of its original event ordering or unknown intervening
revisions. Never create journal rows or ACKs or treat a reserved interval
as a count of lost events. The separate Gap 2 journal recovery process
controls any future rebinding.

## Tests and qualification

`python -m pytest -q --no-cov tests/lint/test_camp_reconstruction.py`.
Synthetic tests cover capture, same-count edits, lane separation, baseline,
hash and manifest drift, missing ACK, ahead checkpoint, inbox lane,
interrupted restore, hydration, and missing suffix evidence. A separate
owner-private real-data detached qualification used the existing
baseline/index, matching local/external snapshots and exact Gap 1 draft
source to run native sync/matrix; no source bodies, private configuration,
generated state, or receipts are included in the commit. The draft
dependency and actual production deployment remain separate gates.
