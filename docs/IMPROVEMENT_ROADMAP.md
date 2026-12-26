# DutchBay Institutional Tightening Roadmap

**Branch**: `feat/2345-successor-timeline-errors-roadmap`
**Status**: Living document — first incremental PR (clean successor to `#2345`)
**Owner**: Core finance / analytics maintainers
**Related**: Top-50 suggestions for lender/DFI-grade hardening

This document tracks the prioritised implementation of the 50 improvement suggestions. It is intentionally incremental: each phase produces reviewable, testable, non-breaking (or carefully gated) changes.

## Guiding principles

- Preserve existing lender-case numerical results (golden regression).
- Fail loud; never silently degrade a material number.
- Single sources of truth for IRR/NPV/WACC, timelines, and contracts.
- Strict typing on the engine surface; unit-aware names and contracts.
- Every material modelling choice has an ADR or is already documented.

## Phase 0 — Foundation (this PR)

- [x] Create clean successor branch from current `main`.
- [x] Roadmap document (this file).
- [x] `finance/timeline_v14.py` — retired in `#2883` (`W7`) after remaining unreached with zero live callers (`finance/period_grid_v14.py` remains canonical).
- [x] `finance/errors.py` — retired in `#2883` (`W7`) after remaining unreached with zero live callers (module-specific exceptions remain canonical).
- [x] Unit tests for the retired skeletons removed in `#2883` (`W7`). (`finance/irr_config.py` and `tests/finance/test_irr_config.py` retired standalone in `#2904` (`W7b`).)

**Exit criteria**: New modules import cleanly under strict `mypy`; zero behavioural change to existing cash-flow, debt, or lender-case results.

## Phase 1 — Typing & contracts (items 11–18)

- Raise mypy to near-`--strict` on `finance/` + `analytics/` core.
- Replace remaining raw `Dict[str, Any]` scenario access with typed models (Pydantic or frozen dataclasses).
- Introduce lightweight unit NewTypes (`USD`, `LKR`, `MWh`, `Percent`, `Rate`).
- Version and freeze all public result contracts; add content hashes.
- Exhaustive `match` on treatment enums.
- Typed error hierarchy adopted by IRR, debt sizing, and tax engines.
- Protocols for DebtSizer, TaxEngine, ResourceAssessment, DiscountingEngine.
- Lint rule / mypy plugin forbidding bare numeric business defaults outside constants.

## Phase 2 — Timeline & EvaluationContext (items 2, 6)

- Promote the Timeline skeleton to the single canonical time axis consumed by cash-flow, debt, tax, and reporting.
- Immutable `EvaluationContext` carrying resolved scenario, timeline, currency basis, jurisdiction pack, and run metadata.
- Eliminate ad-hoc period indexing and bridge folding outside the Timeline.

## Phase 3 — Modularity & single sources of truth (items 1, 3–5, 7–10)

- Decompose largest modules (`cashflow_v14.py`, equity waterfall, debt layer).
- Extract levered-tax fixed-point into a pure, versioned, residual-reporting solver.
- Canonical `CapitalStructure` dataclass.
- Pure-math vs orchestration separation (`finance/core/`).
- Capability / feature-flag registry.
- Resource assessment as versioned, content-addressed frozen artifact.
- Import-linter enforced dependency direction.

## Phase 4 — Numerical verification (items 19–28)

- Hypothesis property tests for IRR/NPV, sculpt, tax vintage, gearing.
- Golden lender-case regression suite with high-precision comparison.
- Independent cross-implementation checks for core math.
- Residual + iteration diagnostics on every iterative solver.
- Optional `decimal.Decimal` path for auditor-critical paths.
- Multi-root IRR diagnostics and ranking flags.
- Coverage-ratio definition registry.
- Reproducible MC seeds and full provenance.

## Phase 5 — Domain financial & energy rigour (items 29–38)

- Explicit cash-flow statement hierarchy.
- IDC / commitment fees at term-debt fidelity.
- Multi-currency debt with FX reset and optional hedges.
- Complete jurisdiction packs (fail if incomplete).
- First-class refinancing / balloon events.
- Optional working-capital / VAT timing module (clearly flagged).
- Formal IEC uncertainty budget object.
- Time-series curtailment, grid charges, availability.
- Configurable equity waterfall and lock-up tests.
- Explicit terminal-value methodology.

## Phase 6 — Performance, observability & tooling (items 39–45)

- Profiling and optional Numba/Cython on hot loops.
- Incremental evaluation for sensitivity / MC.
- Structured logging and run telemetry.
- Content-addressed artifact store.
- Auto-generated lender data-room index.
- CI numerical regression + performance budgets.
- One-command reproducible environment.

## Phase 7 — Documentation & governance (items 46–50)

- Living mathematical model specification kept in lock-step with code.
- ADRs for every material modelling choice.
- Automated contract compatibility checks.
- Reusable independent model-audit checklist.
- Explicit published modelling-scope boundary.

## Tracking

Each completed item should reference a PR and an updated golden or test. Material numerical changes require dual sign-off and a changelog fragment.

---
*Generated as the foundation of the institutional tightening programme.*
