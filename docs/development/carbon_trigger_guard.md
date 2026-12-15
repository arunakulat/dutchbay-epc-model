# Runtime carbon-credit three-trigger guard (#1428)

The opt-in guard (`finance/carbon_trigger_guard.py`) enforces the #1428
three-trigger admission rule over `CarbonCreditContract` and
`CarbonCreditSchedule` (`finance/carbon_credits_v14.py`):

1. **Three mandatory triggers:** `named_project`, `programme_or_standard`, and
   `legal_revenue_right`, each backed by a non-empty `source_locator`, a
   64-character lowercase SHA-256 pin, `evidenced=True`, and
   `owner_approved=True`.
2. **Fail-closed refusal:** unless all 3 triggers are satisfied, any enabled
   contract or positive carbon revenue raises `CarbonTriggerGuardError`.
   `covenant_eligible=True` or `included_in_canonical_kpis=True` is always
   refused.
3. **Structured owner questions:** any missing, unevidenced, or unapproved
   trigger emits an open `CarbonOwnerQuestion` (`Q-CARBON-01`..`Q-CARBON-03`).

This module is strictly default-off and KPI-neutral and preserves `HOLD-79-80`,
`HOLD-1110`, `F-5`, and `TEST-02`.
