---
name: dutchbay-renewable-benchmark
description: Benchmark DutchBay wind, PV and storage/hybrid calculations against explicit equivalent cases. Use for renewable-model validation, sensitivity attribution or dispatch comparisons.
---

# Benchmark renewable models

1. Define the question, case and source basis first. Record resource data, site/timezone/calendar, timestep weights, turbine/PV specifications, capacity units, availability and loss definitions. Preserve measured versus assumed provenance. Do not claim a dispatch pilot is authorized merely because an optimizer exists.
2. For wind use the existing PyWake/TopFarm integration where applicable. Hold inputs fixed while varying geometry, wind rose, rotor diameter, turbulence, deficit/superposition/blockage models. Attribute interactions when a one-factor explanation is inadequate. Separate gross/net AEP, wake loss and other losses; avoid double counting. A comparison is not site validation or bankable P90 evidence.
3. For PV use the existing pvlib integration. Trace irradiance/transposition, temperature, DC rating, inverter/AC clipping, degradation and losses. Check weather intervals, leap days, missing records, kW/MW and power-to-energy conversion. Compare matched PySAM cases only after exposing default assumptions.
4. For storage/hybrid studies consider HOPP, PySAM or PyPSA as bounded comparison tools. Specify SOC dynamics, initial/final SOC, power/energy limits, efficiency convention, degradation, availability, tariff and dispatch objective. Check energy balance, timestep units and simultaneous charging/discharging assumptions. Perfect foresight is not an operational forecast claim.
5. Record tool revisions and data hashes; disclose shared engines, libraries or input datasets that limit independence (including HOPP/PySAM relationships). Match the physical and financial model boundary before interpreting differences. Preserve current QSTS independent-CI requirements; an optimization model does not replace grid execution evidence.
6. Report controlled deltas, explained residuals, conservation and boundary checks, uncertainty assumptions and unavailable evidence. No benchmark grants lender, Board, release or HOLD authority.

## DutchBay scope and authority

Apply this skill to DutchBay tasks. On the owner's Mac, refresh through the unified pointer named by local startup instructions. On every host, read the active checkout's `AGENTS.md`, [session routing](../../../docs/governance/agent_session_routing.md) and applicable canonical `go_with_the_flow_rules_v3_0_clean.csv` rules. Current source rules prevail over this procedural aid. Use the governed persistent runtime and active-checkout imports required there. This skill grants no new mutation, merge, publication, professional, lender, release or HOLD authority.

Read the shared [source and dependency register](../dutchbay-skill-evaluation/references/sources.md) when selecting external tools. Skills provide procedures; their presence is not evidence of installed dependencies or demonstrated competence. Do not run registry installation commands or change the shared environment merely to activate a skill. Missing dependencies require a truthful unavailable result and the existing governed dependency workflow. Retain minimal structured evidence; protect confidential inputs.
