- Debt sizing with quarterly sculpting is several times faster, with the same results
  (#2041). The solver tries many gearings, and each trial used to rebuild a monthly split of
  the same annual rows. It now builds that split once per solve. No figure changes on any
  scenario.
