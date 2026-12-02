# R03-C: committed-interest MC acceptance and research contract

Part of #1991 / #2011. Public research/acceptance draft only. The privately tested
model-only integration is not included here: #2012, #2014 and #2016 acceptance
and current-base reconciliation are still required. This draft provides a
source-independent comparator and clear integration contract for later update;
do not merge or close as full #2011.

## Research and alternatives

[World Bank PPP finance guidance](https://ppp.worldbank.org/financing/issues-in-project-financed-transactions)
describes DSCR as a period-specific coverage measure, distinct from LLCR.
[Risk-based optimization of the debt service schedule in renewable energy project finance](https://www.sciencedirect.com/science/article/pii/S095717872100031X)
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
| Held-interest tax and denominator | R03-C required | Needs canonical reconstruction and schedule/FX admission |
| Full held-financing equity returns | Future separate work | Requires distributions, reserves, cash sweeps, refinance and equity waterfall |

## Proposed integration and independent checks

Freeze base committed financing row identities, actual denomination, dates, paid
versus deductible interest, fees, bridge and post-maturity treatment using R03-A.
Revalue foreign obligations at declared event FX, not average or base FX without
authority. R03-B reconstructs tax/TLCF, WHT and covenant CFADS in exact resolved
trial config. First replay the accepted debt-sizing iteration's own-interest
inputs exactly, then verify final-schedule residual against the existing solver
tolerance; do not relax the strict reconstruction to mask provenance drift.
For every trial, use R01 canonical positive-service coverage against the held
denominator and fee. In strict mode fail on incomplete trial; permissive mode
retain unrelated metrics but withhold the entire stress distribution. No
surviving-subset probability or fixed-financing equity-return claim. R02-A/B
must preserve raw/exceedance, defined/undefined and tail denominators.

Reference oracle deliberately assumes artificial unlimited loss carryforward,
simple tax and no WHT or deduction cap. It is not a second production tax
implementation. Synthetic test shows a held-interest covenant classification
can differ despite the same denominator; another tests carryforward and no-tax
identity; malformed rows withhold the whole distribution. Production acceptance
requires actual source terms, own-interest parity, paid/accrued tax basis,
event-date FX, annual/quarterly bridge and fee coverage, fixed-vs-resized
disclosures, canonical config identity and full ordered cohort replay.
Keep source-independent tests distinct from private runs.

## Repository paths

analytics/evaluation_v14.py is the canonical scenario gateway; finance/cashflow_v14.py
and analytics/pipeline_v14_enhanced.py own tax and solver provenance;
analytics/finance/p90_recomputed_downside.py must share the same seam;
analytics/mc/fixed_debt_coverage.py is the delivered completeness guard (#1992).
The accepted #2014 schedule and #2016 reconstruction are prerequisites.
analytics/mc/engine.py and app/jobs/analysis_runner.py must preserve explicit
opt-in and web owner policy; reporting consumers #2015 preserve populations.
Combined evidence freshness must be regenerated on the actual accepted head.
No production file changed in this research slice. Do not publish private
case metrics, raw archive hashes or local paths. Preserve all HOLDs.

Run from root:
`python -m pytest -q -p no:cacheprovider --no-cov --import-mode=importlib docs/research/r1991_2011/test_method.py`.
