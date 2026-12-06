# Trade-finance Whale — advisory ledger foundation (#2060)

This first slice is an opt-in, standalone screen; no scenario automatically
imports its cash flows. USD 20 million in the tests is a synthetic configurable
reference, not a procurement commitment. All test rates are invented solely
for arithmetic checks, not quotes or market estimates.

## Provider evidence, checked 2 December 2026

| Organisation | Public source and supported role | Unresolved transaction evidence |
|---|---|---|
| Finverity | [About](https://finverity.com/about-us), [contact](https://finverity.com/contact-us): supply-chain/open-account finance technology and capital platform | No direct LC confirmation, bank limit, fee or deal acceptance verified |
| GTR Ventures | [About](https://www.gtrventures.co/about-us), [contact](https://www.gtrventures.co/contact-9): trade-focused venture building and investment | Referral capability, direct guarantee authority and specific transaction acceptance unverified; do not use similarly named domains as contact evidence |
| ADB | [Trade finance](https://www.adb.org/what-we-do/trade-supply-chain-finance-program/trade-finance), [participating banks](https://www.adb.org/what-we-do/trade-supply-chain-finance-program/participating-banks): bank-facing risk guarantees; Sri Lanka in programme scope | Exact issuing and confirming bank, available limits, coverage, tenor, pricing and eligibility require bank confirmation |
| IFC | [Global Trade Finance Program](https://www.ifc.org/en/what-we-do/sector-expertise/trade-and-supply-chain-finance/global-trade-finance-program): guarantees through participating institutions | Transaction eligibility, guarantee availability and fees require confirmation |

Dubai/Singapore bank selection remains an evidence request. The corporate
buyer approaches its local issuing bank for correspondent confirmation or
ADB/IFC support. None of the above sources constitutes an offer.

## Accounting boundary

A guarantee face amount is not a debt draw or an extra supplier payment.
The model records issuance/intermediary fees on full principal, annual
confirmation fees on covered principal (ACT/365 from issuance to expiry),
cash margin on covered principal, and full return of margin at release.
All fees are assumed paid at inception. FX rates are explicitly supplied
for issuance, settlement and release; the contract assumes USD settlement
and USD collateral. No CNY leg or collateral netting is inferred.
Supplier credit is represented as a single deferred principal payment plus
simple interest for shipment-to-payment days; it is not assumed funded by a
separate bank. The current screen only models unsecured supplier credit.
Back-to-back LC is an aggregate security-cost screen, not an SPV cash-flow
or legal model. No instrument is deemed accepted merely by selecting it.

Signed cash movements are not accounting postings: margin is restricted cash,
not CAPEX, and face security is contingent exposure, not funding. No collateral
yield, default/recovery, tax, legal fees beyond explicit fixed input, day-count
convention other than ACT/365, or balance-sheet treatment is inferred.

## Remaining Whale slices

Before using any option in project IRR/DSCR, reconcile procurement settlement
against canonical WBS and financing schedules without duplicating principal;
define currency, period, tax and collateral accounting boundaries. Add
source-bound transaction-specific eligibility, quote expiry and provider
evidence contracts; model multi-leg back-to-back LC and funded credit;
integrate scenario YAML, stochastic population metadata, DBPL/workbook
outputs and exact baseline invariance tests. Current deterministic grid
supports sensitivity only, not calibrated Monte Carlo distributions.
Independent R3 review and exact-head CI are required before reliance.

## Owner-authorized synthetic transaction quote (2 December 2026)

The [owner-directed scenario receipt](https://github.com/arunakulat/dutchbay-epc-model/issues/2060#issuecomment-7341209844)
records permission to use hypothetical eligibility and pricing in engineering
calculations. The machine-readable fixture is
`conf/trade_finance_synthetic_2060.json` (TF-SYN-2060-001).
It is **not** a bank-issued document, market quotation, authenticated
external evidence, credit approval or offer. No actual bank is named.
The terms assume 100% coverage, a 365-day confirmation period, 2% annual
confirmation, 0.5% issuance, 0.25% intermediary fee, USD 10,000 fixed fees,
20% margin, shipment and settlement on day 180 and release on day 370.
The synthetic quote is valid for model runs dated 2 December 2026 through
1 January 2027 inclusive. FX inputs 300/320/330 LKR per USD are hypothetical.
The fee total is USD 560,000; peak restricted cash is USD 4 million.
The quote loader refuses a real-evidence label or extra terms overriding
the provenance. The evaluation returns scenario eligibility separately
from real eligibility; the authenticated-bank gate continues to refuse
this fixture. The external-evidence classification is a declared input,
not a cryptographic verification mechanism. Actual bank evidence remains
necessary for execution, lender reliance or HOLD exit. This quote does not
supply project integration, Monte Carlo calibration or commercial advice.

## Fixed-senior-financing comparison and reporting (continuation)

The opt-in `conf/trade_finance_assessment_2060.yaml` specifies the model
scenario, owner-authorized synthetic quote, WBS allocation and explicit
assumptions for two additional hypothetical structures. Neither the new
assessment nor its reporting imports alter the canonical pipeline. The
named procurement principal is removed once from the baseline time-zero
cash flow and reinserted at its payment date; gross levy-inclusive CAPEX
outside the allocation is preserved. Existing fee overlap must be declared.
The senior financing schedule is frozen and its canonical valuation and
coverage statistics reconciled; no resizing, operating tax or depreciation
change, default, FX revaluation, or post-COD credit is inferred. Post-COD
trade settlements are refused. This is an exact-day ACT/365 advisory overlay,
not an approved cash-flow/debt/tax integration or lender result.
LC faces are contingent, not borrowings. The funded-credit case separately
draws and repays principal and pays interest and funding fees. Upstream
and downstream LC settlements conserve the intermediary balance and pay
the supplier once. Gross end-of-day transaction liquidity, incremental
liquidity against the canonical time-zero assumption and refundable margin
are different measures; same-day payments are assumed nettable.

Run with the protected interpreter and repository root on PYTHONPATH:
```python
from pathlib import Path
from app.reports.trade_finance_annexure import compute, emit
data = compute(Path("conf/trade_finance_assessment_2060.yaml"), repo_root=Path.cwd())
receipt = emit(data, Path("/path/to/new/output_directory"))
```
The JSON-first run includes seed, 1,000 ordered fee-and-interest-stress trials per
alternative, full transfer and annual cashflow vectors and input hashes.
Common random numbers are used for both multipliers across alternatives; this is not calibrated
multi-factor Monte Carlo. The DBPL PDF and engine-valued workbook are
projections of the same data; neither supplies independent bank evidence.
Undefined IRRs stay undefined. Disabled-mode parity is tested across six
wind, solar, BESS and hybrid configurations. No canonical KPI, version
or scenario default is changed; separate advisory metrics are emitted.
Independent domain and assurance review, canonical tax/credit integration
and full required CI remain separate acceptance gates.

## Consolidated R3 remediation R01–R05 (2026-12-02)

Predecessor 3a6285bc: independent domain and assurance both
CHANGES-REQUESTED. The original annual ceiling inflated NPV and conflated
ordinary procurement timing with trade-finance value. The v2 overlay
uses relative model days (ACT/365 via canonical xnpv/xirr rate conversion),
with operating cash flows on the unchanged 365-day canonical grid.
Annual buckets remain additive reconciliation vectors only. Sources-and-uses
CAPEX is verified to canonical NPV within cent precision; only the subcent
rounding residual is recovered. No private CAPEX extractor is called.
Ordinary shipment-date supplier payment is a separate comparator. The
canonical disabled KPI vector remains unmodified. Economic fees reduce
unlevered project value; credit interest, funding fee, collateral and draw/
repayment affect equity only; unchanged canonical CAPEX retains the other
financing charges. Multi-sign-change dated IRRs are undefined, not zero.
The supplier settlement date is not necessarily the ordinary shipment date;
the report uses the quote's explicit shipment date.

The original baseline fee overlap is fixed, not randomly changed or
clipped when the replacement fees fall below it. A negative incremental
cost means a real modeled saving against the displaced baseline fees, not
negative gross fees. Strict deterministic calls reject excessive overlap
relative to the original quote; the stochastic path validates the original
contract once and retains fixed overlap for every draw. Separate seeds
2060 and 2061 drive independent uniform fee and interest multipliers;
principal and both LC faces are invariant. Each trial retains the multipliers,
effective overlap, dated cashflows and frozen model schedule hash.
Counts and defined/undefined quantiles are retained for project NPV, project
IRR and equity IRR. Gross contingent faces are explicitly not funded debt.
USD-only costs exclude LKR FX drift and collateral opportunity cost.
Per-run missing EPC schedule disclosures survive log deduplication.

The converter remains confirmed-LC only; multi-leg and funded transformations
are synthetic derived alternatives. Non-LC instruments, post-COD credit,
canonical tax/depreciation/levy, resizing/covenants, joint FX/collateral/
tenor stress, emit-all integration, and authentic bank evidence remain open.
Issue #2060 must not close on merging this bounded PR. No VERSION or HOLD
change; no authority to merge. Fresh exact-head independent R3 required.
