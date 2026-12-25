- **Questionnaire answers as a scenario file** (#2698): `scripts/run_intake.py propose` writes
  the answers of a questionnaire record, and the values typed over the scenario's own rows,
  into a proposed copy of any scenario file, with a list of each change and the main results
  before and after. Until now the typed values were saved and used by nothing. No committed
  scenario changes, and no result changes.
