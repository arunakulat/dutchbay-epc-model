# Default-off QSTS engineering-validation guard (#1076-B)

The opt-in guard (`analytics/grid/qsts_engineering_validation_guard.py`)
enforces #1076-B engineering-validation and telemetry invariants without
touching `analytics/pipeline_v14_enhanced.py` or `analytics/grid/feeder_evidence_guard.py` (#2500):

- Keeps `finance_wiring_enabled=False` and `canonical_eligible=False`.
- Requires `utility_observed_model` or `engineer_prepared_site_model`,
  64-hex `evidence_manifest_sha256`, 40/64-hex `code_sha`, 100% step
  convergence, and bounded `energy_balance_residual_mwh`.
- Emits structured `IntendedDecision`-style owner questions (`Q-1076-01`..`Q-1076-03`)
  for missing telemetry, unattested engineering review, or pending owner approval.
- Preserves `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) and keeps `bankable=False`.
