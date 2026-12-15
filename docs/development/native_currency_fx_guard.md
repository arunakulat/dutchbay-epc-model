# Runtime native-currency and FX-mismatch guard (#1629)

The opt-in, default-off guard (`finance/native_currency_fx_guard.py`) enforces
runtime evidence submission over `#1629` native-currency project-cost and FX
inputs (`capex`, `opex`, `equipment`, `fx_quotation_source`):

1. **Four mandatory evidence keys:** `capex_currency_basis`,
   `opex_currency_basis`, `equipment_currency_basis`, and `fx_quotation_source`,
   each backed by a non-empty `path`, non-empty `locator`, 64-character
   lowercase hex `sha256`, `evidenced=True`, and `owner_approved=True`.
2. **Fail-closed FX & currency separation:** LKR inputs with `enabled=True`
   require explicit positive finite `fx_rate_lkr_per_usd`, `fx_source`, and
   `fx_rate_date`. Missing evidence blocks `enabled=True`, and
   `claim_bankable=True` is always refused while `HOLD_UNION` (`F-5`, `#1110`,
   `v15.6.1`) is active.
3. **Structured owner questions:** any missing, unevidenced, or unapproved item
   emits an open `NativeCurrencyOwnerQuestion` (`Q-FX-01`..`Q-FX-04`).

This module is strictly default-off and KPI-neutral and preserves `HOLD-79-80`,
`HOLD-1110`, `F-5`, and `TEST-02`.
