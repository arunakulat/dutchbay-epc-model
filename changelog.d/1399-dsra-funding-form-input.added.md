- The DSRA funding form is a scenario input, and the DSRA basis label comes from the
  scenario's evidence register (#1399 Part B, slice 1; owner re-scope 2026-12-10 recorded on
  #2295). Labels only: no committed scenario's figures move.
  - `Financing_Terms.dsra.funding_form` takes `build_from_cfads` (the default) or
    `cash_at_close`. The older `dsra.fund_at_close` flag still works; a scenario that sets
    both must make them agree. `letter_of_credit` is recognised and refused by name until it
    is modelled.
  - `debt_result["funding"]` adds `dsra_funding_form`, `dsra_funding_form_source` and
    `dsra_target_basis_source`.
  - `dsra_target_basis` and `equity_summary.min_reserve_months_basis` are read from
    `evidence_register.entries.debt_terms`: `term_sheet_evidenced` only for a `contracted`
    entry that cites an `evidence_ref`, `<tier>_no_term_sheet` for any other tier of the
    taxonomy, and `assumption_no_term_sheet` when there is no entry. A malformed register
    or entry, a tier outside the taxonomy, `measured`, and a `contracted` entry with no
    `evidence_ref` are refused naming the path.
  - `dsra` must be a mapping, and `dsra.fund_at_close` must be true or false (a bool, 0/1
    or a yes/no word). Null or other values are refused instead of being read as false.
