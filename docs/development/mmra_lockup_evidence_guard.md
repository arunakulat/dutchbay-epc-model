# Runtime MMRA & Multi-Tier Lock-Up Evidence Guard

`finance.mmra_lockup_evidence_guard` implements the default-off, fail-closed runtime
ANN Q&A and transaction-evidence submission gate for `#1400` (`P3-COV-08`).

## Behavior

- **Default-off (`DEFAULT_ENABLED = False`):** Returns `status="disabled_default_off"`,
  `bankable=False`, `canonical_finance_eligible=False`, and emits structured
  `IntendedDecision` owner questions (`MM-01`..`MM-03`).
- **Fail-closed on unauthenticated inputs:** Rejects hold-withdrawal wording via
  `check_no_hold_withdrawal`, enforces `hard_lockup_dscr >= soft_lockup_dscr`,
  enforces same-run binding (`ref.run_id == submission.run_id`), and holds finance
  eligibility (`status="held_pending_authenticated_term_sheet"`, `bankable=False`)
  until an `authenticated_lender_term_sheet` reference with
  `authenticated_by_lender=True` is submitted.
- **Preserves `HOLD_UNION`:** Even when `status="qualified_runtime_mmra_lockup"`,
  `bankable` remains `False` and `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) +
  `F5_NON_RELIANCE_NOTICE` are preserved alongside `MM-04`.
- **Cleanly separated from `#2312`:** Leaves `analytics/pipeline_v14_enhanced.py` and
  `docs/finance/f5_exit_evidence_1893.json` untouched.
