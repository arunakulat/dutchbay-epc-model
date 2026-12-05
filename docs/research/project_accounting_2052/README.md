# Project-specific accounting and technology-neutral shared infrastructure
**#2052 | 2 December 2026 | Research candidate only**

Prerequisite #1841: source reconciliation draft #2053. Actual project tax eligibility, legal rights, current local accounting editions and independent review remain unadmitted. This branch is source-independent arithmetic research, not a production model change, financial statement, legal conclusion or LKAS/SLFRS compliance certificate. No runtime consumer, active jurisdiction-pack binding, project scenario, existing model result or HOLD is changed.

## Project-to-country architecture
A project binds explicitly to its reporting entity, jurisdiction, functional currency, accounting framework/edition, tax pack reference and project evidence. A country basket retains separate reporting-entity and currency sub-baskets and individual project records. A project is not necessarily a reporting entity. No cross-entity tax netting, foreign-currency addition, consolidated accounting or inference of LKR functional currency. In future production the references must resolve to versioned admitted sources and dates rather than the research fixture's declared strings.

Each invoice line has a stable event and asset identity, date, currency/minor-unit scale, gross native amounts, distinct VAT and other levies, category and evidence. The three independent gross allocations are benefit/cost, funding/payment and accounting consideration; declared asset rights are a fourth field. Every allocation conserves native minor units independently, using deterministic largest remainder, while recoverable VAT is separately rounded half-even by recipient. Foreign-currency translation is explicit at the invoice date and the entity's functional currency. A financing-versus-recognition difference is diagnostic only: never infer a receivable, equity contribution, ownership or expense. Actual clearing and interproject balances require a separately admitted contract and journals.

Direct acquisition/construction PPE is admitted into this arithmetic prototype only where separately declared proportionate rights match the accounting cost share. A shared routine O&M or general administration line is expensed only under explicit service/admin classification. Utility-owned connection contributions, lease/usage arrangements, joint-venture interests, concessions, unclassified development costs and other unresolved rights are not automatically PPE or expense. The prototype places unresolved amounts in a separate diagnostic, not an account in a financial statement. Invoice category is intentionally technology neutral. Separate legal rights, liabilities, allocation driver source and asset-level contract schedules remain necessary.

The supplied register refuses duplicate event IDs across periods and duplicate project rows in a basket. A persistent invoice identity registry across runs, transfer elimination, changes in rights over time, legal entity consolidation, lease and JV accounting require separate engineering.

## Three distinct ledgers
- Book: acquisition/recognition date, available-for-use date, component-specific useful life and residual value, straight-line elapsed-day arithmetic; pre-use construction in progress; prospective estimate-change and disposal arithmetic.
- Tax: externally supplied statutory tax base, independently determined reversal rate, ordinary temporary-difference oracle. No statutory tax allowance generator or current tax calculation, no automatic DTA recognition without explicit probability. Initial-recognition exceptions and other special bases require separate reviewed scope. Deferred tax cash effect is zero; it is not a substitute for actual current tax.
- Funding: actual declared financing cost, temporary investment income and specific qualifying-asset capitalisation for homogeneous periods with expenditure, borrowing and active preparation before availability. General borrowing pool and effective-interest accounting remain outside this oracle. Funding payment differs from book recognition and beneficiary cost.

Restoration and impairment routines demonstrate single terminal-cash-flow present value and the higher-of recoverable amount arithmetic. They do not evaluate real obligation or CGU evidence. Replacement requires a distinct new component and an explicit derecognition event; no live BESS degradation link. Amended-standard commissioning sales/costs remain separate from PPE cost, without asserting that the retrieved older LKAS 16 edition contains this amendment.

## Synthetic reference oracle
A USD 128 shared substation invoice (USD 100 acquisition, USD 10 other levies, USD 18 VAT) is allocated among wind, solar and BESS projects. Benefit shares 40:30:30, funding 70:20:10, rights/accounting 50:30:20. Declared half VAT recovery and transaction FX LKR 300/USD. The wind project funds LKR 26,880 but records only LKR 17,850 PPE plus LKR 1,350 recoverable VAT; benefit allocation is LKR 15,360. Diagnostic unsettled funding difference is −LKR 7,680; no intercompany entry is inferred. Total LKR 35,700 PPE and LKR 2,700 VAT receivable reconcile to gross funding LKR 38,400. The first two projects share one reporting entity, BESS has a separate entity. The test also changes BESS functional currency to USD and verifies that no LKR/USD totals are combined.

Additional tests cover eight types of shared infrastructure, utility-owned grid connection uncertainty, routine O&M, noncapitalizable administration, missing rights, bad FX dates, duplicate events, rounding, CIP/residual values, ordinary deferred tax, specific IDC, prospective estimate changes, derecognition, restoration, impairment and pre-use sales.

## ACC acceptance and source references
Primary local source index: https://casrilanka.com/casl/index.php?Itemid=209&id=235&lang=si&option=com_content&view=article
Regulator: https://slaasmb.gov.lk/
Comparative IFRS index: https://www.ifrs.org/issued-standards/list-of-standards/
Earlier supplied local LKAS 16: https://www.casrilanka.com/casl/images/stories/content/publications/publications/accounting_standards/bound_volume/lkas_16.pdf (older edition; see #2053 source manifest). The actual applicable current editions and amendments remain source-admission prerequisites.

| ACC | Local / comparison | Research delivery | Outstanding production scope |
|---|---|---|---|
| 01 | LKAS 16 / IAS 16, Inland Revenue Act | separate component carrying amounts and externally supplied tax base | authoritative statutory component allowance ledger, tax vintages and integration |
| 02 | LKAS 16 / IAS 16 | explicit N-project acquisition/service/unresolved classification, VAT separation | actual recognition evidence, complete WBS/journal rules, interproject clearing |
| 03 | LKAS 12 / IAS 12 | ordinary temporary differences, probable DTA, zero cash effect | exceptions, loss DTA, reversal schedules, current/deferred bridge and disclosure |
| 04 | LKAS 23 / IAS 23 | specific-borrowing eligible cost conditions | general borrowing, dated cost basis, suspension/cessation events and actual funding |
| 05 | LKAS 16 / IAS 16; LKAS 8 / IAS 8 | acquisition, available date, residual/life, prospective estimate oracle | actual approved component policy and full historical ledger |
| 06 | LKAS 16 / IAS 16 | disposal gain/loss arithmetic | W07–W09 physical augmentation/replacement event coupling and tax balancing |
| 07 | LKAS 21 / IAS 21 | transaction FX and currency-separated baskets | monetary retranslation, settlement, FX differences, presentation and lack-of-exchangeability |
| 08 | LKAS 37 / IAS 37, LKAS 16 / IAS 16 | simple PV with declared obligation/probability | full provision and remeasurement/unwinding/asset adjustment |
| 09 | SLFRS 11 / IFRS 11 | separate declared direct rights and funding, unresolved other treatments | enforceable joint control/rights/liabilities, JV/JO classification; SLFRS 10/LKAS 28 where applicable |
| 10 | amended LKAS 16 / IAS 16 | pre-use revenue and costs separate, zero PPE offset | verify local edition, actual revenue and inventory/cost measurement |
| 11 | LKAS 36 / IAS 36 | recoverable-amount arithmetic | CGU identification, impairment allocation/reversal and statements/disclosures |
| 12 | all standards | this research coverage matrix | integrated DBPL evidence annexure, no compliance certificate |

SLFRS 9 / IFRS 9 effective-interest, financial instrument classification, hedge accounting and ECL, and SLFRS 16 / IFRS 16 lease identification, right-of-use measurement and liability schedules, are mandatory applicability gates, not implemented here. Assess LKAS 38, SLFRS 15, SLFRS 10, LKAS 28 and adopted IFRIC 12 where relevant. No assumption that a utility-owned transmission line is an owned asset or concession.

## Release gate
Source admission, tax reconciliation and owner-approved financial-impact evidence precede production integration. Independent exact-head domain/assurance review, canonical ledger and emitter integration, project-specific actual source admission, cross-project deduplication and full default parity are outstanding. No merge, Ready, HOLD or F-5 release.
