# Agent session routing

This note tells a session where to look. It covers local Codex, Claude Code and any other agent
host. It restates no rule. Every rule it names lives in `go_with_the_flow_rules_v3_0_clean.csv`
or in a file a rule there names as canonical. Where this note and a source disagree, the source
wins and this note is stale. Correct it, don't follow it.

## Authority

This note grants no merge, review, lease or approval authority to any session.

- `MERGE-01` says *when* a green pull request may merge. `REVIEW-01` names the merge coordinator
  as the party that merges, and `CLEANUP-01` governs post-merge tracker/issue closure and
  worktree/branch/venv retirement (while preserving `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv`).
  Cleanup closes only the focused issue its merged pull request names, and never closes tracker #1353.
  Cleanup never closes a pull request: closing an unmerged one needs a cited owner decision, posted
  as a comment on it first. The one exception is a `TRAIN-01` car, closed only after the train's
  post-landing check proves its commit is on `origin/main`, with the pointer comment posted first.
  Under the ordinary exact-head route it deletes a branch only when its pull request's `merged_at` is set and
  every ref still present equals the merged head.
  The separately qualified **SUPERSEDED-WRITER LOCAL-ONLY ROUTE** in `CLEANUP-01` and RECRUIT-01
  module 2 §8 applies only to an archived, independently reviewed pre-merge writer head after
  exact squash-tree/ancestry verification. It requires absent remote ref, case-specific owner
  authorization, clean released custody and fresh local compare-and-swap; never reset or rebase a
  branch to manufacture equality. No automatic deletion.
  Reading this note does not make a session the merge coordinator.
- The coordinator recruits each worker to a written profile, and that profile names the
  authorities the worker does not hold, merge among them, unless they are separately and
  explicitly granted (`RECRUIT-01` module 1 §2,
  `docs/governance/recruit_01/01_capability_and_risk.md`). One delivery coordinator holds lease
  authority (module 2 §1).
- Required reviewers must be distinct from the writer, from the coordinator and from each other
  (module 3 §1, `docs/governance/recruit_01/03_independent_review_and_attestation.md`).
- Every session posts under the same login. The steward skill
  (`.claude/skills/steward/SKILL.md`) says how a record is attributed to the session that wrote it.
- `AGENTS.md` "Authority and scope" states how user instructions, the canonical CSV and the
  gateway rank. `RECRUIT-01` treats prior statements as claims to verify. `AGENTS.md` "Session
  continuity" says a handover loses to the CSV and `AGENTS.md`.

## Start of a session, by host

| Host | Read |
|---|---|
| Local session on the owner's Mac (Codex, Claude Code, Gemini, native ChatGPT, or other authorized host) | `AGENTS.md` "Required project association and Python runtime" (`THREAD-01`, `ENV-01`) |
| Claude Code in a cloud container | `CLAUDE.md` "What changes in a cloud session" |
| Any other host | `AGENTS.md` in full, then the notes below |

Codex remains a supported host, not a mandatory operational dependency (`THREAD-01`). A named
project or agent-authored receipt alone does not prove authority: verify owner appointment,
unique session binding, actual host/runtime/repository evidence, and invalidation with fresh
preflight. For generic Command specialist advice within an associated task, follow the
standing specialist-to-session roster distinction in `AGENTS.md` "Required project association and Python runtime";
separate execution tasks and required independent reviews retain their existing checks.

Notes for a host this table does not name:

- A session with no checkout cannot run `dutchbay_bootstrap_rules.py`, `tests/lint` or the two
  checkers under `scripts/ci/`. Its receipts say so as `not run - <reason>` (`VERIFY-01`).
  It does not claim Mac, worktree or environment verification it did not perform.
- A writer lease needs the worktree and environment preflight in `RECRUIT-01` module 2 §2
  (`docs/governance/recruit_01/02_writer_lease_and_recovery.md`). A session that edits only
  through the GitHub file API cannot complete that preflight.
- Before pushing a file written through an API, diff the whole file against its base. On
  #1498's branch a file-API write replaced `go_with_the_flow_rules_v3_0_clean.csv` with a
  placeholder for five commits before a later commit restored it.
- On a draft pull request the test shards and the Coverage Gate report success without running
  (`REVIEW-01`). They are not test evidence on a draft head.

## Mission-specific context management

All hosts follow `SPECTRUM-01` and its canonical module
`docs/governance/spectrum_01.md` through `AGENTS.md`. Receipt validation is provided
by `scripts/spectrum_context_receipt.py`; use the limitations and authority boundaries
in the canonical module.

## CAMP engineering delivery

For CAMP findings, read `DELIVERY-01` and `AGENTS.md` "CAMP engineering delivery (DELIVERY-01)".
The STEWARD skills route the findings into existing issue and draft-PR delivery controls.
For owner-directed fresh-worktree draft delivery, use RECRUIT-01 module 2 §1.1.
This note grants no authority.

## Before the first edit

`INTAKE-01` and `AGENTS.md` "Start every task safely" give the order. `scripts/ci/check_pr_intake.py`
compares creation times: for a human or agent pull request, the work record must exist before the
pull request does. A record posted afterwards cannot clear it.

## STEAM, SCMC and Planet Green Force work

These programmes run through this repository so that other agents and programmers can follow and add
to them. Start at `docs/source_materials/scmc_ananda_coe_2026/README.md` or
`docs/source_materials/planet_green_force_2026/README.md`. `INTAKE-01` and the branch and pull request
rules apply as they do to model work. This repository is public: private material goes to
`arunakulat/DutchBay_RAG`, and only sanitised derivatives and hashes come here.

## Rules and formats

`CLAUDE.md` "Rules and formats that govern this repository" lists the formats the repository checks
or relies on: receipts (`VERIFY-01`), commits (`R18`), changelog fragments, handover records
(`PERSIST-01`), review records (`RECRUIT-01`), the evidence corpus (`DATA-01`) and PDFs (`DBPL-01`).
They apply on every host. Cite the framework principles by ID (`FRAMEWORK-01`, `FRAMEWORK-02`,
`FRAMEWORK-03`) and read their meanings in the CSV.

`tests/lint/test_agent_session_routing.py` checks that every rule ID and repository path this note
cites still exists and that the authority line above is present.

## Shared capability skills

Read `docs/governance/capability_skills.md` for the shared project skill catalog and
next-login procedure. Host discovery and measured capability are separate evidence states;
this routing note grants no additional authority.
