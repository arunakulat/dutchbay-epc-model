---
name: dutchbay-python-verification-performance
description: Strengthen DutchBay Python correctness and performance with property/stateful testing, focused mutation testing and profiling. Use for recurring defects or measured bottlenecks.
---

# Verify and profile Python

1. Establish the concrete defect or benchmark workload and relevant consumers. Inspect existing Ruff, mypy, Hypothesis and Pandera configuration before adding tools or gates. Use current supported APIs and strict data contracts.
2. With Hypothesis, encode domain properties and state transitions, not copies of implementation formulas. For configure/evaluate/mutate/export sequences, test invalidation, identity and serialization. Include malformed inputs, boundary values, units, non-finite values and replayable counterexamples where relevant. Generated cases must remain inside the repository's ordinary-test execution limits; qualification runs are separate.
3. For a small mutation-testing pilot, assess mutmut compatibility and availability first. Limit the exact module and test selection. Mutation occurs only in an owned isolated worktree, never primary main or another writer's checkout. Record killed, surviving, equivalent/invalid and timed-out mutations distinctly. Investigate meaningful survivors; a mutation score is not proof of finance correctness. Do not auto-apply generated mutants.
4. Profile a representative fixed workload using py-spy when available and permitted, or existing standard-library profiling. Avoid capturing unrelated process data. Record scenario/config/input identities, seed, hardware, runtime, warm-up policy, repetitions and output metrics. Keep raw diagnostic captures temporary unless required as evidence.
5. Change one measured bottleneck at a time. Evaluate vectorization, caching or parallelism only against observed costs. Cache identity must include all consumed scenario/source/model inputs and have invalidation tests. Compare numerical outputs under justified tolerances, not speed alone. Preserve deterministic RNG semantics and thread/process ownership.
6. Report baseline and candidate timing distributions, numerical deltas, memory evidence if measured, and checks not run. Distinguish declared dependency, installed distribution, importable backend and executed evidence.

## DutchBay scope and authority

Apply this skill to DutchBay tasks. On the owner's Mac, refresh through the unified pointer named by local startup instructions. On every host, read the active checkout's `AGENTS.md`, [session routing](../../../docs/governance/agent_session_routing.md) and applicable canonical `go_with_the_flow_rules_v3_0_clean.csv` rules. Current source rules prevail over this procedural aid. Use the governed persistent runtime and active-checkout imports required there. This skill grants no new mutation, merge, publication, professional, lender, release or HOLD authority.

Read the shared [source and dependency register](../dutchbay-skill-evaluation/references/sources.md) when selecting external tools. Skills provide procedures; their presence is not evidence of installed dependencies or demonstrated competence. Do not run registry installation commands or change the shared environment merely to activate a skill. Missing dependencies require a truthful unavailable result and the existing governed dependency workflow. Retain minimal structured evidence; protect confidential inputs.
