# CAMP / STEWARD source provenance and offline rollback (#2402 Gap 5)

This source-only tool generates a private census, explicit provenance mappings,
static dependency hints, launch-control comparisons, and non-executable rollback
evidence. It is not a release installer, runtime switch, deletion tool, live
state rollback or authorization mechanism. Every output is generated outside
Git. Configuration and results may contain confidential host paths; keep them
owner-private.

## Invocation

Use an explicit owner-private JSON configuration and independently established
SHA256 of that configuration.

```sh
python -m scripts.camp_provenance inventory --config /private/config.json --config-sha256 PIN
python -m scripts.camp_provenance launch-parity --config /private/config.json --config-sha256 PIN
python -m scripts.camp_provenance rollback --config /private/config.json --config-sha256 PIN
python -m scripts.camp_provenance verify-rollback --config /private/config.json --config-sha256 PIN
```

Inventory configuration:
- `roots`: list of distinct, nonoverlapping canonical source directories:
  name, path, scope (ACTIVE or ARCHIVE), optional exact relative `include`
  file list, `active_paths` override, and `required_paths` mapping relative
  occurrence names to independently established SHA256 pins.
- `targets`: named canonical or historical source files, each with path and
  SHA256. A historical Git object is a legitimate exact provenance target
  only after its bytes and independently observed reachability are verified;
  it is not proof of current protected-main integration.
- `rules`: map observed SHA256 to disposition, target names and specific reason.
- `required_sha256`: optional expected predecessor digest census.
- `destination`: fresh owner-private directory outside Git and adopted state.

Recursive census covers recognized source suffixes; Git internals, caches,
virtual environments and symlinks are not traversed. Explicit selections and
exclusions are recorded. The census is bounded by file count and file size.
A source occurrence and unique digest are distinct measures. Static AST import,
home/path and dynamic-call hints are not complete runtime dependency discovery.
No observed predecessor code is imported or executed by the scanner.

| Disposition | Meaning |
|---|---|
| EXACT_SOURCE | Exact SHA256 match to independently pinned target; historical reachability is not current integration |
| MAPPED_SUCCESSOR | Explicit pinned successor, no claim of byte or behavioral equivalence |
| ARCHIVE_ONLY | Preserve predecessor evidence; no permission to delete or activate |
| UNRESOLVED | No established exact mapping; preserve, investigate, never silently retire |

Missing required occurrence, drifted target, false exact mapping and ambiguous
root overlap fail closed. The report does not authorize retirement or deployment.
For archived review copies, a digest match to a Git object can be established
using read-only Git object reachability from pinned commits and SHA256 of the
retrieved blob; the private evidence inputs must retain that provenance.
Unmatched historical experiments are not automatically promoted to source
requirements or discarded.

## Deployment and rollback comparison

Launch parity configuration: old, old_sha256, proposed, proposed_sha256,
destination. Compare label, scheduling and activation controls with launchd
defaults. Changed command or working directory is separately reported;
equal scheduling controls never imply equivalent runtime behavior.

Rollback configuration: inputs (list of name, path, sha256), destination.
Copy exact pinned bytes into a new digest-addressed directory with non-executable
permissions. Preserve adoption manifests, pointers and receipts only as inert
objects, not at their active runtime paths. Complete the receipt last. Verify
with destination and receipt_sha256; require exact object census, hashes,
sizes and non-executable mode. This rehearsal verifies reproducible bytes,
not an operational rollback. It must never replace a live journal, replay ACKs,
rebind epoch identity, enable a service or reverse source dispositions.

The Gap 1 runtime materializer, Gap 2 recovery staging, Gap 3 opt-in throughput
binding and Gap 4 detached reconstruction remain the existing implementation
boundaries. This module creates no competing controller or scheduler.
Independent review, protected landing, fresh runtime adoption and separate
owner-authorized cutover are required. Actual live rollback must preserve
post-checkpoint revisions and cannot be inferred from this archive.

## Qualification

Run `python -m pytest -q --no-cov tests/lint/test_camp_provenance.py`.
Test exact mappings, required occurrences, target drift, symlinks, launch
differences, object drift, interruption and non-activation. The four preceding
drafts can be overlaid as their exact source diffs on a detached copy of a
compatible base for consolidated offline regression; this is not a merge,
review or CI substitute. Real-data provenance and rollback evidence stays
private. Historical source variants without verified lineage, any remaining
host dependencies, differences in launch controls and live adoption must be
tracked as explicit residuals rather than claimed complete.
