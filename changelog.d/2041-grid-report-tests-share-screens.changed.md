- The tests of the grid report run an identical grid screen once instead of starting a new
  process each time (#2041). `tests/api/test_cashflow_v14.py` is removed: all three of its
  tests, with the same settings and assertions, are in `tests/api/test_risk_haircut.py`.
