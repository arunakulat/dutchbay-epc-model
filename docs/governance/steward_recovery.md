# STEWARD backup, watchdog and recovery source (#2402 Gap 2)

This package recovers the predecessor backup and watchdog implementations
into canonical, configurable Python modules and adds an offline recovery
candidate builder. The predecessor SHA256 values are in config.py. No
snapshot, operational database, receipt, launch plist, journal text, host
identity or private configuration belongs in Git. No new service is created.

## Configuration and invocation

Use the governed Python from an authorized checkout. Create an owner-only
JSON configuration outside Git, with these exact fields:

| Field | Meaning |
|---|---|
| journal_dir, camp_dir | Existing canonical private journal and CAMP state directories |
| dispatch_db, general_inbox, restricted_inbox | Distinct canonical private SQLite paths |
| local_backup, external_mount, external_backup | Existing private backup directories, external_backup directly on the designated mount |
| volume_uuid | Expected external volume UUID (validated via diskutil and distinct device ID) |
| watchdog_dir | Existing private watchdog directory |
| tracker_ids | Three or more distinct authorized public tracker numbers, as integers; they must equal the journal's anchored trackers (every tracker in `config/trackers.json`: six since #2666 and #2667 succeeded #1713 and #1714) |
| roles, monitor_after | Authorized role-name list and nonnegative prior observation watermark |
| collector_plist | Canonical existing collector LaunchAgent path |
| python | Explicit venv launcher; its final executable may be a symlink |
| checkout, collector_checkout | Canonical maintenance source checkout and pinned collector source checkout |
| collector_sha256 | Existing collector expected-source digest |
| gh | Absolute GitHub CLI path. The file may be a symlink; its folder may not. Use the package manager's lasting link, such as `/opt/homebrew/bin/gh`: an upgrade removes a versioned folder |

All path fields are explicit and canonical (resolve parent directory aliases,
except preserve the venv executable). Backup/watchdog roots must not overlap
operational roots; generated output must not be inside Git. There is no
inferred HOME or machine-specific fallback. Tracker/role values are supplied
by the authorized configuration and do not themselves grant authority.

```sh
python -m scripts.steward_recovery --config /private/config.json backup
python -m scripts.steward_recovery --config /private/config.json watchdog --no-notify
```

The backup opens operational SQLite sources query-only, uses the online backup
API, checks integrity/schema/foreign keys and source identity, validates
manifest file census and per-file SHA256 and logical contents, including
general/restricted inbox separation. Local and external copies must verify
before retention; an unavailable external volume retains the verified local
copy and reports DEGRADED. Each database is independently consistent; a
snapshot is **not** a cross-database atomic transaction. Status and backups
are written only to the configured private roots. Retention is limited to
validated named snapshots and does not remove manual archives. Before removal, a snapshot is verified in full against the tracker scope its
manifest recorded, which must be at least three trackers inside the configured set, so
snapshots taken before #2541 was added remain prunable. The watchdog
observes actual journal freshness, prior anchor and exact source/ACK prefix,
bounded pagination retries, ACK delays, loaded labels, the four deletion
guards and recent backup manifest parity. It writes only its own private
status/log. ACK delays and overdue role events remain available in the
structured `roles` (role, unread count, first/last sequence, age, actual last
ACK) and `alerts` fields and operational log, without a desktop modal.
Watchdog does not know which thread a role owner is using, so it never
foregrounds ChatGPT or guesses a chat target. Only an actual recognized
service-health condition (unhealthy collector, unloaded collector service,
missing deletion guard or failed backup verification) may present a
condition-specific Dismiss-only dialog that expires after 60 s. Text is
allowlisted and never includes journal content. `--no-notify` disables
desktop dialogs without disabling watchdog checks, status, logging or
exit-code signals. `notification` records `suppressed`, `not_needed`,
`status_only`, `dismissed`, `expired` or `failed`. Manifest
parity alone does not revalidate all backup payloads; the backup and recovery
paths do. No proxy ACK, dispatch or service manipulation.

## After a macOS restart

The journal is named by device number and inode in `epoch-bridge.json` and
`steward-delta.json`. macOS can give the same disk a new device number at restart;
its volume UUID stays. The optional configuration field `journal_volume_uuid` names
the volume that holds `journal_dir`. With it, backup and watchdog accept a changed
device number only if the inode is the same and the volume UUID read from the disk
equals the configured one. The anchor, prefix and manifest checks still run in full.
Neither command rewrites either record.

A different inode, a different UUID or an unreadable UUID is refused. A wrong
configured UUID is therefore refused even when the device number has not changed.
Without the field, any changed device number is refused as before. A refusal always
means the record must be reconciled by hand.

Read the UUID with `diskutil info` on the journal's volume. Add the field only after
the backup **and** watchdog run a release that knows it, because an older release
refuses an unknown field. Then run one backup and check its status.

Offline staging, `steward_reboot_continuity.py`, the CAMP `steward_delta` runtime and
the retired dispatcher keep their own strict device checks.

## Explicit offline recovery

Use independently established expected manifest and checkpoint SHA256 values
from authorized private evidence. The source checkpoint must match the
snapshot's recorded journal identity, anchor, all checkpoint source versions
and all prior ACK identities. The snapshot must include that checkpoint.
A checkpoint ahead of the backup is **refused**; preserve the original record
and recover the missing suffix from independent evidence before attempting
a new candidate. Unknown intervening versions are not fabricated.

```sh
python -m scripts.steward_recovery --config /private/config.json stage \
  --snapshot SNAPSHOT_NAME --manifest-sha256 MANIFEST_SHA256 \
  --checkpoint /private/prior-checkpoint.json --checkpoint-sha256 CHECKPOINT_SHA256 \
  --destination /private/new-recovery
python -m scripts.steward_recovery --config /private/config.json verify-stage \
  --destination /private/new-recovery
```

An optional explicit --reserve-through preserves a conservative sequence
upper bound without inserting events or ACKs. The previous SQLite sequence
high watermark is never reduced; a reserved range is not a lost-event count.
Recovery copies the journal to a new private root, preserves the prior
checkpoint and epoch history, checks prefix parity, rebinds the candidate
identity only, fsyncs its files and emits the completion record last.
A failure before completion leaves a non-activated candidate for inspection;
never resume by overwriting it. Verification rejects partial or drifted
candidates. This is **journal staging**, not full application state restore.
Other backup files remain available for separately qualified reconstruction;
Gap 4 covers baseline/index producers and complete clean-room bootstrap.

## Launch definitions and deletion guards

```sh
python -m scripts.steward_recovery --config /private/config.json launch-templates \
  --destination /private/new-recovery/launch
python -m scripts.steward_recovery --config /private/config.json guard-candidate \
  --destination /private/new-recovery --plist-dir /private/new-recovery/launch
```

The generator emits the three existing labels (collector, backup at 900 s,
watchdog at 180 s) to a fresh private directory. It never invokes launchctl
load/bootstrap/kickstart or writes to LaunchAgents. Guard-candidate requires
an unchanged staged recovery candidate and applies the macOS named-user
deny-delete ACL to its four core objects, not live state. SQLite WAL sidecars
remain unguarded so normal SQLite operation can proceed. For controlled
maintenance, the owner can remove the exact ACL from a specifically
authorized object using the native macOS chmod -a command; do not remove
guards automatically. Deletion guards cannot prevent privileged removal,
ACL removal, in-place corruption or WAL-sidecar deletion. The initiating
process behind historical journal disappearance remains unestablished.

The operational deployment is deliberately separate: exact independent
review, protected landing, private restore/cutover authorization, service
custody and post-deployment verification are required. These tools do not
automatically replace a live database, rebind a live checkpoint, enable
dispatch, alter the current schedule or certify production recovery. No
additional service or scheduler is required.

## Tests

Run `python -m pytest -q tests/lint/test_steward_recovery.py --no-cov`.
The suite builds synthetic private SQLite inputs, exercises the actual backup,
verification, stage and monitor code, tests interrupted and adversarial
inputs, and performs native ACL and WAL checks on macOS. The external-volume
check is simulated for synthetic dual-copy tests; the native ACL test is
skipped on non-macOS. Real separate-volume deployment/reboot/cutover
qualification remains separate. All generated output is temporary.
