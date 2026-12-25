- A scenario can name its battery's contract (`revenue.contract_profile`), and the run then
  reports the contract's open terms in `result["bess_contract_terms"]`: each clause, its
  readings, the placeholder in use, and the payment under every reading (#2062). The
  synthetic battery assessment now takes any scenario with one capacity-charge battery,
  including a battery inside a larger plant (#2698 item 17). The run's own results do not
  change.
