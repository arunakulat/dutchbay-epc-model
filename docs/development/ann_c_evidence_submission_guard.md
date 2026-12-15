# Runtime ANN Q&A & Evidence-Submission Guard (`RT-02` / `RT-03` / `RT-04` / `RT-06`)

`analytics/ann_c_evidence_submission_guard.py` implements a default-off, fail-closed
runtime Q&A and evidence-submission guard covering:

- `RT-02` (`#2226`): ANN-C bottom-up WBS and lifecycle costing source evidence
- `RT-03` (`#2234`): ANN-C transmission investment and annuity receipt source evidence
- `RT-04` (`#2049`): R10 shared operating settlement and realized covenant replay evidence
- `RT-06` (`#2052`): ACC-01..12 project accounting and jurisdiction compliance evidence

## Behaviour

1. **Default-off:** When `ann_c_evidence_submission_guard` is absent or `enabled: false`,
   `evaluate_ann_c_evidence_submission_guard(config)` returns `None` and alters no
   model output.
2. **Candidate reference collection:** `collect_candidate_evidence_references` enforces
   explicit `gate_id`, non-empty `path`, non-empty `locator`, and a 64-character
   lowercase hex `sha256` digest, rejecting conflicting digests for the same
   `(gate_id, path, locator)`.
3. **Structured owner Q&A:** `build_owner_evidence_questions` emits
   `IntendedDecision`-compatible owner questions (`decision_id`, `decision_question`,
   `decision_owner_role`) for every unauthenticated gate.
4. **Fail-closed & `HOLD_UNION`:** `evaluate_evidence_submission_gate` enforces
   `bankable=False` and validates `non_reliance_notice` against
   `analytics.run_identity.check_no_hold_withdrawal` and `HOLD_UNION`
   (`F-5`, `#1110`, `v15.6.1`). When `fail_closed=True` (default), any unauthenticated
   required gate raises `EvidenceSubmissionGateError`.
