# STEWARD reboot continuity evidence (#2438)

This opt-in, read-only tool distinguishes a device-number-only transition from
a journal replacement using an explicitly pinned pre-reboot observation,
mounted-volume UUIDs, boot identity, and journal contents. It creates evidence,
never authorization or a live identity rebind. No scheduler or launch service
is installed. Do not bypass the existing backup and delta identity guards.

## Private configuration

`python -m scripts.steward_reboot_continuity baseline --config /private/config.json --config-sha256 PIN`

`python -m scripts.steward_reboot_continuity prove --config /private/config.json --config-sha256 PIN`

Use a trusted local macOS environment. Supply independently verified pins and
absolute canonical paths. The configuration is owner-private. Fields:

- journal, bridge, checkpoint: existing live journal and explicitly selected
  identity bridge and checkpoint files; bridge_sha256 and checkpoint_sha256:
  exact SHA256 of those metadata inputs.
- local, external: exact matching detached dual-copy backup directories;
  manifest_sha256: independently verified manifest pin.
- mount, external_mount, volume_uuid, external_uuid: observed mounted-volume
  paths and independently established UUIDs. The local copy must be on the
  journal volume; external must be distinct.
- reserved_intervals: explicit list of known reserved sequence ranges;
  empty ranges are not a count of lost events.
- destination: new owner-private evidence file outside Git and adopted state.
- For prove only: baseline and baseline_sha256, the exact independently pinned
  prior baseline receipt.

Capture a baseline while the journal, bridge and checkpoint identities agree.
Preserve its input bytes, exact backup copies and receipt separately from
normal rotating retention; refresh the baseline before planned maintenance if
the selected checkpoint or bridge changes. The verifier does not archive or
pin rotating snapshots against deletion. A later proof must use the same
selected bridge, checkpoint, snapshot and volume pins. If any are unavailable,
or a checkpoint has advanced without preserved inputs, refuse and perform
separate evidence reconciliation. A same-boot device change is refused.

The baseline stores the complete event prefix count and digest at the
observed tip, including rows beyond the last successful backup; all prior
ACK tuples are preserved in the private receipt. Verification uses read-only
SQLite transactions and exact checkpoint source versions/anchors, checks
the full dual-copy payload census and hashes, and checks each detached
database's integrity, schema and foreign keys. Verify the full saved backup
prefix and baseline prefix, allocator watermark, ACK subsets and reserved
intervals. Source identity, metadata bytes, boot, volumes and backup bytes
are rechecked before returning. This is a bounded observation, not a proof
against arbitrary concurrent or privileged modification. Use existing
maintenance locks for a live operational assessment. The tool does not
authenticate its own caller or independently establish the authority of
provided pins; capture and review that evidence separately.

An accepted proof only states DEVICE_RENUMBER_EVIDENCE_ONLY. It cannot
change an identity bridge, checkpoint, journal, ACK, ACL, service or
schedule. An independently qualified, owner-authorized maintenance procedure
must separately decide and apply any rebind, with rollback evidence and
dual-copy backup verification. No historical UUID pin can be retrospectively
created. The actual 14 Dec incident was recovered through a separately
authorized procedure; the new baseline is prospective, not retroactive
proof. No actual additional reboot is performed by this tool.

Tests: python -m pytest -q --no-cov tests/lint/test_steward_reboot_continuity.py.
Use only generated private evidence outside Git.
