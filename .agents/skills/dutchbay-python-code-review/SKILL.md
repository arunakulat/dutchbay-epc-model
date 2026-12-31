---
name: dutchbay-python-code-review
description: Execute rigorous, multi-pass Python 3.12 code review across architecture, type contracts, numerical/financial integrity, hostile-input security, independent oracles and Pythonic craft. Use for read-only specialist review of DutchBay pull requests and local diffs.
---

# Review Python code

## Purpose and authority boundary

Execute high-signal, low-noise, evidence-backed Python 3.12 code review across `dutchbay-epc-model` and `DutchBay_RAG`. This procedure synthesizes review standards from leading systems providers (Anthropic, Google, Meta, OpenAI, Microsoft, Amazon, Stripe, Dropbox, Jane Street) and Python engineering authorities with DutchBay GWTF v3.0 guardrails.

Apply this skill strictly as a **read-only** specialist procedure (`RECRUIT-01` module 3 §1). Never edit, stage, commit, push or mutate repository files, Git refs, worktrees or GitHub state while reviewing; describe defects and illustrative fixes in findings so an independent writer reimplements them without tainting reviewer independence. This skill complements `RECRUIT-01` Domain and Assurance lanes and grants zero writer, merge, release, lender, Board, professional, publication or `HOLD` authority.

## Multi-pass Python code review protocol

Inspect diffs in six ordered passes so foundational scope or architectural flaws are caught before line-level polish (Google CL navigation; Brandon Rhodes; Meta atomic-diff discipline):

1. **Pass 0 — Scope, contract & risk triage:** Verify exact candidate commit/tree/base, Dolphin-sized single-responsibility scope (`DELIVERY-01`), semantic risk class (`R1_ROUTINE` vs `R2_LOAD_BEARING` vs `R3_CONSEQUENTIAL` under `RECRUIT-01` module 1 §3), `LESSON-01` recall (`scripts/lessons_register.py action=search`), and predecessor finding discharge. Reject scope creep, unrecorded `INTAKE-01` overlap, or mixed refactors bundled with behavioral changes.
2. **Pass 1 — Architecture & Functional-Core / Imperative-Shell:** Verify I/O is hoisted to outer boundaries (`run_*_v14.py`, `api/`, `app/`, file/network adapters) while `finance/` and `analytics/` remain deterministic, pure transformations over explicit data structures. Enforce `CCCDIR` / `ARCH-04` (`analytics.contracts_v14` result types; `analytics.evaluation_v14.evaluate_with_overrides()` as sole evaluation gateway), `ARCH-02` (`finance/irr.py` as sole IRR/XIRR/NPV source), `CLI-01` (Hydra + JSON-first stdout; zero `argparse` or new Typer/Click), `CASPER` call-time `_require_*()` guards for optional dependencies, and import-graph parity (`scripts/gen_architecture_diagram.py --check`).
3. **Pass 2 — Correctness, edge cases & numerical/type safety:** Audit Python 3.12 type contracts (`TYPE-01`, `R15`, PEP 544 `Protocol`, `TypedDict`, `Literal`, `Final`, `Self`, PEP 695 generics, union exhaustiveness via `assert_never`). Verify illegal states are unrepresentable at schema boundaries (`strict=True`, `extra="forbid"`). Challenge empty collections, off-by-one indexing (e.g., augmentation-year `year - 1 == year_index`), mutability/aliasing, mutable default arguments, late-binding closures, generator exhaustion, IEEE-754 `NaN`/`Inf` propagation, `bool`-is-subclass-of-`int` traps, currency/percentage unit scaling (`FIN-02`), and physical conservation bounds alongside monotonicity.
4. **Pass 3 — Security, resource lifecycles & hostile inputs:** Trace untrusted YAML/JSON/CSV/CLI/HTTP/filepath inputs to sinks (`OWASP`, Bandit, `DATA-01`, `SECDEP-01`). Require `yaml.safe_load` with bounded structure, `OmegaConf.to_container(..., resolve=False)` rejecting `${` interpolation tokens on untrusted CLI overrides, single-open `csv.reader(..., strict=True)` with exact row-width and unique column-role checks, anchored `re.fullmatch` positive allowlists (no ReDoS nested quantifiers or partial prefix splits), pre-coercion component `.is_symlink()` traversal checks (allowing macOS `/private` firmlinks and `Path.home()/<dir> -> /Volumes/...` mounts while blocking workspace symlink escapes and keeping restricted OEM stores outside `REPO_ROOT`), side-effect-free validation refusals, explicit network/subprocess timeouts, bounded concurrency/quotas, atomic state transitions, and context-managed descriptors.
5. **Pass 4 — Tests, independent oracles & verification (`TEST-01`, `VERIFY-01`):** Read test bodies rather than relying on pass counts or line coverage alone (Ned Batchelder). Require at least one **independent mathematical, physical or invariant oracle** not authored as a mirror of the production formula, plus a driver-responsiveness guard paired with any pinned KPI constant (`TEST-01`). Flag tautological mocks, weakened production defaults (`strict=False`, `verify_roundtrip=False`) introduced to appease stubs, exact boolean assertions on float thresholds without tolerance, ordinary-suite stochastic evaluations `> 200` (`TEST-03`), changed `tests/` files with no `ruff check` receipt (`ruff check .` covers `tests/` and `scripts/`), and missing negative controls on new validation fences.
6. **Pass 5 — Pythonic craft, clarity, performance & maintainability:** Check algorithmic complexity (hidden $O(N^2)$ loops, repeated DataFrame copies, unvectorized hot inner loops), deterministic RNG seeding (`MRM-01`), cache keys covering every consumed input with invalidation tests, narrow `try`/`except` blocks preserving exception chains (`raise ... from err`), concise Google-style docstrings (`R17`, `R24`), institutional prose compliance (`DOC-03`: no emojis or marketing hyperbole), and `DOC-02` `VERSION` + `changelog.d/` cascades (never editing `CHANGELOG.md` directly). Leave formatting and import order to Ruff, Black and isort.

## Severity taxonomy and comment craft

Optimize for precision and high signal-to-noise (Anthropic, OpenAI, Google, Microsoft). Every finding must cite exact `path:line` (or `path:start-end`), state the concrete failure mode or violated invariant, provide a minimal counterexample or live read-only reproduction receipt where feasible, and state the required remedy without supplying verbatim drop-in subject blocks that compromise `RECRUIT-01` independence:

- **`[BLOCKING]`** (`BLOCKS_CURRENT_CANDIDATE`): Provable logic, financial, physical or numerical defect; security/path/secret exposure; `DATA-01` lossy coercion or restricted-material leak; broken contract/schema or `ARCH-01`/`TEST-01`/`DOC-02`/`HOLD` violation; silent exception swallowing; or missing independent oracle on consequential logic. Must be resolved before `ACCEPT`.
- **`[MAJOR]`**: Significant architectural coupling (I/O buried in pure domain core, gateway bypass), incomplete edge-case coverage, race/timeout/quota gap, or brittle test design that weakens regression protection. Should be resolved in-PR unless explicitly dispositioned with owner, target Dolphin/issue and `HOLD` effect (`RECRUIT-01` module 3 §5).
- **`[MINOR]`**: Localized type-narrowing improvement, non-critical complexity reduction, error-message clarity (`CASPER`), or docstring completeness (`R24`). Non-blocking if recorded cleanly.
- **`[NIT]`**: Optional idiomatic polish or naming clarity that automated formatters/linters do not enforce. Prefix explicitly as `[NIT]` and never withhold approval over nits alone (Google Standard of Code Review).
- **`[QUESTION]`**: Genuine ambiguity in domain specification, source provenance, or cross-module contract requiring clarification before classifying severity.

## Python 3.12 & DutchBay defect radar

Check every changed Python module against these high-frequency repository traps (`dutchbay-engineering-lessons`, `LESSON-01`):

- **`bool` is a subclass of `int`:** `isinstance(True, int)` is `True` and `float(True) == 1.0`. Validate real scalars explicitly with `not isinstance(x, (bool, np.bool_)) and isinstance(x, (int, float, np.integer, np.floating))` before numeric coercion.
- **IEEE-754 `NaN` / `Inf` bypasses:** `NaN < 0.0` and `np.any(arr < 0.0)` evaluate to `False`, and `np.nan_to_num(x, nan=default)` turns `+inf` into `1.797e308` (pinning downstream `np.clip` to upper bounds). Always guard with `math.isfinite` / `np.all(np.isfinite(arr))` or `np.where(np.isfinite(x), x, default)` first.
- **Pydantic v2 strictness:** Require `ConfigDict(strict=True, extra="forbid")` on governed DTOs and contracts; reject `strict=False` shortcuts (`R22`, `CESSPIT`).
- **Config-first `ARCH-01`:** Reject magic numeric business constants and non-zero `.get("key", 0.14)` fallbacks (`scripts/ci/check_magic_constants.py`), workstation `/Users/...` literals, and hardcoded site stems.
- **Unit suffixes & scale traps (`FIN-02`):** Require `*_pct`, `*_years`, `*_usd`, `*_lkr`, `*_mw`, `*_mwh` suffixes; refuse ambiguous `(0, 1.0]` fractions on `*_pct` fields where `100x` scale errors hide.
- **Tabular ingestion (`DATA-01`):** Reject `pd.read_csv` with `errors="coerce"` + `.dropna()`, unchecked leading-column index shifts, or `#` comment substring scans.
- **SSOT & `HOLD` boundaries:** Keep IRR/XIRR/NPV exclusively in `finance/irr.py`; route `HOLD`-gated producers default-off (`enabled=False`) failing closed on `HOLD_UNION` / `bankable=False`; ensure **zero** retired mitigation-identifier literals in live `.py`/`.yaml`/`.html`/PDF/XLSX outputs (legacy receipt normalization strictly via SHA-256 `hmac.compare_digest` in `analytics/bankability_readiness.py`); preserve pinned top-level contract shapes (e.g., 2-key `serialize_resource_trend`) and unique `scripts/*.py` basenames for `mypy`.

## Standard code review report template

Structure every specialist review report cleanly for coordinator and `RECRUIT-01` consumption:

```markdown
## Python Specialist Code Review — <Target / PR #N>

- **Subject:** commit `<40-hex-sha>` | tree `<40-hex-sha>` | base `<40-hex-sha>`
- **Scope & Risk Class:** `<files reviewed>` | `<R1_ROUTINE | R2_LOAD_BEARING | R3_CONSEQUENTIAL>`
- **Read-Only Attestation:** Zero repository, worktree, index, ref or GitHub mutations performed.

### 1. Executive Verdict
- **Recommended Disposition:** `<ACCEPT | WITHHOLD (blocking findings) | ADVISORY_PASS_WITH_RESIDUALS>`
- **Summary:** <2–4 concise sentences stating overall code health, architectural fit, and blocking themes if any.>

### 2. Independent Verification & Oracles Executed
- `<exact read-only command / Python one-liner counterexample / invariant probe>` -> `<exact observed result>`
- `Checks not run:` `<explicit reason if any gate was outside local read-only scope>`

### 3. Findings (Ordered by Severity)
1. **`[BLOCKING]` `<path>:<line>` — `<concise defect title>`**
   - **Invariant / Failure Mode:** <what breaks, under what input/state, citing rule/lesson ID if applicable>
   - **Evidence / Counterexample:** <minimal input or trace proving the bug>
   - **Remediation Direction:** <clear structural description of the fix without co-authoring subject bytes>

### 4. Predecessor Finding & Governance Checklist
- **Predecessor Findings:** `<ID: CLOSED | RECURS | NOT_APPLICABLE>`
- **Guardrails Checked:** `ARCH-01` / `CCCDIR` / `TYPE-01` / `TEST-01` / `DATA-01` / `FIN-01..02` / `DOC-02..03` / `HOLD_UNION`
```

## DutchBay scope and authority

Apply this skill to DutchBay tasks. Read the [playbook](../../../docs/governance/python_code_review_playbook.md) and [sources register](references/sources.md) only when deeper patterns or external citations are needed. On every host, read the active checkout's `AGENTS.md`, [session routing](../../../docs/governance/agent_session_routing.md) and applicable canonical `go_with_the_flow_rules_v3_0_clean.csv` rules. Current source rules prevail over this procedural aid. Use the governed persistent Python 3.12 runtime (`/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv`) and active-checkout `PYTHONPATH` ordering required there. This skill grants no new mutation, merge, publication, professional, lender, release or HOLD authority.

Do not run package-registry installation commands or mutate the shared environment. Report missing optional backends truthfully as unavailable. Retain minimal structured evidence and protect confidential or hash-only source materials (`DATA-01`).
