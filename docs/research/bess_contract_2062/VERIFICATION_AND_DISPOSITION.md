# Envision BESS historical verification and R01/R02 disposition

Work item: #2062; capability intake #1353 comment 7348946812. Risk: R3.
Coordinator/writer: Codex 01a2372f-24e6-7463-bce2-63024312a3b9. Owner-directed
fresh exclusive worktree `BESS-2062-20261202/worktree`, branch
`feat/2062-bess-contract-profiles-20261202`. Verified base:
`005a11821d671fbdd77b2f8d287efeacc38eec62`, via fresh fetch and live ls-remote.
The clean primary checkout and remote matched; no foreign worktree was modified.

## Current verification endpoint and scope — 3 December 2026

R01.6 canonical source transcription and R02 separate strict procurement profiles
remain in this draft. The follow-on #2064 implements explicitly synthetic R03-R09
settlement, operational accounting, annual reconciliation, finance/risk integration
and output projection under the [synthetic resolution register](SYNTHETIC_RESOLUTIONS.md).
Only that register defines the chosen gap assumptions and competing alternatives.
Both official profiles still refuse contractual settlement qualification. Actual
issuer decisions, commissioning/meter evidence and reliance gates remain open.

The source-only head's prior independent review records are historical. Fresh
independent domain and assurance reviews must bind this extension's frozen object;
the writer cannot self-certify R01.7 or R3. Draft publication is the requested
engineering endpoint, not Ready, merge, release or contract qualification.

Unlike the earlier source-only candidate, the default-off synthetic path changes
opted-in annual revenue and downstream KPIs. VERSION is bumped to 15.38.0, with a
DOC-02 fragment, explicit synthetic mode/refusal controls, independent closed-form
and property oracles and both revenue-consumer parity tests. Existing scenarios
remain on their unmodified default path. Shared contract/registry/map paths require
sequential reconciliation with the concurrent finance/accounting drafts; no
path-disjoint merge-train claim is made.

Source authority: [CEB source/interpretation register](../../source_materials/ceb_bess_160mw_2025/APPENDIX_A_TRANSCRIPTION.md).
Source defects are preserved independently of synthetic interpretation. Source
files, historical originals, unrelated worktrees and the protected runtime remain
preserved.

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

All historical defects remain reproducible historical findings. The new path is a
synthetic replacement demonstration, never an in-place repair or entitlement claim.

| Finding | Synthetic engineering disposition | Actual qualification / preserved boundary |
|---|---|---|
| BESS-ERR-001 currency | LKR monetary fields, rate units and output labels enforced | Historical DOCX unchanged; no awarded rate inferred |
| BESS-ERR-002 FEC | Full Equivalent Cycles terminology and range-counting ledger tested | Certified standard and operational SOC absent |
| BESS-ERR-003 equations | Source formulas transcribed; monthly engine and closed-form oracles | Source defects and issuer ambiguities remain |
| BESS-ERR-004 double availability | Availability applied once; three revenue consumers reconcile | Historical workbook remains quarantined |
| BESS-ERR-005 total LD cap | Explicit inside/outside CEB alternatives, NSO exclusion; floor/cash identities | Issuer CEB cap inclusion/base/order still unresolved |
| BESS-ERR-006 name R | Rate explicit in input, output, units and full computation identity | Historical undefined named range unchanged |
| BESS-ERR-007 annual reconciliation | Represented-hour annual review, attributable refund and timing tested | Denominator, proration and timing remain synthetic |
| BESS-ERR-008 Appendix A qualification | Source recovered/transcribed and hash pinned; independent review required | Source recovery is not legal/issuer qualification |
| BESS-ERR-009 PDF glyphs | DBPL replacement with font receipt, extraction and visual inspection | Historical PDF preserved |
| BESS-ERR-010 MDSC definition | Contractual minimum separated from physical SoH/cost | Actual year-end ADSC absent |
| BESS-ERR-011 direct fade revenue | Opt-in settlement uses prior ADSC/MDSC; physical fade and augmentation retained separately | Default historical path unchanged; synthetic opt-in is explicit |
| BESS-ERR-012 storage ratio >1 | Storage payment fraction capped at unity; commissioned/physical consistency checked | Actual commissioning evidence absent |
| BESS-ERR-013 annual scalar | Monthly deductions and annual refund ledger feeds both finance consumers | Actual temporal settlement convention remains unresolved |
| BESS-ERR-014 GRTE/efficiency | Meter/SOC conservation, self-discharge and efficiency LD; NSO alternatives | Source hierarchy and actual eligibility evidence unresolved |
| BESS-ERR-015 functional LD | Unique event IDs, eligibility, per-event/month cap and CC nonnegativity tested | Cause classifications synthetic, not incident verification |
| BESS-ERR-016 cycles/carryover | Rainflow/half-cycle oracles, energy continuity and unused-cycle allocation | Monthly counting windows synthetic; no calibrated operational population |
| BESS-ERR-017 fixed 85% KB | CEB source tiers retained; separate NSO ESA/fixed85 branches | No synthetic precedence promoted to issuer authority |
| BESS-ERR-018 PDF overflow | House print replacement, reconciled annual table and page review | Historical one-page artifact unchanged |
| BESS-ERR-019 PCS duration | Separate CEB >=1-minute / NSO >=2-minute source profiles retained and tested | No PCS hardware test or compliance certification |

## Historical source-only numerical reproduction and its limits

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

## Remaining gates and revisit triggers

The synthetic register supplies explicit choices so implementation and numerical
verification can proceed. Those choices do not close issue #2062's issuer/source
questions: CEB cap interaction, first-year storage basis, annual denominator,
partial-year/refund timing, and NSO GRTE precedence still need authoritative decisions.
Actual meter, dispatch, commissioning, eligible loss/event and SOC records require
separate admission and review before an operational settlement can be qualified.

Fresh R3 reviews, exact-head draft checks and output inspection are recorded in the
PR Evidence pack and external evidence handover. A missing record remains NO_EVIDENCE.
Prior advisory findings are closed only by independently verified remediation.
Full-suite/coverage/Grid Study readiness and merge qualification are not substituted
by targeted checks or a green draft summary. User instruction is draft only, no merge.

The historical base/receipt numbers above remain dated evidence; the current base,
head, tree, file identities, exact commands and results live in the Evidence pack.
Issue #2062 stays open for real contractual qualification. All F-5/#1110, release,
lender and Board HOLDs remain. Synthetic completion is a bounded engineering result.
