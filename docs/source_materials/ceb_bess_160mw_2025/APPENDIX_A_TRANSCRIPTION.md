# CEB 2025 Addendum 02: Appendix A source and interpretation register

Work item: #2062. Status: recovered-source transcription candidate; not a qualified
settlement engine or contractual opinion. Original tender TR/REP&PM/ICB/2025/003/C,
160 MW/640 MWh, issue date printed 12 September 2025, 10 pages. The original scanner
PDF SHA-256 is `b1f82f6b32106f8705cfd9adf97f9280804e1062af0bcda78f7eb1f416235f6c`
(1,167,299 bytes). Handling: CEB2025-SOURCE-HANDLING-2026-12-02, defined in MANIFEST.sha256.

## Provenance and scope

Original filename: `Annex 2 - Addendum No. 2.pdf`, owner's iCloud Documents folder.
The SHA-256 identifies that binary, not an OCR derivative or this document.
Governed MarkItDown returned one newline: no usable text layer. All ten pages were
rendered and inspected; pages 3 and 4-10 govern this record. Full-page OCR is retained
separately as `addendum2.ocr-unverified.txt`; it is a discovery aid, not an equation oracle.
The original remains unchanged. No unrelated October agriculture addendum is used.

Plain-text equation spelling below preserves the visible symbols and numeric values;
ASCII subscript names render the printed mathematical typography. This is an equation
and operative-term transcription, not a claim to reproduce every typographic feature.
All source defects are retained before normalized interpretations are proposed.

## Visible equations and source constraints

| ID | Printed page | Visible source expression or term |
|---|---:|---|
| EQ-A01 | 5 | CA_h = Achieved Power Capacity (MW) / Contracted Power Capacity (MW) |
| EQ-A02 | 5 | MCA_m = (1/H) * sum(h=1..H, CA_h) |
| EQ-A03 | 6 | DA_i = Actual Charge or Discharge (MWh)_i / Scheduled Charge or Discharge (MWh)_i |
| EQ-A04 | 6 | MDA_m = (1/N) * sum(i=1..N, DA_i); DA_i <= 1 |
| EQ-A05 | 6 | MA_m = MCA_m * MDA_m |
| EQ-A06 | 6 | AA_y = (1/1) * sum(m=1..12, MA_m), visibly incomplete denominator; see SD-01 |
| EQ-A07 | 7 | Year-end MDSC schedule: Table A2 below |
| EQ-A08 | 7-8 | If MA_m >= 0.97: CC_ym = R * C_PC * ADSC_(y-1) / MDSC_(y-1) |
| EQ-A09 | 8 | If MA_m < 0.97: CC_ym = R * C_PC * (1 - 2 * (0.97 - M_m)) * ADSC_(y-1) / MDSC_(y-1); MA lettering incomplete in the printed subtraction |
| EQ-A10 | 8 | Total LD for any contract month limited to 20% of capacity charge payable for that month CC_ym |
| EQ-A11 | 8 | FEC_m > 25: GRTE=85%; 15 < FEC_m <=25: 84%; 10 < FEC_m <=15: 83%; FEC_m <=10: 82% |
| EQ-A12 | 8 | RTE_m = (D_m + S_m) / C_m |
| EQ-A13 | 9 | LDE_m = 1.5 * T * (GRT * C_m - (D_m + S_m)); final GRTE letter missing; LDE_m >=0 |
| EQ-A14 | 9-10 | LDP_m = C_ym * E * 0.01; CC lettering incomplete; E <=10; 1% per imposed event, total <=10% of monthly capacity charge |

Page 8 explicitly requires CC_ym >=0 and ADSC_(y-1)/MDSC_(y-1) <=1.
R is LKR/MW/month, fixed throughout 15 commercial operation years, no escalation
(pages 4-5). C_PC and C_SC are contracted MW and MWh respectively. Four-hour
continuous discharge at contracted MW under ambient site conditions is required
at commissioning and designed through at least the first operating year, allowing
for expected degradation (page 5).

| Completed contract year | Minimum dispatchable storage, % of C_SC |
|---:|---:|
| 1 | 97.5 |
| 2 | 95.0 |
| 3 | 92.5 |
| 4 | 90.0 |
| 5 | 87.5 |
| 6 | 85.0 |
| 7 | 82.5 |
| 8 | 80.0 |
| 9 | 77.5 |
| 10 | 75.0 |
| 11 | 72.5 |
| 12 | 70.0 |
| 13 | 67.5 |
| 14 | 65.0 |
| 15 | 62.5 |

## Operative definitions, qualifications and exceptions

- Page 5: submit expected availability to NSCC in 15-minute resolution for a rolling
  three days. Achieved capacity is the lowest magnitude, charging or discharging, of
  declared availability during an hour. NSCC must not dispatch above declared
  availability. If actual power in any 15-minute interval is below the instructed
  magnitude, that lower magnitude determines achieved capacity for the hour.
  Recognized automatic frequency response on agreed droop uses declared availability.
  H is hours in the month. The capacity and dispatch tests are separate.
- Page 6: i denotes a 15-minute scheduled nonzero-energy block. DA numerator is
  visibly labelled actual, but its prose definition erroneously calls it scheduled
  (SD-02). Charging/discharging measurement is Main Energy Meter at the Point of
  Interconnection. Dispatch for block i is issued/changed in block i-1. Seller must
  maintain constant MW through the block to achieve scheduled energy.
- Page 6: recognized automatic frequency response, in-block changes requested by
  CEB, or transmission/distribution failure, curtailment, outage or circumstances
  outside the facility's reasonable control lead to deemed availability of one for
  the affected block. N counts scheduled charge/discharge blocks in the month.
  At least 100 valid dispatch instructions are contemplated: with fewer than 100,
  MDA is deemed 100% unless the seller fails more than 50% of instructions.
  Zero instructions and the failure exception need an explicit ledger policy.
- Pages 6-7: monthly/annual availability starts at commissioning. A monthly shortfall
  below 97% attracts twice R for unavailable capacity. If annual availability meets
  or exceeds 97%, CEB reviews unavailability damages and makes applicable seller-favour
  adjustments without interest. Neither the damaged annual denominator nor partial
  years, exact timing, scope or calculation of refund is resolved here.
- Page 7: CEB maximum base allowance is 400 Full Equivalent Cycles/year, calculated
  by Rainflow from 15-minute SoC in accordance with relevant international standards.
  Unused allocation carries to the next contract year. A particular standard,
  turning-point algorithm and treatment of carryover are not invented here.
- Pages 7-8: ADSC is measured/calculated at each contract year end; MDSC is the
  minimum year-end obligation, not physical SoH or maximum storage. A shortfall
  reduces subsequent-year monthly capacity charge proportionally. The y-1 formula
  provides no explicit Year 0 measurement or complete first-year settlement rule.
- Pages 8-9: GRTE is monthly, AC-to-AC at the metering point, using the FEC tiers.
  Below GRTE, excess conversion loss costs 150% of that month's peak tariff for
  33 kV general-purpose customers. At or above GRTE, no efficiency LD or incentive.
  C_m is imported energy, D_m exported energy, S_m allowable self-discharge adjustment.
- Page 9: where CEB does not dispatch a final charged cycle fully in that month,
  undischarged energy is excluded from that month's RTE and carried into next
  month's calculation, supported by NSCC operational logs. Imported energy is not
  blindly reused as a denominator without this reconciliation.
- Page 9: outside-control prolonged grid outage or no discharge instruction for more
  than 24 h permits self-discharge adjustment at 0.1% of SoC per 24 h, from the last
  discharge while no discharge is required. Seller maintenance and seller-caused
  outages receive no adjustment. No compounding/partial-period convention is inferred.
- Pages 9-10: functional events concern applicable Functional Specifications and
  Grid Code, including frequency response. CEB may impose 1% of monthly capacity
  charge per event, capped at ten events/10%. Outside-control nonperformance,
  including grid outages or operator instructions, is excluded.
- Page 3, replacement A.05.02: PCS 110% current continuously; 120% for at least
  one minute; 150% for ten seconds and 180% for 100 ms are preferred. The repealed
  two-minute clause must not be used for this 2025 procurement.

## Source-defect register, separate from normalized interpretation

| ID | Source defect | Proposed normalized reading | Admissibility |
|---|---|---|---|
| SD-01 | p6 annual denominator visibly 1/incomplete | arithmetic mean over 12 complete contract months | UNRESOLVED; no executable annual entitlement |
| SD-02 | p6 actual-energy definition says scheduled | numerator means actual metered energy; denominator scheduled | disclosed interpretation from equation and metering clause |
| SD-03 | p9 GRT missing final E | GRTE as defined immediately below | disclosed symbol normalization |
| SD-04 | p9 C_ym missing second C | CC_ym from adjoining monthly charge definition | disclosed symbol normalization |
| SD-05 | p8 M_m incomplete MA lettering | MA_m, as preceding threshold and definition | disclosed symbol normalization |
| CG-01 | p7 availability called LD; p8 aggregate LD ceiling | inclusion/exclusion, cap base and deduction order | UNRESOLVED; NSO 2026 clarification is not CEB authority |
| CG-02 | p8 y-1 storage ratio has no Year 0 measurement | no automatic factor one or invented Year 0 | UNRESOLVED; require commissioning/contract basis |
| CG-03 | p6-7 annual/partial-year timing and adjustment detail absent | no automatic refund or annual scalar substitution | UNRESOLVED |

## Normalized equations for later independent qualification

With admissible nonnegative storage measurements and strictly positive MDSC,
the storage factor is min(1, ADSC_(y-1)/MDSC_(y-1)). Availability is
MA_m=MCA_m*MDA_m. The candidate monthly capacity expression is
max(0, R*C_PC*storage_factor*(1-2*max(0,0.97-MA_m))). This applies the
availability adjustment once. It is not net settlement while CG-01..03 remain open.

With a resolved monthly meter/carryover basis and C_m>0,
RTE_m=(D_m+S_m)/C_m and LDE_m=max(0,1.5*T*(GRTE*C_m-D_m-S_m)).
Energy must be kWh when T is LKR/kWh; MWh requires explicit multiplication by 1000.
Functional LD candidate is CC_ym*0.01*min(E,10) for nonnegative eligible imposed
event counts. The overall LD ceiling is recorded but its interaction with the
availability adjustment is not chosen. Zero-import RTE and zero-dispatch months
must fail closed until the required operational basis is supplied.

## Limitations and verification endpoint

This transcription resolves missing-source discovery, not issuer confirmation,
contract precedence, first-year/annual settlement or operational evidence. The R02
profiles remain disconnected from finance and unqualified for settlement. Independent
R3 domain and assurance must review these exact source/profile bytes; a writer's
visual pass and passing regression tests are not independent R3 certification.
