# DutchBay EPC Model — Codex Instructions

## Authority and scope

These instructions apply to the entire repository. User instructions and higher-priority
Codex policies take precedence. The canonical project governance source is
`go_with_the_flow_rules_v3_0_clean.csv`; this file is a concise Codex gateway, not a
replacement copy of the GWTF ruleset.

Before substantial work, load the rules relevant to the task and validate the canonical
CSV when governance or workflow is in scope:

```bash
export DUTCHBAY_VENV="/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv"
DUTCHBAY_FLOW_RULESET_CSV="$PWD/go_with_the_flow_rules_v3_0_clean.csv" \
  PYTHONPATH="$PWD" "$DUTCHBAY_VENV/bin/python" \
  dutchbay_bootstrap_rules.py
```

A session that is not a local Codex task starts from `docs/governance/agent_session_routing.md`.
That note routes each agent host to its sources and grants no merge, review, lease or approval
authority.

When historical sprint instructions conflict with current governance, follow the newer
current workflow, especially `WORKTREE-01`, `GOV-02`, `R23`, `R25`, `DELIVERY-01`,
`DATA-01`, `PERSIST-01`, `THREAD-01`, `MERGE-01`, `RECRUIT-01`, and `CLEANUP-01`. Never restore a retired sprint integration
branch or a nonexistent ruleset filename.

## Mission-specific context management

Apply canonical `SPECTRUM-01` throughout the session. Read
`docs/governance/spectrum_01.md` for lifecycle and receipt requirements; use
`scripts/spectrum_context_receipt.py` for structural validation against independently
obtained expectations. Context compaction never replaces lossless DATA-01 ingestion,
PERSIST-01 evidence retention, authority checks, or existing approval and HOLD gates.

## Shared capability skills

On entry, read `docs/governance/capability_skills.md` for the canonical skill catalog
and Codex, Claude and Gemini discovery/acknowledgement procedure. It grants no authority
and distinguishes candidate files, host loading and measured capability.

## Session continuity

Do not trust or copy a concrete handover filename into this gateway. Run the resolver,
read the first record it prints, and follow that record's own declaration of the startup
record and required actions. If the resolver fails, stop rather than guessing a pointer.

```bash
python scripts/list_session_handover_records.py
```

The resolver orders by each record's introduction commit, so correcting an older record
later cannot make it appear to be the newest successor. It fails loudly when the
matching record sets in `HEAD`, the index and the worktree differ (including ignored
records), when history is shallow or contains repeated additions, when a descendant is
backdated before its predecessor, when introduction commits are incomparable, or when the
newest introduction timestamp is ambiguous. A rename from outside a supported handover
family is dated when it enters the family; a rename within the family preserves the first
entry. Supported suffixes use ASCII letters, digits, underscore, dot, hyphen and space;
near-family names outside that display-safe grammar fail before history is interpreted.
Git path inventories, followed-commit metadata and per-commit changes use NUL
framing. Equal timestamps among older displayed records are ordered by path for display
only.

The model product owner must optimize and review the resolver before its canonical-corpus
runtime exceeds 60 seconds or before the handover corpus reaches 100 records.
Each record names its predecessor and states which parts of it still stand, so read the
newest first and follow the chain back only as far as it tells you to.

These are the PERSIST-01 durable records: they carry the canonical KPI set, the traps that
have already cost a session real time, and the open-item list.

The handover bootstrap is an executable startup checklist, not an independent governance
source. Where a handover and this file disagree about environment or governance, this file
and the canonical CSV win, and the handover is stale.

Write a successor record before a session ends, and correct a live one as soon as it
states something false — a durable record that is confidently wrong is worse than a thin
one, because the next session acts on it.

## Required project association and Python runtime

- Create every new local task, regardless of subject, with an independently checkable
  association to the `DutchBay_EPC_Model` project across any owner-authorized host (Codex,
  Claude Code, Gemini, native ChatGPT, or another supported host). Codex remains a
  supported host, not a mandatory operational dependency (owner decision 2026-11-30,
  `#1353#issuecomment-7274415150`). Do not start any work as an unscoped task or from
  another project.
- A named project or agent-authored receipt alone does not prove authority. Verify owner
  appointment, unique session binding, actual host/runtime/repository evidence, and
  invalidation with fresh preflight on session reset, host change, or interruption.
- The durable project folder is `/Users/aruna/Downloads/Dutchbay_EPC_Model`; its persistent
  governed Python 3.12 environment is
  `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv`.
- At task start, verify that project association and run
  `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv/bin/python -VV`. Invoke Python and other
  environment tools from that absolute `.venv/bin` path, or set `DUTCHBAY_VENV` to the
  persistent path and prepend its `bin` directory to `PATH`.
- Continue to run repository and Git operations from the active
  `/Users/aruna/Downloads/dutchbay-epc-model` checkout or its dedicated worktree. Project
  association does not replace the repository-root requirement in `ENV-01`. Put the active
  checkout first on `PYTHONPATH`; a shared environment must never decide which worktree
  supplies DutchBay imports.
- Local tasks must not create or select a per-task or temporary environment, a
  checkout-local replacement `.venv`, `.venv311`, bare/system Python, or another project's
  environment. The config-first portable `.venv` fallback is permitted only when
  `DUTCHBAY_VENV` is unset on an unconfigured developer host or an ephemeral CI/container
  host; it is not a substitute for the persistent local environment.
- At startup run:

  ```bash
  DUTCHBAY_VENV=/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv ./check_venv.sh
  ```

  If project association, binding verification, or the persistent environment cannot be
  verified, stop before substantive work and repair the context or request user direction.

- Generic Command specialists providing advisory research, design challenges or test design
  within the Command holder's associated task need no standing specialist-to-session
  roster or separate appointment ceremony (owner decision
  [#2541](https://github.com/arunakulat/dutchbay-epc-model/issues/2541#issuecomment-7800525592)).
  This support is not a separate local execution task and confers no writer, reviewer,
  or dispatch authority. A specialist who actually starts a separate local task must
  satisfy the same THREAD-01 and ENV-01 preflight above. Required independent review
  remains task-specific under RECRUIT-01; a standing specialty label is not reviewer
  identity or evidence of independence.

## Mandatory issue-to-PR methodology

For all future issue-to-PR work, including work by roles other than DOG, read
and apply [DOG.md](DOG.md) and the canonical
[dutchbay-dog skill](.agents/skills/dutchbay-dog/SKILL.md). Follow DOG-01 through
DOG-07 and include the seven-stage evidence index in the existing PR evidence
pack. Reconcile existing carriers and custody before edits; document genuine
blockers and avoid duplicate implementation. This owner-directed methodology
adds no writer, independent review, merge, execution or release authority and
does not override the current GWTF rules or owner HOLDs.

## Start every task safely

After the branch/worktree preflight below and before any file edit or PR opening, apply
`INTAKE-01`: fetch and verify `origin/main`, read the
live [capability tracker](https://github.com/arunakulat/dutchbay-epc-model/issues/1353),
and enumerate all open PRs. Record a scoped item in that tracker or a focused issue linked
from it **before editing**. Advance an actionable overlapping PR first; record a blocked
or owner-deferred PR and its revisit trigger without freezing unrelated work. Refresh this
sweep before opening a PR and put the work-item link, base SHA and overlap disposition in
the PR body. A direct tracker comment needs a named deliverable and done-when criterion.
Automated PRs (including weekly Dependabot pull requests) need a non-bot tracker comment
naming the exact PR after it opens, before any follow-up modification, consolidation, or
merge. For weekly Dependabot PRs, the active delivery/merge-queue coordinator on duty — or
the first non-bot session triaging the queue — records that `#1353` tracker comment,
naming each exact bot PR `#N`, `Work item:`, `Done when:`, `Base SHA:`, and the
overlap/consolidation disposition (see `#1969` as a worked example).
#1353 is full (16 Dec 2026): record new tracker comments on successor #2541; read both.
Anyone may propose an item by issue or tracker comment; the tracker maintainer reconciles
the index. The required PR intake check verifies receipts, not the truth of a semantic
overlap judgment or the time the first edit occurred.

1. Run `git status --short --branch` and `git worktree list` before any mutation.
2. Confirm the active branch and worktree. Treat `main` and `master` as protected and
   read-only.
3. Inspect the relevant code, tests, configs, and recent history before editing.
4. Preserve unrelated and pre-existing user changes. Never reset, checkout, stash, or
   clean them away.
5. Resolve secrets through environment or hosting secret stores. Never print, record, or
   commit credentials.

## Git, isolation, and delivery

- Every concurrent or background writing session uses its own dedicated worktree and
  branch. Read-only inspection may use the shared checkout without changing it.
- Base new work on current `origin/main`. Verify the branch again before every commit.
- Follow the Dolphin Strategy: one small, complete, independently reversible change per
  branch and PR. Split broad initiatives into sequential green PRs.
- Never commit or push directly to a protected branch. Merge only through a PR after all
  required CI checks pass and the branch is current.
- Follow `MERGE-01`: merging a green PR is standing-authorized, so do not hold a finished PR
  waiting for a per-PR go-ahead and do not ask whether to merge. Green means every *required*
  check reports success on the exact current head with no failed, pending or unreported required
  check and no conflict; a skipped advisory job is neither a blocker nor a substitute. Red,
  unreported or conflicted means drive it back to green first. Merging on green is delivery
  authority only: it lifts no `HOLD` and confers no grade, release, audit, lender or Board
  authority. For an `R2` or `R3` PR, green includes the required check
  `Independent review (RECRUIT-01)`: an accepting domain record and an accepting assurance
  record bound to the exact head, neither from a session that wrote a commit on it, and no
  withheld acceptance at that head, since one veto blocks (#1486; header format, trains and
  limits in `RECRUIT-01` module 3 §4.1). The check cannot authenticate a declared session, so
  still verify independence before merging.
- Do not use `git stash` for cross-branch peeking because the stash namespace is shared
  across worktrees.
- Stage only files belonging to the task. Commit, push and open PRs when the requested delivery
  workflow calls for it; merging is standing-authorized on green under `MERGE-01`.
- Checkpoint long-running results and coherent work to durable storage early. Do not
  leave load-bearing results only in chat context.
- `RECRUIT-01` applies to every relevant task hereafter, regardless of subject, sprint, workstream
  or named dolphin. Use its four canonical modules under `docs/governance/recruit_01/` for capability
  and semantic-risk classification, one-active-writer leases and recovery, independent exact-object
  review/attestation, and capacity-aware staged delegation/ingress. Load-bearing documentation is
  reviewed by semantic consequence rather than downgraded because it is prose.
- `REVIEW-01`: review comes before the full suite. Open the PR as a draft, freeze the head, post
  one `Evidence pack` comment, and let the lanes the risk class requires bind to that draft head
  before marking it ready for review, so the full suite runs once. The three bounded low-risk
  classes in `RECRUIT-01` module 1 §3.1 take one lane; everything else keeps the domain and
  assurance pair, and a subject change after review restarts both reviews (module 3 §6).
  The PR body declares its class on a `Risk class:` line, and each `R2`/`R3` lane record
  carries the module 3 §4.1 header that the required review-pair check reads.
  `test-suite.yml` defers the shards, the Coverage Gate and Grid Study on a draft, so the
  required `Test Summary` check exists only after the ready run.
- `TRAIN-01`: the merge coordinator may land two or three reviewed draft pull requests as one
  merge train, so they share one full-suite run. The cars are path-disjoint, and at most one of
  them changes a KPI. Each car keeps its own commit, carrying its own message, and the train lands
  by rebase-merge, never squash. A car's binding carries onto the train head only through module 3
  §8's three proofs. A shared runtime input links a car to another car or to an advance of `main`
  only when one side's changed bytes are consumed by the other's code or tests, shown by §8's
  recorded consumption artifact. A changed file that imports a module the other side changes, and
  a change that acts when files load or tests are collected, are links whatever the artifact shows. The steward skill's "Merge trains" section has the build and landing checks.
- `CLEANUP-01`: immediately after any pull request or merge train lands on `origin/main` and
  ancestry/tree verification passes, inform the tasklist and capability tracker (`#1353`), close
  only the focused issue named by number on the merged pull request's `Work item:` or closing
  line, and only when its deliverable is complete, synchronize the clean primary checkout when no
  other session is using it, remove and prune the merged
  worktree and branch (`git worktree remove`, `git worktree prune`, `git branch -D`,
  `git push origin --delete`), and clean any temporary or
  worktree-local virtual environments while NEVER deleting, clearing, pruning, or modifying the
  protected persistent Python 3.12 environment at `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv`
  (`THREAD-01`, `ENV-01`). Two guards bind every cleanup:
  - Cleanup never closes a pull request. Closing an unmerged pull request needs a
    cited owner decision, posted as a comment on that pull request before it is closed. The one
    exception is a `TRAIN-01` car, closed only after the train's post-landing check proves its
    commit is on `origin/main`, with the pointer comment posted first. A `Work item:` line that
    names a #1353 comment closes nothing, and cleanup never closes tracker #1353 or #2541.
  - Under the ordinary exact-head route, delete a branch only when its pull request's `merged_at` is set, its `head.ref` names the
    branch, and every ref still present (remote and local) equals the merged head, read from the
    GitHub API immediately before deleting. Skip a remote ref GitHub already auto-deleted, and
    delete nothing that an open pull request uses as its base.
  - The separately qualified **SUPERSEDED-WRITER LOCAL-ONLY ROUTE** in `CLEANUP-01` and RECRUIT-01
    module 2 §8 applies only to an archived, independently reviewed pre-merge writer head after
    exact squash-tree/ancestry verification. It requires absent remote ref, case-specific owner
    authorization, clean released custody and fresh local compare-and-swap; never reset or rebase
    a branch to manufacture equality. No automatic deletion.

## CAMP engineering delivery (DELIVERY-01)

Measure CAMP progress by tested engineering improvements delivered to the canonical merge
queue, not private experiment or receipt counts. For each substantive reproducible finding,
reconcile an existing or new focused issue, define measurable technical acceptance, implement
against current `origin/main` under an authorized isolated worktree, and publish a tested,
independently reversible draft PR with exact-head evidence. Private prototypes are supporting
evidence, not canonical delivery. Record genuine blockers and revisit triggers; distinguish
tested local, draft published, review-ready and merged. Reuse valid evidence where permitted;
avoid duplicate work and expensive repeat computation solely for administrative receipts.
Apply existing INTAKE-01, WORKTREE-01, TEST-01, VERIFY-01 and REVIEW-01. This grants no new
writer, review, merge or release authority and lifts no HOLD. Owner instruction:
[#1353](https://github.com/arunakulat/dutchbay-epc-model/issues/1353#issuecomment-7298735938).

## Runtime logging and evidence retention

- Runtime diagnostics are ephemeral by default. Do not create durable per-trial,
  per-record, repeated `INFO`, or other high-volume runtime log files unless the user
  explicitly requests retention or a controlling requirement makes it necessary.
- For long-running calculations, suppress routine `INFO` output. Keep concise start,
  completion, and essential warning/error messages as transient process output.
- If failure triage genuinely requires a temporary log capture, give it a narrow,
  explicit path and delete that named capture at the earliest safe opportunity after
  extracting the minimum structured validation facts.
- Durable validation controls should retain only the minimum useful structured facts,
  such as status, warning category/count, timestamps, hashes, and limitations. Do not
  retain raw or repeated runtime log text.
- Governed results, source/raw evidence, model inputs and outputs, manifests, hashes,
  run specifications, and concise validation records are evidence artifacts rather than
  runtime logs; preserve them under the applicable evidence-retention controls.

## Architecture and implementation guardrails

- Keep financial and scenario behavior config-first. Business values and pipeline modes
  belong in YAML or JSON configuration, never hidden constants or switches.
- Use strict v14 schema validation and fail loudly with precise, actionable errors. Do
  not weaken validation with `strict=False` for convenience.
- Use `analytics.contracts_v14` for canonical result contracts and
  `analytics.evaluation_v14.evaluate_with_overrides()` as the evaluation gateway. Do not
  import evaluation internals directly.
- Define IRR, XIRR, and NPV only in `finance/irr.py`; consumers import those functions.
- Keep optional dependencies import-safe and raise actionable errors at call time.
- New canonical CLIs use Hydra and emit JSON-first output. `argparse` is banned; do not
  extend frozen Typer or Click tooling.
- New Python code is typed and uses concise Google-style docstrings for public modules,
  classes, and functions.
- Preserve units in field names and contracts (`*_pct`, `*_years`, `*_usd`, `*_lkr`,
  `*_mw`, and similar). Never silently mix percentage or currency scales.

## Financial-model changes

- Changes that can alter IRR, DSCR, NPV, covenants, debt sizing, tax, tariff, FX, AEP, or
  other lender outputs require focused regression tests and explicit impact disclosure.
- `DOC-02`: a change that can affect IRR, DSCR, NPV or covenant logic adds its
  `changelog.d/` fragment and bumps `VERSION` in the same PR. It never edits `CHANGELOG.md`:
  release cuts compile the fragments into it (`RELEASING.md`).
- Do not compare newly assessed locations, turbines, tariffs, or FX cases against a
  frozen reference that is no longer the applicable basis. Reconciliation guards must
  compare like-for-like cases and expose provenance.
- Stochastic analysis must accept or record an explicit seed so results are reproducible.
- Follow `TEST-01`'s independent-oracle clause. A pinned value proves only that a number
  has not changed, never that it is still being derived, so a pinned-constant oracle is
  paired with a responsiveness guard. Finance-material code must answer to an oracle that
  did not originate in the same change — a pre-existing test, an external benchmark, a
  closed-form check, an independent implementation, or a property/invariant. A change whose
  only evidence is tests written alongside it is unverified, however green.

## Source ingestion and documentation

- Follow `DATA-01`: capture every source datum, table cell, term, caveat, precision, and
  source location. Preserve raw values alongside interpretation; mark uncertainty rather
  than dropping it.
- Convert PDFs with the repository's local MarkItDown workflow before interpreting them.
  Do not infer claims from raw PDF bytes.
- Keep documentation professional, source-grounded, assumption-explicit, and candid
  about limitations. Avoid marketing language and unsupported claims.
- Do not publish confidential or third-party materials without explicit authorization.
  Retain original provenance and confidentiality markings when publication is authorized.

### Four ways a corpus commit goes wrong — check all four before committing

Each of these has actually happened here, each time to someone who believed they were being
careful. Read them as a checklist, not as history. Manifest defects in particular have reached
`main` repeatedly, in two classes: an **incomplete** manifest across five commits from `637aad3` to
`782c958`, closed at #1211, and one **impossible** entry introduced by #1226 and fixed by #1234.
Two of those six commits carried nothing but documentation paths — enough to skip the sharded suite
entirely. (An earlier draft of this section said "four times". It was wrong; the count matched no
individuation of the history, and an accepted review record on `main` had already asked for it to
be enumerated or softened. The table above is reconstructed from the manifest's state at every
`main` commit that touched it.)

**CI now catches most, but not all, of what follows.**
`tests/lint/test_nso_corpus_manifest_integrity.py` runs in the `fastlane` job on every PR — the
sharded suite skips any PR whose diff is only `*.md`, `changelog.d/` and `docs/`, which a corpus
edit easily is — and it fails loudly on: a recorded entry that is absent or hash-mismatched; a
**tracked file absent from the manifest**, the direction `sha256sum -c` is structurally blind to; a
stale parent pin; a nested manifest nobody classified; **a corpus area carrying no manifest at
all**; a handling note nobody registered; a referrer that has stopped citing the handling note;
a restricted clause quoted outside its single home; and **anything tracked directly under
`docs/source_materials` that belongs to no area** — a loose file, or an area held as a symlink or
a submodule, each of which git stores as a single entry that area-based discovery would otherwise
walk straight past. It derives its coverage from the tree —
every immediate child of `docs/source_materials` holding tracked files is a corpus area — so a
**new** corpus area is checked from its first commit and nobody has to remember to enlist it,
provided it is committed as a directory of files rather than linked or vendored in. Read
that last point precisely: what is automatic is that the guard will **fail** until the area's
nested manifests are classified and its handling note is registered. It forces the declaration; it
does not write it for you, and CI stays red until you do. What it cannot judge is **whether a new
disclosure should have been made at all** — item 2 below is still yours.

**1. A nested manifest's parent pin goes stale the moment you edit the child.**
`docs/source_materials/**/MANIFEST.sha256` records the SHA-256 of the *other* manifests beneath it.
Editing a nested manifest therefore invalidates the parent unless the same commit refreshes it. Get
this wrong and `sha256sum -c` reports `FAILED` — content present, hash mismatched — which in an
evidence corpus is the signal reserved for **an evidence file has been altered**. That is a worse
artifact than the stale entry it usually replaces.

  - After ANY manifest edit, run `sha256sum -c MANIFEST.sha256` from the corpus root and require
    `exit 0`. Do not infer success from the edit having applied.
  - Refresh the parent with `scripts/analysis/refresh_corpus_manifest.py`, which refuses unrecorded
    paths by design — that refusal is a feature; do not route around it.
  - Never record a gitignored path. A `__pycache__/*.pyc` entry can never verify, because the file
    can never be in the tree.

**2. "Recorded by hash only" stops being true the moment you quote the source.**
A manifest note or changelog entry that explains *what changed* in a confidential document can
publish the very terms the hash-only route exists to withhold — warranty durations, scope
exclusions, contract clauses, price-line labels. The document then asserts "manifest only" while
disclosing commercial terms, and the assertion is false.

  - Before committing a note about withheld material, diff the disclosure surface against the base:
    `git grep -n '<distinctive phrase>' <base-sha> -- docs/ changelog.d/` should return nothing, and
    if it now returns hits you have widened publication.
  - Describe the finding abstractly in public — its direction, its materiality, where the analysis
    is held — and pin the private analysis document by SHA-256 so it cannot be revised without
    trace. That gives a reader everything except the confidential terms.
  - If publication really is intended, it is a project-owner decision on recorded authority, and
    the change must **say** that the disclosure surface moved and on what basis. This repository
    records handling reversals rather than applying them quietly; see
    `docs/source_materials/nso_bess_250mw_2026/source_packages/README.md`.
  - Publication to a public repository is effectively irreversible. Decide before merge, not after.

**3. A review record can re-publish what the fix removed.** When redaction and a review pass land
together, redact the review record in the same pass — it quotes the material as evidence. This
recurred on 4 September 2026: the consolidation removed clause 6 from four files and left it in the
review record that had flagged the disclosure. Paraphrase the evidence and cite the single home.

**4. And the reason all three keep happening: one fact, written down in five places.**
One persisted `RECRUIT-01` review of the offer re-supply raised three blocking findings, and **one**
of the three was the five copies of the handling statement disagreeing with one another; the other
two were a manifest that did not verify and a false receipts table. That one finding, plus the
divergence between the copies, is what motivated the consolidation. Duplicated state with nothing to
keep it consistent behaves in prose exactly as it does in code. State a fact once,
in the file closest to the data, give it an identifier, and have everything else cite the identifier.
`NSO250MW-OFFERS-HANDLING-2026-09-04` in the offers manifest header is the worked example, and the
guard above fails if a sixth copy appears.

## Presentation layer and PDF generation

- Follow `DBPL-01`. **DBPL / dbpl / DutchBay Presentation Layer names a print contract, not a
  look.** Any PDF described as a DBPL document MUST be generated through
  `app.reports.dbpl.print_core.render_dbpl_pdf`, which requires the **complete** `[report]`
  optional extra — `weasyprint`, `reportlab`, `geopandas` **and** `contextily` — plus the DBPL
  font stack. Never call WeasyPrint directly for a DBPL document.
- The print core **fails loud** rather than degrading: an incomplete, mis-pinned or
  installed-but-unimportable stack raises `DbplDependencyError`. This is a deliberate exception to
  the CASPER degradation default, because for a DBPL PDF the PDF *is* the deliverable. Use
  `app.reports.renderer` for a best-effort render, and do not call that result DBPL.
- Design tokens live only in `app/reports/dbpl/style.py` and are emitted into the stylesheet.
  A surface that hard-codes its own colours, sizes or margins has forked the house style.
- The structural furniture — running header banner, running footer with document ID/version/date
  and `Page n of m`, and a caveat band under every section heading — is **un-suppressible**.
- Surface font provenance. WeasyPrint renders successfully with a substituted face, so a
  successful render proves nothing about which font was used; record substitutions, never hide
  them.
- Full guide: `docs/dbpl_styleguide.md`.

## Verification

For owner-directed fresh-worktree draft delivery use RECRUIT-01 module 2 §1.1.
Do not wait for a separate coordinator writer appointment, checkpoint custodian or
independent journal-tip retention. Preserve actual final-byte tests, normal hooks and
staged/committed identity checks. The formal checkpoint routing below applies when
claiming that qualification, not as an additional draft-publication gate.

- **Checkpoint routing.** Use canonical allowlisted hook readiness, final-byte
  verification, staged and committed blob/mode reconciliation, and the external
  evidence journal (RECRUIT-01 module 2 §4.2). Record execution completion
  separately from reporting observation. Poll active processes while executing;
  persist outstanding process identity and handover on interruption. Use
  read-only recovery and fixed-schema incident classification; never bypass
  platform restrictions or treat helper output as writer or merge authority.

Run the narrowest meaningful checks while iterating, then broaden in proportion to risk.

Before typed-code checkpoint qualification, run successful targeted mypy on final
formatter-stable bytes using the governed interpreter and applicable CI gate
configuration, including the affected type/import surface. Bind the command,
versions, configuration, scope, result, log digest and candidate hashes to the
receipt (R21, VERIFY-01, RECRUIT-01 module 2 §4.1). Missing or failing type
evidence blocks qualification. A persistence-only rescue is not qualified.
All existing local type and required CI gates remain mandatory; R21 and REVIEW-01 defer duplicate full-suite execution to merge qualification.
Preferred focused commands are:

```bash
PYTHONDONTWRITEBYTECODE=1 \
  /Users/aruna/Downloads/Dutchbay_EPC_Model/.venv/bin/python -m pytest \
  -p no:cacheprovider <test-paths> -q
/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv/bin/ruff check <changed-python-paths>
/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv/bin/ruff format --check <changed-python-paths>
git diff --check
```

For shell changes, run `bash -n` and, when the script supports zsh, `zsh -n`. For broad or
financially material changes, run the relevant integration/regression suite and the full
repository gates when practical. GitHub required checks remain the merge authority.

Changes to shared-environment governance must also run
`scripts/verify_shared_venv_worktrees.py` with two distinct, clean worktrees and the one
configured `DUTCHBAY_VENV`; retain its concise receipt, not raw test or runtime logs.

A pull request whose acceptance criteria depend on QSTS execution must independently run
and pass the GitHub-hosted `Grid Study` job against the exact pull-request head SHA before
merge. The governed persistent local environment remains the iteration surface, but its
local evidence is supplementary and cannot replace this independent check. A skipped Grid
Study is acceptable only when the fail-closed changed-path policy classifies the pull
request as unrelated to the governed QSTS/grid execution surface.

## Repository map

- `analytics/`: canonical evaluation, contracts, sensitivity, Monte Carlo, wind, and FX
  analytics.
- `finance/`: cash flow, debt, tax, WACC, equity, and the canonical IRR/NPV implementation.
- `app/` and `api/`: asynchronous jobs and web/API presentation surfaces; no duplicated
  finance mathematics.
- `conf/`, `config/`, `scenarios/`, and `inputs/`: configuration and source inputs.
- `tests/`: unit, contract, lint, integration, and financial regression coverage.
- `docs/`: controlled research and due-diligence corpus; generated runtime artifacts go
  under `outputs/`.

## Handoff

Report the outcome first, then list material files changed and exact checks run. State
clearly whether work is uncommitted, committed, pushed, opened as a PR, or merged. After a
successful merge, follow `CLEANUP-01`: update the tasklist and GitHub Issues (`#1353`),
synchronize the clean primary checkout when no other session is using it, remove obsolete task
branches/worktrees only when it is safe to do so,
and clean any non-protected venvs while preserving `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv`.
Cleanup never closes a pull request, never closes tracker #1353 or #2541, and never deletes a branch
unless its pull request's `merged_at` is set and the branch is still at the merged head.
