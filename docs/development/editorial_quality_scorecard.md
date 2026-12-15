# Editorial quality scorecard and cold-start verification (held preparation)

The opt-in scorecard (`analytics/feasibility_report_contract/editorial_scorecard.py`)
pairs an already-verified `EditorialRegisterReceipt` (#2430) with the canonical
20-section taxonomy (`analytics.feasibility_sections.load_feasibility_taxonomy`)
and a cold-start `EditorialHandoverManifest`.

It verifies that:
- all 20 canonical sections appear exactly once without held/pending rows smuggling
  claim references;
- predecessor and successor handover record IDs are distinct and preserve all
  mandatory HOLD gates (`HOLD-79-80`, `HOLD-1110`, `F-5`, `TEST-02`);
- cold-start status is `blocked` when unresolved blockers exist, `incomplete`
  when successor readback is unverified, and `verified` only when readback is
  verified with zero unresolved blockers.

The scorecard always fixes `qualification="not_evaluated"`, `report_go=False`, and
`release_authorized=False`. It grants no Report Writer GO, execution, or release
authority.
