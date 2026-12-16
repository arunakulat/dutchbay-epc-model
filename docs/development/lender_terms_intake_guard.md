# Runtime lender/term-sheet Q&A and evidence-submission guard (#1399 / #1629)

The opt-in, default-off guard (`finance/lender_terms_intake_guard.py`) enforces
the `#1399` / `#1629` term-sheet evidence gate over candidate lender inputs:

1. **Four mandatory term-sheet evidence keys:** `dsra_funding_form`,
   `coupon_margin_daycount`, `upfront_fee_basis`, and
   `downside_debt_sizing_ratio`, each backed by a non-empty `path`, a non-empty
   `locator`, a 64-character lowercase hex `sha256` pin, `evidenced=True`, and
   `owner_approved=True`.
2. **Fail-closed refusal:** unless all 4 term-sheet evidence items are
   authenticated and owner-approved, `enabled=True` raises
   `LenderTermsIntakeGuardError`. `claim_bankable=True` is always refused while
   `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) is active, and
   `check_no_hold_withdrawal` is enforced on notices and evidence notes.
3. **Structured owner questions:** any missing, unevidenced, or unapproved
   term-sheet item emits an open `LenderTermOwnerQuestion` (`IntendedDecision`-style,
   `Q-LENDER-01`..`Q-LENDER-04`).

This module is strictly default-off and KPI-neutral and preserves `HOLD-79-80`,
`HOLD-1110`, `F-5`, and `TEST-02`.
