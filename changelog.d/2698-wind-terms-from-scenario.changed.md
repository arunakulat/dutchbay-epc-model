- **The wind assessment takes project facts from the scenario** (#2698): the losses, tariff,
  exchange rate, PPA term, site, turbine, count and hub height came from shared files that
  held one project's figures. `scripts/run_wind_analysis_v14.py` now takes `scenario=<file>`
  instead of `location=`, and a missing field is refused by name. A web wind job for a
  scenario without `resource.losses` must give its `losses`. `locations.yaml` is removed.
  These are diagnostic tools: no financial result changes.
