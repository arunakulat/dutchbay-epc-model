- `tests/lint/test_no_site_literals_in_model_code.py` now reads every tracked text file, not
  only Python (#2698): settings, templates, workflows, shell scripts and data. It also
  refuses a file named after a project, a committed scenario's own tariff, capacity, capacity
  factor, exchange rate, capex or opex used outside that scenario, and a scenario that points
  to another scenario's file. The ties that already exist are listed in
  `tests/lint/site_literals_baseline.json` with the item that removes each. The list can
  only shrink. No model code or figure changes.
- Added the lesson that a construction-only scenario is another kind of scenario, not a
  failed one, to the LESSON-01 register.
