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
  - `unknown`: left out of the YAML and listed in the manifest.
  - `rejected`: left out and recorded.

## Adding an input

Add an entry to [`config/scenario_form/catalog.yaml`](../../config/scenario_form/catalog.yaml)
with its path, section, label, unit, kind, help text and a **synthetic** example. Use
`examples_by_technology` where the technologies differ, and `technologies` to offer a field
for some technologies only. `tests/analytics/test_scenario_form_2295.py` builds a scenario
from the examples alone for every technology, so each new entry must validate on `main`.

Held lender terms join the catalog as their slices land. `dsra.funding_form` (#1399 slice 1)
is in. The letter-of-credit DSRA (#2308), lock-up tests (#2309), the MMRA (#2312) and the
LKR tranche (#2324) are added after they merge. The grid `utility_provided` basis (#1075)
needs the full `grid` block first.
