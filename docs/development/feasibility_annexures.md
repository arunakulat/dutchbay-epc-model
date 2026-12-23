# Feasibility annexures

`emit_feasibility_annexures` runs optional annexures on a finished pipeline run. It is off by
default, reads the run without changing it, and moves no IRR, DSCR, NPV or covenant figure.
The output is for screening only: `HOLD_UNION` and `release_authorized=False` are on every file.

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
| `trade_finance_core`, `trade_finance_structures`, `trade_finance_assessment`, `trade_finance_postcod` | A synthetic quotation and its terms |
| `trade_finance_annexure`, `trade_finance_extended_emit` | A settings file that names this run's scenario, and the PDF stack (`[report]` extra) |
| `trade_finance_evidence_guard` | Candidate terms and bank quotation files; runs without inputs and lists the open questions |
| `trade_finance_extended` | Nothing; it reports that no authenticated bank evidence is held |
| `hub_height_finance` | `hub_height_finance.enabled: true`, a fixed WACC, an owner-reviewed valuation basis and candidates |
| `held_equity_returns` | Named trials, each a set of scenario overrides |
| `climate_risk_disclosure` | Perimeter, climate scenarios, time horizons and risk drivers |
| `tender_gap_dossier` | The gap register, with an explicit `generated_at` |
| `solar_long_term_trend` | An annual irradiation table covering at least ten consecutive years |
| `feasibility_execution` | A `ProjectCase`, an `EvaluationRequest` and a registered scenario authority |

`feasibility_execution` is refused in every production run today, because no scenario authority is
registered. That boundary is deliberate, and this emitter does not open it.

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
rejects altered, missing or extra ones. The digests are not a signature.

- A selected annexure with missing or invalid inputs, or an empty selection, is an error. All
  annexures are computed before anything is published, so a failure leaves no partial set. A run
  that configures its own bundle path keeps the earlier bundle; at the default path, the pipeline
  clears the earlier files first.
- An annexure its own module declines to compute is recorded as `refused`, with the reason.
