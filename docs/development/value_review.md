# Original values review (#2541)

The run intake questionnaire (`docs/development/run_intake.md`) asks 55 headline inputs.
The synthetic ANN-C joint plan holds many more original values inside its cost packages,
and the joint run calculates results from them. The owner asked for all of those to be
checked and verified too. This page lists them for review.

## What is listed

- **Original inputs (about 1,000).** Every plain value in the joint plan: quantities,
  masses, unit rates, exchange rates, dates, currencies, contract terms and similar. It
  covers the tower, logistics, civil, erection, electrical, wind service, BESS
  (equipment, lifecycle, service), development, import customs, transmission, funding and
  SPV packages.
- **Calculated values (about 2,650, marked `=`).** Every result of one joint execution,
  in these groups: plant capex and opex, plant KPIs, plant annual rows, debt result,
  equity distribution, VAT bridge, funding and its rounding receipt, transmission
  finance, SPV allocation and group cash projection. Each group says how it is
  calculated.

Left out:
- identifiers, hashes, raw source documents, approval and coverage records (these are
  bindings, not values to verify);
- the inputs the run intake questionnaire already asks (`INTAKE_COVERED` in
  `analytics/value_review.py`; a test keeps it in step with the questionnaire's catalog).

## Reviewing

```bash
python scripts/value_review.py render --out values.html
python scripts/value_review.py build value_review.submission.json --out value_review.record.json
```

On the page, each value can be marked `verified` or `needs change`, with a proposed
value or a note. A group can be marked verified in one step, and a filter finds any path
or value. The submission names the reviewer and carries the inventory digest.

`build` rebuilds the inventory from the same plan, refuses a review made against
different values, and writes a hashed record. The record counts verified,
needs-change and unreviewed values, both overall and per group, and lists every
requested change with the current value next to it. It is never finance-eligible and
changes nothing: a requested change is applied in a later change, either through real
cost registers or by editing the fixture.

`--plan module:function` points the page at another joint plan builder that returns
`(config, plan)`. The default is the committed synthetic fixture.
