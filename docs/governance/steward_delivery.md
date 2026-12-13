# STEWARD delivery-first work packages (REG-03/04A)

The registry exists primarily to accelerate verified engineering obligations into
bounded draft PRs, independent review, and protected Role C integration. Historical
reconciliation continues concurrently; tracker retirement follows successful adoption.

This read-only adapter consumes the existing acceptance register and general v2
registry relationship counts. It does not modify either, allocate a writer lease,
approve a stage, execute code on behalf of another agent, or merge. The operator
must be authorized to read the source register. Same-UID file access is not a new
agent authorization mechanism. Use existing authorized role channels, not a new
pre-development gate.

General operation obtains a bounded GitHub census of main, open PR heads, linked
PRs and parent issues, with before/after checks of main and open heads. It matches
the recorded parent hash to the live body hash. This is an observation, not an
atomic snapshot of GitHub or a verification of all candidate scope clauses.
Unknown parents and missing subjects remain explicit. Open linked and candidate
PRs are routed for existing-scope progression or overlap investigation, not
duplicate implementation. Landed components need parent reconciliation. An open,
matching parent with no landed or open linked subject gets gap investigation:
the recipient inspects actual code and confirms the residual before editing.
The output is not a proof of active writer exclusivity or complete repository
overlap, which remains an ordinary fresh-worktree intake check.

ANN routes to Role A, WHALE to Role B, GEO to the stable recipient Role GEO.
Workspace names are replaceable endpoint metadata, not recipient identities.
Historical workspace-named message bytes and receipts are not rewritten; legacy
messages remain historical and are not new verified-format acknowledgements.
Role GEO remains restricted; this naming change is not authentication, a new
action role, or dispatch activation.
The general output excludes all restricted entries. Restricted mode emits only
minimal local routing metadata for authorized restricted coordination; never
publish it in a general tracker. Original-ten WHALE ordering is preserved:
the current register cannot certify completion, so no new later-wave work is
activated by the adapter; existing explicitly authorized scope can continue.
GEO retains serial stage controls. Role C alone assesses and performs protected
integration. HOLDs, TEST-02, effective-input gates, independent review and CI
are unchanged. No historical backlog clearance or new appointment/qualification
step is required for canonical owner-directed fresh-worktree draft work.

Run locally with the governed Python, using a private output file:
```sh
umask 077
python -m scripts.steward_delivery --lane general --acceptance /path/acceptance.json --registry /path/general/registry.sqlite3 > /private/path/queue.json
```
For restricted routing use --lane restricted with the existing authorized local
register and a separate private output location. Never give a general agent
direct access to the mixed source. Work-package identifiers are deterministic
hashes of the package payload; a changed source observation changes the identity.
The registry index is point-in-time context; the fresh observed GitHub subjects
are used for action routing. Only the general registry metadata checksum and
lane are checked here; run the registry's full verify before operational use.
The adapter does not establish persistent message ACKs, automated dispatch,
incremental ingest or a complete merge eligibility service. Those later
increments should reuse existing channels and authority rather than add gates.

The live pilot's missing registered ANN package links are explicitly investigation
items, not missing implementation. The recipient checks existing merged PRs and
current source first; direct landing evidence should change the next action to
residual reconciliation, without duplicating an already-landed adapter. The Role C
queue includes every observed open PR with its exact observed head/base and
declared draft status, even where an obligation link has not yet been registered.
It does not establish eligibility or supersede existing integration custody.
