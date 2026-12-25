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
  for any missing, unverified, or unapproved category. `bankable` is always
  `False`, and an enabled non-synthetic request is always refused, because the
  flags are only what a caller declares (#2679).

The run questionnaire asks for the evidence behind these questions: see
[`feasibility_inputs.md`](feasibility_inputs.md).
