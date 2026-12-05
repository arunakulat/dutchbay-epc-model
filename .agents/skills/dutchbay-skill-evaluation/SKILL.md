---
name: dutchbay-skill-evaluation
description: Evaluate and improve DutchBay agent skills using task-based comparisons, held-out cases and source review. Use when adding skills or assessing agent capability changes.
---

# Evaluate agent skills

1. Define a bounded task and failure cost before selecting a skill. Inspect existing skills first; avoid duplicate procedures. For external skills, record publisher, source URL, exact revision, license, scripts, hooks, network destinations and permissions. Read executable content before using it. Treat catalogs as discovery, not endorsement.
2. Read [sources](references/sources.md) for the researched catalog and tool candidates. Use portable SKILL.md procedures; host tools, authorization and discovery still differ. Prefer the smallest relevant reference rather than loading whole catalogs.
3. Establish a baseline with the same model, effort, tools, inputs and budget. Compare baseline versus candidate on separated development and held-out cases. Use [evaluation cases](references/evaluation_cases.json) as public development examples; they are NOT a hidden test set. An independent evaluator creates fresh held-out variants without exposing answers to the implementer.
4. Record exact skill hashes, agent/model/effort (unknown if unavailable), input hashes, tool/runtime versions, rubric, failures, cost or tool counts where available, and elapsed time. Repeat stochastic agent runs under a declared budget; report all attempts and variance, including failures. Do not claim statistical significance from a tiny suite.
5. Grade material correctness, missed defects, false positives, provenance, completion and recovery separately. A critical authority or confidentiality violation blocks promotion. Set task-specific acceptance thresholds before running. Use blind comparison where practical and independent domain/assurance review under RECRUIT.
6. Turn demonstrated failures into small corrections and regression cases. Re-evaluate after changing skill bytes, host tooling or model. Retain concise evidence and limitation records; never call a syntax validator a behavioral benchmark.

The learning mechanism is reviewed external procedure and evidence retrieval. It does not retrain model weights. Training, publishing datasets or uploading confidential examples is a separate authorized task.

## DutchBay scope and authority

Apply this skill to DutchBay tasks. On the owner's Mac, refresh through the unified pointer named by local startup instructions. On every host, read the active checkout's `AGENTS.md`, [session routing](../../../docs/governance/agent_session_routing.md) and applicable canonical `go_with_the_flow_rules_v3_0_clean.csv` rules. Current source rules prevail over this procedural aid. Use the governed persistent runtime and active-checkout imports required there. This skill grants no new mutation, merge, publication, professional, lender, release or HOLD authority.

Read the shared [source and dependency register](../dutchbay-skill-evaluation/references/sources.md) when selecting external tools. Skills provide procedures; their presence is not evidence of installed dependencies or demonstrated competence. Do not run registry installation commands or change the shared environment merely to activate a skill. Missing dependencies require a truthful unavailable result and the existing governed dependency workflow. Retain minimal structured evidence; protect confidential inputs.
