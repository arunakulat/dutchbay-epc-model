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
