# GEO engineering delivery and STEWARD communication practice

This implementation guidance applies the existing GWTF DELIVERY-01, DATA-01,
VERIFY-01, PERSIST-01, REVIEW-01, RECRUIT-01 and MERGE-01 rules. It creates no
new authority, approval gate, required CI check, service, lease or HOLD release.
The canonical CSV and governing modules remain controlling. Use the following
practices proportionately on the applicable engineering surface, not as a
reason to delay unrelated authorized work.

## 1. Engineering design and compatibility

- Reuse the canonical solver and typed interfaces; do not build a second
  simulator to evade an existing contract. Identify actual dependencies and
  reconcile landed behavior before porting diagnostic prototypes.
- Correct the defect class, not only the reported counterexample. Cover all
  supported ingress, direct construction, replacement, serialization and replay
  interfaces; test positive legacy behavior and negative precision, type, state
  and override controls. Use the actual supported parser grammar, not a second
  approximation; canonicalize accepted values without loss of precision or
  trusting overridden behavior. Keep default-off and legacy behavior stable.
- For deterministic engineering receipts, bind ordered source inputs, units,
  timebase and governing assumptions to actual output; verify canonical replay
  or an equivalent independent oracle. Conservation and aggregate agreement alone
  cannot establish chronology or the selected operating policy. Validate public
  construction and serialization boundaries; reconcile interval counts with
  elapsed hours. Reject contradictory or unbound provenance.
- Preserve the physical distinctions among available generation, operator
  reduction, direct export, self-shed, charge, directional losses, state of
  charge, outage, PCS limits and discharge. Annual headroom is not chronological
  feasibility; operator reduction is not payment entitlement. Report precomputed
  data and synthetic solver runs honestly, without implying coupled site load
  flow or commercially eligible energy.

## 2. Evidence and reporting

Record source identity, date, units, scope, coordinate reference where relevant,
source tier, applicability and immutable receipt identity. Historical network
concepts and fictional solves are screening or synthetic evidence, not current
utility approval. Verify geometry, resource identity, source-to-output joins,
producer receipts, numerical invariants and generated report assets. Visual
inspection complements machine validation; neither a plausible map nor a
rendered report establishes data admission. Preserve raw evidence and manifests
under DATA-01 and PERSIST-01; keep restricted source material in authorized
lanes. Publish only permitted metadata and conclusions. Actual site operation,
contractual settlement and financial reliance remain distinct qualifications.

## 3. Review, delivery and learning

Apply existing tracker-first scope and overlap checks, single-writer custody,
current-base isolated worktree, governed environment, exact final-byte tests,
types/lint where applicable, ordinary hooks and staged/committed blob/mode
reconciliation. Retain test commands, actual terminal results, exact remote
head, limitations and predecessor findings. Correct defects without suppressing
checks. Distinguish execution completion from observation; report not-run or
unobserved dependency audits honestly. A specific owner waiver applies only to
its stated scope and is not evidence that the omitted checks passed.

Use a compatibility/receipt matrix and independent counterexamples for the
applicable risk; record outcomes in the existing review receipt, not a separate
approval form. Independent exact-object acceptance never transfers to changed
bytes. An actual veto blocks that candidate. Prepare structured intake and
verification metadata before publication and preserve correction chronology.
Draft-deferred checks are not executed test shards or numerical coverage.
Protected landing follows the existing coordinator and required CI/review rules.

Persist transferable lessons with evidence references and explicit residual
limitations. Route changes to operative guidance through the existing governance
review; don't treat a private learning register as a new source of authority.

## 4. STEWARD communication lifecycle

Use the existing STEWARD-PERSIST journal, STEWARD-DISPATCH transport and
qualified role inbox/observability integrations. Do not create another bus or
infer authority from a comment. Track separate evidence for publication,
journal capture, recipient routing, delivery acceptance, recipient reconciliation,
execution, terminal outcome and CAMP reconciliation. A journal event is not a
wake; a delivery receipt is not execution; an actual tracker acknowledgement
is not a SQLite consumer acknowledgement. A review receipt is not a merge or
release receipt. Report absent or ambiguous receipts as pending or unknown.

For public coordination, use the installed canonical journal first when fresh;
verify the relevant live source and exact subject before action. The collector
monitors its configured trackers only, not every PR or private conversation.
Preserve gaps and recover through the existing watchdog and collector. Use
individual stable role/recipient identities and acknowledge only the specific
sequences actually reconciled by that consumer using the supported CLI. Never
acknowledge on behalf of another agent or infer a global acknowledged cursor.
Do not infer delivery from a session UUID, an automation invocation or an idle
lock. Refresh owner-authorized role routing and verify current recipient custody.

For automatic delivery, use supported exact-session transport and existing
reviewed adapters only. Independently qualify actual recipient acceptance,
busy-session coalescing, idempotency, restart/uncertain-outcome reconciliation,
recipient-owned acknowledgement, terminal receipts and controlled rollback before
production adoption. Do not start a competing instance of an active agent, retry
an ambiguous delivery blindly, bypass provider restrictions, or activate draft
code. Maintain source-lane separation and existing authority and HOLD boundaries.
Use the existing CAMP reporting/observability route for unmatched outcomes; this
guidance does not create a new matrix schema or dispatch service. An unavailable
endpoint remains explicit; authorized unrelated engineering may continue.

## 5. Worked evidence references (historical, not current dispositions)

- [Quarter-hour compatibility and committed tests](https://github.com/arunakulat/dutchbay-epc-model/issues/2350#issuecomment-7651202756)
  and [protected landing](https://github.com/arunakulat/dutchbay-epc-model/issues/2350#issuecomment-7652688220).
- [QSTS draft engineering handback](https://github.com/arunakulat/dutchbay-epc-model/issues/2346#issuecomment-7653617902)
  and [domain](https://github.com/arunakulat/dutchbay-epc-model/pull/2371#issuecomment-7654001720)
  and [assurance](https://github.com/arunakulat/dutchbay-epc-model/pull/2371#issuecomment-7653994536)
  counterexamples: source order, deterministic policy, schedule, elapsed count and provenance.
- [Cumulative GEO lessons and scope boundaries](https://github.com/arunakulat/dutchbay-epc-model/issues/1353#issuecomment-7654153882).
- [Actual recipient custody acknowledgement](https://github.com/arunakulat/dutchbay-epc-model/issues/1713#issuecomment-7652745989)
  and [recipient-specific journal acknowledgement request](https://github.com/arunakulat/dutchbay-epc-model/issues/1713#issuecomment-7654131522).
  Refresh current custody and independent dispositions before acting; historical
  links do not grant current authority.

Related canonical operational guidance: [RECRUIT-01 module 3](recruit_01/03_independent_review_and_attestation.md),
[STEWARD-PERSIST](steward_persist.md), [STEWARD-DISPATCH](steward_dispatch.md),
[STEWARD delivery](steward_delivery.md) and [CAMP supervisor](camp_ops_supervisor.md).
