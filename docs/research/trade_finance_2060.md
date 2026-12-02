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
