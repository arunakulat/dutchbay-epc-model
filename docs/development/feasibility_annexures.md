# Feasibility annexures

`emit_feasibility_annexures` runs optional annexures on a finished pipeline run. It is off by
default, reads the run without changing it, and moves no IRR, DSCR, NPV or covenant figure.
The output is for screening only. The bundle, every `annexure.json` and every HTML and Markdown
page carry the hold and non-reliance notice and `release_authorized=False`. The trade-finance PDF,
workbook and data files carry their own module's notice instead, not the release statement; the
`annexure.json` beside them has both.

## Turning it on

Select annexures in the run configuration:

```yaml
emit_feasibility_annexures: true
feasibility_annexures:
  annexures: [trade_finance_core, solar_long_term_trend]
```

Declare each annexure's inputs in the **scenario** YAML:

```yaml
feasibility_annexure_inputs:
  solar_long_term_trend:
    evidence_tier: benchmark            # a tier from config/evidence_register.yaml
    source_reference: "PVGIS SARAH-3 annual GHI, downloaded 2026-12-01"
    inputs:
      series_csv: inputs/annual_ghi.csv # relative to the repository root
      year_column: year
      ghi_column: ghi_kwh_m2
      source: PVGIS SARAH-3
```

`tests/fixtures/feasibility_annexures/scenario_inputs.yaml` has a complete synthetic example for
ten annexures. The exact fields are the contracts in `app/reports/feasibility_annexure_inputs.py`.

## Annexures and what they need

| Annexure | Needs |
|---|---|
| `trade_finance_core`, `trade_finance_structures`, `trade_finance_assessment`, `trade_finance_postcod` | A synthetic quotation and its terms; `sized_to` sets its shipment as a share of a cost line |
| `trade_finance_annexure`, `trade_finance_extended_emit` | A settings file, and the PDF stack (`[report]` extra) |
| `feasibility_inputs` | None. Prints the run's list of evidence and reviews still owed, and is refused when the scenario did not ask for one ([`feasibility_inputs.md`](feasibility_inputs.md)) |
| `trade_finance_evidence_guard` | Candidate terms and bank quotation files; runs without inputs and lists the open questions |
| `trade_finance_extended` | Nothing; it reports that no authenticated bank evidence is held |
| `hub_height_finance` | `hub_height_finance.enabled: true`, a fixed WACC, an owner-reviewed valuation basis and candidates |
| `held_equity_returns` | Named trials, each a set of scenario overrides |
| `climate_risk_disclosure` | Perimeter, climate scenarios, time horizons and risk drivers |
| `tender_gap_dossier` | The gap register, with an explicit `generated_at` |
| `solar_long_term_trend` | An annual irradiation table covering at least ten consecutive years |
| `feasibility_execution` | A `ProjectCase`, an `EvaluationRequest` and a registered scenario authority |

Supplied bank quotations come from the run's own questionnaire record (`run_intake.record`), for
any scenario. The record may have been made for the scenario being run or for a new scenario. A supplied quotation replaces the placeholder's terms for its category in every
trade-finance annexure except `trade_finance_extended_emit`, which has only synthetic terms and says
so in its label. Each annexure's label names the source of all three categories: supplied and not
authenticated, not available, or still open. The bundle and the run result record each supplied
file's name and SHA-256, never its folder or its text. A file that has changed or expired is
refused. A settings file that names its own `intake_record` is an error.

Input files must lie inside the repository checkout, which is **public**. Never commit a bank
quotation. For `trade_finance_evidence_guard`, keep the files in the git-ignored directory
`docs/audit/lender-input/private-returns/`.

`feasibility_execution` is refused in every production run today, because no scenario authority is
registered. That boundary is deliberate, and this emitter does not open it.

## Any scenario

The code names no project. Every figure comes from the run's own scenario and its input block. What
a scenario does not support is refused with a reason, for example:

- the trade-finance assessments need `capex.breakdown.<wbs_key>`. A scenario with one total cost,
  or without that line, is refused, and the reason lists the lines it does have;
- the post-COD replay and the extended PDF decline a senior loan with a cash sweep;
- the held-financing returns decline an unresolved balloon or a COD outside January.

## Trade-finance placeholders

`conf/trade_finance_assessment_2060.yaml` and `conf/trade_finance_extended_2060.yaml` name no
scenario and hold no dollar amounts (#2698). The run supplies its own scenario file, or the
settings may add a `scenario` line. The shipment is `shipment_pct_of_line` percent of the cost line
`wbs_key`, after any price-date escalation. The other amounts are percentages of the shipment. The
percentages are placeholders, not bank prices. The only fixed amount is the quotation's flat bank
charge.

## Labels

The evidence tier is what the scenario author declares. It is not checked against the outside
world, and the label on each output says so:

- Tier `assumption` or `placeholder`: `ASSUMED OR SYNTHETIC INPUT`.
- Any annexure that rests on a quotation: `PLACEHOLDER QUOTATION, NOT A BANK OFFER`. These accept
  only the two tiers above.
- Any other tier: `DECLARED INPUT`, `not independently authenticated`.
- No inputs: `NO SCENARIO INPUT SUPPLIED`.

## Output and failure

The bundle is `feasibility_annexures_bundle.json`. The files are in
`feasibility_annexures_bundle_files/<annexure_id>/`, where `annexure.json` holds the inputs, label
and full result. `verify_feasibility_annexures_on_disk(bundle_path)` re-hashes every file and
rejects altered, missing or extra ones, and checks that the bundle describes each annexure as its
own `annexure.json` does. The digests are not a signature.

- A selected annexure with missing or invalid inputs, or an empty selection, is an error. All
  annexures are computed before anything is published. The earlier bundle is moved aside, the
  new one is verified in place, and only then is the earlier one deleted; any failure puts it
  back. At the default path, the pipeline clears the earlier files before emitters run, so only a
  run that configures its own bundle path keeps an earlier bundle.
- The emitter does not replace a `.json` file that is not a feasibility annexures bundle, or a files
  directory that holds anything else. Two runs writing to one path at once are not supported.
- In `held_equity_returns`, a trial that does not change the held-financing returns is an error: its
  overrides are misspelt, equal the scenario's own values, or set terms that are held fixed, such as
  the debt ratio, or that the scenario's returns do not use. Overrides that belong together, such as a capex total and its breakdown, may be
  given together. One that has no effect of its own is listed beside the trial's figures, or is an
  error if the scenario has no such field. A trial whose changed scenario fails the model's own
  validation is an error too.
- An annexure its own module declines to compute for this scenario is recorded as `refused`, with
  the reason, and the other annexures still run.
