# STEWARD-PERSIST — read-only collector and consumer contract (#2204)

**Status:** draft implementation; this document is not deployment approval, a writer lease, or a merge gate waiver. Owner priority exception 7 December 2026; Role B diagnostic [#1353/7468617636](https://github.com/arunakulat/dutchbay-epc-model/issues/1353#issuecomment-7468617636), [#1714/7468618062](https://github.com/arunakulat/dutchbay-epc-model/issues/1714#issuecomment-7468618062). Role A implements; Role B monitors; Role C independently qualifies. Existing bounded `scripts/steward_tracker_watch.py` and exit semantics are unchanged.

## Architecture and evidence limits

Explicit companion: `python -B -m scripts.steward_persist --state-dir <private-dir> <command>`. Standard library only, governed runtime unchanged. No auto-start, GitHub write, shell execution, comment interpretation, agent launch, custody grant, or merge authority. Comment body and author strings are **untrusted data**, never commands.

* One local collector per resolved private state directory, using a nonblocking POSIX advisory file lock (release on process exit). Use a **single canonical service state directory** and one launchd label; a separately chosen directory represents a separate journal, not shared coordination. Same OS account is the trust boundary; consumer names distinguish logical agents, not OS authentication identities.
* Consolidated fixed read-only GraphQL query obtains all three counts and latest comment IDs/revision timestamps before and after the scan. REST comment reads are fixed GET endpoints with 100 rows/page, explicit page progression, validated links, max 100 pages and 120-second budget per tracker scan; 20-second query timeout. Three independent reads run concurrently. Initial startup and at least every 15 minutes of healthy operation perform a full visible-comment audit. Healthy incremental polls use per-tracker remote revision timestamps with a two-minute overlap, merge observations with previously known comments, and fall back to a full scan if count/anchor consistency fails. A changed anchor during pagination, malformed/partial reply, missing access, or bounded scan failure refuses the entire observation; retry without advancing cursors. GitHub GraphQL and REST do **not** offer a single cross-endpoint transactional snapshot. The double anchor check is a consistency guard, not proof that every historical edit was observed. Full audit eventually reconciles visible older changes. Comments created and removed entirely between observations, intermediate revisions overwritten between polls, or inaccessible historical content cannot be reconstructed; do not claim complete platform history. A full scan on restart recovers still-visible intervening comments without resetting local acknowledgement state.
* SQLite WAL + synchronous FULL, schema version 1, private local state. Journal events, current observed comments, and all three anchors commit in one transaction; no partial cursor advancement. Historical first backfill records visible comments as CREATED observations, not as real-time creation notifications. Deterministic issue/ID ordering and comparison of stored content prevent re-emission of identical observations. EDITED records observed revision changes; DELETED_OR_HIDDEN records previous visible content no longer returned in a consistent scan (not proof of deletion cause). ANCHOR_MISSING explicitly identifies a previously observed latest anchor no longer visible. MONITORING_GAP and RECOVERED record known failed/stale intervals; recovery means visible state reconciled, not unknowable content recovered.
* Independent explicit per-event acknowledgements keyed by consumer and journal sequence. Never advance a global acknowledged cursor. Ack after actual reconciliation; interrupted readers can reread unread events. Event history is retained; do not delete or compact the journal to enforce log retention. Local comments may contain private project data; restrict OS access and do not export raw payloads to external services. Back up the database with SQLite's consistent backup facility, not a live copy of only the main database file. Monitor disk space; archive/migration requires separately governed procedure.
* Normal poll target 30 seconds, no catch-up bursts. Full scans or failure backoff may exceed this. Auth/rate-limit/network failures record sanitized reason, last successful observation remains intact. Exponential delay 60–300 seconds; honor longer server Retry-After/rate reset deadlines, persisted across restart; heartbeat during wait, no requests before deadline. Signal requests stop; in-flight query has a bounded 20-second timeout, no next network request after signal. A durable gap is recorded when service detects stale/downtime; an external health read also computes stale if stopped, gap, absent last successful poll, or more than 90 seconds since last success. A hard-killed/offline service cannot emit events while down.
* Rotating operational diagnostics (default 1,000,000 bytes per file, 3 backups; `run --log-bytes` 1,024–10,000,000 and `--log-backups` 1–10). Raw HTTP/gh error text is not logged. The journal, not stdout, is the durable evidence source. No persistent credentials embedded in state or launch configuration.

References (architecture research): [GitHub issue comment REST endpoints](https://docs.github.com/en/rest/issues/comments), [GitHub rate limits and retry headers](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api), [SQLite atomic commit](https://www.sqlite.org/atomiccommit.html) and [synchronous pragma](https://www.sqlite.org/pragma.html#pragma_synchronous), [Apple launchd jobs](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/CreatingLaunchdJobs.html). Consult host `man launchctl` and `man launchd.plist` for current control semantics.

## Consumer interface

After approved deployment, all roles use the same verified source and state directory. For example, from the pinned release directory:

```bash
V=/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv
STATE="$HOME/Library/Application Support/DutchBay/STEWARD-PERSIST"
"$V/bin/python" -E -s -B -m scripts.steward_persist --state-dir "$STATE" health
"$V/bin/python" -E -s -B -m scripts.steward_persist --state-dir "$STATE" anchors
"$V/bin/python" -E -s -B -m scripts.steward_persist --state-dir "$STATE" unread --consumer role-a --limit 100
"$V/bin/python" -E -s -B -m scripts.steward_persist --state-dir "$STATE" ack --consumer role-a 17 19
"$V/bin/python" -E -s -B -m scripts.steward_persist --state-dir "$STATE" history --after 0 --limit 100
```

Use stable consumer identities `role-a`, `role-b`, `role-c` (other identities assigned explicitly). JSON output includes journal seq, kind, observed time, issue, and JSON-encoded payload. Unread is non-destructive; acknowledge only individual sequence IDs actually reconciled. Avoid using `--after` for unread recovery unless preceding unread events were deliberately handled; repeating unread without it is safe. History returns observed events including acknowledged ones. Health includes heartbeat, last_success, cursor_started, last_audit, retry_not_before, gap, stopped, collector_pid and computed stale. No command writes GitHub. Uninitialized or invalid state fails closed with exit 2. The persistent collector does not replace PR-specific `gh pr checks --watch --interval 30`, remote-ref checks, STEWARD mutation preflights, or formal tracker custody receipts.

## macOS LaunchAgent — prepare, independently qualify, then deploy

**Do not install, bootstrap or persist draft code.** Role C verifies landed head, separate deployment approval and host access before executing these commands. The Mac mini must have the external volume mounted, the canonical venv validated, and an authenticated noninteractive read-capable `gh` session. Verify absolute executable paths and pinned source bytes. Use a clean, detached, retained release checkout at an explicitly verified landed SHA (not a transient feature worktree or mutable developer checkout). Retain the release worktree from CLEANUP-01 for the life of the service; do not delete while referenced. The source digest binds the two watcher files to the generated configuration; it is a drift guard, not a signature, sandbox, or substitute for approved Git provenance. Service reads from GitHub as the logged-in user; use a least-privilege read credential if operationally available.

Generate the plist from the approved release directory only, with no installation side effect until the separately authorized install step:

```bash
# Set RELEASE to the verified pinned release checkout; do not guess a SHA.
cd "$RELEASE"
V=/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv
STATE="$HOME/Library/Application Support/DutchBay/STEWARD-PERSIST"
GH=/opt/homebrew/bin/gh
umask 077
mkdir -p "$STATE"
chmod 700 "$STATE"
"$V/bin/python" -E -s -B -m scripts.steward_persist --state-dir "$STATE" --gh "$GH" launch-agent --python "$V/bin/python" --source "$RELEASE" > "$STATE/org.dutchbay.steward-persist.plist"
plutil -lint "$STATE/org.dutchbay.steward-persist.plist"
```

The generated plist uses fixed service label `org.dutchbay.steward-persist`, RunAtLoad, KeepAlive, ThrottleInterval=30, ExitTimeOut=45, absolute interpreter/gh/source/state paths, pinned source digest, and no shell or credential arguments. Routine logs rotate within private state; stdout/stderr are discarded to avoid unbounded launchd output. Startup failures before the log is opened are diagnosed through launchctl status/last exit and manual foreground invocation. Python ignores ambient PYTHON* settings and user site via -E/-s; -B prevents bytecode writes. User login recovery is not system-daemon operation before login; missing mounted volume or noninteractive credential access is a deployment blocker, not healthy operation.

Only after explicit host deployment approval, verify no incumbent collector for this state and install the plist in the logged-in user's LaunchAgents directory:

```bash
LABEL=org.dutchbay.steward-persist
DOMAIN="gui/$(id -u)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
# Inspect existing service first; never overwrite an unreviewed installed plist.
launchctl print "$DOMAIN/$LABEL"
# If no incumbent, after approval:
mkdir -p "$HOME/Library/LaunchAgents"
install -m 600 "$STATE/$LABEL.plist" "$PLIST"
launchctl bootstrap "$DOMAIN" "$PLIST"
launchctl print "$DOMAIN/$LABEL"
# Controlled stop (unloads the job; KeepAlive does not restart a booted-out job):
launchctl bootout "$DOMAIN/$LABEL"
# Controlled restart after verifying the old process stopped:
launchctl bootstrap "$DOMAIN" "$PLIST"
launchctl print "$DOMAIN/$LABEL"
```

For a deliberate stop across future logins, after bootout retain an audited copy in state and remove the specifically approved installed plist or disable the label; verify no live collector. For recovery after login, verify label, PID, last exit, journal/anchor continuity and actual health before admitting work. Do not use a second collector while the service is active. For rollback, bootout the exact label, preserve state, restore the last approved source/plist only if schema compatibility is verified; never reset cursors or delete unacknowledged events.

**Deployment acceptance, not satisfied by unit tests:** actual host service start, healthy polls and verified events, singleton rejection, controlled stop/start, unexpected process termination and launchd restart, actual logout/login or host interruption recovery, private state/log retention, no duplicate instance, expected source digest, and health/staleness. Record PID, installed plist digest, landed source SHA, timestamps and exact observed outcomes. Preserve all HOLDs. Do not claim service deployment from a generated/linted plist.
