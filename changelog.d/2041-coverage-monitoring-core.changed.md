- Coverage is now recorded with Python 3.12's own monitoring instead of a trace function
  (#2041). It records the same lines, and long model runs in the test suite are several times
  faster under it. The 95% floor and the measured packages are unchanged.
