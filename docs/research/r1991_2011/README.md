# R03-C: committed-interest MC acceptance and research contract

Part of #1991 / #2011. This directory retains the source-independent research
contract and executable synthetic acceptance oracles alongside the opt-in
model-USD-equivalent R03-C production integration in PR #2022. Upstream
prerequisites `#2012` (population contract), `#2014` (`#2009` committed
schedules), `#2015` (MC population exports), `#2016` and `#2067` (`#2010`
canonical CFADS reconstruction, `#2009` adapters, and P90 consolidation) are
landed on `main`. Authenticated native lender schedules (`#920`/`#1399`/`#1400`),
held-financing equity return distributions, and release of active HOLDs
(`F-5`, `#1110`, `v15.6.1`) remain explicitly out of scope and open under `#2011`.

## Research and alternatives

[World Bank PPP finance guidance](https://ppp.worldbank.org/financing/issues-in-project-financed-transactions)
describes DSCR as a period-specific coverage measure, distinct from LLCR.
[Risk-based optimization of the debt service schedule in renewable energy project finance](https://www.sciencedirect.com/science/article/pii/S095717872100031X)
(Firouzi & Meshkani, 2021, *Utilities Policy* 70:101197, `doi:10.1016/j.jup.2021.101197`)
motivates explicitly constrained finance risk rather than reoptimizing every
realization and treating its covenant as held. [OECD BEPS Action 4 overview](https://www.oecd.org/en/publications/corporate-tax-statistics-2026_73af6222-en/full-report/beps-actions_cfce0342.html)
illustrates why deductibility can depend on earnings and jurisdiction. It is not
a prescription of any project's tax regime. [IAS 21 overview](https://www.ifrs.org/issued-standards/list-of-standards/ias-21-the-effects-of-changes-in-foreign-exchange-rates/)
provides accounting context for currency-denominated obligations; contractual
settlement valuation and covenant definition remain separate. [Hyndman and Fan
(1996)](https://doi.org/10.1080/00031305.1996.10473566) explain why quantile
estimator definitions matter. Sources assessed using abstracts and public
guidance, not a systematic full-text review.

| Method | Use | Limitation |
|---|---|---|
| Trial-resized financing | Existing return sensitivity | Not a committed obligation or breach probability |
| Held denominator with trial-own tax | Existing R01 corrected coverage | Interest deduction may change with trial debt |
| Held-interest tax and denominator | R03-C opt-in model-USD mode | Model USD-equivalent assumptions; native authentication separate |
| Full held-financing equity returns | Future separate work | Requires distributions, reserves, cash sweeps, refinance and equity waterfall |

## Integration contract and independent checks

Freeze base committed financing row identities, paid versus deductible interest,
fees, bridge and post-maturity treatment using R03-A (`finance.debt_v14`).
Translate frozen model USD-equivalent obligations at each trial's operating-year
FX (never base FX and never inferred native currency); foreign native obligations
require documentary admission and dated event FX before use. R03-B
(`finance.cashflow_v14`) reconstructs tax/TLCF, WHT and covenant CFADS in the
exact manifest-bound trial configuration (`analytics.evaluation_v14.resolved_trial_config`).
First replay the accepted debt-sizing iteration's own-interest inputs
(`covenant_sizing_interest_basis`) at `1e-6` USD parity, then verify the final
schedule residual against `covenant_cfads_convergence_tolerance_usd`.
For every trial, evaluate R01 canonical positive-service coverage against the
held denominator and base senior fee. In strict mode fail on any incomplete
trial; in permissive mode retain unrelated metrics while withholding the entire
stress distribution. No surviving-subset probability or fixed-financing
equity-return claim. R02-A/B preserve raw/exceedance, defined/undefined and
tail denominators.

The synthetic reference oracle in `method.py` deliberately assumes artificial
unlimited loss carryforward, simple tax and no WHT or deduction cap. It is not
a second production tax implementation. Synthetic tests show a held-interest
covenant classification can differ despite the same denominator, verify
carryforward and no-tax identity, and ensure malformed rows withhold the whole
distribution. Production acceptance still requires independent R3 review,
exact-head qualification, and explicit owner `DOC-02` / merge approval.

## Repository paths

- `analytics/evaluation_v14.py`: canonical scenario gateway (`merge_evaluation_overrides`, `resolved_trial_config`).
- `finance/debt_v14.py` / `finance/debt/committed_schedule.py`: `#2009` validated model and native schedules (imported via `finance.debt_v14`).
- `finance/cashflow_v14.py` and `analytics/pipeline_v14_enhanced.py`: canonical levered-tax reconstruction, `#2009` adapters, and opt-in solver sizing-interest provenance.
- `analytics/finance/p90_recomputed_downside.py`: P90 downside consumer sharing `build_covenant_cfads_on_interest`.
- `analytics/mc/fixed_debt_coverage.py`: R01 completeness guard (`#1992`) and R03-C held-interest trial evaluation.
- `analytics/mc/engine.py` and `app/jobs/analysis_runner.py`: explicit opt-in `committed_model_interest` MC wiring and public web suppression.
- `docs/finance/f5_exit_evidence_1893.json`: genuinely regenerated F-5 exit evidence pack preserving all HOLDs (`F-5`, `#1110`, `v15.6.1`).

Run the standalone source-independent synthetic oracle tests from repository root:
`python -m pytest -q -p no:cacheprovider --no-cov --import-mode=importlib docs/research/r1991_2011/test_method.py`.
