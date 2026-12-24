- **The wind assessment takes project facts from the scenario** (#2698): the losses, tariff,
  exchange rate, PPA term, site, turbine, count and hub height came from shared files that
  held one project's figures. `scripts/run_wind_analysis_v14.py` now takes `scenario=<file>`
  instead of `location=`, and a missing field is refused by name. A web wind job for a
  scenario without `resource.losses` must give its `losses`. `locations.yaml` is removed.
  A figure under a key that is not a known loss is refused instead of left out.
  **Effect:** no committed scenario run changes. A web wind job passes this energy to the
  finance run, so its results do change where the scenario states its own losses. For the lender
  case with one fixed wind distribution, project IRR goes from -1.91% to -2.29%, equity IRR from
  -36.8% to -40.3% and project NPV from USD -101.5 million to -103.8 million. A job that is given
  the former shared losses reports the former figures.
  `VERSION` 15.39.2.
