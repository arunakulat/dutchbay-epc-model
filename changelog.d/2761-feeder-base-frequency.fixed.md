- **The 15-turbine feeder placeholder solves at 50 Hz (#2761).** The solver worked at its own
  60 Hz, where the 50 Hz source is dead, so every voltage was zero. The feeder now states its
  frequency, the solver's own setting is put back after every study, and a solve that converges
  with every voltage at zero is refused. At 50 Hz the made-up 1 km connection cannot carry more
  than about 79 MW, so generator v2 uses 0.1 km. Voltages are then 0.955 to 1.004 pu. The energy
  totals and the main financial results do not change. The wiring report now states the voltages
  that were found.
