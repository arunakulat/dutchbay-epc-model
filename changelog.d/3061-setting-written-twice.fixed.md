- **A setting written twice in a scenario is refused** (#3061) — a key repeated anywhere in a
  scenario file used to replace the first one without a message: a second, empty
  `risk_adjustment:` block lifted the lender case's project IRR from -0.61% to +0.48%. It
  is now refused with the file, the key and both lines, by every command that reads a
  scenario except the PySAM cross-check, whose published record is tied to its exact code.
  Two spellings of one setting are refused too: a section in other capitals, and a loan's
  gearing, tenor, draw schedule or interest rate under two names (`usd_nominal` beside
  `usd_nominal_pct`).
- The check that stops the upfront fee being charged twice also finds `CAPEX` in capitals, and
  `capex.derive_from_breakdown` must be `true` or `false`; the text `"false"` counted as true.
- No committed scenario's result changes. VERSION 16.2.0 -> 16.2.1.
