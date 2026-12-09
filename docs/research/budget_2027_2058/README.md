# Sri Lanka Budget 2027: Dutch Bay and Blue Whale evidence register

**Work item:** #2058 | Capability: #1353 | Engineering: #1991 | Source review: 2026-12-03.

**Scope:** Public research and disconnected opt-in advisory screening, not statutory determination, project finance source admission, grid-compliance assurance or lender/Board reliance. Preserve bankable default scenario, contracted tariff, COD, transmission CAPEX and all HOLDs. No private supplier data in this repository.

## Primary-source register

| ID | Issuer, date, locator | Source-supported finding | Unverified implementation / caveat |
|---|---|---|---|
| MPIP-41 | Sri Lanka National Planning Department; *Major Public Investment Projects 2027–2029*, cover date 2026-11-12, PDF page 45, printed page 41; https://npd.treasury.gov.lk/files/MPIP_English_2027-2029.pdf | World Bank project-preparation grant facility lists Hambantota–Monaragala 220 kV, Norochcholai–Wariyapola 220 kV **with Wariyapola GSS**, New Habarana–Kirindiwela 400 kV, and Kalmunai 132/33 kV. Facility start 2027; expected completion 2028. | Shared preparation facility, not Dutch Bay evacuation-line funding. Total Rs 504 million; 2027 Rs 300m, 2028 Rs 650m, 2029 Rs 400m: annual figures total **Rs 1,350m**, exceeding stated total; 2029 projection follows printed completion 2028. Refuse allocation or costing inference until reconciled by issuer. |
| MPIP-DCC | Same PDF, printed page 41 | Four distribution control centres / ADMS / SCADA: total Rs 8,811m; 2027 estimate Rs 5,130m. | No automatic addition to grid-strengthening umbrella budget (overlap unresolved). No project-specific benefit. |
| CEB-RFP | CEB RFP TR/REP&PM/ICB/2025/003/C dated 2025-07-30, *Volume II*, cover and section 4 (PDF page 10 / printed page 8); https://www.ceb.lk/front_img/tender_pdf/250730090727160MW_BESS_RFP_Volume_II.pdf | Competitive BOO solicitation, 160 MW / 640 MWh overall from 10 MW / 40 MWh units; 15-year operational period; flat **non-escalating LKR/MW/month** storage capacity charge **excluding VAT**. | Form does not prove contract execution, accepted bid rate, commercial equivalence of later tenders, dispatch obligations, or Blue Whale revenue eligibility. |
| BUDGET | Ministry of Finance, *Budget Speech 2027*, delivered 2026-11-12; https://www.treasury.gov.lk/web/budget-speeches/section/2027 | Budget contains energy, environment, transport and investment announcements. Prior reporting identifies Rs 26.5bn grid stability programme, Rs 3.5bn domestic solar-storage incentive and Rs 25,000/kW up to Rs 250,000 per household; also reports Rs 2.033m and Rs 1.808m/MW/month BESS bid figures. | **These amounts still require independently pinned passage/page of official Budget PDF** before modelling. Reported bid prices are not signed contractual prices. Domestic Net Plus incentive is not a utility wind+BESS entitlement; kW power must not be replaced by kWh energy. |
| PAL | Treasury 2027 tax proposal; Customs tariff lookup: https://www.customs.gov.lk/customs-tariff/ | Proposed removal of PAL on batteries used for solar-energy storage from **2027-01-01**. | No effective implementing gazette, classification ruling or eligibility for wind/BESS/integrated systems authenticated. No incentive assumed. Actual consignment HS classes and rates are outside this research. |
| WIND / ENVIRONMENT | Budget Speech and MPIP power/energy and environment sections | National wind targets, grid and coastal/climate programmes form planning context. | No inclusion of 150 MW Dutch Bay in a specific national 2029 commissioning programme and no project environmental-cost offset authenticated. |

## Wariyapola interface acceptance checklist

The Norochcholai–Wariyapola 220 kV corridor/GSS is **not** the separately proposed Dutch Bay–Wariyapola 220 kV evacuation line. Obtain and authenticate these utility-controlled records before making any engineering claim:

- [ ] Signed and revision-controlled Wariyapola 220 kV single-line diagram, available bays, busbar arrangement, line ownership and POC/metering boundary.
- [ ] Project grid-concurrence revision, technical connection agreement, MW/MVA limits, date and responsible utility signatory.
- [ ] Seasonal load flow and N-1 contingency, line/bus thermal ratings, transfer capacity, line losses and evacuation congestion/curtailment criteria.
- [ ] Fault levels and equipment withstand, sequence/protection settings, plant earthing and coordination.
- [ ] Dynamic stability, frequency response, reactive capability, compensation, flicker/harmonics, LVRT/HVRT and QSTS.
- [ ] Planned GSS works, Norochcholai–Wariyapola works, funded status, tender/award dates, commissioning dates and schedule dependency to Dutch Bay COD.
- [ ] Receipt hashes, study revision, utility permission and independently challenged conclusions.

**Status:** all above are evidence requests. The government project-preparation listing alone does not establish electrical capacity, a CEB financing guarantee, an allowable CAPEX credit or COD readiness.

## PAL sensitivity protocol

The default-disconnected module at analytics/budget_2027_advisory.py calculates only a hypothetical PAL levy difference from caller-supplied **decimal** CIF and **verified** original/effective levy rates. It refuses the pre-2027 date, missing ruling, implementing instrument, applicant eligibility determination or classification, unsupported component categories and invalid inputs. It cannot authenticate a nonempty source string; its outputs must not be used without a human legal/source admission gate. Components remain distinct: battery cells/modules, integrated BESS container, PCS, transformers, switchgear and controls. No HS code is assigned by this module. Other import VAT, duties and their cash timing are left to #1841 / statutory ledger / integrated Whale #2057.

The PAL proposal is **solar specific**. Wind+BESS or standalone storage only enters a purely hypothetical calculation when an actual eligibility determination is independently presented; do not infer the determination from a date, generic HS heading or project technology.

## BESS capacity-charge benchmark and Blue Whale segregation

The CEB tender's 15-year, flat, VAT-exclusive storage charge is a *service* benchmark, not battery procurement CAPEX. The Budget-reported **LKR 2.033m** and **LKR 1.808m per MW-month** would represent, by arithmetic only, **LKR 24.396m** and **LKR 21.696m per MW-year** (11.07% reduction, using first rate as denominator). Do not interpret the rate spread as competitive prices for equal technical or contractual scope without later tender records.

The advisory screen requires MW power, MWh energy (duration=MWh/MW), years, flat-rate and VAT status. Annual nominal capacity charge=rate LKR/MW/month × MW × 12. Its 15-year sum is undiscounted and **not guaranteed receipt, project IRR, cost of BESS or an equipment quote**. Use independent availability, dispatch, performance deterioration, augmentation, inverter replacement, merchant/contract rights, financing and loss models before further comparisons.

Blue Whale requires separate authenticated, privately retained prices for each turbine equipment variant, PV, BESS, PCS, substations, marine import/heavy jetty or barge shuttle, civil foundations, shipping and insurance, customs, O&M, lifetime battery augmentation and financing. Never infer a blended price or disclose vendor quotes in a public PR.

## Model and governance boundary

New advisory code is intentionally **not imported into any scenario, YAML jurisdiction pack, report emitter, canonical tax/CFADS/debt/MC solver or grid assessment**; no baseline KPI change occurs by execution path. Dependency integration with #1841/#2055/#2057 and authenticated grid inputs under #1075/#1076/#1078 requires separate controlled approval, source-reliance checks, exact-head test suite and independent R3 review. No automatic legal concession or government budget allocation is inferred. No merge without prior explicit owner approval.


## Successor evidence disposition — 2026-12-03

See #2058 comment 7342070763 for the prior source checkpoint and source access limitations.
The following status distinctions are mandatory; none admits a financial or grid input.

| Evidence | Public locator / page | Verified documentary finding | Withheld inference |
|---|---|---|---|
| D2842-LK implementation agreement | https://documents.worldbank.org/en/publication/documents-reports/documentdetail/099091026094511720 ; original PDF pp. 5–6 | Publisher PDF retrieved and byte-identical to owner original; preparation governance, not construction financing. | Cryptographic signature validation, grant value, eligible corridor, effectiveness, actual withdrawals and disbursements. |
| D2842-LK Letter Agreement | https://documents.worldbank.org/en/publication/documents-reports/documentdetail/099091026094534971 | Disclosure record only. | Original instrument and all operative terms. |
| WB-D2842-DFIL-20260828 | https://documents.worldbank.org/en/publication/documents-reports/documentdetail/099091026095041906 ; original PDF pp. 1–11 | Original 28 August 2026 Disbursement and Financial Information Letter retrieved; issuer PDF byte-identical to uploaded and preserved originals. Withdrawal/reporting instructions and uncompleted forms, detailed below. | Separate Letter Agreement, grant amount, effectiveness, actual disbursements including zero disbursement, Wariyapola allocation and construction finance. |
| Cabinet 2025-11-24 decision 9 | https://www.cabinetoffice.gov.lk/cab/index.php?Itemid=49&dID=13585&id=16&lang=en&option=com_content&view=article | LKR 24.06bn separate construction estimate, intention to seek AIIB financing. | Signed Wariyapola construction finance. |
| NSO interim LTPSDP submitted 2026-08-10 | https://www.pucsl.gov.lk/wp-content/uploads/2026/09/3-Letter-from-NSO-10-08-2026-Submission-of-Updated-Interim-Report-of-LTPSDP.pdf ; printed p.23, PDF p.30 | Planned upstream completion 2030. | Project-specific grid readiness, guaranteed completion or dependency. |
| P505052, ISR 2026-09-23 | https://documents1.worldbank.org/curated/en/099092326085542784/pdf/P505052-4cfc8aa8-36b0-4db1-b3df-e8375f55dce3.pdf | Separate credit IDA-78200, USD 30m original/revised, USD 0 disbursed, effective 2026-03-03, planned close 2030-07-31 (PDF p.5). | Any allocation to D2842-LK or Dutch Bay; any later disbursement. |
| BESS procurement | https://energymin.gov.lk/index.php/2026/02/03/news-05-03-02/ ; https://nso.lk/procurement/tender-notices | Approval to award standalone 160 MW/640 MWh procurement; separate 150 MW/600 MWh solar-integrated procurement. | Signed ESAs, comparable terms, realized revenue or equipment CAPEX. |

Original PDF SHA-256: `d1264cdffbb6dd67a2f5b41ae40e3a59ebe168e5e9fc9bdc362402e566481e84`.
Private successor receipt SHA-256: `2fdc8b0dd6adb6e68d63a7de82be83524629bc286aa176074ee5fe7b73a6b630`.
Receipt hash reverified 2026-12-03. Six original pages indexed in isolated SQLite FTS; literal
`quarterly` returned no hit, while `calendar quarter` returned PDF p.6. The earlier receipt did not qualify shared semantic retrieval or publisher-byte comparison. The later
publisher retrieval below resolves the byte comparison only; DMC was not modified. No private source bytes
or private supplier values are published here. `DB27-P518518-INGEST-01` remains open for the missing
instruments, independent source verification and shared semantic retrieval.

**Scheduling screen:** `upstream_schedule_screen(2029, 2030)` returns a +1 calendar-year planning
gap, not a delay forecast or an automatic COD adjustment. Even a zero or negative gap proves no
readiness. A dependency or independence conclusion requires authenticated utility-controlled SLD,
load flow, N-1, short-circuit, dynamic stability and connection/commissioning evidence. Until then
both dependence and independence remain unqualified. The MPIP full schedule validator now refuses
both over- and under-reconciliation; neither the 504m printed total nor the 1,350m annual sum is
admitted as the actual grant amount.

**Overlap disposition:** contractual storage profiles belong to #2062/#2063, statutory ledger to
#1841/#2055/#2057, and trade finance to #2060/#2061. This advisory slice does not fork or register
those contracts. No change to canonical scenarios, tariff, COD, CAPEX, PAL, DSCR or IRR.


### Publisher-original verification and cross-instrument correction (2026-12-03)

The World Bank publisher URL for the IA is
https://documents1.worldbank.org/curated/en/099091026094511720/pdf/P518518-edf9adea-59ab-4aea-b77f-c03ff9d82040.pdf.
HTTP 200, 100,516 bytes, six pages; SHA-256 matches the owner original above exactly.
This authenticates byte provenance, not the cryptographic validity of signatures or grant effectiveness.
The separate Letter Agreement remains catalogue-only. The later DFIL verification below supersedes
the earlier catalogue-only DFIL status; no synthetic terms are admitted.

P505052 ISR08470, 23 September 2026, PDF pp. 1, 3, 5–6: IDA-78200 is a separate USD 30m
credit (USD 25m infrastructure and USD 5m institutional capacity; p.1). The dated p.5 credit table
reports USD 0 disbursed and USD 30m undisbursed, effective 3 March 2026, closing 31 July 2030.
The p.3 narrative says effectiveness is pending, inconsistent with the dated p.5 status table;
retain the conflict. The report rates progress and implementation moderately unsatisfactory and
risk substantial. The p.6 association with P518518 is not a cross-instrument financial allocation.
The earlier issue-comment description of a USD 150m P505052 programme is not the amount of this
credit; do not use it as a grant, project-finance commitment, or Wariyapola construction allocation.
P505052 original SHA-256: `47774ca0a15f8581d9467ce18ccf8ac5bf3a8fba205c026585db4050e1ee0117`.

New private publisher receipt SHA-256:
`815ad41b33fc148f34e34dc2a99e1d3cc12c48870dbbb3fab7731bf3e04b31cf`.
Both originals retained outside Git, MarkItDown converted, 12 PDF pages indexed in a new isolated
SQLite FTS candidate with per-page text hashes; six page-specific retrieval checks passed and an
isolated wrong-namespace query returned zero. This is not proof of shared cross-corpus isolation,
MLX vector retrieval or legal entitlement. Sealed MLX runtime/model mounts were absent at inspection;
shared LanceDB was not modified. No Ollama service was invoked. `DB27-P518518-INGEST-01` remains
partially open for the separate Letter Agreement, financial ledger and shared semantic qualification.

### DFIL original and private local retrieval (2026-12-03)

Source `WB-D2842-DFIL-20260828` is the original **Disbursement and Financial Information Letter**,
not the separate Letter Agreement. Its issuer PDF is
https://documents1.worldbank.org/curated/en/099091026095041906/pdf/P518518-da583488-a6c7-407c-accc-8f09043e87eb.pdf.
The fresh issuer download, uploaded attachment and preserved Mac original are byte-identical:
374,324 bytes, 11 pages, SHA-256
`4cb535f387ac6844a82505959157cd64dc08d8cbacf6c28736a00370a27346ab`.
Page 2 carries a visible signature above David N. Sislen's name. Byte provenance is established;
cryptographic signature validity and legal effectiveness were not independently authenticated.

| Page | Documentary provision | Limit on interpretation |
|---|---|---|
| 1 | Dated 28 August 2026; additional withdrawal and financial information instructions for D2842-LK; expressly refers to a separate Letter Agreement. | Does not substitute for that agreement or establish its operative grant amount and eligible corridor scope. |
| 2 | Quarterly interim unaudited financial reports within 45 days; annual audited statements within six months of financial year-end. | Reporting obligations are not evidence that reports were submitted or expenditures incurred. |
| 3 | Direct payment, reimbursement and advances permitted; special commitments excluded. Direct payments require invoices/records; reimbursement and advances use the specified interim reports, with bank statements for advances. | Permitted methods do not prove applications, withdrawals or payments. |
| 3 | Segregated USD designated account at CBSL; quarterly reporting; variable ceiling based on a two-quarter IUFR forecast; US$50,000 minimum reimbursement/direct-payment applications. | Specifies an account arrangement, not proof of account opening, account balance, approved forecast or grant size. |
| 3 | Closing date refers to Letter Agreement Article III section 3.03; disbursement deadline is four months after that date. | No calendar closing date or effectiveness date is supplied here. |
| 5–6 | Uncompleted authorized-signatory form, with blank dates, names and specimen signatures. | No executed signatory appointment or authority established by the form. |
| 7–11 | Uncompleted IUFR sources/uses, activity, designated-account and expenditure templates; printed zeros and blanks retained. | Proves neither actual disbursement nor zero disbursement, contract award, invoice, grant amount or effectiveness. |

Preserve the source's internal distinctions: page 2 calls Attachment 2 a statement-of-expenditure
format, while page 7 labels it an IUFR format. The generic page 9 cash-reconciliation row mentions
SC payments, but Schedule 1 on page 3 expressly excludes special commitments; the template cannot
authorize them. Blank forms and synthetic substitutes are never executed financial evidence.

The complete original, native text, all page images, image-annex OCR and checked table labels are
retained in the existing private Dutch Bay energy-policy corpus. Governed MarkItDown conversion
preceded parsing; all 11 pages were visually inspected, and image-based tables on pages 7–11 were
rendered at 300 dpi and OCR-supplemented. Raw OCR is uncorrected and contains grid artifacts;
the original PDF and page images preserve every source cell, and OCR artifacts are not admitted
as financial values. Per-page records bind project/grant, namespace, source URL, PDF hash,
page number, text hash, image hash, extraction method and template class.

The existing local SQLite interface retains all ten historical sections exactly and adds eleven
DFIL pages. Eleven page-specific positive queries and six negative queries passed, with source/page
hash readback and database integrity verified. The private corpus manifest was rechecked for both
complete inventory and matching hashes: 45 files at this dated checkpoint. Stale private README and
catalogue status were corrected; historical receipts remain historical. Detailed bounded receipts
are linked from https://github.com/arunakulat/dutchbay-epc-model/issues/2058#issuecomment-7366085886.

Local namespace-filter negatives are not end-to-end cross-corpus isolation evidence. Shared
MLX/LanceDB semantic retrieval was **not run** because the canonical sealed runtime/model volumes
were absent. No substitute runtime, Ollama service, shared-index or DMC change was made. Independent
R2/R3 source-admission review remains **not run**; this is source preservation and local retrieval,
not independent acceptance. The separate Letter Agreement, grant amount, effectiveness, actual
disbursement ledger, Wariyapola allocation, utility studies and all existing source/reliance HOLDs
remain outstanding. This amendment changes no advisory calculations or canonical model inputs.
