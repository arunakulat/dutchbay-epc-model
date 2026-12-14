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
- Positive integer heartbeat_publisher, intake_comment, plan_comment,
  wave_comment, scoped_authority_comment. These are externally established
  source/owner references, not automatically granted authority.
- owner, public_repo, restricted_repo: repository slugs, with distinct public
  and restricted repositories under the same owner.
- journal, dispatch: canonical absolute paths to separately authorized SQLite
  source databases. The generator does not open either database.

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
fixtures. The repository generator does not create live history or fabricate
adoption evidence. Only an independently reviewed exact subject and an
authorized adoption receipt can enable the existing fail-closed entrypoint.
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
