---
name: dutchbay-finance-reconciliation
description: Independently reconcile DutchBay cash flow, debt, NPV/IRR and financial outputs. Use for financial changes, external benchmarks or workbook parity.
---

# Independently reconcile finance

1. Freeze case identity: source terms, cash-flow dates, currency/FX basis, nominal or real amounts, periodic or effective rates, discount convention, tax treatment and debt timing. Missing terms remain explicit unknowns; do not infer an agreement from a library default.
2. Choose an oracle with a derivation independent of the changed implementation: a closed-form small case, pre-existing benchmark, independent calculation or domain invariant. Record method lineage and shared dependencies. Another wrapper around the same calculation is not independent.
3. Keep production IRR/XIRR/NPV definitions in finance/irr.py and evaluation at the canonical gateway. Analytical checks and separately governed external benchmark artifacts must not become competing production implementations. A workbook importing Python answers is an output transport check, not recalculation.
4. Reconcile opening balance + additions + accrued amounts - payments = closing balance for the specified debt convention; trace sources and uses without double counting; distinguish project and equity cash flows. Compute debt-service coverage from the documented numerator and debt-service definition, with explicit zero-service behavior.
5. Challenge date shifts, unit scales, sign patterns, undefined or multiple IRRs and non-convergence. Pair stable pins with driver responsiveness. Do not silently turn undefined results into zero or select an IRR root without disclosure. Choose tolerances from units and materiality before comparing.
6. Consider QuantLib only for calculations whose conventions match the case. Consider PySAM for matched renewable technology/finance comparisons, with defaults surfaced and jurisdiction-specific tax/financing assumptions reconciled. Neither tool proves local legal terms or lender acceptance.
7. Deliver a metric-by-metric reconciliation with independent expected values, actuals, differences, tolerances, source/convention mapping and unresolved differences. Follow current financial change, version, changelog, oracle and independent review rules; a passing comparison changes no reliance grade.

## DutchBay scope and authority

Apply this skill to DutchBay tasks. On the owner's Mac, refresh through the unified pointer named by local startup instructions. On every host, read the active checkout's `AGENTS.md`, [session routing](../../../docs/governance/agent_session_routing.md) and applicable canonical `go_with_the_flow_rules_v3_0_clean.csv` rules. Current source rules prevail over this procedural aid. Use the governed persistent runtime and active-checkout imports required there. This skill grants no new mutation, merge, publication, professional, lender, release or HOLD authority.

Read the shared [source and dependency register](../dutchbay-skill-evaluation/references/sources.md) when selecting external tools. Skills provide procedures; their presence is not evidence of installed dependencies or demonstrated competence. Do not run registry installation commands or change the shared environment merely to activate a skill. Missing dependencies require a truthful unavailable result and the existing governed dependency workflow. Retain minimal structured evidence; protect confidential inputs.
