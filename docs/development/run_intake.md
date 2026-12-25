# Run intake questionnaire (#2541)

The shared ANN-C report run needs a complete joint plan. Until now that plan existed
only as the synthetic test fixture in `tests/analytics/test_ann_c_joint_mc_2249.py`, so
no scenario could drive it. The run intake page gathers every one of those missing
inputs in one questionnaire, next to the scenario choice and the ANN Q&A.

## What the page shows

1. **Scenario (full YAML).** A dropdown of every scenario in `scenarios/` that has a
   `project` block, plus the #924 composition bundle at
   `config/run_intake/bundles/dutchbay_blue_whale_integrated_wind_bess_2026.yaml`
   (DutchBay lendercase, Blue Whale wind, and Blue Whale solar+BESS members). Selecting
   one shows the full YAML text broken down by top-level key, paginated for long sections, plus
   an optional quick digest. Bundle entries list shared-infrastructure emitters (joint SPV,
   shared BESS). Scenarios without `resource.era5` coordinates still show the site-coordinates
   panel below. "Create a new scenario from scratch" opens the scenario input form
   (`analytics/scenario_form.py`) in the page; build it with
   `scripts/scenario_form.py build`, save it in `scenarios/` and pick it.
2. **ANN Q&A.** The owner evidence questions of
   `analytics/ann_c_evidence_submission_guard.py` for every ANN-C evidence gate the
   selected scenario has not authenticated (RT-02, RT-03, RT-04, RT-06). Each block
   spells out the gate subject, the GitHub work item (`#2226` and peers), what
   `ANN-C-RT-*-EVIDENCE` records, and the evidence sought. Each question takes a note
   and an optional evidence path and SHA-256.
3. **Site coordinates.** When the scenario has wind or solar but no
   `resource.era5.latitude` / `resource.era5.longitude` (for example Blue Whale Wind
   Lot 5B), the page asks for decimal-degree coordinates; they are stored as
   `site_coordinates` on the submission and merged at run time.
4. **Missing inputs questionnaire.** The 72 inputs in
   `config/run_intake/catalog.yaml`, grouped as Monte Carlo rate bounds, group cash and
   discounting, import VAT bridge, accounting stress, replaced headline amounts, price
   escalation, cost risk allowance, the fourteen cost-package registers, **ERA5 wind shear
   and reference window (GEO / ARCH-01)**, the seven report emitter inputs (RG-01 to
   RG-07) and the three trade-finance bank quotations. Every input
   says what it asks, what the model calculates with it and when a changed value takes
   effect. For each one the person keeps the synthetic value, takes the selected
   scenario's value (where the catalog names a `scenario_source`), or enters their own.

The page is a **guided wizard** (Back / Continue through scenario YAML, evidence
questions, and input sections). Run the intake assistant for the best experience
(plain-language RT-02 checklists and in-browser scenario cleanup):

```bash
# Use the governed Python 3.12 venv (or the wrapper script):
"$DUTCHBAY_VENV/bin/python" scripts/run_intake.py serve \
  --selected dutchbay_blue_whale_integrated_wind_bess_2026.yaml

# Or:
bash scripts/serve_run_intake.sh --selected dutchbay_blue_whale_integrated_wind_bess_2026.yaml
```

`render` still writes a single HTML file; use `serve` when you want confirm-button
scenario removal without hand-editing JSON.

## Commands

```bash
"$DUTCHBAY_VENV/bin/python" scripts/run_intake.py render --out intake.html --selected dutchbay_lendercase_2025Q4.yaml
"$DUTCHBAY_VENV/bin/python" scripts/run_intake.py render --out intake.html --selected dutchbay_blue_whale_integrated_wind_bess_2026.yaml
```

On the last wizard step, **Finish (save)** downloads the submission and (when using
`serve`) writes `run_intake.submission.json` and `run_intake.record.json` plus
timestamped copies under the untracked `outputs/run_intake/` directory.

Manual build:

```bash
"$DUTCHBAY_VENV/bin/python" scripts/run_intake.py build \
  outputs/run_intake/run_intake.submission.json --out outputs/run_intake/run_intake.record.json
```

Housekeeping (after downloading `scenario_deletion.request.json` from the page):

```bash
"$DUTCHBAY_VENV/bin/python" scripts/scenario_lifecycle.py plan --request scenario_deletion.request.json --out plan.json
"$DUTCHBAY_VENV/bin/python" scripts/scenario_lifecycle.py apply --plan plan.json --approve DELETE-xxxxxxxx
```

`build` checks every answer against its kind and bounds, checks each "scenario value"
against the named scenario file, and writes a hashed intake record (never
finance-eligible). `analytics.run_intake.apply_intake_to_plan(plan, record)` returns the
joint plan with the answers applied; an all-synthetic record returns the fixture plan
unchanged.

## Putting the answers into a scenario file

A run that is given the record uses its answers on a copy in memory. The scenario file stays
as it is. To get the same answers as a file, for any scenario:

```bash
"$DUTCHBAY_VENV/bin/python" scripts/run_intake.py propose \
  outputs/run_intake/run_intake.record.json --out-dir /a/folder/outside/this/repository
```

It writes two files and changes nothing in the repository:

- `<scenario>.proposed.yaml`: the scenario with the new values in place. Comments and order
  are kept.
- `<scenario>.changes.md`: each value now and proposed, the main results now and proposed,
  and what to check before it is accepted.

Two kinds of value go in: the answers that a run would use, and the values typed over the
scenario's own rows on the page. **A run does not use the typed values.** This command is the
only thing that does. For a combined scenario they go to the member file that each row names.

It stops, and writes nothing, when:

- the scenario file has changed since the questionnaire was saved, or the record is from
  before this check existed. Save the questionnaire again;
- a typed value is empty, is the wrong kind, or replaces a figure that the model calculates;
- a term is both answered in its question and typed over its row;
- the model accepts the present scenario and refuses the proposed one;
- a file of the same name is already in the folder, or the folder is in this repository.

The proposed file never claims evidence. A changed loan or power purchase term is a
placeholder, and documents stay in the record, because a scenario file cannot claim them. The
list names every evidence register entry that still describes an old value.

A proposal is not a decision. Putting it into `scenarios/` is the owner's, in its own pull
request, with the change in results and a new `VERSION`. For a combined scenario, the record
does not show whether a member file changed after the page was filled in; the list says so.

## When an answer takes effect

| `applies` | Inputs | Meaning |
|---|---|---|
| `now` | the 9 Monte Carlo bounds, project and equity discount rates, VAT recovery FX, VAT bridge rate, estimate class, and the 12 accounting stress terms | Applied to the run today. A changed plan still passes the joint execution's own checks, and the lifecycle report's notes state the stress terms it used. Stress answers must still book: rates between 0 and 1, positive LKR amounts, a revision year from 2032 to 2050 and a note EIR above its coupon. |
| `with_registers` | group cash years, VAT bridge dates, escalation, contingency method, uncertainty and confidence, replaced headline amounts, the cost-package registers | Registers: see "Cost package registers" below. For the others, the synthetic packages' amounts, dates and funding lines are built around the synthetic value, so a different value would fail the joint execution's reconciliation. The answer is recorded and applies once real registers replace the synthetic packages. |
| `emitter_gate` | the seven report emitter inputs: interaction grid drivers, technology comparison scenarios, grid study block, and the project accounting, risk-constrained debt, joint SPV and shared BESS requests | Recorded only, as a file path and SHA-256. The questionnaire never switches an emitter on and never changes the shared run, so a named file does not hold the run back (`summary.emitter_inputs_named`). Put the file into the run config to run that emitter; until then the run reports it as not run. |
| `scenario_physical` | the eight ERA5 wind shear and reference-window inputs (`wind_era5.*`) | A **provided** answer is merged into `resource.era5` on the scenario copy the finance pipeline runs (`apply_intake_to_scenario`). Synthetic leaves the scenario YAML (and `wind_resource/config/era5_config.yaml` shear fallbacks) unchanged. Reported under `result["run_intake"]["scenario_physical_applied"]`. |
| `trade_finance` | the three bank quotations: confirming bank, letter of credit terms, procurement security | Used by the trade-finance assessment when it is given the record, and by no other result. See below. |
| `lender_documents` | the signed power purchase agreement and the lender term sheet | Shown as the evidence beside the terms. See [`lender_terms.md`](lender_terms.md). |
| `bess_contract` | the open terms of a battery's contract, asked only for a scenario that names one | Shown beside the term. The placeholder reading stays in use. See [`bess_contract_terms.md`](bess_contract_terms.md). |
| `grid_finance` | the grid study, the engineer's review of it, and the owner's decision to use it | Listed with the results as supplied, not accepted. See "What a grid study's curtailment would do to the results" below. |
| `accounting_determination` | the 12 accounting and tax decisions of #2052 | Listed for each legal entity as signed or as a placeholder. No figure changes. See [`accounting_determinations.md`](accounting_determinations.md). |
| `feasibility_input` and `feasibility_review` | the outside evidence and the three reviews of #1991 | An input is listed as real, estimated or placeholder, and a review as done or not done. No figure changes. See [`feasibility_inputs.md`](feasibility_inputs.md). |
| `scenario_finance` | the tariff and the loan terms that the finance run reads (`lender_terms.*`) | A **provided** answer replaces the scenario's value on the copy that the finance pipeline runs (`apply_intake_to_scenario`). An open question keeps the scenario's value and its label. An answer the debt engine would not read is refused. |
| `recorded_term` | the loan and power purchase terms the model cannot use yet | Recorded in the run's copy of the scenario and listed in the report as used by no result. |

## Questions that ask for a document

Some answers are a document and the terms it states. The catalog marks them
`kind: document`, and `analytics/evidence_document.py` holds the shared rules, so later
questions can reuse them. The person has three choices:

| Answer | Label on the result |
|---|---|
| The document: issuer, date, validity, file path, SHA-256 and each term | "Supplied document, not authenticated" |
| Not available | "PLACEHOLDER: document not available" |
| Not answered yet | "PLACEHOLDER: question still open" |

Building the record checks that the answer is complete. Using the record also reads the
file. A document that is incomplete, expired, dated after the run, unreadable, inside this
repository, or different from its SHA-256 is refused, and the placeholder does not replace
it. A matching SHA-256 shows only that the file has not changed, so it never authenticates
the document (#2679).

The first use is the trade-finance assessment (#2060). Its config may name a record:

```yaml
intake_record: /absolute/path/run_intake.record.json
```

The record holds quoted terms and file paths. Keep it in `outputs/run_intake/`, which git
ignores, or outside the repository, and use a private copy of
`conf/trade_finance_assessment_2060.yaml`. The record must have been made for the scenario
that the config names. Each quotation supplies only its own terms, and the synthetic quote
supplies the rest. Payment at shipment is the only payment timing supported: a letter of
credit that pays later must not be entered as a later shipment.

The report shows the source of all three quotations, and the day they were checked, with
its results. With at least one supplied quotation, the back-to-back option is not run: no
quotation covers its two bank charges or its margin, so it would stand still while the
quoted options move. The funded credit's LC fees follow the quotations, and its loan is
marked synthetic. Exchange rates and the stress ranges are always synthetic. No result here
changes a project KPI or covenant.

The pipeline does not yet pass `run_intake.record` to the assessment by itself.

## Accounting tax rate

The accounting tax rate is not a question. The ANN-C books, the stress schedules, the
impairment case and the tax feedback all use the scenario YAML's
`tax.corporate_tax_rate` (30% in the lender case, the Sri Lanka standard corporate rate);
a stress that states another rate is refused.

`apply_intake_to_plan` refuses a record that holds a changed `with_registers` answer and names those answers, rather than running a plan that
would fail deep in the joint execution or quietly dropping the answer.

### Cost package registers

Any scenario can use supplied cost registers (#2226), through
`analytics/cost_package_registers.py`:

1. On the questionnaire page, download the blank register under the question. The blanks
   are in `config/run_intake/cost_package_templates/`. Fill it in and keep it outside this
   repository.
2. The register names the scenario, the owner whose share counts, the last day its prices
   hold, and the scenario cost lines it takes the place of, with the US dollars replaced.
3. Run with the record and `cost_packages.use_registers=true`.

`result["cost_packages"]` then lists all 15 packages as `supplied`, `held` or `synthetic
placeholder`, the lines replaced, and the main results before and after. The run's own
results do not change, and every repriced figure is `finance_eligible: false` until the
owner approves the exact repriced schedule. Without the setting, no register is opened and
a named one is listed as held.

`config/run_intake/cost_packages.yaml` maps the 14 questions to the 15 packages. Package 14
(escalation, contingency and uncertainty) has no register, because the `risk` and
`mc_bounds` questions ask for it. Registers for packages 7, 12, 13 and 15 are checked and
listed as held, each with its reason.

A register is refused, with its package named, when it is incomplete, has expired, has
changed since the answer, is for another scenario, counts a cost that another register
counts, or replaces more than the scenario line holds. A duty-paid price (DDP) already
includes import charges, and a delivered price (CPT, CIP, CFR, CIF, DAP, DPU or DDP) already
includes transport. A separate register for either is refused beside it, unless the delivered
line names the other line's `line_id` in its `exclusions`. A register is also refused when its prices
are from another year than the scenario's stated price year, when it includes import
charges that the scenario adds itself (`taxes_indirect`), or when it is in a currency other
than US dollars or Sri Lankan rupees. A matching SHA-256 shows only that the file is the one
named. It does not show that the prices are genuine.

Two limits: a scenario that states no price year for its costs gets no check on the year of a
price, and a construction-only scenario (an `epc` block and no operating project) has no
`cost_packages` block in its result, because it takes its own route through the run.

### The 15 cost packages of any scenario

Every run also reports `result["cost_package_statement"]`
(`analytics/cost_package_statement.py`): all 15 packages with the amount that the scenario
itself holds for each. It needs no questionnaire and no setting, and it changes no result.
The amounts are labelled `synthetic placeholder` until a register is supplied.

- A cost line that belongs to one package is stated for it. The list of which line belongs
  where is `scenario_lines` in `config/run_intake/cost_packages.yaml`. It is the same for
  every scenario and names no project. A new cost line is added there.
- A line that covers several packages is listed once under `shared`, with their numbers.
  It is never divided, because the scenario does not say how.
- A cost that the scenario gives only as a total, that no package covers, or whose line is
  not in the list is under `not_in_a_package`, with the reason.
- Together they equal the scenario's own capital cost and yearly running cost, or the
  statement is refused. Import charges and escalation, which the model adds itself, are
  shown apart (`added_by_the_model_usd`), and `financed_capital_cost_usd` is the total with
  them.
- A battery that the scenario carries into its own results is counted. A plant without
  turbines or without a battery is told so in the packages that need them.

The shared ANN-C run (`emit_ann_c_joint`) is still an engineering check on its own example.
It assumes one dollar loan drawn in two equal parts and one capital cost figure, at the
example's exchange rate. In a run of any other scenario, its result has
`covers_this_scenario: false` and a note that says so.

### Grid connection data

The `feeder_data` questions (#1075) ask for the nine items that a grid study needs: layout,
line, transformer, grid strength, generation and load over time, export limit, operator
orders, reactive control and equipment models. They are the same for every scenario.

1. On the questionnaire page, download the blank file under a question. Fill in every value,
   its status (`real`, `engineer_prepared`, `estimated` or `placeholder`), and who supplied
   it, with its custody and usage permission. `real` and `engineer_prepared` also need the
   source document. A long series can sit in its own file (`values_file` in place of
   `values`, with `path` and `sha256`).
2. Keep these files outside this repository. One file may hold several items, and it names
   the scenarios that it describes.
3. Run with the record. `feeder_data.run_study=true` also solves the grid study.
   `feeder_data.package` and `feeder_data.package_sha256` name a file without the
   questionnaire.

`result["feeder_data"]` lists every item with its status, source, units, and for a
placeholder where each value came from. Items can arrive one at a time. Every other item
uses the placeholder in `config/run_intake/feeder_items.yaml`, which takes the scenario's own
facts first and sizes the rest to its plant. A long series is shown as its number of steps,
total and largest value.

The package is classed `placeholder` while any item is an estimate or a placeholder. A
package is refused by name when a value is missing or out of range, when it does not fit the
plant or another item, or when a file does not match its SHA-256. The code never fills in a
value.

The study never changes the run's own results, and the main results refuse it. That stays so
when every item is real, because a stated status and a matching SHA-256 do not show that the
utility accepted the data. The reviewed package of `analytics/grid/qsts_evidence.py` is still
the only way in.

The plant's size comes from `project.capacity_mw`. A scenario that only builds the plant (an
`epc` block and no operating project) states it in `epc.plant_mw`, and gets the same report
beside its margin.

Limits: the voltages and the line loading are for the plant's output before the export limit
and before any ordered reduction. The study models one source, one line, one transformer and one plant. It holds the
stated power factor, whatever the control mode. A utility's full network model needs the
reviewed package instead.

### What a grid study's curtailment would do to the results

Any scenario can ask for this (#1078). It is off unless the scenario's own YAML says:

```yaml
grid_curtailment_case:
  enabled: true
```

The run then solves the grid study of the feeder data above, and evaluates the scenario
twice: as it is, and with the plant's own curtailment taken off its energy.
`result["feeder_data"]["finance_case"]` shows energy, revenue, project return, equity return,
project NPV and minimum DSCR before and after, and the change. Every figure carries its label:
"PLACEHOLDER grid study: not evidence, not for a lender" while any feeder item is a
placeholder, and "Supplied grid data, not accepted: not for a lender" when none is. The run's
own results never change.

- **Energy that the operator ordered the plant not to export** is paid as deemed energy. It is
  reported and takes nothing off the results.
- **No effect** is reported as exactly zero. The placeholder's export limit is the plant's own
  size, unless the scenario states `grid.export_cap_mw`, so a plain placeholder curtails
  nothing.
- **The placeholder is sized to the plant in the scenario.** The frozen 15-turbine placeholder
  package is not used here.
- **Debt is sized again** for each set of results. With less energy the debt can be smaller, so
  the minimum DSCR does not always fall.
- A scenario whose results hold no generated energy, such as a battery paid for capacity or a
  contract that only builds the plant, gets `applies: false` and the reason.
- **A battery that is paid for the energy it sells** keeps the same income before and after. An
  export limit could cut those sales, and the case says that it does not cover that loss.
- A study that did not run, or has no solution at some time step, stops the run with an error.

The `grid_finance` questions ask for the three documents that a real result needs: the grid
study, the engineer's review of it, and the owner's decision to use it. A supplied document is
listed as supplied, not accepted, and changes no figure. A real study enters the main results
only through the reviewed package of `analytics/grid/qsts_evidence.py` (#1075, #1076).

Limits: the study's share of lost energy is applied to every year, although a placeholder study
covers one made-up day at full output, and no energy is counted as saved by a battery.

### The synthetic joint plan

The RW2-10 real register producer lane (#2614) implements Stages 3 and 4
(`analytics/contracts/ann_c_real_register_producer.py`,
`analytics/contracts/ann_c_joint_pipeline.py`, and
`analytics/run_intake.py:apply_intake_to_plan`) behind the fail-closed lane config; see
[ann_c_real_register_lane.md](ann_c_real_register_lane.md). Until
`config/ann_c/real_register_lane.yaml` enables `admission_enabled` and
`bytes_admission_enabled` under owner workflow, `apply_intake_to_plan` refuses named
register answers (`IntakeNotWiredError`) and repository policy keeps register answers
synthetic.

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

## Joint ANN-C run from the pipeline

`emit_ann_c_joint` (off by default, and not run by `emit_all` unless a plan and a
directory are given) runs the shared ANN-C joint execution once from
`run_full_pipeline_v14.py` and writes the joint report, the lifecycle report and
the shared-run receipt into a new private directory. A submitted intake record is
applied to the plan first, so wired answers (MC bounds, discount rates, VAT FX,
bridge rate, estimate class) take effect; an answer that is not wired refuses the
run. The receipt is then verified with `scripts/ann_c_run_identity_consumer.py`
and the result lands under `result["ann_c_joint"]`. Output is synthetic only and
never finance eligible.

```bash
python run_full_pipeline_v14.py config=scenarios/example_a.yaml \
    emit_ann_c_joint=true \
    ann_c_joint.plan=tests.analytics.test_ann_c_joint_mc_2249:case \
    ann_c_joint.directory=/abs/new/dir
```

`ann_c_joint.plan` must name a `module:function` under `tests.` or `analytics.`
that returns `(config, plan)`. The directory must be absolute, must not exist yet
and must sit outside the run's export directory.

## Not enabled in committed config

- Enabling `admission_enabled: true` / `bytes_admission_enabled: true` in `config/ann_c/real_register_lane.yaml` for real cost registers remains gated on owner workflow (`#2614`).
