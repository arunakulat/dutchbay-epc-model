# Runtime lender/term-sheet Q&A and evidence-submission guard (#1399 / #1629)

The opt-in, default-off guard (`finance/lender_terms_intake_guard.py`) enforces
the `#1399` / `#1629` term-sheet evidence gate over candidate lender inputs:

1. **Four mandatory term-sheet evidence keys:** `dsra_funding_form`,
   `coupon_margin_daycount`, `upfront_fee_basis`, and
   `downside_debt_sizing_ratio`, each backed by a non-empty `path`, a non-empty
   `locator`, a 64-character lowercase hex `sha256` pin, `evidenced=True`, and
   `owner_approved=True`.
2. **Fail-closed refusal:** a declared hash and an `owner_approved` flag do not
   authenticate a term sheet (#2679), and nothing in the repository does yet. So no
   term counts as verified, and `enabled=True` raises
   `LenderTermsIntakeGuardError`. `claim_bankable=True` is always refused while
   `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) is active, and
   `check_no_hold_withdrawal` is enforced on notices and evidence notes.
3. **Structured owner questions:** every term-sheet item emits an open `LenderTermOwnerQuestion` (`IntendedDecision`-style,
   `Q-LENDER-01`..`Q-LENDER-04`).

The run questionnaire asks these four questions, and the terms behind them, in its
"Loan and power purchase terms" section. See `lender_terms.md` (#1629).

This module is strictly default-off and KPI-neutral and preserves `HOLD-79-80`,
`HOLD-1110`, `F-5`, and `TEST-02`.
