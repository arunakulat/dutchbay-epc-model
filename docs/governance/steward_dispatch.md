# STEWARD-DISPATCH — event-driven wake transport (#2209)

**RETIRED (17 Dec 2026, owner decision in the Role A thread; intake #2541/7808063921).** The
dispatcher was never deployed. On the owner's Mac its LaunchAgent was only staged, no role endpoint
was registered, and its ledger never recorded a route or an attempt. No supported exact-session wake
API exists for the ChatGPT, Claude or AGY chats. Do not install `org.dutchbay.steward-dispatch`. The
`steward_recovery` watchdog no longer probes it or alerts on it. `scripts/steward_dispatch.py` stays
only as a library for `scripts/camp_action_queue.py`.

Replacement: each lane watches the trackers itself with its own host's tools. On a schedule, or on a
host-native wake, it reads comments on the current tracker of each lineage in
`config/trackers.json` (#2541, #2666 and #2667) newer than its own cursor (highest
comment id seen per tracker). It acts on what concerns it, advances the cursor only after handling,
and records journal ACKs with the collector `ack` command under its own consumer name. Never with
another lane's name. The text below is kept as history.

Status: draft; no service deployment or registered production endpoint implied. Owner instruction to implement automatic agent wake after #2205. Existing STEWARD-PERSIST remains the read-only collector. This separate transport can invoke explicitly registered, independently qualified wake/enqueue adapters. It cannot directly wake arbitrary ChatGPT conversations. Do not replace an assigned agent with another model/session without owner and custody reconciliation.

## Boundaries

* Source journal opens SQLite read-only. Separate private dispatch ledger uses WAL/FULL, singleton lock and per-role cursors. No collector schema/ack mutation, GitHub write, worktree mutation, new lease, review disposition, Ready or merge authority. Events are untrusted; the transport sends only sequence, known event type and tracker number, never comment bodies or executable commands.
* A fresh successful poll after the most recent collector STARTED event is required, within 90 seconds and with no gap. Historical events are retained by the collector; explicitly choose each role's activation watermark. No automatic replay of pre-activation history or acknowledgement of skipped history. Roles remain responsible for historical reconciliation. Never reset the journal in place; on restoration or replacement stop dispatch and reconcile all cursors.
* One bounded scheduled tick inspects roles A/B/C serially. A role may accept up to 100 journal rows per batch; lifecycle-only batches do not wake agents. Five-minute minimum interval and six attempts/hour/role limit feedback loops and preserve capacity. Missing or changed adapters block the affected role; no fallbacks. A 20-second bound is for a short wake/enqueue transport, not a substantive agent turn. Do not wrap a full RECRUIT worker in this timeout. Worker execution/supervision, capacity and lease remain RECRUIT-01 responsibilities.
* Commit IN_FLIGHT before invocation; commit DELIVERED and cursor together only on exact acceptance receipt. Timeout, nonzero exit, excessive output (16 KiB bound), invalid receipt or uncertain crash is UNKNOWN; no automatic retry or cursor advance. Reconcile receiver's durable evidence before explicit resolve. Delivery acceptance is not proof of agent execution, completion, independent review or reconciliation; only actual consuming agent can acknowledge its own journal events.
* Adapter executable is an owner-controlled, reviewed absolute canonical path with pinned SHA256, fixed arguments, no shell interpolation or ambient token variables. Configuration is private, separately registered and fingerprinted. This is a local trust boundary, not a sandbox for hostile adapter code; review dependencies, credentials and endpoint authorization separately. Do not register shell/interpreter wrappers that dynamically execute event content. Actual receiver must deduplicate by role and sequence, coalesce while busy, and enforce read-only reconciliation before any separate lease request.
* If a provider has no supported exact-session wake API, leave that route unregistered. Installed local AGY/Gemini/Claude headless CLIs are not evidence that a particular named chat is addressable. The ChatGPT automation connector was attempted and returned 404 during intake. No browser automation, session-cookie extraction, undocumented private API or permission bypass is authorized.

## Endpoint protocol

Each role has a private JSON file named role-a.json, role-b.json or role-c.json under a private configuration directory. Example schema (illustrative placeholders, not a working endpoint):

```json
{"role":"role-a","identity":"VERIFIED_PROVIDER_SESSION_ID","executable":"/absolute/reviewed/wake-adapter","sha256":"ACTUAL_EXECUTABLE_SHA256","args":[]}
```

Adapter reads one JSON request on stdin: protocol=1, role, endpoint, attempt, after, through, events (seq/kind/issue only), action=reconcile_read_only. It returns exactly protocol=1, same role, endpoint, attempt and status=accepted **only after the actual receiver has durably accepted the wake**. No raw comment bodies, secrets or arbitrary instructions. If receiver busy, use its supported idempotent queue; if unavailable return nonzero and let operator reconcile UNKNOWN. Adapter must not start a competing writer, bypass permission prompts, treat an event as authority, or claim receipt without actual acceptance.

## Commands

From a clean retained pinned **landed** checkout after independent qualification and host approval:

```bash
V=/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv
P="$HOME/Library/Application Support/DutchBay"
JOURNAL="$P/STEWARD-PERSIST"
STATE="$P/STEWARD-DISPATCH"
CONFIGS="$STATE/endpoints"
umask 077
mkdir -p "$CONFIGS"
chmod 700 "$STATE" "$CONFIGS"
# Establish actual activation watermark after reconciling journal history.
# Create a reviewed private config for each verified endpoint before registering.
"$V/bin/python" -E -s -B -m scripts.steward_dispatch --journal "$JOURNAL" --state "$STATE" register --endpoint "$CONFIGS/role-a.json" --after "$VERIFIED_WATERMARK"
"$V/bin/python" -E -s -B -m scripts.steward_dispatch --journal "$JOURNAL" --state "$STATE" tick-all --configs "$CONFIGS"
"$V/bin/python" -E -s -B -m scripts.steward_dispatch --journal "$JOURNAL" --state "$STATE" status
# ONLY after independently checking actual receiver records:
"$V/bin/python" -E -s -B -m scripts.steward_dispatch --journal "$JOURNAL" --state "$STATE" resolve "$ATTEMPT" confirmed-not-delivered
# Or confirmed-delivered, if actual evidence establishes acceptance.
```

A resolved not-delivered attempt is eligible for a later bounded retry; a delivered disposition advances only its role's delivery cursor. Do not resolve uncertain outcomes by guessing. Agents separately use the canonical collector unread/ack CLI with their own identity.

Generate a LaunchAgent definition (no install side effect):

```bash
"$V/bin/python" -E -s -B -m scripts.steward_dispatch --journal "$JOURNAL" --state "$STATE" launch-agent --configs "$CONFIGS" --python "$V/bin/python" > "$STATE/org.dutchbay.steward-dispatch.plist"
plutil -lint "$STATE/org.dutchbay.steward-dispatch.plist"
```

A distinct label org.dutchbay.steward-dispatch runs one tick per 30 seconds, with source digest pinned, no shell, no KeepAlive spin, no competing collector. Inspect incumbent job first; install only after landing, actual endpoint qualification, explicit host approval and capacity reconciliation. Retain pinned source worktree. Use launchctl bootstrap/bootout/print in gui/$(id -u). Stop dispatch without stopping collector; preserve ledger and endpoint evidence. Scheduled stdout/stderr are discarded; inspect ledger status/attempts and launchctl last exit, and run foreground tick for diagnosis. A route without a registered endpoint does not wake anyone.

## Acceptance gates

Synthetic real subprocess delivery, role independence, stale/startup gating, explicit activation watermark, timeout/invalid/oversized receipt, ambiguous crash recovery, rate/cooldown bounds, singleton, pinned executable and source, original watcher regressions. Actual provider acceptance and actual target-agent turn with session identity, busy-agent coalescing, independent acknowledgement, reconnect/restart and host service operation require separate end-to-end verification. No production adapter supplied by this draft; do not mark these gates satisfied by fixture receipts. No unreviewed permanent service deployment. Preserve all existing HOLDs and writer authority.
