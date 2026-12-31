- **Stricter checks on scenario paths** (#3061): a scenario submitted to the web service may only
  name files in the scenario folders listed in `config/defaults.yaml` and the files that committed
  scenarios name, and error texts about such files are shorter. A wind job takes its dates as
  year-month-day only, and names both of its output files alike. An output place may have
  any name in the `outputs` folder, and a hydro screening may describe its source in words.
  Committed scenarios and their results are unchanged.
