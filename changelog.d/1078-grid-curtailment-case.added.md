- What a grid study's curtailment would do to any scenario's results (#1078): with
  `grid_curtailment_case.enabled: true` in its YAML, a scenario also gets its energy,
  revenue, returns, NPV and minimum DSCR before and after the plant's own curtailment, beside
  its normal results, which do not change. Every figure carries a placeholder label until all
  feeder data are supplied, and is never accepted for finance. Energy that the grid operator
  orders held back is paid, so it takes nothing off. The questionnaire asks for the real
  study, its engineering review and the owner's decision.
