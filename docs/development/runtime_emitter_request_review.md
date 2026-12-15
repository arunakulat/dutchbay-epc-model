# Held runtime emitter request review

G2.04 consumes a closed-native receipt, separate caller expectation, independently pinned historical review JSON array and exact case. Run:

`python -m scripts.runtime_emitter_request_review --root /private/output --receipt /private/receipt.json --receipt-sha256 "$RECEIPT_PIN" --expectation /private/expectation.json --case "$CASE" --review /private/emitter-review.json --review-sha256 "$REVIEW_PIN"`

The review rows carry case, flag, actual_status, reason and receipt_config_sha256. All canonical flags must occur exactly once for the selected case; duplicate review identities refuse. Use an independently retained expectation and pins, not a receipt constructed from untrusted subject bytes. Historical retrospective receipts are weaker and must be disclosed as such. Quiescent root required.

The canonical closed-native verifier checks exact artifacts, successful outcomes and run identity. The current canonical planner is replayed with the deliberately restricted counterfactual invocation (emit_all true, write_artifacts true, other invocation fields absent) and the verified resolved scenario. This does not reconstruct the original invocation. A mismatch refuses, rather than silently repairing it. Only verified successful and not_run outcomes in this scope are accepted; failed executions cannot be presented as missing requests. Preserves the recorded reasons without generalizing them to producer failure or project applicability. Synthetic planner tests check prerequisite shapes for the seven historical omitted families, not actual content/engineering qualification. No request files, producer runs, effective inputs or release generated. No source or scenario values committed.
