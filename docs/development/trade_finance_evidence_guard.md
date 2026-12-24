# Runtime trade-finance Q&A and bank-quotation guard (#2060)

The opt-in guard (`finance/trade_finance_evidence_guard.py`) enforces the #2060
bank-quotation admission gate around candidate confirming-bank, LC, and
procurement-security parameters:

1. **Three required quotation categories:** `confirming_bank`, `lc_terms`, and
   `procurement_security`, each carrying `institution_name`, `path`, `locator`, and a
   64-char lowercase `sha256`.
2. **HOLD_UNION & non-bankable enforcement:** reuses
   `analytics.run_identity.HOLD_UNION` and `check_no_hold_withdrawal`. `bankable` is
   always `False`. The caller types the `authenticated` and `owner_approved` flags, and
   the guard does not yet check a record of either, so they satisfy no category (#2679).
3. **Structured owner Q&A:** emits open `IntendedDecision`-style
   `TradeFinanceOwnerQuestion` items (`Q-TF-01`..`Q-TF-03`) for any missing,
   unauthenticated, or unapproved category.

The run questionnaire asks for the same three quotations. See
[Questions that ask for a document](run_intake.md#questions-that-ask-for-a-document).
