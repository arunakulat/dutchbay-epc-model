# STEWARD Registry — REG-02 derived index pilot

This first increment is an explicitly rebuildable snapshot of the existing historical-work
source, not an authority register, workflow service, deployment approval or change to INTAKE-01.
It preserves GitHub authority, the canonical journal/epoch and original evidence. No existing
database is migrated or modified. General project and restricted snapshots are built into
different owner-only directories. Same-UID filesystem separation is **not** a multi-agent
authorization boundary: only an authorized local coordinator may run this pilot. No agent
endpoint or general access to the restricted database is enabled.

Run with the verified governed Python, from an isolated candidate checkout. Create each
destination parent with mode 0700, outside the repository. Example:

```sh
python -m scripts.steward_registry --lane general --db /private/path/general/registry.sqlite3 build --source /private/path/historical-work.sqlite3
python -m scripts.steward_registry --lane general --db /private/path/general/registry.sqlite3 search '"native receipt"' --limit 10
python -m scripts.steward_registry --lane general --db /private/path/general/registry.sqlite3 exact 1353 COMMENT_ID SHA256
python -m scripts.steward_registry --lane general --db /private/path/general/registry.sqlite3 verify
```

Build uses one consistent read transaction per lane, validates source body SHA-256 and known
tracker boundaries, creates FTS5 and relationship indexes, verifies integrity and atomically
replaces its own previous verified snapshot. Queries return bounded version metadata by
default; exact retrieval requires tracker, comment ID and hash. Search defaults to current
versions; --history includes historical versions. Candidate and recorded-disposition links
are distinct; neither certifies acceptance. Review rationales, free-text next actions,
cross-source evidence lists, parent metadata and non-obligation scopes are not copied in this
increment. Omitted links are counted, not silently promoted. The separate historical-work
source remains authoritative for their content. Unknown disposition labels remain unclassified.

This is a point-in-time index, not a live queue. Rebuilds are manual during qualification;
the timestamp and logical digest are returned. Each lane has its own snapshot timestamp,
not a cross-database atomic view. Existing source backups remain the recovery mechanism;
rebuild from a verified restored historical-work copy. No irreversible data lives in the
derived index. Subsequent work must qualify authorized consumer access, incremental ingestion,
staleness policy, full semantic links and backup of any new durable messages/ACKs. Do not
retire trackers, activate dispatch, alter HOLDs or declare programme acceptance from this pilot.

## Reviewed hardening — derived format v2

The version-2 pilot refuses old-format destinations; build in a separate private directory
and preserve the previous pilot. A nonblocking per-destination advisory lock spans source
snapshot acquisition through publication; a contending builder refuses without replacing the
prior snapshot. The destination cannot be in a Git worktree. Duplicate current versions,
invalid source fields and a changed destination identity are rejected before publication.

Both construction and subsequent verify check FTS5 external-content parity against evidence.
Subsequent verify performs the FTS5 INSERT-form integrity command on an isolated in-memory
backup, never on the original index. CLI search returns a snapshot envelope even for zero
hits; exact results also include the same snapshot metadata. The envelope includes build UTC,
source file identity, a lane-specific input digest, the logical digest and authority marker.
"Current" means current as of the snapshot, not live freshness. The source file identity may
identify a restored or intermediate consistent backup, not the live canonical source. The
lane input digest includes the selected source rows and obligation fields at build time.
The metadata checksum covers metadata apart from its own checksum; it and the logical
digest detect accidental inconsistency, not malicious same-UID rewriting. Query and exact
validate metadata and requested lane, not the full database/FTS integrity on every call;
run verify for complete snapshot integrity before use. No authenticated access boundary,
freshness threshold, incremental refresh, durable workflow state or agent adoption is
conferred by this increment. Locks coordinate this implementation's cooperating builders;
uncoordinated same-UID mutation remains outside the trust model.

## Unchanged input — no rebuild

`build` first verifies the existing index in full. It then leaves that index in place, and
returns its metadata, when a rebuild would derive the same content. All of these must match:

- the lane input digest, recomputed from the source: every selected comment version, its
  recorded disposition state and scopes, and the lane's obligation fields;
- the source file identity;
- `builder_sha256`, the digest of `scripts/steward_registry.py` that derived the index. An
  index built before this field existed is rebuilt once.

Anything else causes the full rebuild described above. The source schema, tracker and
obligation boundary checks run in both cases, and a damaged existing index is still refused,
never silently replaced. The nonblocking lock covers the comparison as well as the rebuild.

`built_utc` therefore records when the index was derived, not when it was last checked. The
collector's `semantic-projection.json` carries the time of the last successful check. A review
rationale is not part of the index, so editing only the rationale does not cause a rebuild.
