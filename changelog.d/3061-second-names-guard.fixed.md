- **The remaining settings with two names are refused when the two differ** (#3061): a whole
  loan or equity section under two names (`Financing_Terms` beside `financing` or `debt`,
  `equity_distribution` beside `equity`), the equity amount, the depreciable amount and the
  capital allowance multiple, a technology's capacity factor and operating cost, a simulation's
  number of runs, its drivers and their limits (`low` beside `min`), and a cost of debt that
  is not the base rate plus the margin beside it. The same holds for names that only a side
  calculation reads: the exchange rate of the sensitivity runs, the site air density, the
  voltage and rating at the grid connection, and three settings of the hybrid grid study.
  The second figure used to be ignored without a message.
- A new check in the test suite finds every place in the code that tries several names. Each is
  in a table that refuses two values or is explained in `config/setting_name_readers.yaml`.
- The names in the tables are written out a second time for the tests, so a name that disappears
  from a table fails them. An override of the capital asset pricing inputs that gives debt to
  equity where the scenario gives the gearing, or the reverse, is refused, not converted.
- The scenario form's example for the plant rating at the grid connection now agrees with the
  rating that its other examples give for each technology.
- A simulation refuses, before its first trial, a scenario or a drawn setting that gives one
  setting two values under any of these names, and no longer points to the stand-in results.
- A run is about 5% faster than in 16.2.1, because looking up a setting under all its names no
  longer reads the whole section each time.
- A sensitivity request over the web may name 10 variables instead of 20; the standard set
  has 7.
- No committed scenario's result changes. VERSION 16.2.1 -> 16.2.2.
