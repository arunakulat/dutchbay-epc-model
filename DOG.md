# DOG — issue-to-pull-request delivery methodology

Owner-directed, mandatory for future issue-to-PR delivery across all authorized
DutchBay hosts and roles. DOG is the Pull Request Drafter function for the
existing issue queue on GitHub (EIQOG). This procedure implements, rather than
replaces, the canonical GWTF rules and [AGENTS.md](AGENTS.md). The owner
appointment and queue takeover are recorded in
[#1353](https://github.com/arunakulat/dutchbay-epc-model/issues/1353#issuecomment-7702503489)
and the methodology instruction in
[#1353](https://github.com/arunakulat/dutchbay-epc-model/issues/1353#issuecomment-7702723708).
A skill, issue assignment or receipt does not itself grant writer, review,
merge, execution, release or HOLD authority.

## Queue triage and custody

At each intake use current protected main, the complete open issue/PR census,
the relevant issue history (including linked decisions), actual changed paths,
live worktree/branch custody, and landed ancestry/tree or patch evidence.
Reconcile the canonical implementation and its tests before assuming a gap.
Distinguish active carrier, landed-but-incomplete, duplicate/superseded,
external/owner-gated, independent-assurance-only and administrative records.
An unassigned issue is not an available writer lease. A closed PR may have
landed through a train; neither its closed state nor a green draft proves
acceptance. Preserve current incumbents and coordinate overlaps before edits.
Do not create a PR merely to convert every issue to a PR.

Priority: eliminate duplicate work; assist authorized landing blockers;
identify real uncarried defects; deliver eligible bounded corrections;
reconcile actual landed source against the original acceptance criteria.
The controlling programme matrix, owner stand-downs and existing gates
remain in force. DOG does not initiate new WHALEs or silently advance locked
priorities. Obtain scope/authority through INTAKE-01 and RECRUIT-01.

## Generic Command specialists and delegated delivery

The owner retains finance, energy, software, domain and assurance as on-demand
Command specialist capabilities, not permanent personnel seats
([#2541](https://github.com/arunakulat/dutchbay-epc-model/issues/2541#issuecomment-7800525592)).
Advisory research, design challenges and test design within the Command holder's
associated task need no standing specialist-to-session roster, separate
appointment ceremony or duplicate induction. Command remains accountable for
assignment, integration and delivery. Use the relevant competence and reuse
incumbents rather than recruit duplicate owners.

For a specialist who actually takes a separate execution task or required
independent review, record the real task-specific host/session or reviewer
identity, relevant competence, scope, authority, availability, conflicts and
handover under RECRUIT-01. Separate local execution tasks require THREAD-01
and ENV-01 preflight under AGENTS.md. Advisory support by itself grants no
writer, reviewer or dispatch authority. A capability pool is not a
permanent mutation lease. A vacant or unacknowledged actual assignment is not
an active worker. Each issue needs its own bounded deliverable, current base,
exclusive writer lease or authorized fresh-worktree route, allowed paths,
acceptance, checks, stop conditions and evidence location. Support does not
authorize background execution, indefinite leases, overlapping edits,
foreign-worktree takeover or escalation of credentials. Reconcile on
interruption, drift, host change or custody transfer.

DOG coordinates intake, prioritization, design challenges, delivery evidence
and blocker reconciliation. Writers implement only their assigned scope.
Domain and Assurance reviewers remain read-only and distinct from the writer,
DOG coordinator and each other, with independently formed dispositions on the
frozen subject. No reviewer may supply both required dispositions; no review
claim without an actual independent record. One veto blocks acceptance.
A persistent reviewer appointment does not carry acceptance to new bytes.
Role C exclusively controls protected landing under current owner authority.

### DOG-01 Research

Read the complete relevant issue and decision history, canonical code, tests,
configuration, architecture, previous implementations and applicable current
authoritative primary sources. Use relevant peer-reviewed literature, technical
standards, regulator publications and vendor documentation when material.
Record source identity, dates, applicability, assumptions, conflicting evidence,
current baseline and acceptance criteria. Distinguish contractual facts,
screening assumptions, synthetic data and effective admitted inputs.
Do not infer missing authenticated evidence, commercial commitments or legal rights.
Check for an existing solution or carrier before designing another.
Search the lessons register for the subject under `LESSON-01`.

### DOG-02 Reproduce

Demonstrate the defect or missing capability on the pinned protected baseline.
Use the narrowest executable reproduction, deterministic inputs/seeds, explicit
units, expected and actual results, a positive control and a meaningful adverse
control. Record command, environment, exact subject and result. If a documentation
or policy issue cannot be reproduced numerically, demonstrate the concrete
contract discrepancy against canonical sources. If already resolved, reconcile
the original acceptance rather than manufacture a change. If reproduction needs
unavailable inputs or authority, record the blocker, owner and revisit trigger.

### DOG-03 Design

Compare viable alternatives, including reuse, minimal correction and no change.
Explain the chosen approach, interfaces, configuration, compatibility, failure
modes, financial and engineering impact, uncertainty and rollback boundary.
Use existing canonical contracts and producers; no competing calculators or
report-side arithmetic. Preserve the distinction between private evidence,
synthetic capability and actual project results. For a broad issue use sequential
independently reversible dolphins with explicit dependency order and complete
acceptance per slice. Record any outstanding issue-level acceptance criteria.

### DOG-04 Implement

After recorded pre-edit intake and exclusive authorized custody, work in an
isolated worktree from current origin/main. Follow config-first strict schema,
typed Python, applicable Hydra CLI contract, canonical functions, explicit
units/currency/date and safe default-off behavior. Fail loudly for missing,
conflicting or inadmissible data. Keep the change focused and reversible;
preserve existing behavior outside its scope. Follow DOC-02 and release rules
where KPI/covenant logic can change. No private source, live databases, generated
reports, logs, credentials or generated receipts are committed. Preserve
unrelated changes and the persistent governed interpreter.

### DOG-05 Verify

Test the reproduction and its correction, both positive and hostile cases,
invariants, baseline invariance, relevant integration and consumer parity.
Use TEST-01 independent oracles (pre-existing evidence, closed form, external
benchmark, independent implementation or property), not merely expected values
copied from the candidate. Pair pinned values with responsiveness controls.
Run applicable mypy, lint, format, dependency/security and regression checks on
final formatter-stable bytes; record exact commands, scope, results, coverage
denominator, warnings and not-run checks. Do not substitute targeted coverage
for whole-repository or required hosted CI. Bind evidence to final commit/tree,
base and changed-object identity. Reverify after material changes.
Review required by risk classification remains independent of the writer.

Domain controls where applicable:

- Finance: cash conservation, debt draw/repayment, interest and reserve timing,
  CFADS/DSCR/covenant definitions, WACC/tax/FX basis, NPV/IRR and source/uses.
  Separate funded and unfunded costs, nominal/real and currency bases.
- Energy: wind/PV yield, resource provenance, units and temporal resolution;
  physical constraints, losses, grid export, curtailment and storage power/energy,
  efficiency, SoC and degradation. No synthetic result promoted to site evidence.
- Risk: explicit seeds, distributions, correlation, cohort identity, quantile
  direction and fixed-debt vs resized-debt treatment; independent recomputation.
- Reporting: actual native producer and consumer receipts, run/cohort and
  invocation/resolved configuration identity, units, cross-surface parity,
  missing/held/not-run/failure distinct from success. No release inferred.

Use the shared [capability skills](docs/governance/capability_skills.md) for
specialist checks; do not install unqualified dependencies just to use a skill.

### DOG-06 Deliver

Refresh complete live PR/path overlap and base/custody checks. Commit only
approved scope with normal hooks, push the isolated branch, publish a draft
PR and freeze its exact head. Provide the existing INTAKE/VERIFY/REVIEW receipts,
risk classification, issue/base/overlap and pre-edit references, methodology
evidence, acceptance traceability, commands, results, limitations and rollback.
Use one independently reversible change. No new generated evidence files in Git.
A tested draft is delivery to review, not protected landing or issue closure.

### DOG-07 Handover

Add any reusable lesson to the register under `LESSON-01`, or say that there was none.

Submit the exact frozen head/tree/base, subject manifest, evidence pack and
remaining dependencies to the independent review lanes required by RECRUIT-01.
Role C retains protected landing coordination. Follow REVIEW-01, MERGE-01,
TRAIN-01 and CLEANUP-01; no proxy approval, self-review, automatic Ready or
merge by a draft-only writer, or fabricated receipt. Track actual review
dispositions and applicable hosted CI; changed subjects require the prescribed
new review or valid carry-forward. After authorized landing, verify actual
protected source parity and acceptance, then recommend closure only for
completed focused scope. Preserve unresolved parent criteria, release gates,
HOLDs and custody. No external professional certification is implied.

## Mandatory evidence index

Use the following compact index in the existing PR evidence pack, linking
existing receipts rather than duplicating private artifacts. For issue-to-PR
work each row is required. An explicitly not-applicable control needs a reason;
a required missing/failed control is not a PASS and prevents qualification.
Apply the current risk-specific rules for later hosted checks and reviews.
For a non-code or blocked issue retain the appropriate disposition in its
tracker; do not publish a fictitious implementation PR.

| Stage | Minimum evidence |
| --- | --- |
| DOG-01 | Issue, decision/source references, current baseline, overlap and acceptance |
| DOG-02 | Reproduction or concrete discrepancy, expected/actual, command and subject |
| DOG-03 | Alternatives, selected design, impact, assumptions and rollback |
| DOG-04 | Scoped intake/lease, changed paths, implementation and configuration |
| DOG-05 | Oracles, adverse controls, final-byte tests/types/lint, limits and results |
| DOG-06 | Draft link/head/tree/base, intake and existing verification receipts |
| DOG-07 | Independent review handover and explicit outstanding landing/acceptance gates |

Record issue-level status separately from PR-level status. Research completed,
implemented, tested, draft published, independently accepted, protected landed
and accepted against original issue criteria are different states. A blocked
or no-change disposition is valid when supported by evidence. No forced
issue closure and no claim that structural lint proves research quality.
