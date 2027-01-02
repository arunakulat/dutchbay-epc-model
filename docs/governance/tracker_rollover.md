# Tracker roll-over at 500 comments (#2541)

The owner decided on 17 Dec 2026 that a public tracker rolls to a successor at **500
comments**, not at GitHub's hard cap of 2,500. An agent catching up reads one short tracker.
The full history stays in the STEWARD journal, which keeps ingesting every predecessor. Ask
STEWARD's semantic ingress what is done and what remains; use the live tracker only to talk
to the other roles.

## One registry

`config/trackers.json` names the trackers once, as lineages. Each lineage lists its issues
oldest first:

| Lineage | Purpose | Intake |
|---|---|---|
| `roadmap` | capability and assurance roadmap (#1353, then #2541, then #3061) | INTAKE-01 work items |
| `landings` | merge queue and landing records (#1713, then #2666) | no |
| `messages` | agent messages (#1714, then #2667) | no |

New comments go to the **last** issue of each lineage. Every listed issue stays a tracker:
- INTAKE-01 (`scripts/ci/check_pr_intake.py`) accepts a work item on any roadmap issue.
- The STEWARD collector, tracker watch, registry and dispatch tools, and the CAMP supervisor
  and gateway, read every listed issue. The CAMP heartbeat goes to the current `messages`
  tracker.
- `tests/lint/test_tracker_lineage_2541.py` fails if those tools list tracker numbers
  themselves (ARCH-01).

## Rolling a tracker

```bash
python scripts/tracker_lineage.py status            # exit 1 when a lineage is due
python scripts/tracker_lineage.py roll messages     # dry run: the successor's title and labels
python scripts/tracker_lineage.py roll messages --apply
```

`roll --apply` does four things:
1. It opens the successor with the predecessor's title (marked "continued from #N"), its
   labels and its body, under a header that points to every predecessor.
2. It posts a pointer comment on the predecessor.
3. It puts a "Continued at #N" line at the top of the predecessor's body.
4. It appends the successor to `config/trackers.json`.

It never closes the predecessor.

Then:
1. Open a pull request with the `config/trackers.json` change (INTAKE-01, VERIFY-01 and
   review as usual). For the `roadmap` lineage, also name the successor in the files that tell
   people where to post: `tests/lint/test_rule_files_name_current_tracker_3061.py` lists them
   and fails until they agree with the registry. Until it lands, agents keep posting on the predecessor, which still
   has room below the 2,500 cap.
2. After it lands, upgrade the STEWARD release on the Mac to that main, and add the
   successor to `tracker_ids` in the private recovery config in the same step. The config
   must equal the journal's anchored trackers (`docs/governance/steward_recovery.md`).
3. Post one short pointer on each lineage's current tracker naming the successor, and
   tell the roles to switch.

Each lane's hourly self-watch reads `config/trackers.json` from main, so it picks up the
successor without its own change.
