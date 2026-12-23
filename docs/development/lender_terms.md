# Loan and power purchase terms (#1629)

The financing and tariff terms are scenario inputs. The run questionnaire asks for each one,
shows the scenario's present value, and says what that value rests on. Real terms replace
placeholders when the signed documents arrive.

## In the scenario

Terms the model uses stay at their own paths, such as `Financing_Terms.debt_ratio`. The
optional `lender_terms` block adds two things:

- `status`: where each present value comes from. `placeholder`, `owner_decision` or
  `published_rate`. A term without a status is shown as a placeholder whose source is not
  stated.
- `recorded`: terms the model cannot use yet, such as the benchmark, the day count and the
  fee basis. Empty means the question is open.

Pre-flight refuses an unknown key, term or status. A scenario without the block is not
affected.

## In the questionnaire

The "Loan and power purchase terms" section asks for the signed power purchase agreement, the
lender term sheet, and each term. Every term question is open, keeps the scenario's value, or
takes a new value. `scenario_source` in `config/run_intake/catalog.yaml` names the scenario
path of each term.

When a run is given the record:

- a new value is written to the run's copy of the scenario, never to the scenario file;
- a supplied document is read, matched to its SHA-256, and refused if it is expired, dated in
  the future or kept inside this repository;
- an answer that the debt engine would not read is refused. Examples are a dollar rate for a
  project with no dollar loan, a downside ratio when the downside case does not limit the
  debt, an energy price for a project paid by capacity, and an upfront fee when the cost of
  capital is not built from the loan. An accepted term can still leave the results as they
  were when another limit decides the debt;
- a benchmark and margin that do not add up to the rate in use are refused, when the project
  has one loan currency.

## In the report

The lender report of a scenario with the block lists every term, its value and its evidence,
in two tables: the terms its results use, and the terms no result uses. A supplied document
is labelled "supplied, not authenticated". No label makes a result bankable or lifts a HOLD.

## Not covered yet

The upfront fee enters the cost of debt in the discount rate only. Paying it in cash at
financial close is separate work under #1629.
