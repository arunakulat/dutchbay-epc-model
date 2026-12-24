- **DSRA top-up and release terms are scenario inputs (#1399 Part B).** `dsra.top_up_years`
  limits each year's top-up of the cash reserve to an even share of the requirement.
  `dsra.release` returns spare reserve cash to equity as the requirement falls, or holds it
  until the year after the last scheduled debt service (`after_final_service`). Both are off
  by default: a scenario without them, or with the default values, gives the same result as
  before. They move the timing of equity cash only, so project IRR, project NPV and DSCR are
  untouched. A letter-of-credit reserve, a cash-sweep balloon and the held-financing Monte
  Carlo refuse them. The report and the scenario form show them. `VERSION` 15.39.1.
