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
   stage receipt, the 58-column / 696-cell `matrix.json` counts and per-cell
   attribution signatures, and optional local evidence file digests. Fails
   closed on duplicate keys, unlinked receipts, signature drift, or tampered
   evidence bytes.
2. **`verify_reg02_shadow`** — Opens a SQLite `REG-02` shadow database strictly
   in read-only URI mode (`mode=ro`, `PRAGMA query_only = ON`) after verifying
   regular-file no-symlink custody, confirms the table is an FTS5 virtual
   table, and diffs exact `(record_id, sha256(content))` sets against caller
   expectations.
3. **`compute_phase_metrics` & `select_adaptive_rate`** — Aggregates immutable
   `camp.supervisor.receipt.v1` intent/terminal journal entries into per-stage
   `p50`/`p95`/`max` latencies, `BUSY` (exit 75) rates, interruption rates, and
   orphan-intent counts, then emits a deterministic, hysteresis-bounded
   read-only target (`[10, 100]` multiples of 10) and poll (`[30, 300]`s)
   recommendation.
4. **`preflight_cutover`** — Performs non-mutating cutover verification
   (`0700` private state directory, regular-file supervisor and entrypoint
   digests, and `camp.supervisor.cutover.v1` verification via
   `verify_cutover`) without creating lock files or installing launchd agents.

## Governance invariants preserved

- `original_ten_certified: false`
- `programme_release_authority: "NONE_MATRIX_ONLY"`
- `programme_certified: false`
- `test_02_status: "NOT_READY"`
- No mutation of controller state, source/disposition/acceptance databases, or
  host scheduling configuration.
