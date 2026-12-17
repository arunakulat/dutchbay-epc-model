# Held first-run report recovery inventory

Use this read-only inventory for a historical, quiescent native pipeline output
directory. It does not run the model, generate a report, follow artifact paths
stored in a summary, reconstruct missing receipts, or qualify financial reliance.

```bash
python -m scripts.report_writer_recovery_audit /path/to/native-output
# If a separate custodian retained the original summary digest:
python -m scripts.report_writer_recovery_audit /path/to/native-output --expected-summary-sha256 SHA256
```

The output inventories canonical emitter dispositions, distinguishes all planned
success from full output coverage, counts workbook sheets and reports whether
the PDF contains the assembly attachment and the summary contains a readiness
receipt. Presence is not validation. A deterministic workbook with no MC sheets
and no pairing declarations or sidecars is explicitly unpaired rather than
classified as a lost producer receipt. A partial pair remains incomplete; where
all pair inputs are present the canonical pair capture is compared to the stored
receipt and summary digests. The candidate's own expectation cannot authorize
itself: `paired_internal_match` is not independent verification, closed-pair
admission or numerical parity. The workbook producer sidecar is checked for byte
digest consistency only. For actual qualification use the independently anchored
closed native/paired verification interfaces in
`scripts/verify_native_artifact_receipt.py`, the applicable report parity checks,
and exact-subject review. No result grants report GO or release.

Retain receipt outputs privately and do not commit historical configs, figures,
report content, or private artifact roots.
