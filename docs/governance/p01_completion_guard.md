# Runtime P01 additive hash-bound completion decision guard (#1160)

The opt-in, default-off guard (`analytics/p01_completion_guard.py`) enforces
the `#1160` P01 additive completion gate:

1. **Hash-bound inputs:** binds `clean_room_recovery_sha256`,
   `manifest_attestation_sha256`, `reviewed_commit_sha`, independent reviewer
   metadata (`reviewer_identity`, `independence_statement`,
   `decision_timestamp`, `review_scope`), `immutable_inputs_resolved`, and
   `population_complete`.
2. **Four mandatory P01 evidence keys:** `p01_clean_room_recovery_execution`,
   `p01_manifest_attestation`, `p01_independent_reviewer_attestation`, and
   `p01_immutable_inputs_and_population`, each backed by a non-empty `path`,
   non-empty `locator`, 64-character lowercase hex `sha256`, `evidenced=True`,
   and `owner_approved=True`.
3. **Fail-closed refusal:** unless all 4 evidence items are authenticated and
   owner-approved, `enabled=True` raises `P01CompletionGuardError`.
   `claim_bankable=True` is always refused while `HOLD_UNION` (`F-5`, `#1110`,
   `v15.6.1`) is active, and `hold_retained=True` is always preserved.

This module is strictly default-off and preserves `HOLD-79-80`, `HOLD-1110`,
`F-5`, and `TEST-02`. It does not modify `analytics/pipeline_v14_enhanced.py`.
