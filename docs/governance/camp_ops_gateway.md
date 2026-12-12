# CAMP-OPS external handoff gateway (#2348)

Status: candidate, not adopted. This is the transaction and tool-free
inference transport slice. It does not install, enable or schedule a daemon,
supply a complete production coordinator, or grant disposition authority.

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
