- **An amount or rate that cannot be read, or cannot be true, stops the run** (#3061) — these
  used to run without a message, and most of them improved the result:
  - a loss, levy, fee or haircut that is negative, above 100% or not a number. A curtailment of
    -5 took the lender case's project IRR from -0.61% to +27.56%, and an unreadable haircut or
    O&M escalation counted as zero. An escalation may still be negative, down to -50% a year;
  - a technology block with a negative or unreadable capacity or capacity factor, which a larger
    block could hide;
  - battery cycles that are not a positive number. More cycles than fit in a year at the
    battery's duration give a warning;
  - an equity investment, terminal value or withholding rate written as text or out of range;
  - `wacc.drives_discount_rate` written as anything but `true` or `false`: the text `"false"`
    counted as true.
- No committed scenario's result changes. VERSION 16.2.2 -> 16.2.3.
