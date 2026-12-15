# Runtime Transmission Investment & Annuity Evidence Guard

`analytics.contracts.transmission_evidence_guard` implements the default-off,
fail-closed runtime ANN Q&A and evidence-submission gate for `#2234` (`#2226` ANN-C
package 12).

## Behavior

- **Default-off (`DEFAULT_ENABLED = False`):** Returns `status="disabled_default_off"`,
  `bankable=False`, `canonical_finance_eligible=False`, and emits structured
  `IntendedDecision` owner questions (`TX-01`..`TX-03`).
- **Separate SPV isolation:** Enforces `separate_spv_entity=True` so transmission
  investment and annuity receipts are never commingled with generation SPV cash flows.
- **Fail-closed on unauthenticated inputs:** Rejects hold-withdrawal wording via
  `check_no_hold_withdrawal`, enforces same-run binding (`ref.run_id == submission.run_id`),
  and holds finance eligibility (`status="held_pending_authenticated_transmission"`,
  `bankable=False`) until an `authenticated_utility_transmission` reference with
  `authenticated_by_utility=True` is submitted.
- **Preserves `HOLD_UNION`:** Even when `status="qualified_runtime_transmission"`,
  `bankable` remains `False` and `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) +
  `F5_NON_RELIANCE_NOTICE` are preserved alongside `TX-04`.
