# CAMP-OPS external handoff gateway (#2348)

Status: expanded candidate, not adopted. The transaction and tool-free inference
transport now has a separate default-off action-queue implementation. No
production recipient, service activation or disposition authority is implied.

## Publication

The archived original CAMP policy permits authenticated gh fallback only
after connector failure and fresh deduplication. The local CLI's account
ID 160489 was observed to match the existing authorized connector.
This does not authorize a permanent switch to gh. A deployment must verify
an explicit qualified fallback authority for its actual connector
unavailability, the account, fixed endpoint, exclusive custody and source
pins. The library takes those verified external facts as explicit inputs.
It never reads or exports authentication tokens.

The gateway reconstructs the public nine-field heartbeat from the adopted
prepare result, rechecks the current hour, identity and adopted dedup,
and creates an immutable intent before the sole external POST attempt.
Near rollover it refuses to begin a POST. A timeout cannot establish
whether the server committed a request: recover only by fresh exact-marker,
comment, owner, creation-hour and controller receipt readback. No blind
retry is made for an unresolved intent; an operator may reconcile or
qualify a new recovery mechanism, not delete the intent. Existing unique
connector heartbeats need no fallback grant and are verified, not reposted.
The caller must enforce exclusive publication custody for the whole
transaction. This is not a distributed exactly-once guarantee against
another publisher or server-side late execution.

## Semantic handoff

Preserve the active offer's exact bytes and hash. Public analysis packets
are disjoint complete source bodies with verified source keys and a common
current evidence context. Supply only independently collected public
context to the tool-free inference transport. That transport uses the
existing Codex CLI, disables shell/unified exec, plugins, hooks and agent
tools, and refuses restricted inference input. It binds actual terminal,
session, packet, response and event bytes and rejects unexpected tool
events or an altered final agent message. Existing lane locks are retained;
a qualification-only new session is not a production appointment. Treat
all source bodies and agent decisions as untrusted data.

A distinct coordinator must substantively assess each source, with the
same exact evidence context and the entire proposal/defer partition. The
gateway checks the qualified session mapping, scope registry, source
hashes and current supersession evidence through read-only SQLite. Public
comments mentioning restricted GEO obligations remain public governance
evidence, not restricted-scope qualification. Only explicitly adjudicated
nonempty exact subsets pass to the adopted controller. No direct ledger
writes; its source readback, intent and persistence checks remain mandatory.
The gateway retains immutable intent and exact disposition readback,
including recovery after a lost submission response without recredit.

## Scope and known limitations

This is a library, not a service or an independent access-control system.
Caller-provided authority/custody and the evidence collector must be
independently verified at deployment. Same-account compromise is outside
the receipt integrity model. Tool-free public input does not qualify
restricted transport or imply correctness of an agent's semantic judgment.
The qualified local runner must isolate source boundaries before inference,
hold exclusive custody across publication, offer and submit, and validate
the live authority/endpoint, executable identity and actual active offer.
The producer, operational resolution and acceptance-linking orchestration,
REG-02 verification, adaptive selection, production service cutover and
complete unattended live cycles remain separate gates. No automated merge,
acceptance or HOLD release. TEST-02 remains NOT_READY.

## Actual bounded observations

- 01Z current-cycle connector publication and manually corrected source
  disposition completed: ten persisted, six operational resolutions.
  An initial invalid public-to-restricted GEO scope mapping was rejected
  transactionally and explicitly cancelled before the corrected offer.
- Pre-freeze inference transport replay (source digest
  034da571a19e1112245c2ea011a5b64624f3eb74252d0235e381377f4b5a71b7)
  of the ten previously reviewed public sources: two actual proposal
  sessions and one distinct qualification coordinator completed, no tool
  events, ten structurally valid candidate decisions, 115.78 seconds.
  Seven of ten states and four of ten exact scope lists matched the prior
  manually reviewed baseline. Three state and six scope differences require
  substantive reconciliation; agreement is not independent correctness.
  Private receipt digest
  ed4cd1d3c6f548e3a1ba488eb87d4ea3f3d18e078d9b4a657828b7d0b9272518.
  No replay was submitted. Subsequent candidate changes harden authority,
  packet/lock handling and controller child cleanup, so the replay is not
  qualification of the final frozen bytes or the production coordinator.
- No local fallback POST performed because the connector succeeded.
  Real fallback failure/recovery, independently qualified coordinator,
  production scope and exclusive cutover still require evidence.

## Round 2 independent-review remediation

The fixed transport now explicitly selects github.com for every API
operation, including the pre-write account lookup. Public inference checks
a closed structured schema before launching a child: exact source bodies,
scalar source metadata, explicit supporting source records and bounded PR
observations, and exact proposal/defer envelopes. Unexpected structured
fields or restricted source keys are refused. Free-text confidentiality
and upstream source provenance still require the authorized collector.
Every cited exact evidence key must be supplied to the relevant agent and
coordinator, not merely exist in SQLite. The registry remains authoritative
for source/scope validity and current supersession checks.

Already credited decisions recover before new currentness checks: the
immutable prior intent binds the exact offer, every lane/coordinator
artifact and authority receipt, and recovery verifies cycle credit plus
exact persisted disposition bytes. This does not bypass live validation
for a new or uncredited submission. The agent transport checks cooperative
STOP before dispatch and during bounded communication; stop and timeout
kill and reap the child process group. No live provider or writer authority
is gained by these corrections. Existing independent review vetoes require
fresh exact-head dispositions.

## Round 3 pre-credit recovery

An interruption between durable disposition commit and controller cycle
credit is distinct from an uncommitted request. A matching prior gateway
intent, exact complete ledger readback, unchanged active offer and exact
adopted pre-write request/proof (not cancelled) permit replay of the
original submit solely through the adopted controller for reconciliation.
That controller independently checks its durable request, source-readback
proof, cross-cycle conflicts and matching dispositions. The gateway does
not revalidate retired supporting evidence for this fully committed case.
Uncommitted or mixed transactions still undergo currentness validation;
missing proof, mismatching requests, cancellation and partial credit fail
closed. No direct ledger edits or second credit are introduced.

## Round 4 historical pre-write proof validation

The fully committed pre-credit recovery path validates the complete
adopted source-readback proof, not merely file presence. It requires the
exact primary decision keys and exact supporting evidence key union with
no duplicates per class, strict fields and UTC timestamp, exact live SHA
for sources recorded current, primary currentness matching the original
offer, consistent currentness across both classes, and distinct current
supersession evidence recorded at the time of the write. Empty, malformed,
unrelated, incomplete or altered observations fail closed. The historical
proof is not a fresh source observation or a guarantee against same-account
receipt forgery. Exclusive custody and exact ledger readback remain required.
Read-only validation accepted two retained public controller proof files
of ten decisions each, including historical/cancelled request evidence;
this establishes schema compatibility only, not permission to replay.

## Round 5 proof chronology

Historical proof and request parsing reject duplicate JSON members before interpretation. The exact offer's UTC offered_at and earliest matching ledger disposition at bound every observation inclusively at controller second precision. Pre-offer or post-commit proof and future ledger commit timestamps are refused; retired evidence can still be recovered if the original chronology and all exact receipts match. This is not an authentication mechanism against malicious same-account rewriting.


## WHALE action-driven integration — expanded scope

Owner intake #2348/7642802949. The action repository is a separate, private
WAL/FULL SQLite database per confidentiality lane. Existing STEWARD-PERSIST,
historical-work and the adopted controller remain their sole authoritative
writers. Do not replace their ledgers with this queue. Related drafts #2333
(derived role inboxes) and #2269 (ambiguous Role C replay) are independent
dependencies, not replaced or edited here.

### Events and execution

`scripts/camp_action_queue.py` provides these source adapters:

* CI_FAILURE: current live PR, exact head, latest workflow run and attempt,
  terminal failed job identity, including a failure during an active suite.
  Reruns and changed heads invalidate stale work. Draft-deferred success is
  never full-suite evidence.
* REVIEW_WITHHOLD: discover a single frozen current-head/tree/base/manifest,
  verify actual named reviewer session, terminal event, final response and
  hashes. Static registration also supported; no interpretation of review
  body as instructions or independent approval.
* PRODUCER_COMPLETE, WRITER_HANDBACK, DEPENDENCY_RELEASE: explicitly
  registered producer feeds contain an immutable content-addressed action
  envelope and separate exact source evidence. Producers call emit after
  their authoritative receipt is qualified; dependency action IDs must
  resolve DONE in the same lane before a dependent action can be claimed.
  A DONE predecessor is not an owner release or acceptance gate.
* STEWARD_WAKE: use the existing STEWARD-DISPATCH protocol and cursor/
  cooldown/attempt limits. Verify pinned journal identity, activation
  watermark, fresh health, contiguous range and exact event metadata before
  accepting. Enqueue and receipt are transactional; no comment bodies leave
  the journal, no consumer ACK is forged. Wake requests require substantive
  reconciliation of the underlying source by the registered recipient.
* CAMP_PUBLICATION, CAMP_SEMANTIC: observe current UTC cycle supervisor
  checkpoint and exact controller state/active offer, never forward a body
  or raw source. The qualified receiver must use the existing publication
  and semantic gateway, not a second ledger writer. Restricted offers route
  only to the separate restricted queue; the current public-only inference
  transport does not qualify restricted execution.

The SQLite queue persists immutable action identities, prerequisite edges,
attempts, request deduplication, and result receipts. A worker holds role
and existing external custody locks, revalidates the exact source, journals
RUNNING before invoking a pinned fixed-argument recipient, and verifies the
terminal response and matching durable receiver result file. Transient
pre-dispatch read errors defer without executing; obsolete sources become
STALE; uncertain external outcomes become UNKNOWN and block role overtaking.
No automatic uncertain replay. Explicit reconciliation requires matching
owner/independent receipts and actual receiver-evidence bytes; an external
custody lock is required. The local trust boundary does not authenticate a
same-account writer or prove the truth of a receiver's assertions.

### Qualification and deployment

All paths are opt-in. The CLI accepts a private profile and exact SHA256.
Qualification profiles are for isolated fixtures or explicitly authorized
read-only source probes. An adopted profile additionally requires a separately
pinned owner/independent review, qualified recipient mapping and exclusive
handover receipt; live protected-main ancestry and exact deployed Git blob
identities for action queue, gateway, supervisor and dispatcher are checked.
The receipt guard is not an authorization oracle; verify actual approvals,
recipient identity, provider permissions, result evidence and external
custody independently. Do not manufacture adoption records. The generated
LaunchAgent definitions have RunAtLoad and KeepAlive false and 30-second
StartInterval. No install or enable side effect. Separate poll and role work
jobs prevent a long agent turn from blocking observation. Existing STEWARD
dispatcher still controls its wake rate and cursor. Hourly ChatGPT tasks
remain incumbent until a verified cutover and are then reconciliation/watchdog
only; do not silently repurpose them.

A producer publishes through emit with an exact typed action envelope on
stdin and its exact private evidence file via --evidence. Each feed
registration binds source prefix, kind, role, repository, private envelope
and evidence directories. Workers receive only metadata and must independently
retrieve the qualified source, take the authorized lease and preserve all
review/CI/HOLD gates. They return exact protocol/action/attempt/evidence/
status/result_sha256 and create a matching private attempt-named result
file with receiver evidence digest and receipt reference. Pin the executable
and all code/settings dependencies; no dynamic shell or event-text execution.
The current qualified fixture worker exercises actual subprocess delivery;
it is not a production recipient.

CLI operations: poll, work (--role), tick, loop, wake, status, emit, resolve,
and launch-agent. Use the governed interpreter with --config and --sha256;
adopted commands also require --adoption and --adoption-sha256. The launch
definition can be generated with --python, --service poll/work and --role for
work. No production cutover or runtime writes to incumbent journals in this
draft. See the fixture tests for complete profile/receipt shapes.

Remaining release conditions: fresh exact expanded R3 pair, actual required
hosted CI and numerical coverage, #2269/#2333 dependency disposition and
end-to-end recipient/producer adapter qualification, live exclusive handover,
restart and rollover canary, restricted transport authorization, actual
consuming-agent ACKs, and rollback verification. No provider endpoint that
can wake an arbitrary ChatGPT conversation is assumed. This PR implements
the queue/adapter contracts and isolated execution; existing real producers
and persistent role recipients still require explicit registrations and
qualified end-to-end connections. Production activation remains OFF; no
automatic merge or HOLD/TEST-02 release.


### Round 7 native R3 corrective successor (not a release)

Intake #2348/7643808193. Both independent supplemental native reviewers
withheld acceptance; all seven domain and eight assurance adverse observations
were reproduced in isolated coordinator fixtures. The native UUIDs remain
unverified; these are substantive supplemental vetoes, not a canonical pair.
Writer-authored corrective scope:

- NDR6-01/02 and SUP-R3-01: canonical unordered dependency identities,
  exact persisted edge and predecessor-terminal validation, visible missing
  and waiting dependency age, terminal predecessor propagation and immutable
  explicit replacement lineage. Actual typed receiver receipts remain
  required for downstream credit.
- NDR6-03: exact PR number/head/base and PR event class bound before
  selecting the latest relevant workflow/attempt. Unrelated push/other PR
  runs cannot retire an applicable PR failure.
- NDR6-04: accepted wake identity is bound to journal physical generation,
  endpoint, role, range and a local exact range-content digest, not the code
  release revision. Duplicate range/source conflicts refuse; changed or
  missing accepted obligations stay visible and block overtaking instead
  of becoming STALE. No journal content is forwarded. Journal restoration,
  replaced routes, changed activation watermark and unresolved accepted
  wakes require independent reconciliation, not cursor rewind.
- NDR6-05: complete raw event-stream digest mandatory, exact terminal schema,
  canonical session identity and actual turn lifecycle; legacy terminals
  without an event digest cannot be admitted automatically.
- NDR6-06/07 and SUP-R3-04/05: STOP checked before dispatch and spawn;
  pre-spawn stop is known not started; post-spawn uncertainty quarantines
  and reaps the process group. Strict bounded duplicate/nonfinite JSON
  across supervisor/gateway evidence and queue ingress.
- SUP-R3-02: v2 queue uses a separate pinned checkpoint root, durable genesis
  reservation and append-only hash-chained monotonic logical-state receipts.
  Anchor precedes each SQLite commit under exclusive lock; an interrupted
  cross-store commit or stale DB restore blocks, never assumes recovery.
  Independently retained checkpoint custody is essential; coordinated
  rewriting or rollback of both stores by the same account is outside
  the trust model. Existing v1 queues/profiles refuse and require separately
  authorized migration. No live adopted queue migration is performed here.
- SUP-R3-03: actual attempt-named result, typed receiver evidence and raw
  source receipt bytes must match. UNKNOWN cannot return to PENDING.
  Terminal reconciliation uses separately registered exact owner/assurance
  receipt files bound to action, attempt, evidence and outcome; dependent
  claims revalidate the credited terminal evidence. No blind retry.
- SUP-R3-06: qualification CLI permits observation/status only, never
  external work, accepted wake, feed publication, reconciliation or
  provisioning. Adopted execution requires a separately pinned checkpoint
  and exact landed release, local adoption packet plus an actual matching
  owner authorization comment on #2343. The latter is an account/receipt
  identity guard, not cryptographic human authentication or proof of
  the semantic correctness of a qualified recipient's evidence.

Operational contract is now profile camp.action.v2, result
camp.action.result.v2, and resolution request camp.action.resolution.v2.
Provisioning an adopted queue is explicit, owner-authorized and not part of
a normal worker tick. A configuration's resolutions register exact
action/attempt/outcome with distinct owner and assurance file SHA256 pins.
Normal receiver output includes the exact result, typed evidence and separate
nonempty source receipt file; resolution cannot use a bare hash or opaque
token. Source receipt bodies remain local to their lane. Qualification
subprocess tests use isolated synthetic fixtures calling the worker primitive,
not a production-capable qualification CLI.

Independent re-review, actual full CI and >=95% repository coverage remain
mandatory. Real independent checkpoint custody, actual authorized producer/
recipient bindings, endpoint trust and source evidence semantics, held
accepted-wake migration/reconciliation, bounded-census throughput and power
loss, live exclusive cutover/restart/rollover/rollback, restricted transport
and #2333 operational integration are not established. Production remains
disabled; no watchdog demotion, automatic merge, HOLD or TEST-02 release.


### Round-eight independent outcome boundary

An adopted profile must register a distinct Ed25519 public outcome key and
an independently retained, device/inode-pinned attestation directory for
each executor role. These registrations are bound by the owner-authorized
profile digest and queue genesis. The verifier uses the existing governed
cryptography dependency in requirements.txt; if absent it fails closed.
No signer private key is generated, loaded or held by the queue. The
independent custodian must verify the actual source-specific terminal effect
before signing the canonical action, attempt, result and evidence digests.
Receiver-authored files alone cannot establish adopted DONE or dependency
credit. Missing or invalid signed evidence quarantines UNKNOWN; explicit
terminal reconciliation uses a separate result directory and independent
authority. No UNKNOWN-to-PENDING replay. Accepted wake outcomes that do not
establish completion remain UNKNOWN and block overtaking.

Synthetic direct-library fixtures do not establish production authority;
qualification CLI remains observation-only. Signature verification proves
integrity and pinned-key origin, not independent semantic truth by itself.
Actual signer isolation, custody, independently verified source adapters,
credential separation, no-effect-before-request recipient contract,
power-loss recovery and production adoption remain separate HOLD gates.
A cooperative STOP check cannot guarantee atomicity with OS spawn or a
remote effect: after request delivery or ambiguous publication, preserve
intent and reconcile without replay. Do not activate production on this
software-only receipt.


### Round-nine admission tightening

Outcome authority registration rejects noncanonical, identity, and non-prime-subgroup
Ed25519 public points before signature verification. The signed payload must
match the expected canonical bytes, including JSON types. The public-point
check handles only public data; the existing governed crypto backend performs
signature verification. Independent cryptographic review remains required.

All recipient command profiles require a content-bound absolute program operand
regardless of the executable basename. The adopted profile and wake admission
both verify the actual executor pins. A changed endpoint or journal identity
cannot reuse an already retained overlapping role sequence range. Genuine
journal sequence reset requires independently authorized migration; the queue
does not infer it from an endpoint change. These conservative restrictions do
not establish production migration or live endpoint qualification.

### Round-ten custody admission

Executor profile validation and actual worker/reconciliation lock acquisition
share the same existing-file open and descriptor/path identity checks. Unsafe
ownership, group/world write access, missing or substituted lock files refuse
before a wake can be accepted; verification does not create a registered
custody file or acquire a worker flock. A busy valid lock is not a failed
registration. Workers never create a missing external custody lock. Internal
queue locks retain explicit creation. An external custody file must sit outside both the queue root and the
checkpoint anchor directory and must not alias `checkpoint.lock`, `poll.lock`,
any `<role>.worker.lock`, or internal queue/checkpoint state files by path or
hardlink inode. Adopted profile validation and wake admission check these
boundaries without creating internal locks or acquiring a flock; workers and
reconciliation recheck the opened descriptors before acquiring nested locks. This is a bounded point-in-time check,
not a guarantee that an independently controlled path or live recipient cannot
change after acknowledgement; exclusive custody and operational cutover
qualification remain required.
