# Runtime R10 operating settlement & covenant replay guard (#2049)

The opt-in, default-off guard (`finance/r10_settlement_intake_guard.py`) enforces
runtime evidence submission over R10 shared operating settlement candidates and
`CovenantReplayReceipt` (`finance/covenant_replay_verify.py`):

1. **Four mandatory R10 evidence keys:** `external_storage_settlement_bridge`,
   `lkr_operating_allocation_once`, `realized_r04_r05_trial_projection`, and
   `covenant_replay_ledger`, each backed by a non-empty `path`, a non-empty
   `locator`, a 64-character lowercase hex `sha256` pin, `evidenced=True`, and
   `owner_approved=True`.
2. **Fail-closed refusal:** unless all 4 evidence items are authenticated and
   owner-approved, `enabled=True` raises `R10SettlementIntakeGuardError`.
   `claim_bankable=True` is always refused while `HOLD_UNION` (`F-5`, `#1110`,
   `v15.6.1`) is active, and `check_no_hold_withdrawal` is enforced on notices
   and evidence notes.
3. **Structured owner questions:** any missing, unevidenced, or unapproved R10
   item emits an open `R10OwnerQuestion` (`IntendedDecision`-style,
   `Q-R10-01`..`Q-R10-04`).

This module is strictly default-off and KPI-neutral and preserves `HOLD-79-80`,
`HOLD-1110`, `F-5`, and `TEST-02`.
