"""Single source of truth for the canonical lender-case KPI vector (#955).

These ten values are the canonical economics of the ``dutchbay_lendercase_2025Q4``
scenario. They are pinned by the oracle
``tests/finance/test_multitech_generation.py::test_canonical_lendercase_economics_unchanged``
and were previously echoed as bare literals across a dozen unit tests, so that a
re-baseline had to hand-edit every copy or the echoes silently diverged from the oracle.

This module centralises the full-precision values. Consumers import the named
constants (aliasing to their local name where they already had one) instead of
repeating the literal, so a re-baseline updates this file alone.

Values are the exact ``float`` repr of the pipeline output; keep them at full
precision. When the canon legitimately re-baselines, update the number here and the
one-line "Re-baselined by ..." note in the oracle docstring — nothing else.

Provenance of the current vector (see the oracle docstring for the full history):
#2960 (2026-12-27, REM-05) Sri Lanka statutory 10% CIF uplift & parallel SSCL/VAT ordering
(VAT Act s.6; SSCL Act No. 25 of 2022; Customs Tariff Guide preamble pp. 11–12): import SSCL
evaluates on ``1.10 * CIF + CID + PAL`` (1.15x CIF on the lender case's 5% PAL), lifting
capitalized import levies USD 7.708M -> 8.094M (+$385,407.03): project IRR -0.581% -> -0.607%,
equity IRR -8.324% -> -8.557%, project NPV -$91.10M -> -$91.49M, facility $52.91M -> $53.03M.
Prior: #2541 (2026-12-19) EN-206/10.5 SSPC, 147 MW, Wariyapola POI, P50 417.1 GWh.
# Capex stays the 14-turbine WBS (USD 151.41M); it is not scaled again by 147/148.9.
# project IRR -0.581%, equity -8.32%, NPV -91.10M, CFADS 150.74M.
#1845 (2026-11-22) sizes the lender case to the ANNUAL covenant DSCR
(``Financing_Terms.sizing_dscr_basis: annual_covenant``; owner decision and KPI sign-off
2026-11-22): the gearing solve also binds ``dscr_by_year``, so the year-1 fold holds the
1.30 target. Facility USD 58.87M -> 55.29M; min_dscr 1.2214 -> 1.30, LLCR 1.2910 -> 1.3795,
PLCR 1.3344 -> 1.4249, equity IRR -23.37% -> -7.76%, project IRR -0.251% -> -0.138%,
project NPV -88.03M -> -87.98M, total CFADS 155.46M -> 157.10M, prudential NPV -92.39M ->
-92.33M, prudential rate 11.213% -> 11.322%. min_dscr_period reads 1.30 to the last bit
(1.2999999999999998).
Prior: #1577 (2026-11-08) drops DutchBay to 14 turbines, because the Blue Whale turbine stands on
T2 (owner decision): 148.9 MW, wake 7.32%, bankable P50 433.2 GWh, capex USD 151.41M, opex
USD 2.85M/yr. Project IRR -0.060% -> -0.251%, equity IRR -23.01% -> -23.37%, project NPV
-91.40M -> -88.03M (a smaller loss on a smaller plant), min_dscr 1.2196 -> 1.2214, LLCR
1.2905 -> 1.2910, PLCR 1.3342 -> 1.3344, total CFADS 166.93M -> 155.46M, prudential NPV
-96.09M -> -92.39M, prudential rate 11.177% -> 11.213% (more equity in a smaller stack
lifts the WACC). min_dscr_period stays at the 1.30 sculpt target.
Prior: #1505 (2026-11-01) deducts the balloon interest paid after maturity in the levered tax
pass (owner decision: deductible when paid, ``tax.balloon_interest_tax_basis``). On the
lender case that is the refinanced tranche's USD 7.24M: equity IRR -26.44% -> -23.01%;
nothing else in this vector moves.
Prior: #1504 (2026-10-31) charges the senior credit-support fee on the balloon actually
outstanding after maturity instead of the structural USD 28.63m in every period to the
horizon: total fee USD 15.11m -> 13.14m. Equity IRR -30.54% -> -26.44%, project IRR
-0.142% -> -0.060%, project NPV -91.57M -> -91.40M, total CFADS 165.69M -> 166.93M,
prudential NPV -96.23M -> -96.09M; min_dscr, the facility and LLCR do not move. #1503
(post-maturity balloon interest) does not reach the canon, which refinances.
Prior: #1396 (2026-10-27) resolves the lender case's USD 28.63m scheduled-maturity balloon by
refinance on assumed YAML terms (3 years, +2%) instead of a cash sweep that left USD
9.80m unpaid; only the equity IRR moves (-9.99% -> -30.54%). The refinanced tranche
covers 0.28-0.34x against the 1.30 floor, so equity funds the shortfall.
Prior: #1397 (2026-10-27) sizes the facility, and reports DSCR/LLCR/PLCR, on CFADS bearing the
levered tax the SPV actually pays. Prior: F5-01 (2026-08-16) aligned the first operating cashflow row to COD after the
two-period construction window while preserving financial-close FX for capex,
levies and IDC tax basis; reports now reuse those exact annual-row FX rates.

Scope note (#955): this is the *unit-test byte-vector* single source of truth. It is
deliberately kept separate from the *scenario-oracle* JSON fixtures introduced by D3/D3b
(``tests/fixtures/finance/*_expected_kpis.json``), which pin whole-scenario
``expected_results`` for several scenarios. The two share the single-source-of-truth
spirit but are distinct artifacts (Python constants for the lender KPI vector vs
multi-scenario JSON); reconciling them, if ever wanted, is a separate deliberate step.
"""

from __future__ import annotations

from typing import Final

# Base-case (undiscounted / as-modelled) economics.
LENDER_PROJECT_IRR: Final[float] = -0.00606699823410241
LENDER_EQUITY_IRR: Final[float] = -0.08556575369820318
LENDER_PROJECT_NPV: Final[float] = -91488721.21245696

# Debt-service coverage. ``min_dscr`` is the #790 conservative fold-corrected covenant
# minimum (the annual number covenants are tested on); ``min_dscr_period`` is the
# per-period sculpt floor, which the dual-DSCR sculpt re-pins at the 1.30 target.
#
# #1397 separated the two. The sculpt still re-pins every period at 1.30, but the
# conservative annual fold now reads 1.2196 in operating year 1, which also carries the
# orphaned bridge service. ``_solve_gearing_for_dscr`` targets ``min_dscr_period`` and
# does not bind the ``dscr_by_year`` fold, so the nine 0.0025 gearing steps the larger
# levered-CFADS capacity buys all clear the per-period floor while pushing year 1 below
# it.
#
# The steps are only half the account, and a four-way control says so. At the pre-change
# 59,590,051.50 facility WITH the credit-support fee the fold reads 1.30; at this
# change's larger 63,366,885.75 facility with the guarantee and PRI rates zeroed it reads
# 1.30 again, at BOTH trees. Only the larger facility TOGETHER WITH the fee it costs
# drops the fold below the floor. The mechanism is the RS-A8 pre-fee/post-fee seam: the
# solve sculpts on pre-fee coverage CFADS, while the year-1 fold nets that year's senior
# fee out of the cash and divides by the year's service PLUS the orphaned bridge period's
# (see ``finance/debt_v14.py``'s ``dscr_by_year``), so a fee that scales with the facility
# eats the slack that fold had. The hole is pre-existing and #1397 made it visible rather
# than created it -- ``tests/finance/test_senior_fees.py`` already recorded year 1 reading
# ~1.288 for the same reason -- and it is tracked as its own work item (#1353,
# issuecomment-6433557550). Owner decision 2026-10-27: correct the CFADS basis and report
# the year-1 figure honestly rather than hold 1.30 by constraining the solver.
#
# #1845 (owner decision 2026-11-22) closes that hole for the lender case by opting it into
# ``Financing_Terms.sizing_dscr_basis: annual_covenant``: the solve now also binds the
# ``dscr_by_year`` fold, so the covenant minimum is the 1.30 target. Scenarios without the
# key keep the per-period basis and the account above.
LENDER_MIN_DSCR: Final[float] = 1.2999999999999998
LENDER_MIN_DSCR_PERIOD: Final[float] = 1.2999999999999998

# Loan- and project-life coverage ratios, on the levered-tax coverage CFADS net of the
# senior credit-support fee actually charged. Pinned at full precision by #1526 because
# nothing pinned them closely before: the lender fixture holds PLCR to 0.02, so removing
# #1510's post-maturity LLCR/PLCR re-net (PLCR back to 1.3238) left the suite green
# (#1510 domain DOM-1, assurance A-2). #1505 moves both: LLCR 1.2875 -> 1.2905, PLCR
# 1.3283 -> 1.3342, because their windows reach the years the deducted balloon interest
# is paid.
LENDER_LLCR: Final[float] = 1.3763506594142296
LENDER_PLCR: Final[float] = 1.4209401131244659

# Total cash available for debt service over the modelled life, on the PROJECT basis
# (unlevered tax, after the senior credit-support fee) -- the same series project NPV and
# IRR are discounted from. #1397 moved it DOWN, not up, and the reason is the fee, not
# the tax: the larger facility (USD 59.59M -> 63.37M) costs a larger credit-support fee,
# and the project rows bear it. The COVERAGE basis the facility was sized and covenanted
# on moves the other way and is published per row as ``cfads_coverage_usd``: USD 191.99M
# against USD 175.55M for the same rows unlevered, so the interest shield is worth USD
# 16.44M of coverage CFADS. That is the figure audit P2-F4-01 is about; the register's
# USD 17.32M was measured at its own commit. Emitting the coverage total as a KPI of its
# own would change the KPI contract and is deliberately not done here.
LENDER_TOTAL_CFADS_USD: Final[float] = 150739345.71314216

# What equity receives over the modelled life, and the same as a multiple of equity paid
# in. Both were disclosed for #1397 while nothing pinned them, so a change could move them
# unseen.
LENDER_TOTAL_EQUITY_DISTRIBUTED_USD: Final[float] = 33401643.473776184
LENDER_EQUITY_MOIC: Final[float] = 0.3137284061414562

# Prudential (downside) NPV: CFADS discounted at the haircut WACC (prudential_rate =
# WACC + spread), strictly below the base NPV.
LENDER_PROJECT_NPV_PRUDENTIAL: Final[float] = -95645828.24604447
LENDER_PRUDENTIAL_RATE_USED: Final[float] = 0.11394479472547966
