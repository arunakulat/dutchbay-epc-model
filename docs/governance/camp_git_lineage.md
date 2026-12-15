# CAMP historical Git lineage (#2402)

The opt-in verifier replaces the private reachability diagnostic with source
code. It consumes a pinned Gap 5 provenance inventory and a separately
pinned commit census; it does not fetch, change refs, run source, promote a
candidate, or delete archival files.

Run `python -m scripts.camp_git_lineage --config /private/config.json
--config-sha256 PIN`. Configuration is owner-private, with these fields:

| Field | Contract |
|---|---|
| inventory, inventory_sha256 | Exact private provenance inventory and independently established SHA256 |
| roots | Map of inventory root names to canonical private source directories |
| git, repository | Explicit trusted Git executable and complete local repository |
| main_commit | Full, independently verified protected-main commit ID |
| other_commits | Explicit full secondary commit IDs, at most 4096 distinct entries |
| destination | Fresh private output outside Git and adopted runtime |

The caller is responsible for the provenance of the commit pins; an
arbitrary commit supplied as main is not a proof of branch protection.
The tool verifies commit types, refuses shallow history, disables replacement
objects and lazy fetching, and uses read-only commands with fixed arguments.
Only UNRESOLVED inventory occurrences are examined. Each source must match
the recorded SHA256 and size, including duplicate occurrences. Git blob IDs
are computed with the repository's object format, and reachable objects are
matched by exact ID, then reopened and compared byte-for-byte. Main matches
take precedence over secondary matches. No working-tree source is executed.

The resulting private lineage.json records the commit set, inventory pin,
exact evidence, unresolved digests and Gap 5-compatible targets/rules. Blob
objects are non-executable and content-addressed. The evidence is not a
protected landing or deployment record; use independently reviewed mappings
with the existing provenance generator. No automatic inventory mutation.
A locally present blob is not necessarily reachable from a pinned commit.
If refs have moved or disappeared since an older observation, keep earlier
evidence separately, report the reproducibility shortfall, and do not
fabricate a historical commit census.

Bounded inputs, fixed command deadlines, and output hashes are diagnostic
safeguards, not a complete hostile-repository sandbox. Use a trusted local
repository and executable. Git output is captured in memory; very large
repositories may exceed the configured bound. Unresolved variants remain
preserved. No actual activation, retirement, or operational state rollback.
