# RECRUIT-01 module 3 — independent review and exact-object attestation

**Status:** canonical operational sub-module of GWTF `RECRUIT-01`

## 1. Independence

An implementation worker does not self-approve. Required reviewers must be distinct from the writer,
coordinator, and each other; one worker cannot supply both required dispositions. A repeated pass by
the same worker may correct or deepen its own record but does not become a second independent review.

A reviewer supplies findings, not subject bytes. Where a reviewer demonstrates a gap with code — a
test, a patch, a command — that snippet is a description of the gap, and the writer reimplements it
in its own terms rather than committing the reviewer's lines. A writer that adopts them verbatim
makes that reviewer a co-author of the subject, so that lane's disposition on those bytes is a pass
over its own work rather than an independent review. Reimplementing is what keeps the lane eligible
to review the result, which is the point: the reviewer who found the gap is usually best placed to
judge whether the writer's own version closes it. The finding stays credited to the reviewer; the
implementation is the writer's.

Reviewers remain read-only: no file, index, ref, branch, worktree, PR, issue, release, or other
external-state mutation. Each reviewer returns an initial disposition independently before being
shown or anchored by the other reviewer's conclusion. The coordinator reconciles disagreement only
after both dispositions exist. One veto blocks acceptance.

A read-only pre-implementation design challenge is allowed for `R2`/`R3` work and may expose likely
failure modes before code exists. It is advisory and never substitutes for the fresh post-freeze
exact-object disposition.

## 2. Frozen subject manifest

Before review, the coordinator freezes and reports:

- candidate commit and tree;
- protected base and merge base;
- clean index/worktree state;
- exact changed paths;
- a deterministic subject manifest of sorted `path<TAB>git-blob-SHA` entries for every substantive
  implementation, test, configuration, schema, changelog, and substantive documentation object,
  including governance modules and implementation records;
- governing charter/rule identities and applicable predecessor findings; and
- writer receipts, limitations, HOLDs, and declared checks not run.

A disposition naming no exact object is not a disposition. Acceptance never transfers to changed
subject bytes.

## 3. Review method

A reviewer reads the relevant source and test bodies; passing counts alone are not evidence of
coverage. Each load-bearing review must include at least one independent positive/negative oracle,
hostile counterexample, predecessor-finding replay, invariant proof, or an explicit bounded reason
why source-level analysis is sufficient. Merely rerunning writer-authored tests is supplementary.

Applicable predecessor findings are dispositioned in a matrix with: finding ID, applicability,
probe/evidence, and `CLOSED`, `RECURS`, `DEFERRED`, or `NOT_APPLICABLE` result.

For applicable engineering interfaces, use the source-order, canonical replay,
compatibility and provenance practices in [GEO engineering delivery](../geo_engineering_delivery.md).
Record the applicable oracles and residual limitations in the existing review receipt;
this introduces no separate review gate.

## 4. Structured disposition receipt

Every review record contains:

```text
reviewer_role
reviewer_identity
candidate_commit
candidate_tree
base_sha
merge_base_sha
subject_manifest_sha256
corpus_and_rule_identities
review_scope
checks_executed_and_exact_results
independent_oracles_or_counterexamples
predecessor_finding_matrix
findings_and_residual_limitations
hold_and_authority_effect
disposition
mutation_attestation
```

Narrative detail may follow. The structured fields must remain machine-readable enough for a
focused policy test or future required check.

### 4.1 The header the required check reads (#1486)

Since the owner's decision on #1486 (2026-11-21), an `R2` or `R3` pull request cannot be green
until the required check `Independent review (RECRUIT-01)` (`scripts/ci/check_pr_review_pair.py`)
finds an accepting domain record and an accepting assurance record on it. Each lane therefore
posts its record as one pull-request comment that states the SHA-256 of the record block and
holds that block between two lines starting `8<`. Inside the block, at line starts:

```text
Review-Record: 1
Role: domain            (or: assurance)
PR: #<number>
Commit: <40-hex head the lane reviewed>
Reviewer-Session: <the lane's own session id>
Disposition: ACCEPT     (or APPROVE or PASS, as the whole value; anything else withholds)
Car: #<car number>      (train pull requests only; see §8)
```

The digest is over the block's bytes with LF line endings and one trailing LF. The check counts a
record only when its `Commit` is the pull request's current head, its `PR` is that pull request,
the comment comes from the owner or a collaborator, and its `Reviewer-Session` names no session
that wrote a commit on the pull request (read from the commits' `Claude-Session:` trailers). The
two records must name two different reviewers.

**One veto blocks acceptance (§1).** For each reviewer and role the check reads only the
reviewer's latest record at the current head, so a lane can correct its own record. If any such
latest record does not accept (`REJECT`, `CHANGES-REQUESTED`, a conditional acceptance, or any
other value), the check fails, whatever accepting records sit beside it. A record bound to an
older head is not a veto at the new head. The check cannot tell who posted a later record, so a
later accepting record that names the vetoing lane's session lifts the veto; the coordinator
confirms that any such superseding record came from the vetoing lane itself.

**What the check cannot see.** Every agent posts as the owner's account, so the check compares the
session a record *declares* with the sessions in the commits' `Claude-Session:` trailers. It
refuses a declared identity that matches a trailered writer, which catches the honest mistakes (a
lane that pushed a commit, a writer that names itself). It cannot authenticate the declared
identity, so an invented session name passes, and a commit without a trailer (Codex, manual or
train commits) names no writer to compare against. The check is therefore an anti-accident
control, not proof of independence: the coordinator still verifies independence under §1 before
merging.

**Class.** The body declares the class on a line `Risk class: R<n>` (a list item or bold label is
read too; the template's guidance sits on the line above). An undeclared class fails, except on a
Dependabot pull request, which is read as `R2` because `REVIEW-01` classes dependency bumps as
`R2`; its lanes still post records at the Dependabot head, and a recreated Dependabot pull request
needs them again.

**Audit evidence is always `R3` (#2688).** A pull request that changes the register
`config/qualification/audit_evidence_admissions.yaml`, or a file that the register on `main`
names, is judged as `R3` whatever class its body declares, so evidence cannot be admitted or
altered on one review. A pull request with more files than GitHub lists (3,000) is judged the
same way. The check reads the changed files for every class for this reason.

**Where it runs.** The workflow triggers on `pull_request_target`, so GitHub takes the workflow
file from `main`, and it checks out the base branch tip (`main`), so the script is `main`'s too. A pull request
cannot edit the check that judges it, and no pull-request code runs. From 2 December 2026 GitHub
blocks `pull_request_target` in public repositories unless an Actions event policy allows it, so
the owner's settings work (#1713) has two steps, in this order or together: allow
`pull_request_target` for `.github/workflows/pr-review-pair.yml` in the Actions event policy, then
add `Independent review (RECRUIT-01)` to the `main` ruleset's required checks, bound to GitHub
Actions. Before the second step, the first ready `R2` pull request after landing should show the
check on its head SHA.

**Trains.** On a `train/` branch the check reads each car's number from the end of its commit
subject (the last number of a list such as `(#1578, #1800)`; a commit with none fails) and
requires one accepting pair per car, from §8 carry-forward records posted on the train pull request,
bound to the train head, each with `Car: #<car>`; a veto for any car blocks the train.

Consequences: a head that moves for any reason, including a merge-only base refresh under §7,
needs both roles bound again at the new head (a light re-bind for each role is enough when §7's
proofs hold); and a record in an older format does not count until it is re-posted with this
header.

## 5. Findings ledger

Every finding receives one explicit state:

- `BLOCKS_CURRENT_CANDIDATE`;
- `ACCEPTED_RESIDUAL_WITHIN_SCOPE`;
- `DEFERRED_TO_NAMED_DOLPHIN`;
- `TRACKED_IN_NAMED_ISSUE`;
- `NOT_APPLICABLE_WITH_REASON`; or
- `SUPERSEDED_BY_SUCCESSOR_FINDING`.

A deferred finding names an owner, destination, why it does not block now, the future acceptance
gate, and its `HOLD` effect. `NO BLOCKER` never silently discards a finding.

## 6. Review records without SHA recursion

The substantive disposition binds to the frozen subject manifest. The coordinator may then add only
allowlisted review records and delivery metadata in a documentation-only receipt commit. Both
reviewers must rebind to the final delivery head after proving:

- all reviewed subject blobs are byte-identical;
- only named receipt/delivery files changed;
- receipt content accurately represents their dispositions; and
- base movement, if any, is separately dispositioned.

Open the PR before final rebind so its evidence channel exists. Persist the final rebind outside
the Git tree it attests to, with the reviewer identity, exact commit/tree/base, subject-manifest
digest, evidence identifier/URL, and content SHA-256. PR reviews, evidence comments and check runs
are not inherently immutable: treat the record as append-only, preserve its exact content in a
durable receipt, and verify its identity and content again at merge. An edit, deletion or mismatch
invalidates the rebind until the reviewer issues a new one. A later PERSIST-01 successor may mirror
that evidence after merge. If any subject blob changes, both
substantive reviews restart; the documentation-only shortcut does not apply.

## 7. Base movement and merge continuity

The 2026-09-02 base fast-forward carve-out remains mandatory. When the base advances purely to
satisfy the up-to-date-branch requirement, acceptance may carry forward only if all three proofs
are recorded in the PR:

1. **BLOB-HASH IDENTITY** for every file the reviewer judged, including documentation and files
   outside the changed-path list. An empty diff is not proof of matching object hashes.
2. **BIDIRECTIONAL IMPORT ISOLATION**: no changed module references a reviewed module and no reviewed
   module references a changed module. For non-code sources, also account for normative references
   and dependencies; if isolation cannot be established, require fresh review.
3. The **complete diff between reviewed and updated head**, shown in full, not a summary.

If any proof is absent, incomplete or fails, the disposition LAPSES. A judgement that a delta
cannot matter never substitutes for these artifacts. The exception covers only a base update;
any change to the candidate's own subject bytes requires fresh substantive review. After all three
proofs, reviewers bind the carry-forward disposition to the updated commit/tree/base and the
coordinator reruns the affected gates. No earlier acceptance silently transfers.

A squash merge creates a new commit identity. It preserves acceptance only when the protected merge
tree exactly equals the accepted final-head tree, expected ancestry is proven, and every required CI
check passed on the exact PR head. Otherwise merge verification fails closed.

Green CI is delivery evidence, not independent semantic review. Neither CI nor review lifts a
release, lender, Board, professional, evidence, deployment, publication, or `HOLD` boundary.

## 8. Merge trains (`TRAIN-01`)

A merge train lets two or three reviewed pull requests, the cars, share one full-suite run and still
land as separate commits on `main`. This section is how a car's disposition reaches the train head and
how the landing is verified. It adds a second carry-forward beside §7 and does not change §7.

**Carry-forward.** A car's disposition, bound to its frozen draft head, carries onto the train head
only when its lane records all three of §7's proofs, applied to the train:

1. **BLOB-HASH IDENTITY** for every file the lane judged, between the car's reviewed head and the
   train head.
2. **BIDIRECTIONAL IMPORT ISOLATION** between the car and everything else the train head changes,
   meaning the other cars and any advance of `main`. For non-code sources, also account for normative
   references and dependencies. Count shared runtime inputs as dependencies too: a scenario or
   configuration file, a test fixture, a `conftest.py`, `pyproject.toml`, `VERSION`, a module that
   `tests/conftest.py` loads, an installed library, or anything else that two cars' code or tests
   both read. A shared runtime input links the car to another part of the train head only when one
   side changes bytes in it that the other side's code or tests consume. Two kinds of change are
   links whatever the consumption artifact shows:
   - **Import references.** The narrowing covers only an input shared by loading it, through
     `tests/conftest.py`, pytest's configuration or the installed environment. A module or test file
     that one side changes and that imports a module the other side changes is a link under the
     import-reference test, whatever the consumption artifact shows. Applied in both directions,
     this also covers a changed module that is imported by the other side's changed files.
   - **Load-time effects.** Changed bytes that take effect when a file is loaded or tests are
     collected, without a consumer naming them, are consumed by every test that loads them, so they
     are a link: an autouse fixture, a pytest hook, a module-level statement with a side effect (an
     environment variable, a warnings filter, a random seed, a plotting backend, a patch or a
     registration), and pytest's or coverage's own configuration in `pyproject.toml`.

   Otherwise, loading a file is not consuming the bytes changed in it: a definition or constant that
   only a named reference reaches is consumed only where something names it. A module that every
   test imports through `tests/conftest.py`, in which one car changes a constant that the other car
   never reads, is not a link once the consumption artifact below shows that. Whether changed bytes
   are consumed is shown by that artifact, never by a judgement. Path-disjoint cars that share an
   input whose changed bytes are consumed are not isolated, and neither are cars whose consumption
   artifact is missing or incomplete.
3. The **complete diff from the car's reviewed head to the train head**, shown in full, not a summary.

**Consumption artifact.** For every runtime input that one side changes and the other side's code or
tests read, the lane records the artifact in both directions: whether the car consumes what the rest
of the train head changes, and whether the rest consumes what the car changes. A side is a car or an
advance of `main`. Anyone may produce the artifact, and the lane re-runs what it needs before relying
on it. It has three parts, and any hit or difference is a link:

- **The changed bytes:** the input's full diff, and the names, keys, lines or distribution versions
  that it changes, with their old and new literal values.
- **A reference search:** every reference to those names, keys, distributions and old or new literal
  values in the other side's changed files and test selection, each hit listed with its file and
  line. A hit is a link even when the test that holds it would pass either way.
- **A differential run:** a side's test selection run on two trees that differ only by the other
  side's changes. Each car's selection runs on `main` plus that car alone and on the train head, which
  differ only by the other cars; because every car records its own pair, the pairs cover both
  directions between cars. Each car's selection also runs on its own train commit, the tree it lands
  as on `main`. Where `main` has advanced past a car's reviewed base, the car's selection also runs
  on its reviewed head and on `main` plus the car, and the advance's selection runs on `main` and on
  `main` plus the car. All runs of a car's selection must collect the same test IDs with the same
  outcomes. Where a side changes the lock or an installed library, each run uses an environment
  installed from its own tree's lock.

A side's test selection is the test files it adds or changes, and every test file whose own import
statements name a module it changes. An empty selection is recorded as empty, and the reference
search then carries the direction alone. §7's proof 2 for a single pull request's base advance is
unchanged: this narrower link test applies only to a train.

**Posting the carry-forward.** A car's disposition reaches the train head only as a record: each of
the car's lanes posts its carry-forward on the train pull request in the §4.1 header, with
`Commit:` the train head and `Car: #<car>`, and the train body declares the highest class among its
cars. The required check `Independent review (RECRUIT-01)` then needs one accepting domain and
assurance pair per car and no withheld acceptance for any car (§4.1). Every car on a train
requires a full domain and assurance pair, including a car (such as an `R1` car) that `REVIEW-01`
would review with one lane alone when outside a train; the check fails closed without both roles
for every car. This is how §4.1's rule that
a moved head needs both roles bound again applies to a train: the binding is this carry-forward, not
a fresh review.

If any proof is absent, incomplete or fails, the car leaves the train and its disposition stays bound
to its own head. A judgement that another car cannot matter never substitutes for these artifacts.
The cars are never edited on the train branch. A fix belongs on the car's own branch, which is a
subject change, so §6 restarts both of the car's reviews.

**Landing check.** Run the pre-landing check twice: on the built train before it is opened ready, so a
mis-built train never spends a full-suite run, and again just before landing. Each time, record the
protected `main` SHA, which must be `origin/main` at that moment. The train head's commits must form a
chain of non-merge commits, one per car, whose first parent is that `main` SHA. **Each train commit
must be exactly its car's reviewed diff:** it changes the same paths that the car's reviewed head
changes from its merge base, with the same modes and blobs. Compare both old and new modes and blob IDs, change status, and
every path byte using unambiguous framing. Its message and author equal the car's
recorded merge message and author, where the author is the car pull request's author as a squash
merge of that pull request would record it, and its subject ends with that car's pull-request number.
Each car's reviewed head must still be its pull request's head, so a car list that pairs a number with
another car's head fails. The three proofs above compare trees, so they cannot say which commit carries
which car. Without this check, a train whose cars' messages were swapped, or whose commit for one car
also carries a stray file or part of another car, passes every tree comparison. It would then land
under the wrong message on a `main` whose history is never rewritten, and reverting one car would
revert another. If `main` moves before landing, the train is rebuilt from the new `main`, never
refreshed with a merge commit, and the three proofs and the pre-landing check are repeated on the new
train head. The train lands by rebase-merge, never squash. After it lands, verification passes only
if:

- the SHA the merge returned equals the freshly fetched `origin/main` tip, so a side-parent or
  stale reachable commit cannot substitute for the protected landing; reconcile before proceeding
  if protected main has advanced again;
- the landed commits contain no merge commit;
- each landed commit's tree, message and author equal those of the matching train commit;
- each landed commit's parent is the previous landed commit, and the first one's parent is the
  recorded `main` SHA; and
- the last landed commit's tree equals the train head's tree.

Any mismatch fails merge verification closed, exactly as a squash whose tree differs from the accepted
head does under §7. The commands that run these checks must fail closed on their own: each stops at its
first failed comparison and reports success only with an explicit line. A check that passes in silence
is not a check.

**What a train does not prove.** The full suite ran on the union of the cars. The intermediate commits
between cars on `main` were never run by the full suite on their own, which is why the cars must be
path-disjoint and import-isolated. The differential run narrows that gap without closing it: each
car's own test selection ran on `main` plus that car alone, but the rest of the suite did not. The
artifact also has known blind spots. A value that one side reads through code neither side changed
(a configuration key read by unchanged finance code, a transitive library dependency, a shared test
helper or fixture) is invisible to the reference search, and the differential run sees it only if
it changes a test outcome. The full suite on the train head and the KPI-vector check bound that
residual; they do not remove it. A train lifts no `HOLD`, and it confers no release, lender, Board,
professional, evidence, deployment or publication authority.

## 9. Reviewer-session lifecycle, evidence reconciliation, and safe retirement (#1954)

Reviewer sessions follow an explicit, auditable lifecycle under `RECRUIT-01`, `PERSIST-01`,
`THREAD-01`, and `CLEANUP-01`. Recruitment remains independent (§1); when supported by the
provider, prefer headless external review with structured outputs rather than creating redundant
imported conversations.

Keep each lifecycle concern distinct so no indicator or receipt substitutes for another:

- **Provider execution** (`PLANNED`, `RUNNING`, `COMPLETED`, `FAILED`, `INTERRUPTED`, `UNKNOWN`)
  and **display state** (`api_archive_state` versus `ui_activity_state`): record API and
  displayed UI state separately. Never assert active execution from unread or activity UI
  indicators, and report any unsupported UI activity-dismissal limitation candidly.
- **Terminal disposition** and **evidence custody**: record a stable `reviewer_identity`,
  `session_id`, exact `candidate_commit`, `candidate_tree`, `base_sha`, `subject_manifest_sha256`,
  `terminal_disposition`, and independent `receipt_sha256` / evidence digests. Preserve all original
  evidence read-only in external custody.
- **Coordinator receipt**, **per-finding reconciliation**, and **supersession**: reconcile every
  finding explicitly under §5 (`BLOCKS_CURRENT_CANDIDATE`, `ACCEPTED_RESIDUAL_WITHIN_SCOPE`,
  `DEFERRED_TO_NAMED_DOLPHIN`, `TRACKED_IN_NAMED_ISSUE`, `NOT_APPLICABLE_WITH_REASON`, or
  `SUPERSEDED_BY_SUCCESSOR_FINDING`). Any deferred finding names an owner, destination, rationale,
  future acceptance gate, and `HOLD` effect. Historical acceptance never qualifies a new head;
  vetoes (`REJECT`, `CHANGES_REQUESTED`, `WITHHELD`) and `NO_EVIDENCE` remain blocking where
  applicable.
- **Fail-closed reconciliation**: missing or unmatched evidence, live writers or locks, ambiguous
  ownership, unresolved scope, stale exact-head review, unique unmerged commits, or dirty paths
  fail closed.
- **Safe retirement and supported archival**: before retiring any reviewer worktree, branch, or
  dedicated temporary environment, separately verify (1) merge/ancestry on protected `origin/main`,
  (2) exact branch head, (3) clean worktree status with no dirty paths or unique commits, (4) no
  active process usage, (5) no unresolved recovery or handover references, and (6) dedicated
  environment ownership. Preserve the shared governed environment at
  `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv`, all original evidence, and all existing
  cleanup restrictions. Transcript archival must use only supported, reversible application
  operations after evidence reconciliation; database edits, forced lock removal, unsupported
  client mutation, and transcript deletion are forbidden.

Use `scripts/gwtf_reviewer_lifecycle.py` for fail-closed schema validation, evidence
reconciliation, and safe-retirement verification.

### Reviewer-owned record preparation and publication readback (#2454)

Use `python -m scripts.ci.review_record render --input reviewer.json > record.txt`
with explicit reviewer-owned JSON fields `role`, `pr`, `head`, `reviewer`,
`disposition`, `evidence`, and optional `car`. Inspect the exact output before
posting it yourself. Negative dispositions are retained, not converted to approval.
For trains, first use `python -m scripts.ci.review_record train --input train.json`
with `head_ref`, REST `commits`, and independently reconciled ordered `expected_cars`
(actual constituent PR numbers, not issue numbers). A mismatch blocks preparation.
After posting, retrieve the actual comment with `gh api repos/OWNER/REPO/issues/comments/ID`
into a local JSON file, then run `python -m scripts.ci.review_record verify --body record.txt
--comment comment.json --pr NUMBER --head SHA --repository OWNER/REPO --comment-id ID` (add `--car NUMBER` for trains).
The expected repository and comment ID must come from the intended publication subject,
not be inferred from the supplied readback file. Retain the JSON receipt. This is a
byte/readback check, not authentication, a review
verdict, or an override of the canonical review-pair check. The reviewer remains
responsible for independent evidence and the coordinator for exact repository and
subject reconciliation. Never edit historical attestations to manufacture acceptance.
