# R04: fixed-financing risk-constrained debt selection — research contract

Part of #1991 / #2019. Public, source-independent research only. No reliance,
transaction terms, actual covenant limits, project numbers or production integration.
This initial draft is intended to precede the dependent implementation, not close
the child. Do not merge without prior explicit owner approval.

## Research and methodological decision

The [World Bank PPP finance guide](https://ppp.worldbank.org/financing/issues-in-project-financed-transactions)
distinguishes period debt service coverage from loan-life coverage. The
[renewable project-finance debt-service optimization study](https://www.sciencedirect.com/science/article/pii/S095717872100031X)
motivates an explicit risk constraint alongside capital-structure economics; a
covenant shortfall is not necessarily legal default, so never equate the two.
[Luedtke and Ahmed (2008)](https://doi.org/10.1137/070702928) and
[Pagnoncelli, Ahmed and Shapiro (2009)](https://doi.org/10.1007/S10957-009-9523-6)
study sample approximations of probabilistic constraints and the distinction
between empirical and population feasibility. [Glasserman and Yao (1992)](https://doi.org/10.1287/mnsc.38.6.884)
provide common-random-number comparison guidance: pairing can improve precision,
but its benefit is not universal. [Rockafellar and Uryasev (2002)](https://doi.org/10.1016/S0378-4266(02)00271-6)
treat CVaR for general loss distributions, including discrete mass. These findings
support explicit scenario identities and separate breach incidence and severity.
Sources assessed from publication abstracts and public guidance, not a systematic
full-text review. No theorem is transferred without checking its hypotheses.

| Alternative | Benefit | Limitation | Decision |
|---|---|---|---|
| Deterministic P50/P90 sculpt | Transparent and existing | Single path; resized debt may pin coverage | Keep as baseline |
| Exhaustive declared candidate lattice with common cohort | Auditable, supports nonmonotonic responses | Expensive as dimensions grow; finite-lattice only | First bounded method |
| Bisection on debt | Cheap | Invalid if tax, fees, tranches, maturity or balloon cause nonmonotonic risk | Only after proved monotonic restricted case |
| Scenario/discrete optimization | Wider search | Nonconvex finance gateway, computational and certification burden | Subsequent research |
| CVaR on covenant shortfall | Severity sensitivity | Different objective, requires loss and tail convention | Separate optional constraint after owner selection |

## Formulation and interface

For candidate d, freeze its actual contractual payment schedule S(d) *before*
sampling. On common operating/FX realization j, rebuild numerator CFADS_j(d)
using held-interest tax, not the trial's newly sculpted debt. Use the accepted R01
row mapping and committed fees/bridge treatment. Let m_j(d) be minimum DSCR over
all positive-service periods. For explicit covenant c and risk cap e, empirical
risk is sum_j I(m_j(d)<c)/N using the canonical noise-tolerant breach primitive.
Select maximum debt amount among feasible alternatives, with deterministic
tie-breaking. Other objectives (NPV, equity risk) are separate owner decisions;
do not infer fixed-financing equity returns from a covenant distribution.

Each candidate must carry ordered realized driver identity, its own schedule
identity, complete finite observations and zero toy evaluations. A missing
required period makes that cohort unavailable, not a smaller denominator. An
infeasible lattice returns no optimum; zero debt requires a separately approved
non-covenant convention. The code is an independent reference comparator, not a
source authenticator. It consumes precomputed candidate observations.

## Selection bias and validation

Do not report in-sample risk as certified risk. Freeze the selected alternative
and validate on an independently generated holdout, with separate seed/stream
lineage, no retuning against holdout and the same operational distribution.
For a declared IID Bernoulli holdout, one-sided Clopper–Pearson upper limit is
Beta^{-1}(confidence; k+1, N-k), or 1 when k=N. Zero breaches yields
1-(1-confidence)^(1/N). The test includes zero observed breaches that still fail
a 10% cap at 95% confidence. This limit does NOT apply directly to stratified LHS,
Sobol, dependent scenarios, adaptive reuse or model misspecification. For randomized
QMC, design independent scrambles and study estimator uncertainty separately.
Disjoint row labels are necessary but do not prove independent generation.
The candidate validator is a synthetic oracle, not a statistical attestation.

## Repository integration evaluation

- analytics/capital_structure_optimizer_v14.py: existing deterministic grid and
  canonical evaluation gateway; extend explicitly, never replace default search.
- finance/debt/sizing.py and finance/debt/layer.py: authoritative service, gearing
  and debt result. No duplicate debt solver.
- analytics/mc/fixed_debt_coverage.py and #2011: exact full-row and held-interest
  denominator. R03-A/B/C must be accepted and native obligations admitted.
- analytics/mc/engine.py and #2007: retain effective and defined populations,
  sampler identity and no fallback. #2008 controls presentation.
- analytics/core/covenant_breach.py: canonical floor-noise policy reused by oracle.

Synthetic finite-lattice control uses four artificial CFADS amounts and debt
service alternatives; independent arithmetic yields a nontrivial boundary.
Tests also attack missing/reordered rows, toys, forged cohort and nonfinite inputs,
nonmonotonic alternatives, empty feasibility, changed holdout schedule, re-used
realizations and non-IID design. Production acceptance still needs actual
candidate schedule provenance, separate period replay, transaction constraints
(LLCR, gearing, tenor, balloon, etc.), owner-selected objective, independently
qualified result and default-off KPI invariance. No production KPI is changed.

Run from repository root:
`python -m pytest -q -p no:cacheprovider --no-cov --import-mode=importlib docs/research/r1991_2019/test_method.py`.
