- **The statements check no longer fails when the debt reserve is funded at close (#2691).**
  `verify_three_statement_waterfall_tieout` took the opening cash as zero unless the caller gave
  it, so a reserve paid in at close was counted twice in year 1. The three statements were right.
  The check now reads the opening cash from the statements, and refuses a given figure that
  disagrees with them. No model result changes. Tested for every way of funding the reserve on
  four scenarios from three projects.
