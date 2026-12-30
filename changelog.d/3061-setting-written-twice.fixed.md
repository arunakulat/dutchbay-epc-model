- **A setting written twice in a scenario is refused** (#3061) — a key repeated anywhere in a
  scenario file used to replace the first one without a message: a second, empty
  `risk_adjustment:` block lifted the lender case's project IRR from -0.61% to +0.48%. It
  is now refused with the file, the key and both lines, by every command that calculates a
  result from a scenario or a what-if case except the PySAM cross-check, whose published record is tied to its
  exact code. Two spellings of one setting are refused too: a section in other capitals, and
  a loan's gearing, tenor, draw schedule or interest rate under two names (`usd_nominal`
  beside `usd_nominal_pct`).
- **One plant figure under two names is refused when the two differ** (#3061) — the total
  cost (`capex.usd_total` beside `finance.capex_usd`), the capacity, the capacity factor, the
  operating cost and the other figures the cash flow reads under more than one name. Half the
  cost under the second name lifted the lender case's project IRR from -0.61% to +6.36%.
  A tariff in rupees beside one in dollars is refused as well.
- An override may use another name than the scenario does (`finance.capex_usd` over
  `capex.usd_total`). It replaces the scenario's figure, as before, where the engine reads
  its name first. Where the engine read the scenario's name first, the override was ignored
  without a message; it is now refused.
- The check that stops the upfront fee being charged twice also finds `CAPEX` in capitals, and
  `capex.derive_from_breakdown` must be `true` or `false`; the text `"false"` counted as true.
- No committed scenario's result changes. VERSION 16.2.0 -> 16.2.1.
