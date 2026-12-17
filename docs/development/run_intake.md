# Run intake questionnaire (#2541)

The shared ANN-C report run needs a complete joint plan. Until now that plan existed
only as the synthetic test fixture in `tests/analytics/test_ann_c_joint_mc_2249.py`, so
no scenario could drive it. The run intake page gathers every one of those missing
inputs in one questionnaire, next to the scenario choice and the ANN Q&A.

## What the page shows

1. **Scenario.** A dropdown of every scenario in `scenarios/` that has a `project`
   block, with its name, location, latitude and longitude, technology, capacity and
   tariff. "Create a new scenario from scratch" opens the scenario input form
   (`analytics/scenario_form.py`) in the page; build it with
   `scripts/scenario_form.py build`, save it in `scenarios/` and pick it.
2. **ANN Q&A.** The owner evidence questions of
   `analytics/ann_c_evidence_submission_guard.py` for every ANN-C evidence gate the
   selected scenario has not authenticated (RT-02, RT-03, RT-04, RT-06). Each question
   takes a note and an optional evidence path and SHA-256.
3. **Missing inputs questionnaire.** The 54 inputs in
   `config/run_intake/catalog.yaml`, grouped as Monte Carlo rate bounds, group cash and
   discounting, import VAT bridge, accounting stress, replaced headline amounts, price
   escalation, cost risk allowance and the fourteen cost-package registers. Every input
   says what it asks, what the model calculates with it and when a changed value takes
   effect. For each one the person keeps the synthetic value, takes the selected
   scenario's value (where the catalog names a `scenario_source`), or enters their own.

The page is one self-contained HTML file: no server and no network. It downloads a
submission JSON.

## Commands

```bash
python scripts/run_intake.py render --out intake.html --selected dutchbay_lendercase_2025Q4.yaml
python scripts/run_intake.py build run_intake.submission.json --out run_intake.record.json
```

`build` checks every answer against its kind and bounds, checks each "scenario value"
against the named scenario file, and writes a hashed intake record (never
finance-eligible). `analytics.run_intake.apply_intake_to_plan(plan, record)` returns the
joint plan with the answers applied; an all-synthetic record returns the fixture plan
unchanged.

## When an answer takes effect

| `applies` | Inputs | Meaning |
|---|---|---|
| `now` | the 9 Monte Carlo bounds, project and equity discount rates, VAT recovery FX, VAT bridge rate, estimate class, and the 12 accounting stress terms | Applied to the run today. A changed plan still passes the joint execution's own checks, and the lifecycle report's notes state the stress terms it used. Stress answers must still book: rates between 0 and 1, positive LKR amounts, a revision year from 2032 to 2050 and a note EIR above its coupon. |
| `with_registers` | group cash years, VAT bridge dates, escalation, contingency method, uncertainty and confidence, replaced headline amounts, the cost-package registers | The synthetic packages' amounts, dates and funding lines are built around the synthetic value, so a different value would fail the joint execution's reconciliation. The answer is recorded and applies once real registers replace the synthetic packages. |

The accounting tax rate is not a question. The ANN-C books, the stress schedules, the
impairment case and the tax feedback all use the scenario YAML's
`tax.corporate_tax_rate` (30% in the lender case, the Sri Lanka standard corporate rate);
a stress that states another rate is refused.

`apply_intake_to_plan` refuses a record that holds a changed `with_registers` answer and names those answers, rather than running a plan that
would fail deep in the joint execution or quietly dropping the answer.

## Every pipeline run

Every `run_full_pipeline_v14.py` run checks the intake and reports it under
`result["run_intake"]`. With no record (`run_intake.record` null, the default) the
status is `not_submitted`, with the commands to fill the questionnaire in, and a
warning is logged. `run_intake.required=true` refuses a run without a record. A
record must be intact for the current catalog, name the scenario being run (unless
it was made for a new scenario), and every `from_scenario` answer must still match
that scenario. The run reports the record and never applies it: the lender case
does not consume the synthetic ANN-C plan, so `applied` and `finance_eligible` stay
false. EPC-only scenarios are checked too, but their margin result does not carry
the report.

```bash
python run_full_pipeline_v14.py config=scenarios/dutchbay_lendercase_2025Q4.yaml \
    run_intake.record=/abs/path/record.json run_intake.required=true
```

## Not wired yet

- Reading real cost registers named in the questionnaire.
