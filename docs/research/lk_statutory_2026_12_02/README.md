# Sri Lanka statutory baseline and ACC predecessor research
**2 December 2026 | #1841, #2052 | Internal research; not a tax opinion or accounting compliance assertion**

## Evidence and dispositions
The nine official PDFs identified in source_manifest.json were retrieved, extracted and hashed on the authorized workstation. The original bytes remain in the private evidence directory. IRD consolidations are convenience texts; read enacted amendments and subsequent gazettes. Review of further applicable regulations, project agreements and legal opinions remains required. LKAS 16 URL supplied by the owner is an older text: paragraph 17(e) predates proceeds-before-intended-use. Do not use this edition to assert contemporary compliance. Verify the applicable CA Sri Lanka amended edition separately.

The 1.1.0 candidate is unsupported and unbound; it is a comparison of the 13 previously recorded parameter values and their source evidence, not activation. Version 1.0.0 and scenario bindings remain byte-identical. A published statutory rate in this research pack does not determine project eligibility.

| Topic | Primary source / locator | Reconciliation and gap |
|---|---|---|
| Standard CIT | IRA First Schedule 4(1)(d); Act 11/2026 s36 | 30% from 1 April 2023 subject to special categories; no project election inferred. |
| Ordinary losses | IRA s19(1), (3) | Six subsequent assessment years; restricted rate/exempt-income treatment requires separate cohorts. |
| Regular allowances | IRA s16(2)-(3A), Fourth Schedule 1–3 | Owned and used at assessment-year end; ordinary allowance capped by asset cost. Classes 1–3: 5 years; permanent structures Class 4: 20; intangibles separately Class 5. Utility equipment is not universally Class 2. Tax years are not book lives. |
| ECA | IRA Second Schedule 1(1)–(9); Act 11/2026 ss1(3),37 | Existing outside-Northern >3m to 100m USD: 100%; >100m: 150%; Northern >3m: 200%; new undertaking >250k to 3m from 1 April 2026: 100%. Expansion route under 1(1A) requires BOI agreement and specific approval. Separate assessment-year/completion period, non-stacking, and ECA loss vintages. Review three-year implementation rule and longer loss windows with counsel; no automatic project award. |
| Borrowing costs | IRA s18(2)(b),(3) | Ordinary current-year cap proportional to financial instruments and four times issued share capital/reserves; disallowed cost has its own six-year carryforward subject to unused limits. Existing Boolean deduction inadequate. Accounting IDC is separate. |
| Nonresident interest | IRA Third Schedule (i)(ii); First Schedule 10; Act 11/2026 s38(2) and s1(3) | Loan exemption conditional on foreign-currency bank remittance and domestic use, effective 1 April 2025. Legacy 10% is unconfirmed as a universal nonresident rate. Validate lender residence, treaty and exemption, do not switch defaults. |
| Dividends | IRA First Schedule 10; applicable charging sections | Recorded 15% where applicable; recipient, treaty and exemption assessment. |
| VAT | VAT Act s2, s6, s22, First Schedule Part III(b)(iii); Act 14/2026 ss2,6,17 | Standard 18%; electricity supply exempt. Input recovery depends on taxable use and applicable credit/registration conditions, not a universal relief flag. VAT on import value includes statutory 10% uplift and specified duties/cess/PAL/excise/surcharge. |
| SSCL | SSCL consolidation June 2026, First Schedule Part IA 24, Part II 1 | Generation equipment exemption includes minister-approved HS scope and qualifying CEB/pre-18-Feb-2025 agreement. Generation/supply exemption excludes specified distribution licence holders; separate capacity/service characterization, successor-law licence and import tax evidence. |
| Customs | Customs Tariff 2026 Chapter 85, 3 Nov update; preamble pp11–12 | HS 8502.31 is not a BESS/transformer/switchgear/cable default. 8507.60.90 general duty 10%; 8537.20 general duty 20% and PAL 10%; confirm tariff row, exact item, preferential origin, rates and relief at actual import date. Guide formula for VAT and SSCL uses CIF+10% and listed levies (not SSCL in VAT base). Exclude suspended/bonded/quantity-based or special commodity levy cases from simple oracle. |

The exact rational functions in screening.py are independent arithmetic oracles only. They deliberately do not calculate an actual project's tax liability, admit source evidence, replace the canonical engine or select exemptions. ECA screen is limited to new undertaking bands, not qualifying expenditure certification or aggregation policy. Section 18 screen is only current-year arithmetic; prior disallowed costs are not computed. Import oracle accepts separately declared payable duty, cess, PAL, excise and surcharge amounts. Recoverable VAT is a separate cash/receivable amount, not capital cost.

## Production gates
1. Retain actual source edition, effective date, project/entity and assessment year, source opinion/approval and scope; no assumption if missing.
2. Add project/asset component classifications and tax allowance event ledger; distinguish ordinary and ECA vintages, interest restrictions, balancing allowances and assessable charges.
3. Add invoice-level HS/origin, duty/cess/PAL/SSCL/VAT, suspension/relief and recoverable VAT; compare existing model to documented project facts. No assumed project exemption or uniform aggregate rates.
4. Reconcile the candidate with project scenarios and owner-approved financial-impact evidence before active binding; no legal assurance on model regression alone.

## Accounting successor (#2052)
Primary local standard index: https://casrilanka.com/casl/index.php?Itemid=209&id=235&lang=si&option=com_content&view=article
Regulator: https://slaasmb.gov.lk/
Comparative standards: https://www.ifrs.org/issued-standards/list-of-standards/
Local editions and effective amendments must be admitted for each entity's reporting framework (full SLFRS versus applicable SME/smaller-entity framework). No assumption that LKR is the functional currency.

| Local / comparative standard | Model acceptance scope |
|---|---|
| LKAS 16 / IAS 16 | Recognize only controlled eligible assets; exclude recoverable taxes, overhead and abnormal waste; component life/residual/available-for-use, replacement derecognition and pre-use proceeds separately recognized under amended edition. |
| LKAS 23 / IAS 23 | Qualifying asset, expenditure/borrowing/activity commencement, interruption and cessation, eligible cost versus financing IDC. |
| LKAS 12 / IAS 12 | Book carrying amount vs statutory tax base, temporary differences, exceptions, probable DTA, reversal rates; deferred tax never cash CFADS. |
| LKAS 21 / IAS 21 | Entity functional currency, transaction-date rates, settlement/retranslation versus historical asset cost. |
| LKAS 36 / IAS 36 | CGU and recoverable amount, impairment/reversal and disclosures. |
| LKAS 37 / IAS 37 | Present obligation, probability, measured restoration liability, unwinding/reassessment; distinguish contractual costs. |
| LKAS 8 / IAS 8 | Estimate changes prospective; separate policy/error handling and disclosures. |
| SLFRS 9 / IFRS 9 | Effective-interest amortised cost, fees, hedging, classification and ECL. |
| SLFRS 11 / IFRS 11 | Joint control, legal rights/obligations, joint operation vs JV; contribution not ownership. |
| SLFRS 16 / IFRS 16 | Identified asset/control, lease term, right-of-use and liability; cash rental separately. |

Screen LKAS 38/IAS 38, SLFRS 10/IFRS 10, LKAS 28/IAS 28, SLFRS 15/IFRS 15 and IFRIC 12/locally adopted interpretation where relevant. Distinguish utility-owned connection contributions, service access, own infrastructure, leases and joint arrangements. N-project asset register separates beneficiary usage/cost allocation, rights/ownership, funding and legal entity recognition. Country pack contains dated law, project pack contains contractual facts. A country basket aggregates per-entity records only at comparable dates/currencies; no cross-entity netting or pooled legal tax base.

Current #2050 model audit is not proof of LKAS/SLFRS compliance. Production ACC-01–12 activation remains gated by admitted tax/project evidence, independent review and source reconciliation; no effect on existing scenarios or HOLDs.
