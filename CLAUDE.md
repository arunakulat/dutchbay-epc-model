# DutchBay EPC Model — Claude Code entry point

Claude Code loads this file automatically. It adds no governance of its own. The authority is
the canonical ruleset `go_with_the_flow_rules_v3_0_clean.csv`, and `AGENTS.md` is the
repository's gateway to it. Read `AGENTS.md` before substantial work. Where this file disagrees
with either of them, this file is stale: correct it rather than follow it.

## What changes in a cloud session

`AGENTS.md` governs local tasks on the owner's Mac across supported hosts (Codex, Claude
Code, Gemini, native ChatGPT, and other owner-authorized hosts). In a Claude Code cloud
session:

- **Python environment.** `THREAD-01` and `ENV-01` bind *local* threads to the persistent
  runtime at `/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv`, which does not exist in a
  container. Both rules permit the checkout-local `.venv` as the portable fallback on "an
  ephemeral CI/container host", and that is the case here. `.claude/hooks/session-start.sh`
  provisions it: Python 3.12, the pinned lock and the full extras set. The hook is registered
  in this checkout's `.claude/settings.json`, so a session that starts in a parent directory
  (a multi-repository session, for example) never runs it. If `.venv/` is missing, run it
  yourself from the repository root and allow several minutes. Prefix `DUTCHBAY_EXTRAS=dev`
  for a faster tests-and-linters-only environment.

  ```bash
  CLAUDE_CODE_REMOTE=true CLAUDE_PROJECT_DIR="$PWD" bash .claude/hooks/session-start.sh
  .venv/bin/python -VV   # must report Python 3.12
  ```

- **Local-host binding steps do not apply in a container.** The local Mac project
  association (whether via Codex or another owner-authorized local host) and the
  `check_venv.sh` run against the Mac path cannot be verified in a container. Their absence
  is not a reason to stop. Record the container environment and execution-task session
  binding in your receipts instead. A named project or agent-authored receipt alone does not prove authority.
  Generic Command specialist advice within the holder's associated task needs no standing
  specialist-to-session roster; follow the distinction in `AGENTS.md`. This does not waive
  preflight for a separate execution task or task-specific independent review.
- **Native reservation.** The `MERGE_CAPACITY_NATIVE_RESERVATION.json` protocol in the H05–H08
  handovers was released by the project owner on 2026-09-26, recorded on #1255. It does not
  gate merges.
- **Evidence on the owner's Mac.** Handovers and review records cite files under
  `/Users/aruna/Downloads/...`. A container cannot read them. Say so rather than infer their
  contents.

Everything else in `AGENTS.md` applies unchanged: the start-of-task checks, Dolphin-sized
pull requests (`DELIVERY-01`), no direct commits to `main` (`GOV-02`), receipts (`VERIFY-01`),
and the financial-model and corpus-commit rules.

## Rules and formats that govern this repository

A single ruleset governs both this repository and `DutchBay_RAG`: the Go-with-the-Flow (GWTF)
CSV, `go_with_the_flow_rules_v3_0_clean.csv`. It is held only here. `DutchBay_RAG`'s lint
fetches it from this repository at a pinned commit rather than keeping a copy. Load it at
the start of substantial work:

```bash
DUTCHBAY_FLOW_RULESET_CSV="$PWD/go_with_the_flow_rules_v3_0_clean.csv" PYTHONPATH="$PWD" \
  .venv/bin/python dutchbay_bootstrap_rules.py
```

- **The framework principles are rules.** CASPER, CESSPIT and CCCDIR are the CSV rows
  `FRAMEWORK-01`, `FRAMEWORK-02` and `FRAMEWORK-03`. They are peers, not parts of one another,
  and each carries a primary and a secondary meaning. Read them in the CSV and cite them by
  rule ID. Any spelled-out expansion that is not in the CSV fails
  `tests/lint/test_framework_expansions_match_csv.py`, because invented expansions have
  reached this repository before (#1283, #1286).
- **Formats the repository checks or relies on:**
  - *Receipts* (`VERIFY-01`): the table in `.github/pull_request_template.md`, checked by
    `scripts/ci/check_pr_receipts.py`.
  - *Commits*: `R18`.
  - *Changelog*: one fragment per change, named `changelog.d/<id>.<category>.md`
    (`scripts/compile_changelog.py`). Under `DOC-02`, a change that can affect IRR, DSCR,
    NPV or covenant logic also bumps `VERSION` in the same PR. It never edits
    `CHANGELOG.md`: release cuts compile the fragments into it (`RELEASING.md`).
  - *Handover records* (`PERSIST-01`): `docs/SESSION_HANDOVER_*` and `docs/H<n>_*`, ordered by
    `scripts/list_session_handover_records.py`.
  - *Review, lease and delegation records* (`RECRUIT-01`): the four modules in
    `docs/governance/recruit_01/`.
  - *Evidence corpus* (`DATA-01`): `MANIFEST.sha256` files and handling notes under
    `docs/source_materials/`. See `AGENTS.md` "Four ways a corpus commit goes wrong".
  - *PDFs* (`DBPL-01`): `docs/dbpl_styleguide.md`.

## Full history and tags

Cloud clones are usually shallow and carry no tags. The handover resolver refuses shallow
history, and `tests/lint/test_audit_findings_current_state_overlay.py` needs the release
tags. Fetch both before relying on either:

```bash
git fetch --unshallow --tags origin main
python scripts/list_session_handover_records.py
```

Then follow `AGENTS.md` "Session continuity". Under `PERSIST-01`, write a successor record
before a session ends if it changed load-bearing state.

## Shared capability skills

On entry, read `docs/governance/capability_skills.md` for the canonical skill catalog
and Codex, Claude and Gemini discovery/acknowledgement procedure. It grants no authority
and distinguishes candidate files, host loading and measured capability.

## Pull requests

Watching, fixing or merging a pull request follows `.claude/skills/steward/SKILL.md`. After a
pull request or merge train lands on `origin/main`, follow `CLEANUP-01`: update the tasklist and
tracker `#1353` (new comments go on its current successor `#3061`, see `config/trackers.json`), close only the focused issue named by number on the merged pull request's
`Work item:` or closing line once its deliverable is complete, synchronize the clean primary
checkout when no other session is using it, remove and prune
the merged worktree and branch, and clean any
temporary/worktree-local venvs while never touching the protected local
`/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv` (`THREAD-01`, `ENV-01`). Cleanup never closes a
pull request: closing an unmerged one needs a cited owner decision, posted as a comment on it
first. The one exception is a `TRAIN-01` car, closed only after the train's post-landing check
proves its commit is on `origin/main`, with the pointer comment posted first. Cleanup never
closes tracker #1353 or a successor. Under the ordinary exact-head route, delete a branch only when its pull request's `merged_at`
is set and every ref still present equals the merged head.
The separately qualified **SUPERSEDED-WRITER LOCAL-ONLY ROUTE** in `CLEANUP-01` and RECRUIT-01
module 2 §8 applies only to an archived, independently reviewed pre-merge writer head after exact
squash-tree/ancestry verification. It requires absent remote ref, case-specific owner
authorization, clean released custody and fresh local compare-and-swap; never reset or rebase a
branch to manufacture equality. No automatic deletion.

## Known local-only failures

In cloud containers, up to five tests in `tests/lint/test_cloud_audit_review_sandbox.py` (the
sandbox watchdog and process-reaping cases) fail on an unmodified `main` and pass in CI
(recorded on #1289 and #1292). The count varies with timing: 3, 4 and 5 have all been
observed on the same bytes, always from that same family. Declare the count you observed in
your receipts as pre-existing and local; do not skip them, and do not treat them as caused by
your change.
