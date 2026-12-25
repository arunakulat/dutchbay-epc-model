- A construction-only run now writes a short report, `epc_margin_report.html`, beside its
  `summary.json` (#2698). It shows the margin, the cash the contractor must fund, and what a
  cost overrun does. Every scenario with an `epc` block now reports the overrun that removes
  its margin, and the margin at each overrun it lists in `epc.cost_overrun_cases`; the lender
  report's margin section shows the same table. The committed construction-only scenario
  loses its $6.0M margin at a 12.5% overrun. No existing figure changes.
