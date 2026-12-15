# Runtime POC Feeder & QSTS Evidence-Submission Guard

`analytics.grid.feeder_evidence_guard` implements the default-off, fail-closed runtime
ANN Q&A and POC feeder evidence-submission gate for `#1075`, `#1076`, `#1078`, and
`#2346`.

## Behavior

- **Default-off (`DEFAULT_ENABLED = False`):** Returns `status="disabled_default_off"`,
  `bankable=False`, `canonical_finance_eligible=False`, and emits structured
  `IntendedDecision` owner questions (`FD-01`..`FD-03`).
- **Fail-closed on unauthenticated or synthetic inputs:** Rejects hold-withdrawal wording
  via `check_no_hold_withdrawal`, enforces same-run binding (`ref.run_id == submission.run_id`),
  and holds finance eligibility (`status="held_pending_authenticated_feeder"`,
  `bankable=False`) until an `authenticated_utility_feeder` reference with
  `authenticated_by_utility=True` is submitted.
- **Preserves `HOLD_UNION`:** Even when `status="qualified_runtime_feeder"`,
  `bankable` remains `False` and `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) +
  `F5_NON_RELIANCE_NOTICE` are preserved alongside `FD-04`.
