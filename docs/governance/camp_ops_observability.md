# CAMP-OPS observability, REG-02 shadow and cutover preflight (#2343)

Candidate read-only verification helpers complementing
`scripts/camp_ops_supervisor.py` (landed in `#2344`) without overlapping the
publication gateway (`#2348` / PR `#2349`). No service installation, production
cutover, publication, mutation, merge authority, or `TEST-02` release is
established here.

## Scope

`scripts/camp_ops_observability.py` implements four unprivileged, strictly
read-only verification functions:

1. **`verify_acceptance_linkage`** — Verifies operational resolution and
   acceptance linkage records against the controller's `COMPLETE` `acceptance`
   and `matrix` stage receipts, cross-artifact `matrix.json` binding
   (`generated`, `counts`, `matrix_cells == 696`, per-cell attribution
   signatures, and optional `matrix_sha256`/`final` consistency), exact signed
   per-cell receipt `kind` and `sha256`, and optional local evidence file
   digests via ancestor-safe `O_NOFOLLOW` traversal. Fails closed on kind
   relabelling, cross-cycle matrix substitution, duplicate keys, unlinked
   receipts, signature drift, symlinked ancestors, or tampered evidence bytes.
2. **`verify_reg02_shadow`** — Rejects symlinked ancestor directories and
   present `-wal`/`-shm`/`-journal` sidecar files, reads the SQLite file once
   via `O_NOFOLLOW`, hashes those exact bytes, and deserializes them into an
   isolated in-memory SQLite database (zero TOCTOU, zero on-disk mutation).
   Verifies the target is a true virtual FTS5 table via `PRAGMA table_list`
   and anchored `CREATE VIRTUAL TABLE ... USING fts5` DDL, runs FTS5
   `integrity-check` plus live `MATCH` parity, and diffs exact
   `(record_id, sha256(content))` sets against caller expectations.
3. **`compute_phase_metrics` & `select_adaptive_rate`** — Aggregates immutable
   `camp.supervisor.receipt.v1` intent/terminal journal entries into per-stage
   `p50`/`p95`/`max` latencies, `BUSY` (exit 75) rates, interruption rates, and
   orphan-intent counts while rejecting non-`int`/`bool` exit codes and
   contradictory terminal states. Emits a deterministic, hysteresis-bounded
   read-only target (`[10, 100]` multiples of 10) and poll (`[30, 300]`s)
   recommendation, forbidding scale-up when STEWARD headroom telemetry is
   absent (`None`).
4. **`preflight_cutover`** — Performs non-mutating cutover verification
   (`0700` private state directory, ancestor-safe no-symlink regular-file
   custody for the pinned supervisor and canonical `camp_ops_entry.py` pinned
   strictly to `ENTRY_SHA`, and `camp.supervisor.cutover.v1` verification via
   `verify_cutover`) without creating lock files or installing launchd agents.

## Governance invariants preserved

- `original_ten_certified: false`
- `programme_release_authority: "NONE_MATRIX_ONLY"`
- `programme_certified: false`
- `test_02_status: "NOT_READY"`
- No mutation of controller state, source/disposition/acceptance databases, or
  host scheduling configuration.

### Batch100 profile

The explicit batch100 rate recommendation uses a 500-record floor, a
100-record logical step and a 10000-record upper configuration bound;
the transaction ceiling remains 100. Recommendations are read-only and
cannot change the pinned cutover target, dispatch, or override authority.
The legacy range remains unchanged. Explicit batch100 preflight validates
the v2 cutover and adopted runtime binding, not merely an entrypoint hash.
It never treats an unadopted generated candidate as live authority.
