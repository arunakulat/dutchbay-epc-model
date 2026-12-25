# Loan and power purchase terms (#1629)

This is one module for every scenario. The questions, the YAML structure and the code are the
same for all of them, and none names a project. Project facts sit in that scenario's own YAML.

The financing and tariff terms are scenario inputs. The run questionnaire asks for each one,
shows the scenario's present value, and says what that value rests on. Real terms replace
placeholders when the signed documents arrive.

## In the scenario

Terms the model uses stay at their own paths, such as `Financing_Terms.debt_ratio`. The
optional `lender_terms` block adds two things:

- `status`: where each present value comes from. `placeholder`, `owner_decision` or
  `published_rate`. A term without a status is shown as a placeholder. If the scenario has an
  evidence register, the label names its tier.
- `recorded`: terms the model cannot use yet, such as the benchmark, the day count and the
  fee basis. Empty means the question is open.

A term the scenario already holds elsewhere stays there. The power purchase term is
`tariff.ppa_term_years`, for example.

Pre-flight refuses an unknown key, term or status. It also refuses a scenario file that claims
an answer or a supplied document: only a questionnaire record applied in the same process can
give those. So a run copy that is saved and loaded again in another process is refused too;
apply the record again instead. A scenario without the block needs no change.

## In the questionnaire

The "Loan and power purchase terms" section asks for the signed power purchase agreement, the
lender term sheet, and each term. Every term question is open, keeps the scenario's value, or
takes a new value. `scenario_source` in `config/run_intake/catalog.yaml` names the scenario
path of each term.

When a run is given the record:

- a new value is written to the run's copy of the scenario, never to the scenario file;
- a supplied document is read, matched to its SHA-256, and refused if it is expired, dated in
  the future or kept inside this repository;
- a new value for a term that the scenario tests over a fixed range, in Monte Carlo or the
  two-way grid, needs the lowest and highest value to test. Without them it is refused, because
  the old range would hide the answer in the risk results. The module does not invent a range;
- an answer that the debt engine would not read is refused. Examples are a dollar rate for a
  project with no dollar loan, a downside term when the debt share is fixed or the downside
  case does not limit the debt, a sizing ratio for a fixed debt share with level repayments,
  an energy price for a project paid by capacity, and an upfront fee when the cost of capital
  is not built from the loan and no shareholder pays it. An accepted term can still leave the
  results as they
  were when another limit decides the debt;
- a benchmark and margin that do not add up to the rate in use are refused, when the project
  has one loan currency.

## In the report

Every report of a scenario with a `Financing_Terms` section lists every term, its value and its
evidence, in two tables: the terms the results use, and the terms they do not read. The second
table also says what the results use instead, such as the scenario's own tariff indexation. A supplied document
is labelled "supplied, not authenticated". No label makes a result bankable or lifts a HOLD.

## The upfront fee in cash

`Financing_Terms.fees.upfront_pct` enters the cost of debt that builds the discount rate.
On its own it moves no cash. `Financing_Terms.fees.upfront_paid_from`, off by default, says
who pays the cash at financial close:

| Value | Effect |
|---|---|
| not declared | No cash payment is modelled. This is the case in every committed scenario. |
| `equity` | The shareholders pay the fee on top of their share of the cost. Equity invested rises by the fee, so the equity IRR and equity NPV fall. |
| `capex_line` | The fee is already inside `capex.breakdown.financing_fees_usd`. Nothing is added, and a line smaller than the fee is refused. |

The fee is `upfront_pct` times the whole senior loan, interest capitalised during
construction included. The project IRR, the debt size and every coverage ratio stay the same.
The project NPV also stays the same, because its discount rate already carried the fee. That
rate and the equity cash flow measure two different things, so neither figure counts the fee
twice.

Refused, with the reason:

- `equity` when the capital cost already holds financing fees, because the fee could be
  counted twice;
- `loan`, because the loan is sized before the fee and would need a new sizing;
- a payment source with no fee to pay.

Limits: no tax relief is given for the fee, and the balance sheet expenses it at close
instead of spreading it over the loan's life.

## The capacity discount rate

`Financing_Terms.interest_rate_nominal` is not asked. It discounts the debt capacity detail
only, moves neither the debt nor a return, and does not follow an answer on the loan rates. The
report says so. Aligning it is separate work under #1629.
