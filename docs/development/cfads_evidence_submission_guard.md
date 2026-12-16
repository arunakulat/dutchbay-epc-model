# Default-off CFADS and feasibility evidence-submission guard (#1991)

Part of #924. The opt-in guard (`analytics/cfads_evidence_submission_guard.py`)
enforces fail-closed admission around external CFADS and feasibility
qualification evidence without touching `analytics/pipeline_v14_enhanced.py` or
`analytics/cfads_qualification_verify.py`:

- Refuses quarterly CFADS / intra-year DSCR covenant representation while `F-5`
  is active (`quarterly_covenant_representation_requested=True`).
- Preserves `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) via
  `analytics.run_identity.check_no_hold_withdrawal`.
- Emits structured `IntendedDecision`-style owner questions (`Q-CFADS-01`..`Q-CFADS-04`)
  for any missing, unverified, or unapproved category and keeps `bankable=False`
  until all 4 categories and `runtime_evidence_verified=True` are satisfied on
  an enabled non-synthetic request.
