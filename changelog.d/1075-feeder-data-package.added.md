- Grid connection data for every scenario (#1075): one YAML package holds the nine items a
  grid study needs, and the questionnaire asks for them one at a time. An item without data
  keeps a labelled placeholder sized to the scenario's plant. `feeder_data.run_study=true`
  solves the study beside the normal results, which do not change and still refuse it. The
  feeder evidence guard no longer accepts a declared "authenticated by utility" flag: it
  checks the file, and waits for the evidence review. A scenario that
  only builds a plant states its size in the new `epc.plant_mw`, which no margin figure uses.
