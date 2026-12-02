# Envision BESS historical verification and R01/R02 disposition

Work item: #2062; capability intake #1353 comment 7348946812. Risk: R3.
Coordinator/writer: Codex 01a2372f-24e6-7463-bce2-63024312a3b9. Owner-directed
fresh exclusive worktree `BESS-2062-20261202/worktree`, branch
`feat/2062-bess-contract-profiles-20261202`. Verified base:
`005a11821d671fbdd77b2f8d287efeacc38eec62`, via fresh fetch and live ls-remote.
The clean primary checkout and remote matched; no foreign worktree was modified.

## Verification endpoint and scope

R01.6 source/equation transcription and R02 separate strict profiles are implemented
as a disconnected candidate. R01.7 requires actual independent frozen-object domain
and assurance dispositions, retained outside the subject tree and linked from the
draft PR evidence pack. This writer record is not R3 acceptance. Contractual
settlement qualification remains blocked on the explicit source/interpretation gates.
Neither profile can return a qualified settlement result.

Source authority: [CEB source/interpretation register](../../source_materials/ceb_bess_160mw_2025/APPENDIX_A_TRANSCRIPTION.md).
All values are discovery records, not authenticated project or commissioning inputs.
The module is not imported by default finance or report paths. No live scenario,
physical degradation calculation, revenue consumer, KPI or model VERSION changes.
The required module-role registry and generated coverage map gain the disconnected
module's inventory entry only. These shared metadata paths require sequential
reconciliation with concurrent drafts; no path-disjoint merge-train claim is made.
No separate settlement engine is integrated; later R03-R09 work is not claimed complete.

## Historical source objects preserved

| Artifact | SHA-256 | Verification method |
|---|---|---|
| CEB_BESS_AddendumA_Calculator_v1.xlsx | a84a2f094b1772e657bb35c8a2bdc60a629cf6ceafea68cf78eae0eda24a626b | Original reopened read-only; stored formulas, names and labels examined; not recalculated in Excel |
| CEB_Math_Annex_CapacityCharges_v2.docx | 663dcdad59990e7ecc54fdcdd65dd08f3f57f44044466d5cc047ee616e922793 | Original OOXML text inspected, no formatting/edit; MarkItDown DOCX converter unavailable in governed runtime |
| CEB_BESS_Addendum_Math_Annex.pdf | 82add7660907075f11e7d41883f9457c3e041181486c0413fccd37af42218448 | Governed MarkItDown then both rendered pages visually inspected |

The historical files remain in the owner's Envision BESS proposals archive. Concise
formula evidence, source renders and reproduction JSON are retained privately under
`/Volumes/Data backup/DutchBay_Verification/BESS-2062-20261202/evidence/`.
Historical originals are not repaired in place or used as a contractual oracle.

## Finding-by-finding disposition

"Confirmed historical" is a completed verification finding, not correction of that
artifact. "Tracked" names remaining engineering work under #2062, not source acceptance.

| Finding | Evidence and current disposition | Remaining destination / acceptance |
|---|---|---|
| BESS-ERR-001 currency | Confirmed historical DOCX uses USD; current revenue/spec uses LKR | Historical DOCX quarantined; R08 replacement after settlement basis qualified |
| BESS-ERR-002 FEC | Confirmed DOCX defines Functional Efficiency Commitment; source says Full Equivalent Cycles | R01 transcription and KB corrected; R05 Rainflow implementation still required |
| BESS-ERR-003 equations | Historical unsupported formulas confirmed; existing annual revenue is not Appendix A settlement | R01 equation record delivered; R03 remains tracked and blocked by CG-01..03 |
| BESS-ERR-004 double availability | Workbook Calculations!C3 already derates; C8 subtracts C4 again. Inspected annual function applies scalar factor once | Historical workbook quarantined; independent R03 ledger must avoid duplicate deduction |
| BESS-ERR-005 total LD cap | Workbook has no combined 20% ceiling; inspected annual module has no complete efficiency/functional LD ledger | R02 records ceiling without resolving CEB scope; R03 cap policy needs authorized source interpretation |
| BESS-ERR-006 name R | Names list lacks R; Calculations!C3 and C4 reference it | Confirmed historical, stored formulas unqualified; R08 replacement, not original overwrite |
| BESS-ERR-007 annual reconciliation | No monthly/annual reconciliation ledger in inspected annual revenue/workbook | R02 refuses qualification; R04 requires denominator, timing, partial-year and refund evidence |
| BESS-ERR-008 Appendix A qualification | Original PDF recovered, matching hash, all ten pages inspected; missing equations transcribed | R01.6 delivered; R01.7 independent source/code review separate from issuer/contract qualification |
| BESS-ERR-009 PDF glyphs | Rendered historical PDF shows black squares in CC/GRTE/FEC subscripts | Confirmed historical; no current report-generator defect inferred; R08 qualified replacement required |
| BESS-ERR-010 MDSC definition | KB called it maximum capacity; source p8 defines Minimum Dispatchable Storage Capacity | Corrected KB; physical SoH and contractual year-end minimum explicitly separate |
| BESS-ERR-011 direct fade revenue | Current annual function multiplies revenue by mdsc_soh_for_year; source adjusts prior ADSC against prior MDSC | Reproduced conditional numerical counterexample below; R06 integration blocked pending R03/R04 |
| BESS-ERR-012 storage ratio >1 | Workbook C3 uses ADSC/MDSC without min(1,...) | Confirmed historical; source cap transcribed; no settlement activation |
| BESS-ERR-013 annual scalar | Current annual availability factor cannot reproduce monthly interim deductions then annual review | Confirmed scope gap; R03/R04 monthly ledger and timing needed |
| BESS-ERR-014 GRTE/efficiency | Current annual module does not calculate monthly energy LD; workbook manually supplies shortfall | CEB tiers transcribed, strict lookup implemented; NSO cross-volume conflict refuses lookup; R05 ledger needed |
| BESS-ERR-015 functional LD | Workbook has event formula; current annual revenue has no eligible-event/LD ledger | R01 source records 1%/event, 10% ceiling and exclusions; R05 ledger needed |
| BESS-ERR-016 cycles/carryover | Source requires 15-minute SoC Rainflow and unused-cycle carryover; physical EFC model is not proven contractual counting | R02 records source parameters; R05 algorithm/standard and operational proof outstanding |
| BESS-ERR-017 fixed 85% KB | CEB source p8 tiers 82/83/84/85 by monthly FEC | Corrected KB; NSO Volume I/ESA disagreement preserved, not resolved by this correction |
| BESS-ERR-018 PDF overflow | Rendered one-page historical summary table extends beyond right boundary and overlaps columns | Confirmed historical; R08 replacement after computation basis resolved |
| BESS-ERR-019 PCS duration | Original p3 replacement explicitly >=1 minute at 120%; repealed text says >=2 | Corrected source/profile; historical cheat-sheet/addendum companions remain superseded by this source record |

## Numerical reproduction and its limits

Existing four-module targeted regression: 219 passed in 8.39 s, exit 0, on the
verified base code. Modules: `test_bess_revenue.py`, `test_bess_project_economics.py`,
`test_bess_economics_any_scenario_1774.py`, `test_tariff_indexation.py` under tests/finance.
These include tests expecting revenue decline from physical fade. Passing is evidence
of current implementation behavior, not Appendix A compliance.

Executing `resolve_bess_specs` and `bess_revenue_lkr_for_year` with the current
`scenarios/ceb_bess_10mw_capacity_charge.yaml` reproduces the prior 15-year result:
current model LKR 3,039,129,051.55 versus a conditional benchmark LKR 3,154,500,000.00,
difference LKR 115,370,948.45 (3.65734%). Year 10 augmentation is included.
The benchmark assumes compliant availability, no other LD, full first-year payment,
and prior-year physical SoH as a proxy for measured ADSC. The input rate is an NSO
bid-level illustration, not a CEB award. This is undiscounted revenue, not NPV or a
qualified claim. It shows why physical fade and contractual payment require separate
models; it cannot authorize booking the benchmark.

Existing scalar availability function was replayed at 0, 46.9, 47, 90, 94, 96.99,
97, 97.01 and 100 percent. Expected normalized multipliers: 0, 0, 0, .86, .94,
.9998, 1, 1, 1. This does not test an integrated monthly reconciliation or LD cap.

## Explicit remaining gates and revisit triggers

- CEB cap interaction, cap basis and deduction sequence: issuer clarification or
  authorized contractual determination under CG-01, then fresh R3 numerical review.
- CEB first year/Year 0 and annual/partial-year availability: commissioning/contract
  evidence and resolved denominator/refund/timing under CG-02/03; no invented defaults.
- NSO fixed 85% Volume I versus ESA tiers: establish governing source precedence or
  written clarification before using a monthly GRTE threshold for settlement.
- R03-R05 require admissible meter, dispatch, energy carryover, allowed self-discharge,
  eligible event and cycle ledgers; zero-import/zero-dispatch behavior explicit.
- R06-R09 require full canonical cashflow/CFADS, debt and MC integration, independent
  numerical oracles, corrected Excel/PDF parity and independent end-to-end assurance.
  Existing scenario behavior is preserved until that separately reviewed change.
- R02's generic structural model does not authenticate arbitrary reconstructed policy
  combinations. Only the two committed, independently inspected discovery records
  are in scope. Procurement-specific semantic authentication is a prerequisite to
  any external-configuration or R03/R06 operational interface; the unconditional
  settlement refusal remains. Initial assurance finding ASSURANCE-2062-01 is an
  accepted residual within this bounded slice, not a waived integration gate.
- Independent R3 on this bounded source/profile candidate is not issuer interpretation,
  legal certification, full contract qualification or acceptance of R03-R09.

Issue #2062 remains open. Draft publication only; no Ready/merge request, no merge
authorization, and no #1110, F-5, release, lender or Board HOLD exit.
