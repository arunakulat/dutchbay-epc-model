# CAMP runtime source materialization (#2402, Gap 1)

This source-only package recovers the independently adopted local batch100
runtime as parameterized source templates, with its 49 historical regression
cases. It is a candidate generator, not a live deployment or adoption grant.
Use the existing CAMP/STEWARD collector, gateway, supervisor, registry and
authority controls. No production dispatch or report-writing authority follows.

## Explicit scenario generation

From an authorized checkout with the governed Python, prepare a private JSON
object **outside Git**. Required fields:

- Positive integer tracker IDs: master_tracker, role_c_tracker,
  coordination_tracker, restricted_tracker (four distinct IDs).
- `public_successor_trackers`: explicit JSON list of all public successor issue
  IDs from the authorized tracker lineage, possibly empty only when no
  successors exist. They must be positive integers, unique and disjoint from
  the four original IDs. Do not infer authorization from a journal row or an
  anchor. Existing scenario JSON without this field must be migrated before
  regenerating a candidate.

- Positive integer heartbeat_publisher, intake_comment, plan_comment,
  wave_comment, scoped_authority_comment. These are externally established
  source/owner references, not automatically granted authority.
- owner, public_repo, restricted_repo: repository slugs, with distinct public
  and restricted repositories under the same owner.
- journal, dispatch: canonical absolute paths to separately authorized SQLite
  source databases. The generator does not open either database.

For DutchBay operational materialization, derive this field from the
authoritative tracker registry after the tracker-rollover change lands, rather
than maintaining a second number list. In the authorized private scenario
preparation, using the registry's `load_registry()` API, check that its
repository matches `owner/public_repo` and its original tracker set matches
`master_tracker`, `role_c_tracker` and `coordination_tracker`; then set
`public_successor_trackers = sorted(set(registry.all_trackers()) -
set(registry.originals()))`. Re-render and requalify the candidate each time
the registry changes. Source history uses all original and successor trackers;
this does not retarget the inherited CAMP command routes or authorize any
operational cutover.

Run from the source checkout:

```sh
python -m scripts.camp_runtime --config /private/path/scenario.json \
    --destination /private/path/new-candidate
python -m scripts.camp_runtime --config /private/path/scenario.json \
    --destination /private/path/new-candidate --verify
```

The destination must not exist, must have an owner-only existing parent, and
must not be inside Git or an adopted runtime. The generator compiles every
rendered source, binds utility byte hashes into the generated controller, and
writes seven runtime modules, four test modules and a candidate manifest.
Verification re-renders from the canonical templates and supplied scenario and
checks the exact file census, bytes and private permissions before use. It is
not an independent review. No active pointer, acceptance receipt, journal,
database, or generated report is created. Different destinations or source
settings produce separate candidate identities; use one explicit configuration
per private state root. A failed materialization is unadopted: preserve it for
diagnosis and use a fresh destination, never overwrite a live root.

The source templates are text source, not output archives. They are rendered
as flat Python files to preserve the existing controller's subprocess/import
ABI. Tests render into private temporary directories and execute the historical
suite and utility self-tests with the external CLI unavailable. Host-specific
paths, account IDs, restricted repository references and operational snapshots
are not embedded in source. The WHALE/ANN/GEO scope and special scoped-evidence
contract remain the inherited DutchBay schema; this is not an arbitrary
programme-authority generator. New scope semantics need separate qualification.

## Runtime inputs and adoption boundary

Before running non-test commands, an authorized coordinator must restore or
provide the independently verified existing private baseline/index, source
journal, acceptance and ledger inputs; their actual bytes are not repository
fixtures. The generated historical sync reads only the independently configured
public journal lineage, validates an exact anchor set and comment census under one
read transaction, and rejects unknown/restricted issues and inconsistent
source identities before committing. Newly ingested source versions remain
review-required unless an existing explicit disposition is present. Source
ingestion does not acknowledge role delivery, establish acceptance, or
resume the CAMP controller. The repository generator does not create live
history or fabricate adoption evidence. Only an independently reviewed exact
subject and an authorized adoption receipt can enable the existing fail-closed entrypoint.
Use the existing receipt schema and verify source provenance, independent
identities and current scope; do not synthesize acceptance from a test.
A generated manifest is only a candidate subject; no old independent
acceptance carries forward to modified or rendered bytes.

The landed supervisor currently pins the earlier entrypoint hash and has a
different batch/target contract; it must remain disabled pending separately
qualified compatibility and cutover work (Gap 3). No live runtime swap or
automatic installer, new service or scheduler is part of this change.
An actual production clean-room restoration and deployment adoption remain
distinct from synthetic execution.

## Verification

```sh
python -m pytest tests/lint/test_camp_runtime.py
```

The tests materialize two distinct scenarios, check candidate and pin parity,
run all 49 recovered regression cases per scenario and five utility self-tests,
exercise real synthetic SQLite history/delta and matrix generation, and reject
invalid configuration, path escape, existing destinations, tampered candidates
and absent adoption. Generated material remains outside the checkout.
