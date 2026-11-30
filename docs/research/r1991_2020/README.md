# R05: joint two-SPV realized driver and paired-event contract

Part of #1991 / #2020. Source-independent research, not project calibration,
consolidated valuation, production integration or contractual risk qualification.

## Literature and alternatives

[Demarta and McNeil (2005), The t Copula and Related Copulas](https://doi.org/10.1111/j.1751-5823.2005.tb00254.x)
explains extreme-value dependence in t copulas; [Copulae: an overview and recent developments](https://doi.org/10.1002/wics.1557)
covers marginal/dependence separation. A Gaussian copula with absolute latent
correlation below one has no asymptotic tail dependence, whereas finite-degree
Student-t copulas can express simultaneous extremes. Parameterization and
marginal distributions need evidence; a tail family alone is not calibration.
[Glasserman and Yao](https://doi.org/10.1287/mnsc.38.6.884) concerns paired simulation
comparison, not proof of cross-entity dependence. [NumPy random stream guidance](https://numpy.org/doc/stable/reference/random/parallel.html)
explains explicitly spawned streams, while [SciPy Sobol guidance](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.qmc.Sobol.html)
warns about sequence balance when sample counts or thinning differ.
These sources were assessed using abstracts and public documentation; not a
systematic literature review.

| Approach | Strength | Risk | Disposition |
|---|---|---|---|
| Separate same-seed SPV simulations | Easy | No proof of common realization or aligned transformations | Reject as joint study |
| One matrix with explicitly shared and entity-specific columns | Exact common identity; retains marginal provenance | Requires documented mapping/units | Adopt first |
| Existing Iman-Conover / Gaussian rank method | Marginal permutations; existing SSOT | Approximate rank dependence / no asymptotic tail dependence | Reuse, disclose |
| Student-t or factor/crisis regime | Tail co-movement / outages | Degrees of freedom, event rates and factor loads not established | Subsequent calibrated extension |
| Perfect shared / independent / adverse coupling | Transparent bounds and hostile controls | Not forecasts | Mandatory synthetic controls |

## Mathematical and provenance contract

Use a single ordered matrix of *realized transformed* drivers, with column name,
unit (production), declared marginal/transform, provenance and owner. Exactly
one shared FX or outage realization feeds both SPVs; two idiosyncratic drivers
may be correlated but must not alias each other's field. Production should
retain pre-transform and post-transform matrices and versioned correlation,
inverse CDF and FX stages under R10. The reference digest binds column ownership,
values, order and field mapping, not just a seed. It is not authentication.

For aligned events A and B over complete N trials, count n_A, n_B, n_union,
n_intersection. Verify n_union=n_A+n_B-n_intersection and
max(0,n_A+n_B-N)<=n_intersection<=min(n_A,n_B). The independent balanced 2x2
synthetic case has both marginals one half, union three quarters and intersection
one quarter. Exact shared and disjoint controls produce union one half and one,
respectively. These are algebraic controls, not estimates of real probabilities.
Common drivers need not imply perfectly shared outcomes. No inference of
consolidated IRR or NPV by adding standalone IRRs/NPVs; consolidate dated cash
flows in common currency/valuation basis, remove intercompany transfers,
then use finance/irr.py. Shared physical outage and BESS allocations belong to R06.

## Repository assessment

analytics/mc/correlation.py already implements Iman-Conover and opt-in Gaussian
rank reordering. Reuse canonical transformation, do not silently repair an invalid
matrix; a perfect common factor is one shared column, not a singular target that
must be perturbed. The executable reference validates a strictly positive
definite matrix and preserves each empirical marginal, binds identical shared
columns and refuses unbound/cross-owner aliases. Engine currently evaluates one
scenario; a joint evaluator needs a separately reviewed two-scenario adapter
using analytics/evaluation_v14.py. #2007 population contract and #2011 held
financing are upstream. #2021 supplies shared asset event ownership; R10 supplies
stage identities. No changes to production code or scenario configuration.

A production slice should validate field names/units, resolved configuration
identity and complete paired outcomes per SPV; sample common-mode asset events
once and propagate to both, including conditional outages and service obligations.
Independent holdout/scrambles, sensitivity to dependence and explicit stress
envelopes precede calibration. Do not imply that latent Gaussian rho is exactly
Spearman rho or that marginal preservation establishes dependence fit. Real
source and legal consolidation remain gated.

Run from root:
`python -m pytest -q -p no:cacheprovider --no-cov --import-mode=importlib docs/research/r1991_2020/test_method.py`.
