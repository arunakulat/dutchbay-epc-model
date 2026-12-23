# Default-off P02 111-finding adjudication guard (#1161)

Part of #1110. The opt-in guard (`analytics/p02_adjudication_guard.py`)
enforces #1161 population exactness and independence invariants without touching
`analytics/pipeline_v14_enhanced.py`:

- Default-off when `enabled=False` (`bankable=False`, `release_authorized=False`).
- When `enabled=True`, requires `independence_attested=True`,
  `reviewer_id != implementer_id`, a valid 40/64-char `sandbox_commit_sha`,
  exactly the finding IDs in the committed register
  `docs/audit/2026-08-controlled-successor/registers/findings_register.v2.json` (111 today),
  and `P2-F5-02` preserved as `blocked_external`. An unknown or missing ID is refused.
- Counts a finding as `closed_verified` only when the request names the additive independent
  result that `#1161` requires (`result_path`, `result_locator`, `result_sha256`), and
  `analytics.audit_evidence_admission` finds it registered and byte-matched. The result must
  state the reviewer, the implementer, the sandbox commit, the register's digest,
  the number of closures and `adjudications_sha256` for these exact rows. Otherwise the closures count as
  `review_pending`, and each question says why (`#2679`).
- The receipt digest (schema `v2`) covers every row and the register, not only the counts. A
  receipt built by hand that counts closures is refused.
- The container image leaves out `docs/`, so an enabled run there fails with a clear error.
- Emits structured `IntendedDecision`-style owner questions (`Q-P02-001`..) for
  `blocked_external`, `not_reassessed`, `review_pending`, and unapproved rows.
- Always preserves `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) and keeps
  `bankable=False` and `release_authorized=False`.
