# P03 42-Claim & 74-Retained-Object Evidence Guard (`#1162`)

`analytics/p03_claim_object_guard.py` provides a default-off, fail-closed runtime
Q&A and evidence-submission guard for P03 (`#1162`):

1. **Default-off:** When `p03_claim_object_guard` is absent or `enabled: false`,
   `evaluate_p03_claim_object_guard(config)` returns `None` and alters no model
   output.
2. **Population & semantic/rights checks:** The claims and retained objects must be those in the
   committed plan `docs/audit/2026-08-controlled-successor/registers/primary_source_review_plan.v1.json`
   (42 and 74 today), each with the plan's digest. `claim_id` is the plan's `record_id`, and
   `retained_objects` maps each object's path to its SHA-256. The caller cannot set either total:
   `expected_claim_count`, `expected_retained_object_count` and the typed `retained_object_count`
   are no longer accepted (`#2679`). The guard also rejects hash-only verification (`semantic_supported` and
   `rights_reviewed` must both be `True` for a claim to count as verified).
3. **Preserved PSR statuses & negative controls:** Preserves `PSR-0009`
   (`analyst_judgment`), `PSR-0005` (`transaction_evidence_unavailable`), and
   `PSR-0012` (`internal_evidence_status_limited`), and refuses supplier-assertion
   escalation or public confidential disclosure.
4. **Fail-closed & `HOLD_UNION`:** Emits `IntendedDecision`-compatible owner Q&A and
   enforces `bankable=False` + `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) via
   `analytics.run_identity.check_no_hold_withdrawal`.
5. **Bound evidence only (`#2679`):** Nothing counts as verified until the independent result that
   `#1162` requires is named by `result_path`, `result_locator` and `result_sha256`, and
   `analytics.audit_evidence_admission` finds it registered and byte-matched. The result must
   state the reviewer, the sandbox run, the plan's digest and the digests of these exact claims
   and objects (`p03_result_claims`). `receipt_sha256` covers the same facts.
6. The container image leaves out `docs/`, so an enabled run there fails with a clear error.
