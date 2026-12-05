---
name: dutchbay-report-parity
description: Trace DutchBay run identity, units, provenance and reliance labels across API, database/result contracts, workbook and DBPL outputs. Use for cross-output reconciliation.
---

# Reconcile output contracts

1. Select one complete scenario and freeze input/config/source/model identities. Enumerate the real producers, canonical contracts and every affected consumer before changing labels or serialization.
2. Build a field mapping for run identity, scenario, model version, config/source digest, units, currency, precision, assumptions, missing-value semantics and reliance classification. Compare canonical values before presentation rounding. Do not assume a matching displayed number implies the same run.
3. Trace evaluation through API and persisted results into workbook and DBPL. Challenge stale cache, modified scenario, model-copy/serialization boundaries, null versus zero, percentage scale, currency conversion and timestamp/timezone handling. Rejection or invalidation must occur at the documented boundary.
4. Verify workbook formulas independently where recalculation is claimed; cached values and successful file opening do not prove formulas recalculated. Identify the calculation engine and version. Trace reliance/caveat labels through every output, including missing-source and failed-validation cases.
5. Use the canonical DBPL render contract and inspect rendered pages for clipping, labels and footnotes. A substitute renderer is not DBPL. Render/transport success is not finance correctness or a reliance upgrade.
6. Deliver a cross-surface reconciliation matrix, reproducible minimal failing cases, relevant targeted checks and unresolved limitations. Load-bearing contract or reliance changes require the applicable independent review lanes.

## DutchBay scope and authority

Apply this skill to DutchBay tasks. On the owner's Mac, refresh through the unified pointer named by local startup instructions. On every host, read the active checkout's `AGENTS.md`, [session routing](../../../docs/governance/agent_session_routing.md) and applicable canonical `go_with_the_flow_rules_v3_0_clean.csv` rules. Current source rules prevail over this procedural aid. Use the governed persistent runtime and active-checkout imports required there. This skill grants no new mutation, merge, publication, professional, lender, release or HOLD authority.

Read the shared [source and dependency register](../dutchbay-skill-evaluation/references/sources.md) when selecting external tools. Skills provide procedures; their presence is not evidence of installed dependencies or demonstrated competence. Do not run registry installation commands or change the shared environment merely to activate a skill. Missing dependencies require a truthful unavailable result and the existing governed dependency workflow. Retain minimal structured evidence; protect confidential inputs.
