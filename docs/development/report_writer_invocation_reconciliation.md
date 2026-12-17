# Held historical invocation reconciliation

Use a separately pinned archived invocation YAML, native summary and original
planner commit, not the current emitter universe. The tool checks both raw
byte hashes and canonical configuration hashes, compares the complete
historical planner and re-reconciles recorded outcomes without opening the
recorded artifact paths or executing producers. It never creates producer
receipts nor admits evidence. Explicit OFF, NOT_RUN, failed and recorded
success remain distinct. A failed emit-all row is compared with its independently
replayed failure outcome; optional stale-output cleanup metadata is checked for
structural validity only, never followed or treated as proof of deletion; this is not effective-run qualification.

Create a private JSON pin file containing `summary_sha256`,
`invocation_file_sha256`, `resolved_config_sha256`,
`invocation_config_sha256`, and `planner_git_sha`, from independently
retained evidence. The invocation digest hashes the unresolved Hydra
configuration; it is not the scenario digest.

Run with the governed interpreter from a clean detached checkout of the
original planner commit, with that checkout first on PYTHONPATH. Invoke
the script using its absolute path in the newer source checkout:

```sh
cd /private/original-planner-checkout
PYTHONPATH="$PWD" /path/to/governed/python \
  /path/to/tool-checkout/scripts/report_writer_invocation_reconciliation.py \
  --summary /private/run/summary.json \
  --invocation /private/archived-hydra/config.yaml \
  --pins /private/pins.json > /private/held-reconciliation.json
```

The CLI checks the actual imported planner checkout is clean and its commit
matches the pins and run manifest. Changed planner universes refuse, not
silently pad earlier receipts. Unresolved interpolations that alter the
plan likewise refuse. Output contains reasons and counts, so keep it
private alongside the original evidence. A matching plan and accounting
receipt do not prove artifacts exist or establish any authority; existing
HOLDs, owner decisions, independent review, G0/G1 and Report Writer GO
remain separate. No generated content belongs in Git.
