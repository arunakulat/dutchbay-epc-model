# CAMP / STEWARD launch-control parity (#2402)

This source-only, offline reconciliation consumes four independently pinned
installed definitions and four proposed definitions. It copies all original
non-command keys verbatim at the parsed-plist level, including omitted versus
explicit values, logging destinations, scheduling and priority controls.
Only ProgramArguments and WorkingDirectory come from the proposed definition.
The proposed command must match the fixed collector, backup, watchdog or
health-only supervisor interface. The supervisor predecessor must be disabled,
non-looping at launchd level (KeepAlive=false), and not RunAtLoad.

Run:

```sh
python -m scripts.camp_launch_parity --config /private/config.json --config-sha256 PIN
```

The owner-private configuration contains installed and proposed mappings, each
with exactly the four existing labels, each entry containing path and sha256.
The destination is a fresh private directory outside Git, LaunchAgents and
adopted state. Use independently established input pins. The three maintenance
proposals can be produced by the Gap 2 launch generator, and the supervisor
proposal uses the Gap 3 entrypoint with health_only=true, loop=false and
batch100=false. Do not include a cutover receipt or execution arguments.

The original watchdog throttle and backup low-priority I/O values are retained.
Omitted KeepAlive is preserved rather than silently normalized. The receipt
records original/proposed/candidate hashes and changed non-command keys.
No service is installed, loaded, enabled or restarted. No live plist, ACL,
journal, scheduler or cutover is changed. The supervisor remains disabled.
The command shape checks are not authentication of the interpreter, source
checkout, configuration or owner authorization; these must be independently
established at a separate deployment gate. Equal control fields and syntactic
plist validity are not proof of equivalent runtime behavior.

Tests: python -m pytest -q --no-cov tests/lint/test_camp_launch_parity.py.
Private qualification compares actual installed definitions with generated
proposals using synthetic state paths and native plutil lint. Generated plists,
private paths, and receipts stay outside Git.
