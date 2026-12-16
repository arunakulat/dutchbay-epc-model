# Runtime P01 Portable-Manifest & Evidence-Integrity Attestation Guard

`app.ops.portable_manifest_attestation_guard` implements the default-off, fail-closed
runtime ANN Q&A and P01 portable-manifest attestation gate for `#1159`.

## Behavior

- **Default-off (`DEFAULT_ENABLED = False`):** Returns `status="disabled_default_off"`,
  `bankable=False`, `canonical_finance_eligible=False`, and emits structured
  `IntendedDecision` owner questions (`P01-01`..`P01-03`).
- **Independence & integrity:** Rejects self-attestation (`attester_id == producer_id`),
  enforces 64-hex SHA-256 digests, enforces same-run binding (`ref.run_id == submission.run_id`),
  and rejects hold-withdrawal wording via `check_no_hold_withdrawal`.
- **Preserves `HOLD_UNION`:** Even when `status="qualified_runtime_attestation"`,
  `bankable` remains `False` and `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) +
  `F5_NON_RELIANCE_NOTICE` are preserved alongside `P01-04`.
