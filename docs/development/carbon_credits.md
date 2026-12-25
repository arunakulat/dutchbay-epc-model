# Carbon credits as an opt-in module (#1428)

Any scenario can show what carbon credits might earn. The module is off unless the scenario
switches it on, and it can be switched on only where credits are known to be available.
**It changes no main result.** Carbon revenue is in no IRR, NPV, DSCR, covenant or KPI.

## Where it can be switched on

`conf/jurisdiction_carbon_credits.yaml` says for each jurisdiction whether carbon credits are
`available`, `not_available` or `unconfirmed`, with the official source and the date it was
checked. The key is the code that `project.jurisdiction` selects through
`conf/jurisdiction_scenario_bindings.yaml`.

A run is refused before anything is computed if the jurisdiction is missing, unknown,
`unconfirmed` or `not_available`. To add or change an entry, open and read an official source
and give it its own reviewed pull request. Sri Lanka is `unconfirmed` today.

## Switch it on

```yaml
carbon_credits:
  enabled: true
  evidence_status: placeholder      # or estimate, documented, or one status for each input
  sources: Study name, reference, date   # needed for estimate and documented
  registry_name: Example Registry
  methodology_id: EX-GRID-RENEWABLE
  methodology_version: example-1.0
  crediting_years: 10
  gross_eligible_tco2e_per_year: 50000.0
  deduction_pct: 10.0
  rejection_rate_pct: 5.0
  issuance_delay_years: 1
  price_usd_per_tco2e: 8.0
  issuance_cost_usd_per_tco2e: 1.5
  tax_rate_pct: 30.0
  revenue_share_pct: 5.0
```

The values above are made up. Every input is needed: none has a default, not even zero. The
scenario form offers the same inputs, and leaves them out until they are given a status.

`crediting_years` may not be longer than the project life. The life is the one that the main
results use, whichever field states it. If the scenario states none, the run is refused.

The module does not check that the plant earns credits. A battery on its own may switch it on,
because the tonnes are the scenario's own input. A scenario that only builds a plant may not.

A scenario may also name a document for each evidence question:

```yaml
  evidence:
    legal_revenue_right: {reference: Letter of 1 June 2026, sha256: <64 lowercase characters>}
```

## What the run shows

`result["carbon_credits"]` holds:

| Key | Meaning |
|---|---|
| `jurisdiction` | The register's entry, with its source and date |
| `inputs` | Each input's value, evidence status and source |
| `uses_placeholders`, `placeholder_inputs` | Whether placeholders are used, and which |
| `open_evidence` | Which of the three evidence questions are open, and why |
| `years`, `totals` | Estimated, issued and sold units, and the money from sold ones, in US dollars |

All three evidence questions stay open even when documents are named. Accepting one is the
owner's decision, outside the scenario (#2679). The schedule is in
`finance/carbon_credits_v14.py` and the evidence questions in `finance/carbon_trigger_guard.py`
([guard](carbon_trigger_guard.md)).
