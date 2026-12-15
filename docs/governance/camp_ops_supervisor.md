# CAMP-OPS deterministic supervisor (#2343)

Candidate only: no service installation, production cutover, qualification,
merge authority or TEST-02 release is established by this document.

## Failure and intended boundary

On 11 December 2026 the hourly scheduled agent repeatedly completed after
status inspection. There were no durable 19Z–21Z controller cycles. The
22Z cycle progressed only after manual intervention. Controller availability
was not the demonstrated failure. Deterministic sequencing must not depend
on a model remembering a long prompt.

This slice adds a bounded resumable supervisor around the already adopted
CAMP-OPS entrypoint. It does not modify that entrypoint or the source,
disposition or acceptance databases. It reuses the controller's checkpoints,
live source checks and fail-closed adoption. It never runs archived CAMP-MQM
code, merges, posts, dispatches agents, submits proposals, resolves ledger
records or grants acceptance. The existing coordinator remains responsible
for actual source-specific judgments, independent reviews and authority.

The loop (opt-in after qualified cutover) takes one singleton lock, checks
adoption, resumes current state, runs current prepare/dedup, verifies an
existing unique heartbeat, advances STEWARD/history, ingests both lanes in
separately bounded calls, and detects prior active offers before new offers. It offers at most ten
records, prioritizing public operational exceptions and the original ten
in canonical order. Restricted offers remain on the authorized local host;
the supervisor never returns their bodies in its output or sends them to an
agent. Empty scopes are not closure or permission to start later waves.

An external publisher must perform fresh dedup and authorized connector
publication on WAIT_PUBLICATION. The supervisor supplies a deterministic
nine-field publication body derived from allowlisted public census fields;
the gateway still rechecks dedup and current hour immediately before posting. An existing exact offer must be reviewed,
validated and submitted by the current sole coordinator through CAMP-OPS on
WAIT_SEMANTIC. Operational resolution and acceptance record/link evidence
remain explicit, not inferred. On an old active offer the coordinator must
reconcile it or explicitly abandon an invalidated offer; never silently discard.
On WAIT_FINAL_RECONCILIATION inspect real controller blockers. The accelerated
target is not an acceptance criterion; a qualified minimum of ten is not a
successful forty-record pilot. Finalization verifies the controller's durable
state, stage output hashes and derived matrix readback, and reports TARGET_MET
only for the configured target and actual controller qualification. This is a
bounded observation, never full semantic reconciliation or programme acceptance.

Each controller invocation has private immutable intent and terminal receipts
with monotonic elapsed time, exit and output digest. No raw evidence or secrets
are logged by the supervisor. A latest tick summary is atomic and separate.
Ordinary SIGTERM/SIGINT set a lock-free flag and cooperatively stop, collect owned subprocesses
and record interrupted attempts before singleton release. Uncatchable SIGKILL
and escaped descendants remain outside this guarantee. A stale cached STEWARD
response triggers one adopted forced finalization refresh, then exact recheck;
this recovery is not target achievement. Cached positive collector evidence also expires
under the adopted 90-second age bound, measured conservatively from the
controller stage start rather than the later receipt generation timestamp;
recheck before each new offer. Prior active offers are checked across
all durable cycle states, including minimum-met cycles. Matrix verification
reconstructs the adopted nested summary from the raw 58-column/696-cell register
and checks the hashed stage receipt and per-cell signatures. The terminal observation
binds exact raw matrix bytes and controller state bytes; later same-count changes
are rejected. This is observed integrity, not protection against a same-account
writer changing the original source and all receipts before observation.
On interruption resume from the adopted controller's durable state, not the
supervisor's prior exit or claimed success. A BUSY exit returns to the supervisor, which revalidates hour, stop and
applicable freshness before one retry; exit78
stops. A read-only Hydra health_only=true invocation detects stale or incomplete checkpoints;
a current terminal observation is not evidence of live process health or
programme completion. The queue census uses fixed read-only commands in a separate lane and
checks stable protected base; no eligibility conclusion from rollup or draft
checks. Detailed CI/review and custody evaluation remain external.

## Qualification and cutover

The initial implementation is tested against fixture controller responses;
it is not a live execution qualification. No production cutover receipt is
created here. A later qualified cutover must pin the actual landed supervisor
source, verify its independent review/CI and owner deployment authority,
verify the existing controller adoption, establish that the incumbent hourly
mutation orchestration is disabled or converted to read-only/handoff, and
ensure no active writer. The supervisor singleton only excludes other
supervisors in the same state directory; it cannot exclude a legacy coordinator
that does not honor that lock. Do not start both. The local digest-bound
cutover record is a drift guard, not cryptographic proof of external approval
or a new permissions system.

After qualified cutover the explicit command is the governed interpreter
running the pinned landed Python file directly (not a namespace-package import) with the authorized cutover record digest
as cutover_sha256=<digest> and, for persistence, loop=true. No launch agent or timer is installed by the
candidate. Stop on absent/mismatched cutover or entrypoint; preserve all
checkpoint files. Rollback stops the supervisor, verifies exclusive custody,
then resumes the last approved controller workflow without resetting cursors.

Outstanding integration: deterministic authorized publication gateway,
qualified semantic proposal/validation handoff and operational resolution,
acceptance evidence linkage, REG-02 shadow verification, phase metrics and
adaptive rate selection, and external watchdog/launchd installation and
failure/restart/rollover qualification. A local loop alone cannot establish
unattended delivery while publication or semantic decisions require an external
participant. Do not call this a complete autonomous workflow. Preserve
confidentiality, all HOLDs, original-ten precedence and TEST-02 NOT_READY.

## Explicit batch100 compatibility (codification Gap 3)

The legacy profile remains unchanged by default. An independently qualified
batch100 cutover uses `batch100=true target=500` (explicitly set both);
the configured logical target is a multiple of 100 from 500 through 10000.
A target is not a single transaction: each offer and submit is bounded at
100 exact source versions, with one active offer at a time. Existing legacy
cutover records do not authorize the new profile.

The private v2 cutover record must bind the exact supervisor SHA256,
entrypoint SHA256, active adoption-pointer SHA256, subject manifest and
controller SHA256, transaction_limit=100, logical_target, profile=batch100,
exclusive writer verification, owner receipt and two distinct review
references. Schema is camp.supervisor.cutover.v2; status ADOPTED. The
independently established cutover record SHA256 must be supplied separately.
Every controller call rechecks the binding and manifest utility hashes.
The adopted entrypoint still verifies actual independent review and adoption
receipts. Local hashes and fixture records are not evidence of authority.
The runtime materializer from Gap 1 alone does not create such authority.
The existing DutchBay gateway tracker and recipient contracts remain fixed;
arbitrary program scope substitution is not qualified here.

The explicit batch100 profile prioritizes operational records, original
scopes in canonical order before unscoped fallback within each phase,
then historical records. The restricted V7 lane and restricted fallback
are separate offers. A new offer follows a cleared active offer, not a
previously offered count. Existing prior-hour offers block new offers and
are reconciled through the separately authorized incumbent lane; there is
no old-hour publication. The gateway requires the same binding for larger
packets, keeps exact source and decision validation and replays only a
previously bound intent; already persisted receipts credit zero new work.
Queue metadata contains only an offer digest, never restricted bodies.

The supervisor checks exact distinct current-cycle keys against the
read-only disposition database and the existing authoritative finalization
and matrix verifier before reporting TARGET_MET. An exhausted backlog
below target is a distinct observation, never TARGET_MET or programme
certification. It may still have unresolved operational obligations.
An independently qualified semantic coordinator and actual terminal
controller evidence remain indispensable. No scheduler, deployment,
provider call, approval or production activation is included in this slice.
Synthetic five-packet tests demonstrate protocol behavior and exact
readback, not measured live 500/hour throughput.
