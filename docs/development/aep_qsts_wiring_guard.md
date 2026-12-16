# Authenticated AEP/QSTS Finance-Wiring Evidence Guard (`#1078` / `#923-B`)

`finance/aep_qsts_wiring_guard.py` implements a default-off, fail-closed runtime
Q&A and evidence-submission guard for `#1078` (`#923-B`):

1. **Default-off:** When `aep_qsts_wiring_guard` is absent or `enabled: false`,
   `evaluate_aep_qsts_wiring_guard(config)` returns `None` and finance uses no
   real-feeder AEP/QSTS output.
2. **Prerequisites:** Requires `#1075` acceptance, `#1076` acceptance, an
   authenticated AEP/QSTS financial-outcome reference (`run_id`, `path`, `locator`,
   `sha256`), a before/after financial oracle digest (`before_after_oracle_sha256`),
   and an explicit `owner_signoff_id` before `wired_with_owner_signoff` sets
   `finance_wired=True`.
3. **Negative controls:** Refuses `allow_inferred_revenue` and
   `allow_synthetic_feeder_in_finance`.
4. **Fail-closed & `HOLD_UNION`:** Emits `IntendedDecision`-compatible owner Q&A and
   enforces `bankable=False` + `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) via
   `analytics.run_identity.check_no_hold_withdrawal`.
