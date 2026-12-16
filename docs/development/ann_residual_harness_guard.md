# Residual ANN Evidence Harnesses & Clean-Room Verification Guard (`#2403`)

`analytics/ann_residual_harness_guard.py` implements a default-off, fail-closed
clean-room verification and runtime Q&A guard for `#2403` (`LOT-01`..`LOT-04`).

## Behaviour

1. **Default-off:** When `ann_residual_harness_guard` is absent or `enabled: false`,
   `evaluate_ann_residual_harness_guard(config)` returns `None` and alters no model
   output.
2. **Execution & custody boundaries:** Distinguishes `live_execution` from
   `retrospective_receipt` and `synthetic_fixture`, refuses
   `allow_retrospective_execution_credit` and `allow_custody_deletion_authority`, and
   never grants custody deletion authority.
3. **Structured owner Q&A:** Emits `IntendedDecision`-compatible owner questions for
   every unauthenticated harness lot.
4. **Fail-closed & `HOLD_UNION`:** Enforces `bankable=False` and validates
   `non_reliance_notice` against `analytics.run_identity.check_no_hold_withdrawal` and
   `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`).
