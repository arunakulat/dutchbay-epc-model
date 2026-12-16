# P03 42-Claim & 74-Retained-Object Evidence Guard (`#1162`)

`analytics/p03_claim_object_guard.py` provides a default-off, fail-closed runtime
Q&A and evidence-submission guard for P03 (`#1162`):

1. **Default-off:** When `p03_claim_object_guard` is absent or `enabled: false`,
   `evaluate_p03_claim_object_guard(config)` returns `None` and alters no model
   output.
2. **Population & semantic/rights checks:** Enforces the 42-claim / 74-retained-object
   contract and rejects hash-only verification (`semantic_supported` and
   `rights_reviewed` must both be `True` for a claim to count as verified).
3. **Preserved PSR statuses & negative controls:** Preserves `PSR-0009`
   (`analyst_judgment`), `PSR-0005` (`transaction_evidence_unavailable`), and
   `PSR-0012` (`internal_evidence_status_limited`), and refuses supplier-assertion
   escalation or public confidential disclosure.
4. **Fail-closed & `HOLD_UNION`:** Emits `IntendedDecision`-compatible owner Q&A and
   enforces `bankable=False` + `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) via
   `analytics.run_identity.check_no_hold_withdrawal`.
