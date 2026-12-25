# Runtime `ACC-01..ACC-12` Accounting & Jurisdiction Compliance Guard (`#2052`)

`finance/project_accounting_compliance_guard.py` provides a default-off, fail-closed
runtime Q&A and evidence-submission guard for jurisdiction-bound and external
accounting determinations (`ACC-01`..`ACC-12`).

## Behaviour

1. **Default-off:** When `project_accounting_compliance_guard` is absent or
   `enabled: false`, `evaluate_project_accounting_compliance_guard(config)` returns
   `None` and alters no model output.
2. **Boundary enforcement:** Refuses `allow_pooled_debt_or_tax`,
   `allow_blended_tariff`, or `allow_inferred_statutory_consolidation`.
3. **Candidate reference collection:** `collect_accounting_evidence_references`
   validates `(determination_id, jurisdiction, entity_id, path, locator, sha256,
   authenticated)` and rejects conflicting digests.
4. **Structured owner Q&A:** `build_owner_accounting_questions` emits
   `IntendedDecision`-compatible owner questions for every missing determination.
5. **Fail-closed & `HOLD_UNION`:** `evaluate_accounting_compliance_gate` enforces
   `bankable=False` and validates `non_reliance_notice` against
   `analytics.run_identity.check_no_hold_withdrawal` and `HOLD_UNION` (`F-5`, `#1110`,
   `v15.6.1`), raising `AccountingComplianceGateError` when `fail_closed=True` and any
   required determination lacks authenticated runtime evidence.
6. **A declared flag admits nothing (#2679):** `authenticated: true` and the
   `authenticated_determinations` list only choose which files to check. A file must exist
   outside the repository and match its SHA-256. The status is then
   `HELD_PENDING_EVIDENCE_REVIEW`. No review can be recorded yet, so a fail-closed gate
   always blocks.

The 12 subjects follow the list in #2052. The run questionnaire asks for each one: see
[`accounting_determinations.md`](accounting_determinations.md).
