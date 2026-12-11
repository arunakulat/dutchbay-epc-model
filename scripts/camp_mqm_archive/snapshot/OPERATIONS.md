# Mac-only CAMP-MQM (R3 remediation candidate)

The owner directed that the controller must remain local, not merged to origin/main.
PR #2169 was closed unmerged and its remote branch deleted. Historical PR data remains.
The deployed source is under ~/.local/share/dutchbay/camp-mqm; two Git-excluded entry
points in the canonical EPC repository root resolve to those files. This candidate is
not deployed: deployment, activation and service changes are separate owner decisions.
State and evidence: ~/.local/state/dutchbay/camp-mqm.

Frozen release: OPERATIONS.md, camp_mqm.py, camp_mqm_ops.py, camp_mqm_review_pair.py
(the review-pair gate vendored byte-for-byte from ROOT scripts/ci/check_pr_review_pair.py,
blob 84c7f936, loaded only from bytes matching the pinned SHA-256), conftest.py and the
three test modules. `camp_mqm_ops.py hashes` prints the manifest and its digest.

Authority: every external write (merge, PR create/ready/comment/close, issue
comment/close, push, worktree/branch retirement) passes `camp_mqm.mutate`, which
live-authenticates the pinned owner receipt #1713 comment 7403874191 (author, association,
unedited creation time and body SHA-256), re-checks loaded-module integrity, the signed
local activation, activated coordinator, every supplied action/approval expiry and PAUSE,
and journals intent before the call. An ambiguous outcome is journaled and never retried.
This is a pre-call recheck, not an atomic GitHub transaction. Head matching alone cannot
prevent base or adverse-evidence changes after the last read.

Merge method: rebase only (owner receipt). Solo approvals bind the head commit's exact
message blob, author and the verbatim merge-boundary/HOLD texts it must carry; after
landing the landed commit's raw message bytes, author and date must equal the head's.
Approvals are short-lived (issued_at/expires_at, at most 60 minutes).

Activation (activation.json, schema v3) is never manufactured by the controller. It must
name the complete release manifest, toolchain identities (including the SSH verifier),
KPI-block and gate pins, writer sessions, coordinator, two parsed reviewer evidence
files (distinct files, distinct non-writer sessions, both accepting, bound to the
manifest digest), validity window and a verified local owner signature. See the
local-only activation design below. The former GitHub activation-comment design is
not accepted by the v3 parser.

Reviewer recruitment fails closed on this host (REVIEWER_ISOLATION_UNENFORCEABLE): the
controller cannot enforce no-write/no-credential isolation for an agy process. Reviews
must be run by a coordinator through an independently verifiable read-only route.

Daemon: monitoring and reviewer reconciliation run outside the controller lock; inbox
packets are claimed by rename, parsed once from captured bytes, quarantined exactly once
in blocked/ with their raw bytes, and never overwritten by name. A dispatched action
interrupted before its outcome is stored halts execution for manual reconciliation.

Train build is restricted to zero-KPI declarations and at most one R3 car; cars, message
and author blobs come from an unedited TRAIN_CARS comment on the focused train issue.
Hooks are disabled for every controller Git call. The train opens ready for review with
INTAKE-01 fields and a VERIFY-01 receipts table; independent carry-forward and the pinned
canonical KPI proof must precede landing. Cleanup keeps a per-PR ledger and is idempotent.

Pending or ambiguous actions fail closed. No automatic replay. No activation authority.


## v3 local-only activation design (candidate, not qualified)

Local activation is distinct from repository mutation authority. No GitHub
activation comment is required. The owner, outside agent custody, must provision
a root-owned, non-group/world-writable public OpenSSH allowed-signers file at
`/private/etc/dutchbay/camp-mqm/allowed_signers` with principal
`camp-mqm-owner`. All ancestors must be real, root-owned directories with no
group/world write. Keep the corresponding private key entirely outside agents'
custody. The controller does not generate or sign owner keys.

The activation receipt is schema `camp-mqm.local-activation.v3`, with explicit
issued_at/expires_at (maximum 7 days), exact manifest, toolchain, pinned policy
dependencies, writer sessions, coordinator and independent review evidence.
The receipt's `owner_activation_receipt` has exactly principal and ASCII SSH
signature fields. The owner signs the ASCII line
`CAMP-MQM-ACTIVATION-V3: <sha256 of canonical activation fields excluding owner_activation_receipt>\n`
using SSH namespace `dutchbay-camp-mqm-activation-v3`. A missing trust anchor,
invalid signature, expired activation, identity mismatch, or changed release
fails closed. Removing the owner-controlled trust anchor revokes verification.
This does not establish reviewer isolation or eliminate same-UID action-packet
races. No owner trust anchor, activation receipt or production deployment was
created by this remediation. Repository mutations still independently
authenticate the pinned GitHub merge authority.


The candidate also rejects an empty merge-boundary text list; binds train promotion
and landing to the recomputed train subject manifest; validates the dedicated
train worktree, common repository and single canonical fetch/push destination before
publication; and checks cleanup origin, both open-PR head and base dependencies,
and local branch registry before expected-old-OID ref deletion. These checks
reduce, but do not eliminate, races with noncooperative concurrent processes.
Train intake chronology/authenticity, all local Git mutation boundaries, full
semantic HOLD/message verification, owner trust-anchor provisioning, reviewer
isolation, and atomic remote landing preconditions still require disposition.


Train intake now requires an open focused issue and an immutable, trusted human
tracker comment with matching comment ID, URL, author identity and issue
reference. The tracker creation time must be between focused-issue creation and
the declared build authorization; the resulting receipt includes the body hash
and is rechecked before publication and landing verification. TRAIN_CARS is
re-read against the live immutable human issue comment. This proves the tested
chronology relative to the declared authorization, not a separately authenticated
historical timestamp for all prior editing. A mutable same-UID action packet and
remote changes between last read and write remain residual risks.


## WHALE containment candidate — advisory-only, NOT an autonomous executor

The MQM-01 adverse race cannot be prevented by the available head-matched merge
API. Both solo and train automatic landing now unconditionally refuse. The
shared mutation gate, action entry points and execute-mode daemon refuse
unqualified automation, independently of packet flags or activation signatures.
Retain manual governed repository landing outside this controller, with all
applicable review/CI/owner requirements. This is deliberate loss of automated
mutation functionality until a new independently qualified release, not a
claim of full remediation of MQM-02/03/06. No production activation is authorized.

The bounded capture uses a no-follow, nonblocking descriptor and checks file
identity/size/timestamps. A separate fsynced captured artifact is retained before
dispatch. Changed claimed bytes halt with both artifacts and an interruption
marker preserved; outcome storage/recovery checks the recorded digest. Oversize
or non-regular quarantines explicitly lack verified capture. Same-UID malicious
filesystem mutation cannot be excluded; independent custody is still required.
Train apply/commit go through the shared gate; remaining direct Git fetch and
filesystem subject writes must be classified before removing containment.
Tracker comments are account-attributed, not proof of a human author; app
metadata is retained. Authentic action authorization and externally anchored
chronology, complete derived HOLD/message union, and OS reviewer isolation
remain blockers. The dormant reviewer supervisor has no default elapsed-time
kill deadline; no reviewer launch is permitted on the current isolation report.

Regression tests explicitly simulate the containment gates only inside the
predecessor fake-world and disposable Git fixtures to retain lower-level
oracles. New release-gate tests use the actual refusing functions. Neither
simulation nor a passing regression suite qualifies automatic execution.


Action-specific owner signatures now have a separate SSH signature namespace
`dutchbay-camp-mqm-owner-action-v1`. The signed ASCII message is
`CAMP-MQM-OWNER-ACTION-V1: <SHA256 of canonical packet excluding action_signature>\n`.
Each packet binds its 32-lowercase-hex action_id, exact activation digest,
activated coordinator, short validity and complete action payload, including
nested approval. Separate signatures are checked on nested approvals. This
demonstrates exact-byte authorization using the owner-controlled anchor;
no production action signatures or keys were generated. It does not establish
the time of signature creation, authenticate an independent historical
pre-edit journal, prove full semantic HOLD enumeration, or enforce one-time
action IDs under crash/replay. Those remain required before enabling execution.
No mutation gate is relaxed by a valid signature. The regression fixture
explicitly simulates action signatures for historical oracles; new signature
tests restore the real verifier and use synthetic test-only keys.

## WHALE custody successor — advisory-only

The independent Assurance review of b18165a6 identified a direct supervisor
path escape: a malformed run ID could select and rewrite an outside receipt.
Reviewer IDs now use the same bounded grammar in recruitment and supervision;
review roots, lanes and receipts reject symlinks, foreign ownership and
group/world-writable custody, with single-link regular receipts. The actual
advisory release refuses recruitment and supervisor execution before writes,
and monitoring does not rewrite review lifecycle records. Historical lifecycle
tests simulate the containment gate, not a qualified runtime. Same-UID races
between custody checks and filesystem operations remain unqualified.

Signed actions now reserve their globally unique action_id at the action entry
boundary after signature verification, including nested approvals. A private
action-claims directory and exclusive no-follow creation, with fsync, retain
the canonical packet digest, signature digest, activation digest and claim time.
A previously existing ID (including an interrupted partial claim) refuses
rather than replaying or overwriting. Subsequent write-boundary verification
does not re-reserve that ID. This is a local one-time claim, not an independently
anchored historical timestamp, and not a tamper-proof ledger against the state
owner or a privileged process. No automatic cleanup of consumed IDs is allowed.
The actual advisory-only gate remains unconditional. No owner key, activation,
deployment or repository mutation is authorized by these changes.

Full semantic HOLD union and authenticated pre-edit chronology still require
independent evidence, not keyword heuristics or the owner's signed timestamp
alone. Actual separate OS credential/filesystem/network isolation remains
unproven; autonomous review and execution remain unavailable.

## WHALE journal and outcome custody successor (advisory-only)

Q-04: state journal, lock, directory sync and atomic JSON update use absolute
descriptor-relative no-follow directory walks. Reject unsafe ancestry,
non-owned/unsafe modes, nonregular and multiply linked file objects; root-owned
sticky temporary ancestors are allowed for scratch tests. Append uses an
exclusive advisory file lock and fsync. Atomic JSON replacement uses an
exclusive temporary file in the opened directory, rechecks the destination and
verifies the resulting entry. The public mutation CLI refuses before creating
locks or logging a refused action; direct consume/execute_action and signed
claim reservation also check the actual advisory-only gate. Monitor-only
startup does not create execution inbox/outcome directories. These controls
protect tested symlink/hardlink cases but are not a proof of isolation against
a hostile same-UID process, ACLs or privileged filesystem operations.

Q-05: bounded captured outcome bytes are stored by exclusive no-replace
creation, checked against captured source identity and digest. A separate
*.verified.json receipt binds the artifact digest and exact outcome-record
digest; readers must call verify_stored_outcome and check any pending
dispatch/claim marker before relying on lifecycle completion. The receipt
states VERIFIED_BYTES_NOT_EXTERNAL_EFFECT. Oversize/nonregular quarantines
remain explicitly unverified; their link/unlink move is no-replace but not an
atomic move across crashes. Preserve ambiguous artifacts and do not retry.
These controls do not establish an immutable external-effect transaction
or fully race-free state custody. All actual mutation paths remain contained.

The full semantic HOLD union, independently anchored pre-edit chronology,
external anti-rollback ledger, operation classification, OS reviewer isolation
and independent qualification remain open. No deployment or activation.

## WHALE pending-effect recovery successor — advisory-only

Q-05c: dispatch marker recovery is now read-only and fail-closed. Inspect the
claim ID, digest, captured bytes, available outcome identity, duplicate records
and terminal byte receipt; contradictory or even consistent pending dispatches
require independent reconciliation. No automatic deletion or redispatch.
Historical recovery path superseded by the pending-intent barrier below:
no interrupted NOT_DISPATCHED claim may be recovered automatically, even if
locally recorded bytes, digest and destination appear consistent. Preserve all
artifacts and require independent effect reconciliation.

Q-05d: once dispatch begins, any raised exception is an uncertain effect, even
a policy Blocked exception, since effects may precede refusal. Keep the raw
claim, capture, dispatch marker and a distinct UNCERTAIN_EXTERNAL_EFFECT
receipt. Never publish an ordinary blocked outcome in that branch. Unknown or
syntactically unauthorized actions are refused before dispatch. A normally
returned result is recorded as RETURNED_NORMALLY_NOT_INDEPENDENTLY_VERIFIED;
verified bytes are not independently verified external effects. The consumer
also refuses continuation while action claims require reconciliation, including
partial claims. No automatic retirement of claims or effect resolution.

Q-04b/Q-05a/b: exclusive JSON record creation, packet capture and operational
receipt reads use owned no-follow directory descriptors and regular single-link
file checks. Recheck the captured source after terminal marker publication
before unlink; deterministic substitution at that boundary is refused. This
does not make compare-and-delete atomic against a hostile same-UID process.
Dormant path operations and core activation reads remain subject to the
outstanding operation inventory and enforced custody requirements. Advisory
monitor journal/queue concurrency and directory substitution are not fully
resolved. No independent semantic HOLD union or historical pre-edit timestamp
is established by a local receipt.

The separate MLX custody integration prototype is not connected, provisioned
or used to qualify these changes. Actual automatic mutation, landing and
reviewer launch remain refused. Independent OS custody, anti-rollback,
chronology, semantic completeness and fresh independent qualification remain
mandatory; no deployment or activation.

## WHALE pending-intent barrier
All pre-existing entries in claimed/ require independent reconciliation,
regardless of suffix, or a locally recorded NOT_DISPATCHED disposition.
Missing dispatch/capture markers are not proof that dispatch never occurred.
Automatic completion of interrupted pre-dispatch records is removed. A fresh
ordinary malformed or unauthorized packet may still be quarantined before
dispatch, while interrupted quarantine requires manual reconciliation.

A normal dispatch return creates a bounded, verified-byte outcome with
RETURNED_NORMALLY_NOT_INDEPENDENTLY_VERIFIED, preserves original raw bytes,
capture and dispatch marker, and refuses further consumption. Neither a normal
return nor byte verification is an independent external-effect attestation.
No automatic pending-intent clearing, replay, or deletion of action claims
is authorized. Tests simulate effects only; the actual advisory-only gate
still refuses execution.

This conservative availability tradeoff intentionally holds every interrupted
claim, including genuine pre-dispatch interruptions. External anti-rollback,
independent pre-edit chronology, semantic HOLD union, actual OS isolation,
same-UID state/queue races and qualified effect-reconciliation protocol remain
unresolved. No deployment or activation is authorized.


## Queue observation successor — local cooperative concurrency only

The daemon now serializes collection and publication under a separate
queue-observation.lock. Contenders refuse before collecting an observation.
Generic write_json refuses queue.json; only observe_queues may publish it.
The prior captured bytes and descriptor identity are rechecked after collection
and immediately before replacement, including on unchanged observations.
Malformed, oversized or substituted prior snapshots fail closed. The existing
at/queues JSON shape is retained; duplicate observations do not rewrite it.
No controller mutation lock is held during the network reads.

This fixes cooperative lost-update interleavings in this release. It does not
protect against a hostile same-UID process bypassing the lock, an external
rollback, namespace substitution after the last check, or simultaneous remote
state change. The snapshot and its journal receipt are separate publications.
The monitor is not an authoritative approval or transaction mechanism. No live
service upgrade, automatic landing, activation, or new authority is inferred.

## Q02 / Q03 / Q05 evidence successor (advisory only)

The additional manifest-bound module camp_mqm_evidence.py uses the existing
GET-only GitHub adapter. This is not an activation or policy change.

* tracker-census --repo OWNER/REPO --issue N: stable, count-first double read
  of issue and complete comment list; print digest and count only.
* subject-census --repo OWNER/REPO --pr N --related WORK_ITEM ...: capture
  exact PR head/base, title/body/labels, commits, reviews, inline comments,
  PR issue and mandatory tracker sources. EPC trackers 1353/1713/1714 are
  always included; RAG adds its 32/84 trackers and restricted output lane.
  Explicitly supply every related issue; no discovery of unlinked obligations
  is claimed. Two reads reduce drift, not establish atomic remote snapshot.
* resolve-holds --packet ABSOLUTE_JSON: packet has repo, pr, related,
  history, history_pin, assessment, assessment_pin, prior_holds, prior_pin.
  History is detached STEWARD registry.evidence rows (repository, tracker,
  comment_id, body, sha256, created, updated, current_version); pin is
  SHA256 of core.canonical(history), independently acquired. Current tracker
  comment versions must match the live census. Historical versions remain
  subjects. The assessment binds subject, census_sha256, history_sha256 and
  classifications (key, sha256, disposition, reason, restrictions). Every
  missing or UNKNOWN classification blocks the advisory decision. Explicit
  HOLD scopes: MERGE, ALL, UNKNOWN, PROJECT_EXECUTION, RELIANCE, RELEASE,
  PRODUCTION. Preserve previously pinned restrictions, never infer release.
  Native title/label vetoes and historical CHANGES_REQUESTED remain blocking.
  A caller's pin does not independently authenticate an exhaustive semantic
  assessment or historical census. No source classification is generated
  by keyword matching, and no genuine HOLD is lifted.
* verify-chronology --packet ABSOLUTE_JSON: bind exact scope (repo/pr/work_item/
  base/paths), subject (repo/pr/head/base/tree/manifest_sha256), action_id
  and separately pinned intake, publication and authorization comment
  versions. Pins name repository, issue, id, created_at, body_sha256, author,
  author_id, association, author_type and app_id. A comment must be unedited
  and match account attribution and the unique exact payload digest marker.
  CAMP-MQM-INTAKE-V1 binds scope; CAMP-MQM-PUBLICATION-V1 binds scope digest,
  verified intake version and subject; CAMP-MQM-AUTHORIZATION-V1 binds
  action_id, merge, verified publication version and subject. Verify strict
  external ordering, remote current base, PR head, tree, changed path
  allowlist and canonical manifest. These are proposed evidence encodings,
  not new mandatory project policy. Existing prose owner directives are
  not rewritten. Server creation times prove receipt order only, not the
  first unobserved local edit, human identity or a signature creation time.
* reconcile-effect --packet ABSOLUTE_JSON: read the existing solo rebase
  merge intent schema, never synthesize an intent for an observed PR. Verify
  PR identity, merged_at, exact remote head/tree/parent, message blob,
  API author/date and ancestry on current main, with repeated live reads.
  MATCHING_LANDING_OBSERVED is evidence, not causal request attribution.
  UNCERTAIN_EXTERNAL_EFFECT or CONFLICTING_OR_UNPROVEN_LANDING blocks any
  recovery inference. An open PR never proves no effect. Do not retry,
  remove pending markers or permit another action. Other mutation types,
  raw author timezone, API message normalization and independent effect
  adjudication remain outside verified scope.

Census, HOLD and chronology results are digest-addressed private files
under the isolated candidate's evidence/general-* or restricted-* folders;
stdout contains summaries only. Effect evidence is append-only by exact
intent/observation digest; repeated identical observations reuse the same
file, conflicting or partial stored bytes refuse. No live controller state,
protected repository or service is written. RAG effect observations remain
private and must not be transcribed to public trackers. No automatic-landing,
mutation, owner-key, reviewer-isolation or trust-anchor gate is relaxed.
Independent review and external custody/anti-rollback qualification remain.

## Provisioned infrastructure integration (offline/advisory)

The fixed public owner anchor is now provisioned. custody-report observes
account IDs, root-controlled homes, supplementary group lists, anchor hash
and visible POSIX metadata. It does not prove root-only receipt contents,
ACL/sharing, provider isolation or actual worker process separation.

verify-checkpoints --packet ABSOLUTE_JSON --tip SHA256 --challenge SHA256
--subject SHA256 verifies a bounded genesis-to-tip sequence of signed
checkpoint payloads (schema, sequence, previous, subject, ledger_sha256,
created_at) with the existing owner trust anchor in a separate namespace.
The checkpoint message is CAMP-MQM-CHECKPOINT-V1: <canonical payload digest>
plus newline. The freshness object (schema, tip, challenge, subject, sequence,
issued_at, expires_at) uses CAMP-MQM-FRESHNESS-V1: <canonical payload digest>
and its separate namespace. Both namespaces are defined in the boundary module.
The tip and fresh challenge must be obtained independently; a self-supplied
local pin or a replayable signed packet is not external freshness evidence.
The verifier does not prove ledger contents or an external storage witness.
The release is fixed within one chain; migration between releases is not
authorized by this adapter.

The standalone sealed probe and root-operated probe launcher are fixed
offline synthetic qualification tools, not model reviewers. They take no
arbitrary command, credentials, network endpoint or user-chosen packet path.
Root must install reviewed exact bytes in the root-owned release directory,
seal the role-specific input packet root-owned, group lane, mode0440, and
invoke the launcher through the root-controlled system runtime. It drops
UID/GID and supplementary groups, uses a minimal environment, requests
sandbox-exec deny-network and deny-file-write policies, and validates exact
bounded stdout. Actual root-run enforcement and denial tests are required;
sandbox policy presence is not proof of enforcement. No source installation
or privileged run is performed by the advisory CLI. Provider credentials,
provider network routing and independent reviewer execution remain separate
qualification work. Do not grant workers administrator membership or use a
shared provider/GitHub credential. Never execute a user-writable root script.

remote-gate-report --repo OWNER/REPO reads effective rules twice, records
required contexts and strict policy, and reports whether a native queue is
present. Native queue presence alone does not establish atomic project
veto/base/review/CI enforcement, bypass exclusions or authority. Existing
unconditional automatic landing and mutation refusals remain unchanged.

## Read boundary successor and broker / landing preflight

Supersedes the previous allow-default outer sandbox invocation. A runtime
startup sandbox that denied file-read-data aborted both native and Python
process startup; applying a second sandbox after the outer sandbox also
refused. The standalone fixed Python worker now starts from the trusted
root-owned release with a minimal environment, no provider secrets,
closed inherited nonstandard descriptors, explicit UID/GID and dropped
supplementary groups. Before reading the sealed packet, it applies a
one-way post-startup Seatbelt policy: deny default, allow file metadata,
allow file-read-data for the exact fixed lane packet only. Failure to
initialize refuses. The startup phase is not confined by this policy:
the actual root-installed interpreter/runtime/import chain must be
independently qualified. The policy does not hide metadata, prove kernel
coverage, or imply that arbitrary model/tool code may run. sandbox_init
is deprecated and host-version dependent. Actual UID501 synthetic native
and system-Python tests show exact packet read succeeds, unrelated data
read, disposable file creation and loopback connect fail EPERM. Root-run
UID600/601/602, cross-lane and startup trust remain unverified.

broker-preflight --packet ABSOLUTE_JSON --pin SHA256 --role ROLE --subject SHA256
validates bounded exact synthetic-only request, approved provider/model label,
lane, subject, prompt digest and expiry. Unrecognized fields, URLs, tokens,
other classification and stale pins refuse. Responses bind the request and
output hashes; never a review acceptance. No network transport, live
credentials or live provider operation exists here. A distinct qualified
credential custodian must supply provider-specific authenticated transport,
request custody, egress enforcement and private project disclosure policy.
A SYNTHETIC_ONLY label alone is not proof of content classification.

landing-preflight --snapshot ABSOLUTE_JSON --current ABSOLUTE_JSON compares
exact repo/PR/head/base/review/HOLD/CI/rules evidence digests and reports
stale fields. Matching preflight cannot authorize landing: a HOLD or veto
can change without changing the head or base commit. GitHub REST direct
merge sha pins the PR head only; strict required checks and expected App
identity add protections but are not an atomic transaction over mutable
tracker records. Both actual repositories are individually owned, so
native merge queue is unavailable under current ownership. No rules,
ownership, check publishing or merge writes are made. A future design
requires independently controlled App identity, required exact check,
non-bypass rule, controlled veto/authority semantics at the transaction
boundary, and adversarial qualification; do not claim that a webhook or
recheck closes the race. Existing autonomous mutation refusal remains.

## Production qualification: direct runtime startup correction

Actual /usr/bin/python3 xcrun shim injects SDK-related environment fields,
which correctly fail the worker allowlist. The fixed launcher now uses the
canonical Command Line Tools framework interpreter observed on this host,
with LANG=C and LC_ALL=C. The path and root-owned non-writable ancestors
are checked by the existing launcher. The strict environment allowlist is
retained (adding only fixed LC_ALL). The system may supply the already
allowed __CF_USER_TEXT_ENCODING. A new live process test checks actual
observed environment and canonical executable. Root-installed runtime
closure/ACL custody and service identity execution remain unqualified.

## D1/D2/D3 successor — local-only, unqualified for privileged launch

The actual sealed worker now uses Darwin legacy native getgroups with a
bounded buffer larger than the reported kernel maximum. Query failure,
ambiguous capacity, duplicate or foreign groups refuse before the packet
boundary. Empty supplementary groups and a single primary group are allowed.
Python directory-group membership is diagnostic, not the kernel credential
gate. Actual service-UID worker execution remains unqualified.

The v3 owner synthetic harness tests both peers for each of the three lanes
before and after Seatbelt, verifies the exact peer and group-canary census,
and permits a genuinely empty extra-group set. The UID501 rehearsal has no
peer lanes and is not service-UID or production isolation evidence. No
privileged v3 harness run is authorized until exact independent review.

The previous root Python launch path is now deliberately blocked even when
root calls it: it cannot authenticate its own interpreter startup. There
is no worker-spawn escape hatch. The bounded output collector independently
tests simultaneous stdout/stderr byte and deadline limits; it is not a
qualified native process supervisor.

The read-only runtime audit snapshots the complete fixed CLT framework
tree twice, including root-controlled directories, regular-file descriptor
hashes, symlink targets, native load commands, explicit dynamic library
loads, extended ACL observations, root anchor metadata, and a redacted share
overlap census. Static linkage resolution and Apple code-signing/SSV
observations are not a complete independent dyld-cache/runtime closure.
Inaccessible service-account input ACLs remain unknown. The external
release attestation verifier binds all separately supplied exact pins to
the owner signature but never grants launch. An independently reviewed and
owner-installed native pre-exec verifier, external signed release
manifest, independent OS/dependency trust, root-side ACL/remote-sharing
qualification and actual bounded service-UID tests remain prerequisites.
No private signing key, live provider credential, root installation or
deployment is needed or authorized by the diagnostic.

Checkpoint freshness/nonce/ledger, independent provider credential custody
and authenticated transport, OS/network/IPC isolation, server-atomic veto
and protected landing are separate unresolved production gates. The
existing monitor and substantive HOLDs remain unchanged.


### Exact release binding correction after independent WITHHOLD (2026-12-11)

The controller's manifest now includes all 21 frozen source/test/harness files.
The owner signature verifier snapshots bounded public anchor bytes and passes the
same snapshot to ssh-keygen; an independently pinned anchor must match that
snapshot. This is not a freshness guarantee. Sharing diagnostics are UNKNOWN
unless the complete recognized nonempty SMB record census is present; no
unsupported empty census is accepted. The separate synthetic harness uses a
self-contained bounded two-pipe collector, not unbounded subprocess capture.
These are source corrections only. Root v3 and native pre-execution trust remain
unqualified; no privileged launch or automatic execution is permitted.


## Offline service-UID engineering scope — owner continuation

Automatic mutation and landing remain unconditionally refused. This scope
does not require live provider access, credentials, an external freshness
witness, or a native merge queue; those controls remain unqualified for any
future autonomous mode and are not treated as passed.

The owner signature now uses the locked cryptography Ed25519 backend to
verify a single owner SSHSIG key from the captured public bytes in memory.
No staged pathname is used by the verifier. Sharing diagnostics fail closed
on stderr and compare device/inode ancestry, not path spelling.

The owner-operated synthetic harness now additionally runs the exact shared
worker operation under all three service UIDs against disposable root-owned
lane-specific packets, with independent packet pins, random challenges,
bounded output and exact result validation. It checks root-side home/input
ACLs and custody without reading existing packet contents. The fixed worker
CLI still uses only its fixed input path; the harness exercises the shared
operation, not the deployed CLI or a production provider. Root execution
requires a reviewed, root-controlled staging copy of both source files and
the explicit worker SHA-256. No automatic launcher is enabled. The owner
must authenticate interactively if sudo requires a password. No private
credential is necessary. OS runtime verification and the actual service-UID
receipt are separate evidence, not a proof of every pre-exec dependency or
general production isolation.

### Further offline reviewer findings
Exact child JSON rejects duplicate keys, existing lane directories must grant
group traversal, ambiguous share pathname suffixes refuse, and the public
anchor and root staging checks refuse unknown or present Darwin extended ACLs.
The Ed25519 backend import fails closed. Bounded worker-file read and
regular-file checks precede source execution. Actual positive worker and
separate synthetic denial census are still distinct; fixed-path CLI and
actual-worker denial behavior are not yet qualified. Root operation remains
blocked pending independent acceptance and owner authentication.

## Fixed-path owner qualification v4

The root harness refuses existing offline-probe.json files and exclusively
creates fresh synthetic packets at the three actual fixed CLI input paths.
Only files created by this run are removed, after identity validation.
The exact worker is staged root-owned, read-only and traversable in a
disposable root-controlled directory. Three direct CLI successes, three
wrong-pin refusals and three same-process actual-worker boundary tests are
required. The diagnostic wrapper executes the unmodified worker main and
then tests the irreversible sandbox in that process, with before controls
and all directed peer checks. This is bounded offline qualification, not
live provider or automatic execution. The dedicated production launcher
still refuses until its startup trust and installation are qualified.

### Fixed-path recovery

Every synthetic packet is prepared in a persistent root-private journal under
receipts, with its exact identity and hash durably recorded before any
atomic, no-overwrite hard link publishes the fixed path. The staging link
is removed before worker execution. Ordinary SIGTERM/SIGINT trigger the
cleanup path; hard kills retain the intent record. Cleanup examines every
record, removes only matching synthetic objects and reports changed or
inaccessible residue rather than deleting it. Intent and cleanup records
remain root-private. No automatic recovery of an unknown object is allowed.

The exact worker now distinguishes a sealed-packet digest mismatch (exit 2)
from all earlier identity, startup and confinement failures (exit 1).
The fixed-path wrong-pin oracle requires this specific diagnostic and
empty stdout. The changed worker must receive a fresh root qualification;
the predecessor's positive test is not transferred to the changed bytes.

A root-private nonblocking filesystem lock serializes fixed-path tests.
It is not a change to service permissions or controller policy.

### Child supervision and replacement preservation
Catchable signals only set a pending flag. The child collector owns every
spawned child before an interrupt is raised; cleanup is non-interrupting
for SIGTERM/SIGINT until journal outcomes are recorded. Before deletion,
a matching fixed object is moved atomically into a fresh root-private
quarantine name, then checked again. An unexpected moved object is restored
without overwrite where possible or preserved in quarantine with a report.
The root owner is trusted; this is not protection against a malicious root
that can alter the private journal itself.
