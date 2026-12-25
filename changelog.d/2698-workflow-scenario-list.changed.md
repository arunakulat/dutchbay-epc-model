- The release and currency workflows read their scenarios from `config/scenario_runs.yaml`
  (#2698). A release packs each scenario's results in its own folder, and the currency check
  runs scenarios of four projects, not one. No result moves.
