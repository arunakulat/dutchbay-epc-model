# Feasibility evidence and reviews (#1991)

A feasibility study of any scenario needs outside evidence and three independent reviews. The run
lists what is there and what is missing. **No answer changes a figure, accepts a wind source, or
makes a study qualified or bankable.**

## Ask for the list

```yaml
feasibility_inputs:
  enabled: true
```

The block is optional. Without it, the list appears only when the run's questionnaire record holds
evidence or a review. The result is `result["feasibility_inputs"]`. To print it as a page, select
the `feasibility_inputs` annexure (see [`feasibility_annexures.md`](feasibility_annexures.md)).

## What it shows

| Part | How it is answered |
|---|---|
| Battery: restoration duty, acceptance limits, equipment data | Real, estimated or placeholder. Asked only when the scenario has a battery, also one that `storage_options.headline_option` carries into the results |
| Wind: site measurements, turbine curve and permission | Real, estimated or placeholder. Asked unless the scenario shows it has no wind turbines: a technology's `type` decides, then whole words of its name |
| Three specialist reviews | Done or not done. There is no placeholder |
| Grid data (`Q-CFADS-03`) | Read from the feeder data list ([`run_intake.md`](run_intake.md)), so nothing is asked twice |
| Cover test for every debt year (`Q-CFADS-01`) | The model checks this run itself. Nobody is asked |
| Permission to rely on the study (`Q-CFADS-04`) | Held by the owner under #1110 |

A real or estimated input is recorded beside the results. The results still use what the row says
under `used_in_results`. To use a measured value in the model, change the scenario's YAML.

## Supply evidence

The questionnaire has a question for each input and review, with a blank file to download. Each file
names the scenario, and gives the source, the date and the evidence with its SHA-256. Turbine curve
data also need the maker's written permission. Keep every file outside this repository. The values
and names stay in the file and are not copied into the results.

## Supply a review

The reviewer fills in and signs the file. It counts only for the exact scenario reviewed:
`scenario_sha256` must equal the one in the list, so a review becomes "not done" when the scenario
changes. An answer that the run applies, such as the debt share, is part of what was reviewed. Adding
the review to the questionnaire record is not. Each review needs a different reviewer and its own signed record. "Done" says that a record
exists, and the outcome can still be "not accepted".

The run refuses a file that is missing, changed, out of date, inside the repository or for another
scenario. Files are matched to their SHA-256 and are not authenticated (#2679).

## Where the text is kept

`config/run_intake/feasibility_inputs.yaml` holds the questions and placeholders. It names no
project. #1991 stays open for the real evidence and the three reviews.
