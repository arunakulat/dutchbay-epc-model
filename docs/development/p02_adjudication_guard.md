# Default-off P02 111-finding adjudication guard (#1161)

Part of #1110. The opt-in guard (`analytics/p02_adjudication_guard.py`)
enforces #1161 population exactness and independence invariants without touching
`analytics/pipeline_v14_enhanced.py`:

- Default-off when `enabled=False` (`bankable=False`, `release_authorized=False`).
- When `enabled=True`, requires `independence_attested=True`,
  `reviewer_id != implementer_id`, a valid 40/64-char `sandbox_commit_sha`,
  exactly 111 unique finding IDs, and `P2-F5-02` preserved as `blocked_external`.
- Emits structured `IntendedDecision`-style owner questions (`Q-P02-001`..) for
  `blocked_external`, `not_reassessed`, `review_pending`, and unapproved rows.
- Always preserves `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) and keeps
  `bankable=False` and `release_authorized=False`.
