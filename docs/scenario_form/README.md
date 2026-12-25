# Scenario input form (#2295 slice 5)

An HTML form for entering scenario YAML inputs, including the held lender terms of
#1399, #1400 and #1075. You choose the country and the technology first. Each input then
shows what it means, where the value usually comes from, a synthetic example and an
editable value, and you mark each value's evidence status.

```bash
python scripts/scenario_form.py render --out form.html        # open in any browser
python scripts/scenario_form.py build my.submission.json --out-dir drafts/
```

- **The form** is one self-contained HTML page. It uses no network and no server.
  "Fill all with examples" starts from the synthetic template for the chosen technology.
  "Download submission" saves a JSON file.
- **The build step** is the gate. `build` checks the submission against the catalog, takes
  each unit from the catalog (never from the submission), and sets `project.jurisdiction`
  from the country. It then runs `analytics.scenario_builder.build_evidence_bound_scenario`
  (#2030). That applies strict v14 validation, project-namespace isolation, unit checks and
  the historical-project contamination check. It writes `<namespace>.draft.yaml` and
  `<namespace>.evidence_manifest.json`.
- **Evidence status** per input:
  - `assumption`: an entered value.
  - `measured_evidenced`: needs a source (document and page or line) and should carry an as-of date.
  - `unknown`: left out of the YAML and listed in the manifest. The form warns beside the input
    when a value has been filled in but its status is still `unknown`.
  - `rejected`: left out and recorded.

## Batteries and mixed projects

Seven kinds of project can be chosen: wind, solar, a battery alone, and every mix of the three.
A battery alone has no capacity factor and no tariff for generated energy; its income comes from
the battery inputs, either as a capacity charge or as a tariff for discharged energy. In a mixed
project the plants are entered one by one. The build step refuses them when their capacities do
not add up to the installed capacity, and the engine refuses them when their energy does not add
up to the project's. The power of a battery alone must equal the installed capacity, and its
capacity factor must be 0, because it generates nothing. The
battery's capital cost is part of the total capital cost and cannot be higher.

**The returns of a project with a battery can be an upper limit.** The model books no cost for
the energy that charges the battery (`finance/bess_revenue.py`, BESS-6). In a mixed project all
the output of the plants is also sold at the plant tariff, including the part that is stored. So
with `energy_tariff` the returns are too high by the value of the charging energy; with
`capacity_charge` too, where the project itself pays for charging. The size can matter: in
`scenarios/ceb_solar_bess_nightpeak_10mw.yaml`, counting it (at the
other-period rate of 20.72 LKR/kWh) takes the project IRR from 13.58% to 2.33%. The build writes this as a note at the top of the draft scenario and in its manifest
(`reader_notes` in the catalog).

## Adding an input

Add an entry to [`config/scenario_form/catalog.yaml`](../../config/scenario_form/catalog.yaml)
with its path, section, label, unit, kind, help text and a **synthetic** example. Use
`examples_by_technology` where the technologies differ, and `technologies` to offer a field
for some technologies only. `tests/analytics/test_scenario_form_2295.py` builds a scenario
from the examples alone for every technology, so each new entry must validate on `main`.

Held lender terms join the catalog as their slices land. In now: `dsra.funding_form`
(#1399 slice 1), the DSRA's top-up years and release rule (#1399), the LKR tranche's currency terms and local rate (#2324, #2295 T7) and the
lock-up tests and cure (#2309, #1400 slice 2a). Their examples are the engine's defaults, so a
form left on its examples models them as before they existed. The letter-of-credit DSRA
(#2308) is in with its fee starting as `unknown`.

The major-maintenance reserve (#1400) takes a list of events and the years to build up to each.
Both start as `unknown`, so a form left on its examples models no reserve. Once both are filled
in, the engine builds the reserve and pays the events from it. Set
`Financing_Terms.balloon_treatment` to `amortize` or `bullet` for it, also on the form; the build
refuses the reserve with the default, `cash_sweep`.

The lender facilities list (#2295) is **a record only**. The engine sizes debt from the
financing terms and does not read the list, so it refuses a scenario with
`Financing_Terms.facilities.enabled: true`, and one that lists facilities without stating
`enabled`. With `enabled: false` the list shows in the lender pack as not used by the model.

The `grid:` block (#872, #873) is in too. It feeds the advisory grid-strength screen only, so
no KPI moves. Its examples are a switched-off screen on a screening estimate. To enter a
utility-provided fault level (#1075), choose `utility_provided`, set
`grid.allow_unvalidated_grid` to false, and fill in the two `grid.thevenin.evidence` inputs:
the utility document and the SHA-256 of its bytes. Those two start as `unknown` (left out of
the YAML) because only a utility-provided fault level needs them; the build refuses
`utility_provided` without them.

A `record_list` field takes rows, each with the same `columns`. The form shows one box per row
with buttons to add and remove rows, and every column must be filled in.

A catalog entry's `default_status` (`assumption` or `unknown`) sets the status it starts on.

A `choice_list` field takes one or more of its `choices`, typed on the form separated by
commas. The engine's own pre-flight (`analytics/schema_guard.py`) runs when the scenario is
built, so a term the engine does not model (an LKR tranche repaid in USD, a cure of 0 years)
is refused there, naming its YAML path.
