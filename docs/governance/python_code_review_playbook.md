# DutchBay Python 3.12 Code Review Playbook

## 1. Purpose, Scope, and Authority Boundary

This playbook is the authoritative technical reference for specialist Python 3.12 code review across `dutchbay-epc-model` and `DutchBay_RAG`. It pairs with the executable capability skill [`.agents/skills/dutchbay-python-code-review/SKILL.md`](../../.agents/skills/dutchbay-python-code-review/SKILL.md) and its dated [research and sources register](../../.agents/skills/dutchbay-python-code-review/references/sources.md).

This document is procedural and analytical guidance, not a replacement governance ruleset. Where any passage here differs from [`AGENTS.md`](../../AGENTS.md), [`go_with_the_flow_rules_v3_0_clean.csv`](../../go_with_the_flow_rules_v3_0_clean.csv), or active Owner instructions, the canonical ruleset and Owner instructions govern.

**Strict Read-Only and Authority Boundary (`RECRUIT-01` Module 3 §1):**
- Reviewers inspect frozen exact-object subjects (`commit`, `tree`, `base`, sorted `path<TAB>blob-SHA` manifest) in a strictly read-only posture.
- Reviewers never mutate repository files, indexes, refs, branches, worktrees, or GitHub state, and never supply verbatim drop-in code blocks for a writer to paste unchanged (which would make the reviewer a co-author and void `RECRUIT-01` independence).
- Neither this playbook nor an accepting review disposition grants merge, release, lender, Board, professional, deployment, publication, or `HOLD`-lifting authority.

---

## 2. Cross-Provider Comparative Synthesis Matrix

Modern high-reliability software organizations converge on a clear insight: **as code authoring accelerates—especially with AI-assisted development—line-by-line syntax inspection fails unless deterministic checks are pushed into automated harnesses and specialist reviewers concentrate exclusively on architecture, invariants, failure modes, security, and verification oracles.**

| Provider | Core Review Philosophy | Velocity & Diff Sizing | Verification & Signal-to-Noise Discipline | Direct DutchBay Governance Mapping |
|---|---|---|---|---|
| **Anthropic** | Continuous verification in the loop; enforce invariants via deterministic harnesses rather than bloated prompt prose. | Risk-scaled multi-agent review depth; independent subagent cross-checking. | Demand executable receipts (test runs, type checks, diffs), never self-reported prose; suppress false positives and style noise before human/coordinator escalation. | `VERIFY-01` (receipts, not claims), `RECRUIT-01` (writer vs independent reviewer separation), `SPECTRUM-01`. |
| **Google** | Improve overall **code health** with every change; never let code health regress, yet never block on unattainable perfection. | Small, self-contained CLs; fast turnaround; structured 3-step navigation (intent -> core logic -> tests/rest). | Strict distinction between blocking design/functionality defects and `Nit:`-prefixed non-blocking polish; style guide beats personal taste. | `DELIVERY-01` (Dolphin sizing), `R17`/`R24` (Google-style docstrings), `DOC-03` (matter-of-fact institutional prose), `[NIT]` vs `[BLOCKING]` taxonomy. |
| **Meta** | Stacked/atomic diffs (Sapling / Phabricator heritage) paired with machine-assisted risk routing (DRS / RADAR). | Vertical stacks of small, single-concern, independently revertable commits. | All formatting, lint, and static heuristics run pre-review; reviewer attention scales strictly with blast radius and regression risk. | `DELIVERY-01`, `REFACTOR-01..04` (4-phase Dolphin Strategy), `REVIEW-01` (`R1` single lane vs `R2`/`R3` dual lanes), `TRAIN-01`. |
| **OpenAI** | Precision-first review (`P0`/`P1` correctness & security over noisy recall) with full-repository context and execution access. | Scoped changes anchored to localized `AGENTS.md` contracts and hard CI gates. | Trace callers, configs, and runtime behavior across the entire repo rather than reading isolated diff hunks; require empirical safety/verification cases for high-consequence runs. | `AGENTS.md` gateway, `GOV-01`, `TEST-03..05` (stochastic, report, and hosted Grid Study qualification boundaries). |
| **Microsoft** | Shift-left engineering fundamentals: automate style, typing, secret detection, dependency scanning, and SAST (`Bandit`). | Focused PRs; out-of-scope legacy debt tracked in backlog issues rather than derailing clean incremental fixes. | Layered checklists covering architecture separation, idiomatic Python, explicit exception handling, and `pytest` unit/integration coverage. | `R10` (pre-commit), `R15`/`TYPE-01` (`mypy`), `SECDEP-01` (Bandit + 3-pass `pip-audit`), `RECRUIT-01` Module 3 §5 findings ledger. |
| **Amazon** | Operational Excellence (Builders' Library): design assuming partial network, disk, and downstream failures are routine. | Incremental, rollback-safe deployments with bounded blast radius. | Audit explicit timeouts, bounded retries with exponential backoff + jitter, bulkheads/quotas, and persistent atomic idempotency. | `app/api/` semaphore/rate/turbine quotas, atomic Redis `WATCH`/`MULTI`/`EXEC` state updates, side-effect-free refusals. |
| **Stripe** | Financial systems must be "boringly correct": explicit state machines, immutable audit trails, and backward-compatible versioned contracts. | Strict schema evolution behind explicit contract versions. | Reject loose boolean status flags, floating-point currency drift, and parameter-mismatched idempotency retries; enforce multi-way ledger tie-outs. | `FIN-01..02`, `CCCDIR` / `ARCH-04` (`contracts_v14`), `verify_three_statement_waterfall_tieout`, `DOC-02` (`VERSION` + `changelog.d/`). |
| **Dropbox & Jane Street** | Static type contracts at million-line Python scale (`mypy` + faithful stubs) and algebraic domain modeling ("make illegal states unrepresentable"). | Gradual -> strict typing ratchet; boundary-first schema enforcement. | Encode domain constraints into `Literal`, discriminated unions, `Protocol`, and `strict=True` runtime validators so invalid states cannot construct. | `TYPE-01`, `CESSPIT` (`VAL-01`, `R22`), Pydantic v2 `ConfigDict(strict=True, extra="forbid")`, `pandas-stubs`/`scipy-stubs`. |

---

## 3. Automated Gates vs. Specialist Review Division of Labor

Never spend specialist review tokens or human attention manually simulating a formatter, import sorter, or basic unused-import linter—**except** where a repository configuration boundary leaves a blind spot.

| Quality Dimension | What Automated Gates Catch (`R10`, `TYPE-01`, `SECDEP-01`) | Blind Spots & High-Leverage Semantic Defects Specialist Review MUST Catch |
|---|---|---|
| **Formatting & Imports** | `black`, `isort` (`profile=black`), `ruff check` (`E`, `F`, `B`), trailing-whitespace/EOF hooks. | `ruff check .` covers `tests/` and `scripts/` (`ruff.toml` excludes only `legacy` and one demo file), and `flake8-bugbear` (`B`, e.g. `B904` `raise ... from`) is gated for the whole repository. Reviewers must still see a `ruff check` receipt for the changed files. |
| **Static Type Checking** | `mypy` (`>=1.18`) with `pandas-stubs`, `scipy-stubs`, `types-PyYAML`, `types-openpyxl` checks static signatures across `analytics/`, `finance/`, and `scripts/`. | **`scripts/` basename collision trap:** `mypy` checks `scripts/` by basename; duplicate basenames break type resolution. Also: `Any` leakage across dynamic dict lookups, `bool` passing `int` annotations (`isinstance(True, int)`), and runtime JSON/YAML/CSV boundary payloads that static types never validate without `strict=True`. |
| **AST / LibCST Structural Rules** | `tests/lint/` LibCST guards ban `argparse` repo-wide, ban `Typer`/`Click` in v14 paths, confine `irr`/`xirr`/`npv` definitions to `finance/irr.py`, enforce `contracts_v14` gateway imports, and check `ARCH-01` magic constants. | Semantic duplicate re-implementations of discounting/WACC/debt math under different function names; `# arch01:` comment rationalizations applied to business assumptions rather than genuine physical/calendar constants; new cross-package imports breaking `scripts/gen_architecture_diagram.py --check`. |
| **Security & Dependency Hygiene** | `Bandit` SAST scan + 3-pass `pip-audit` (`make security`), `SECDEP-01` allowlist fence (`test_pip_audit_allowlist.py`), corpus SHA-256 manifest checks (`test_nso_corpus_manifest_integrity.py`). | Business-logic auth posture (`DUTCHBAY_ENV="production"`), ReDoS backtracking regexes, YAML/OmegaConf `${oc.env:...}` secret interpolation, symlink/TOCTOU path escapes, restricted OEM data written inside `REPO_ROOT`, and public prose paraphrasing confidential commercial terms. |
| **Tests & Coverage** | `pytest` shards, `TEST-02` coverage floor, `TEST-03` 200-evaluation MC cap, `VERIFY-01` PR receipts parser (`check_pr_receipts.py`), `INTAKE-01` link parser (`check_pr_intake.py`). | **Tautological tests** (copying the buggy formula into the assertion), missing `TEST-01` independent oracles or driver-responsiveness guards, production guard defaults weakened (`verify_roundtrip=False`) to satisfy lazy mocks, branch-combination blind spots under 100% line coverage, and plausible-looking but stale/untrue receipt table cells. |

---

## 4. Deep Python 3.12 Code Review Taxonomy & Checklists

### 4.1 Architecture, Modularity & Clean Boundaries ("Functional Core, Imperative Shell")

Following Brandon Rhodes, Gary Bernhardt, and Hynek Schlawack:
- [ ] **Hoisted I/O:** Are filesystem reads/writes, environment lookups, clocks (`datetime.now`), network calls, and database/Redis operations pushed up to outer entrypoints (`run_*_v14.py`, `scripts/`, `api/`, `app/`) while domain engines (`finance/`, `analytics/`) accept immutable inputs and return deterministic value objects?
- [ ] **Gateway & SSOT Integrity (`CCCDIR`, `ARCH-02`, `ARCH-04`):** Do consumers import result contracts exclusively from `analytics.contracts_v14` and invoke evaluation exclusively via `analytics.evaluation_v14.evaluate_with_overrides()`? Are IRR, XIRR, and NPV imported solely from `finance.irr`?
- [ ] **Config-First Discipline (`ARCH-01`, `CESSPIT`):** Are all scenario parameters, tariffs, FX assumptions, loss factors, and mode toggles loaded from governed `conf/*.yaml` or `config/*.yaml` schemas with zero hidden numeric `.get("k", 0.14)` fallbacks, zero hardcoded site stems, and zero workstation paths?
- [ ] **Optional Dependency Call-Time Guards (`CASPER`, `REFACTOR-02`):** Are optional extras (`[wind]`, `[gis]`, `[grid]`, `[api]`, `[dashboard]`) guarded with import-safe `_AVAILABLE` flags and call-time `_require_*()` helpers raising actionable errors—while `[report]` DBPL PDF rendering deliberately fails loud via `DbplDependencyError` (`DBPL-01`)?
- [ ] **Composition & Dolphin Sizing (`DELIVERY-01`, `REFACTOR-01..04`):** Does the diff prefer flat composition over deep class inheritance, keep one reversible concern per PR, use 4-phase `MOVE -> SHIM -> UPDATE -> DEPRECATE` shims for >5-file moves, and isolate dead-module retirements that still carry dedicated tests/docs into standalone PRs?

### 4.2 Python 3.12 Type System & Runtime Data Contracts

Following PEP 484/544/585/604/673/695, Dropbox `mypy` lessons, and Jane Street's illegal-state elimination:
- [ ] **Modern Python 3.12 Idioms:** Uses built-in collection generics (`list[float]`, `dict[str, Any]`), `X | None` union operators, `Self` for fluent/alternate constructors, `Final` for true module constants, and PEP 695 `type Alias = ...` / `def fn[T](...)` syntax where appropriate without `Any` escape hatches.
- [ ] **Parameter Variance & Structural Typing (`Protocol`):** Do pure functions accept abstract read-only interfaces (`collections.abc.Sequence`, `Mapping`, `Iterable`, or PEP 544 `Protocol`) rather than demanding concrete mutable `list` or `dict`, while returning concrete, narrowly typed structures?
- [ ] **Illegal States Unrepresentable:** Are mutually exclusive modes modeled as discriminated unions or `Literal[...]` enums verified with `typing.assert_never` in `match`/`if-elif-else` chains rather than bags of `Optional` fields and loose boolean flags (`all_guards_schema_submitted` kept strictly distinct from `all_evidence_independently_verified`)?
- [ ] **`dataclasses` vs. Pydantic v2 Strict Boundary:** Are internal validated domain records light `@dataclass(frozen=True, slots=True)` objects, while external/YAML/JSON/API boundary models enforce Pydantic v2 `ConfigDict(strict=True, extra="forbid")` so silent string-to-number coercion and unknown/misspelled keys fail immediately?
- [ ] **Circular-Import Hygiene (`R16`, `REFACTOR-02`):** Are type-only cross-references isolated under `if TYPE_CHECKING:` blocks or PEP 562 lazy `__getattr__` package shims without import-time side effects?

### 4.3 Data, Numerical, Financial & Physical Integrity

Following `FIN-01`, `FIN-02`, `DATA-01`, Stripe financial engineering, and DutchBay `LESSON-01`:
- [ ] **`bool`-is-`int` Guard:** Does every runtime scalar validator explicitly reject `bool` and `np.bool_` before `int`/`float` checks or coercion (`True` must never become `1.0 MW` or `year 1`)?
- [ ] **IEEE-754 `NaN` and `Inf` Defense:** Are all scalar and array inputs checked with `math.isfinite` / `np.all(np.isfinite(arr))` *before* comparison operators (`NaN < 0.0` is `False`!) and before `np.clip` (`np.nan_to_num` maps `+inf` to `1.797e308`, silently pinning clipped shear/ratios to upper caps instead of defaults; use `np.where(np.isfinite(x), x, default)`)?
- [ ] **Units & Scale Explicitness (`FIN-02`):** Do all fields carry explicit unit suffixes (`*_pct`, `*_years`, `*_usd`, `*_lkr`, `*_mw`, `*_mwh`, `*_kw`, `*_mps`)? Are ambiguous `(0, 1.0]` values rejected on `*_pct` fields where a decimal fraction (`0.08` vs `8.0%`) causes a 100× error?
- [ ] **Currency, FX & Three-Statement Tie-Out (`FIN-01`, `R6`):** Is FX treated strictly as a structured mapping (`start_lkr_per_usd`, `annual_depr`), authored on a single FX basis upstream of Monte Carlo to prevent double-conversion, distinguishing `0.0` from `None` on non-convergent IRR, and wired through `schema_guard`, held-MC parity, `finance/debt_v14.py` re-exports, and `verify_three_statement_waterfall_tieout`?
- [ ] **Physical & Spatial Domain Invariants:**
  - *Tabular curves:* Physical lower/upper bounds (`0.0 <= ws_mps <= 100.0`, calm-air zero power, `0 <= cut_in < cut_out`) enforced alongside strict monotonicity.
  - *BESS & dispatch:* Same-timestep charge/discharge LP relaxation overlap checked and re-solved via binary MILP complementarity when `sell_price * rte > charge_cost`; monthly SoH continuity (`physical[m+1].soh_start == physical[m].soh_end`) and `int(event["year"]) - 1 == year_index` augmentation indexing verified; distinct physical energy custody buckets preserved; solver receipts bound to ordered inputs *and* deterministic outputs.
  - *Grid & GIS:* OpenDSS Sri Lanka models explicitly set `Set DefaultBaseFrequency=50` (not default 60 Hz); complex vector impedance `|Z_src + Z_conn|` reconciled with explicit `source_rx`; real coordinate warps performed rather than relabeling `EPSG:4326` affines as `EPSG:32644`; `RegularGridInterpolator` guarded against extrapolation outside coarse cell-centre hulls; `Resampling.bilinear` used for continuous DEMs vs `Resampling.nearest` for categorical land-cover rasters.

### 4.4 Concurrency, Async, I/O, Resource Lifecycles & Operational Resilience

Following the Amazon Builders' Library, Luciano Ramalho, and Brett Slatkin:
- [ ] **Deterministic Context Cleanup:** Are all files, sockets, temporary directories, database connections, and locks managed via `with` / `async with` or `contextlib.ExitStack`, with explicit `encoding="utf-8"` on every text open?
- [ ] **Explicit Timeouts & Bounded Retries:** Does every `httpx`/`requests` client, RPC stub, database query, and `subprocess.run` declare an explicit non-infinite `timeout`? Do retry loops bound attempt counts and apply exponential backoff + jitter at a single architectural layer?
- [ ] **Concurrency Quotas & Bulkheads:** Are worker pools, async tasks, and expensive API endpoints (`num_turbines`, ERA5 batch spans, sync compute semaphores) bounded per subject so timed-out shielded workers or oversized payloads cannot exhaust memory, threads, or file descriptors?
- [ ] **Atomic State Transitions & Idempotency:** Are shared state updates (e.g., `RedisJobStore` quotas, job state machines, file writes via atomic temp-file + `os.replace`) free of check-then-act (TOCTOU) read-modify-write races?
- [ ] **Ephemeral Runtime Logging (`AGENTS.md`):** Are routine `INFO` logs suppressed inside hot Monte Carlo / time-series loops (preventing multi-megabyte stdout/disk bloat), keeping durable artifacts restricted to structured validation facts, hashes, and governed outputs under `outputs/` (`R20`)?

### 4.5 Security, OWASP, Deserialization & Hostile Inputs

Following OWASP Cheat Sheets, Bandit/CWE taxonomies, `DATA-01`, and `SECDEP-01`:
- [ ] **Safe Deserialization & Interpolation:** Zero `pickle`, `eval`, `exec`, `yaml.load` (without `SafeLoader`), or `subprocess(..., shell=True)` on untrusted inputs. Are Hydra/OmegaConf CLI inputs converted via `OmegaConf.to_container(..., resolve=False)` rejecting `${` tokens so `${oc.env:...}` cannot exfiltrate secrets?
- [ ] **Whole-Token Positive Allowlists (`re.fullmatch`) & ReDoS Safety:** Are unit headers, identifiers, and signed numeric workbook cells validated via bounded-length, anchored `re.fullmatch` positive allowlists rather than porous denylists (`mph|knots`), `re.match` prefix checks, or `.split(",", 1)[0]` truncations? Are regexes free of nested quantifiers `(a+)+`?
- [ ] **Lossless Strict Tabular Parsing (`DATA-01`):** Does governed CSV parsing use single-open `csv.reader(..., strict=True)` with exact per-row column-count enforcement, unique column-role checks, and structured `# key,value` metadata slots—never `pandas.read_csv` with silent leading-column index shifting or `errors="coerce"` + `.dropna()`?
- [ ] **Symlink, Traversal & Restricted-Store Protection:** Do filesystem guards inspect path components with `.is_symlink()` *before* `.resolve()` or `mkdir()`, use `O_NOFOLLOW` / side-effect-free refusals, permit legitimate macOS `/private` firmlinks and `Path.home()/<dir> -> /Volumes/...` mounts while rejecting workspace symlink escapes, and verify that restricted/hash-only OEM importers refuse any target inside `REPO_ROOT`?
- [ ] **HTTP Authority, Constant-Time Digests & Timezone Awareness:** Do `Host`/`Origin` parsers reject userinfo (`user@host`), paths/queries, and malformed IPv6 (`ValueError` -> `403`)? Are legacy receipt hashes and auth tokens compared via `hmac.compare_digest`? Are all timestamps timezone-aware UTC (`datetime.now(timezone.utc)`) with raw sub-microsecond qualification applied *before* parser normalization?

### 4.6 Testing, Independent Oracles, Coverage & Mutation Discipline

Following `TEST-01..05`, `VERIFY-01`, Ned Batchelder, and `dutchbay-python-verification-performance`:
- [ ] **Independent Mathematical / Domain Oracle (`TEST-01`):** Does every financially or physically material change answer to an oracle derived independently of the production code (closed-form analytic case, conservation identity, pre-existing benchmark, or algebraic Hypothesis property) rather than duplicating the newly written formula inside the test?
- [ ] **Driver-Responsiveness Guard (`TEST-01`):** Is every pinned KPI regression constant paired with a perturbation check proving the output still moves with its underlying physical/financial driver (catching frozen return constants)?
- [ ] **Tolerance Discipline over Fragile Float Booleans:** Do tests assert continuous financial/physical quantities with justified `pytest.approx` / `math.isclose` tolerances rather than pinning exact boolean outcomes on float boundaries (`dscr_min >= 1.30`) that flip on sub-ULP platform drift?
- [ ] **Zero Weakened Production Guards for Mock Convenience:** Did the author keep production defaults fail-closed (`strict=True`, `verify_roundtrip=True`) and test caller-level refusal across *all* sibling ingress callers rather than flipping a production default to let a minimal mock pass?
- [ ] **Negative Controls & Branch Combinations:** Does every new lint fence, schema guard, or security filter include a hostile negative control proving the guard actually fires (`VERIFY-01` item 5), covering empty inputs, boundary conditions, and interacting branches beyond bare line coverage?
- [ ] **Suite & Environment Isolation (`TEST-03`, `TEST-04`):** Do ordinary tests cap model evaluations at `<= 200` with explicit deterministic seeds (`MRM-01`), write exclusively to `tmp_path`, resolve repo paths via `Path(__file__).resolve().parents[N]`, and test subprocess/PDF helpers under clean Ubuntu-equivalent tool availability (`PATH="/usr/bin:/bin"`, `shutil.which("pdffonts") -> None` fallback via `pymupdf`)?

### 4.7 Performance, Algorithmic Complexity & Caching

Following `dutchbay-python-verification-performance`, Brett Slatkin, and Raymond Hettinger:
- [ ] **Asymptotic & Allocation Hygiene:** Flag hidden $O(N^2)$ list membership scans (replace with `set`/`dict`), repeated `DataFrame` concatenation inside loops (accumulate rows as tuples/dicts and construct once), and redundant disk/YAML re-parses inside trial loops.
- [ ] **Vectorization & Numerical Stability:** Prefer vectorized NumPy/SciPy operations over Python-level element loops on 8,760-hour or multi-trial arrays, preserving float64 precision, calm-denominator floors, and deterministic axis reductions.
- [ ] **Complete Cache Identity & Invalidation:** When `@functools.lru_cache` or persistent artifact caching is used, does the cache key include *every* consumed config, scenario, schema version, and file digest—backed by an explicit cache-invalidation test and zero mutable return-value aliasing?

### 4.8 Readability, Pythonic Idioms & API Ergonomics

Following PEP 8/20/257, Luciano Ramalho, Raymond Hettinger, and Real Python:
- [ ] **Guard Clauses & Low Cognitive Complexity:** Flatten deeply nested conditionals with early returns/refusals; replace sprawling `if/elif` chains or magic tuple indices (`res[3]`) with named dataclasses, `TypedDict`, or dictionary/protocol dispatch.
- [ ] **Mutability, Aliasing & Iterator Safety:** Never use mutable default arguments; avoid mutating caller-owned collections in place (or return `None` if explicitly an in-place mutator, matching `list.sort()` vs `sorted()`); use `zip(..., strict=True)` so unequal sequence lengths never truncate silently; guard against single-pass generator exhaustion and late-binding loop closures.
- [ ] **Exception Chaining & Actionable Diagnostics (`CASPER`):** Keep `try:` blocks minimal (wrapping only the statement expected to fail), catch specific exceptions, chain causes via `raise DomainError(f"path={cfg_path}: ...") from exc`, and never swallow errors with bare `except Exception: pass`.
- [ ] **Docstrings & Institutional Prose (`R17`, `R24`, `DOC-03`):** Verify concise Google-style docstrings (`Args`, `Returns`, `Raises`) on public modules, classes, and functions, with zero emojis, zero marketing language, and zero retired mitigation-identifier literals anywhere in live outputs.

---

## 5. DutchBay EPC Model & `DutchBay_RAG` Governance Integration

Every specialist Python review must reconcile code changes against repository-specific cascades before recommending `ACCEPT`:

1. **`RECRUIT-01` & `REVIEW-01` Risk & Attestation Discipline:** Confirm `Risk class:` matches highest semantic consequence (`R2` default when unsure; `R3` mandatory for KPI/finance changes or `config/qualification/audit_evidence_admissions.yaml` touches). Verify `Evidence pack` blob hashes match the frozen candidate commit and ensure Cycle 1 `WITHHOLD` records remain posted unedited before Cycle 2 re-review (`S-A5-02`).
2. **`DOC-02` & Scenario/Digest Pin Cascades:**
   - Any PR capable of moving IRR, DSCR, NPV, or covenant logic must include a `changelog.d/` fragment (never editing `CHANGELOG.md`) and bump `VERSION` + `pyproject.toml`, cascading cleanly to `engine_identity`, `analytics/grid/synthetic_feeder_placeholder.{py,yaml}`, feeder manifest tests, and D3C digests.
   - Touching `finance/three_statement.py`, `finance/debt/layer.py`, `finance/debt/plan.py`, or `analytics/pipeline_v14_enhanced.py` requires verifying the committed `#1893` exit-evidence SHA-256 digest pin test under `tests/finance/`; adding `scenarios/what_if/*.yaml` updates `runnable_scenarios_scanned`; editing `scenarios/dutchbay_wind_bess_2026.yaml` requires refreshing `test_p90_recomputed_downside_1836.py`.
   - Adding cross-package imports requires updating `docs/ARCHITECTURE.md` and `docs/architecture_import_graph.mmd` (`scripts/gen_architecture_diagram.py --check`).
3. **`DATA-01` Corpus Manifests & Disclosure Surface:** Verify nested `MANIFEST.sha256` edits refresh parent pins (`scripts/analysis/refresh_corpus_manifest.py`), record zero gitignored paths, and never leak confidential/hash-only commercial terms into docstrings, tests, changelogs, or review records themselves.
4. **`HOLD_UNION` & Retired Identifier Hygiene:** Verify externally `HOLD`-gated producers default to `enabled=False` and fail closed on `HOLD_UNION` / `bankable=False`; ensure zero retired mitigation-identifier strings appear in live code, configs, HTML, PDF, or XLSX surfaces; preserve active `HOLD`s (`#1110`, `v15.6.1`, `HOLD-79-80`, `HOLD-1110`, `TEST-02 NOT_READY`, `#924`, Met Mast `617725`).
5. **`DutchBay_RAG` Cross-Repository Differences:** When reviewing `arunakulat/DutchBay_RAG`, enforce its stricter rules: never spell out the three EPC framework acronym expansions (`CASPER`, `CESSPIT`, `CCCDIR`) in tracked RAG files, never delete functions during refactors (`REFACTOR-01`), and remember RAG requires explicit per-PR Owner merge approval (no `MERGE-01` standing self-merge).
6. **`LESSON-01` Recall & Capture:** Query `scripts/lessons_register.py action=search` before reviewing unfamiliar subsystems, and recommend recording a sanitized `docs/governance/lessons/<id>.yaml` entry whenever a review uncovers a reusable defect class.

---

## 6. Concrete Python 3.12 Anti-Pattern -> Preferred-Pattern Catalogue

### 6.1 Scalar Validation, `bool`-as-`int`, and `NaN` / `Inf` Guards

```python
# ANTI-PATTERN: bool passes isinstance(..., int); NaN bypasses `< 0.0`; nan_to_num turns +inf into 1.79e308
def parse_wind_shear(raw: object, ws_hi: np.ndarray, ws_lo: np.ndarray, z_hi: float, z_lo: float) -> np.ndarray:
    if not isinstance(raw, (int, float)) or raw < 0.0:  # True -> 1.0 passes; float("nan") < 0.0 is False!
        raise ValueError("Invalid default shear")
    alpha = np.nan_to_num(np.log(ws_hi / ws_lo) / np.log(z_hi / z_lo), nan=float(raw))  # ws_lo == 0 -> +inf -> 1.79e308!
    return np.clip(alpha, 0.0, 0.40)  # +inf silently pins to 0.40 instead of default `raw`


# PREFERRED (Python 3.12): Reject bool explicitly, check finiteness & height ratio, guard denominators & non-finite ratios
import math
import numpy as np
import numpy.typing as npt


def parse_wind_shear(
    default_shear: object,
    ws_hi_mps: npt.NDArray[np.float64],
    ws_lo_mps: npt.NDArray[np.float64],
    *,
    z_hi_m: float,
    z_lo_m: float,
    min_wind_mps: float,
    max_shear: float,
) -> npt.NDArray[np.float64]:
    if isinstance(default_shear, (bool, np.bool_)) or not isinstance(
        default_shear, (int, float, np.integer, np.floating)
    ):
        raise TypeError(f"Expected finite real scalar for default_shear, got {type(default_shear).__name__}")
    fallback = float(default_shear)
    if not math.isfinite(fallback) or not (0.0 <= fallback <= max_shear):
        raise ValueError(f"default_shear={fallback} outside [0.0, {max_shear}]")
    if not (math.isfinite(z_hi_m) and math.isfinite(z_lo_m)) or z_lo_m <= 0.0 or z_hi_m <= z_lo_m:
        raise ValueError(f"Invalid measurement heights z_lo_m={z_lo_m}, z_hi_m={z_hi_m} (require 0 < z_lo_m < z_hi_m)")
    if not (np.all(np.isfinite(ws_hi_mps)) and np.all(np.isfinite(ws_lo_mps))):
        raise ValueError("Wind speed arrays contain non-finite values")
    if np.any(ws_hi_mps < 0.0) or np.any(ws_lo_mps < 0.0):
        raise ValueError("Wind speed arrays contain negative physical speeds")

    ln_z_ratio = math.log(z_hi_m / z_lo_m)
    valid_denom = (ws_lo_mps >= min_wind_mps) & (ws_hi_mps > 0.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        raw_alpha = np.log(np.where(valid_denom, ws_hi_mps / ws_lo_mps, 1.0)) / ln_z_ratio
    safe_alpha = np.where(valid_denom & np.isfinite(raw_alpha), raw_alpha, fallback)
    return np.clip(safe_alpha, 0.0, max_shear)
```

### 6.2 Strict Boundary Schemas (`CESSPIT` & `ARCH-01` Config-First)

```python
# ANTI-PATTERN: Lax coercion, extra keys ignored, magic non-zero fallback, ambiguous percentage scale
from pydantic import BaseModel


class TariffConfig(BaseModel):
    escalation_pct: float = 0.05  # Ambiguous 0.05 vs 5.0%; magic default violates ARCH-01!


def read_tax(cfg: dict) -> float:
    return float(cfg.get("corporate_tax_pct", 30.0))  # Hidden non-zero fallback violates ARCH-01 / VAL-01


# PREFERRED (Python 3.12 + Pydantic v2): Strict schema, extra="forbid", explicit unit-scale validation, no hidden defaults
from typing import Literal
from pydantic import BaseModel, ConfigDict, field_validator


class TariffConfig(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    currency: Literal["LKR", "USD"]
    base_tariff_per_kwh: float
    annual_escalation_pct: float

    @field_validator("base_tariff_per_kwh", "annual_escalation_pct")
    @classmethod
    def _validate_finite(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("Tariff parameters must be finite")
        return v

    @field_validator("annual_escalation_pct")
    @classmethod
    def _reject_fraction_scale_ambiguity(cls, v: float) -> float:
        if 0.0 < v <= 1.0:
            raise ValueError(
                f"annual_escalation_pct={v} is in ambiguous (0, 1.0] range; supply percentage points (e.g. 5.0 for 5%)"
            )
        return v
```

### 6.3 Lossless Tabular Ingestion & Positive Allowlists (`DATA-01`)

```python
# ANTI-PATTERN: pandas silent coercion/dropna, prefix split ignoring trailing qualifiers, substring comment scan
import pandas as pd


def load_power_curve_bad(path: Path) -> pd.DataFrame:
    text = path.read_text()  # Missing encoding="utf-8"
    if "DOC-000123 Rev A" not in text:  # Matches "# superseded DOC-000123 Rev A"!
        raise ValueError("Missing doc ID")
    df = pd.read_csv(path, comment="#")  # Extra comma shifts columns into index; duplicate cols become power.1
    df["kw"] = pd.to_numeric(df["kw"], errors="coerce")
    return df.dropna()  # Violates DATA-01: silently drops corrupted source rows!


# PREFERRED (Python 3.12): Single-open strict CSV reader, exact column order/widths, anchored re.fullmatch allowlist
import csv
import math
import re
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Final

_EXPECTED_HEADERS: Final[list[str]] = ["wind_speed_mps", "power_kw"]
_UNIT_HEADER_RE: Final[re.Pattern[str]] = re.compile(r"^(wind_speed_mps|power_kw)$")


@dataclass(frozen=True, slots=True)
class PowerCurveTable:
    document_id: str
    points_mps_kw: tuple[tuple[float, float], ...]


def load_power_curve_strict(csv_path: Path) -> PowerCurveTable:
    metadata: dict[str, str] = {}
    rows: list[tuple[float, float]] = []
    header: list[str] | None = None

    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle, strict=True)
        for line_no, fields in enumerate(reader, start=1):
            if not fields:
                raise ValueError(f"{csv_path}:{line_no}: empty line forbidden in governed table")
            first = fields[0].strip()
            if first.startswith("#"):
                if header is not None or len(fields) != 2:
                    raise ValueError(f"{csv_path}:{line_no}: malformed metadata slot")
                key = first.removeprefix("#").strip()
                if key in metadata:
                    raise ValueError(f"{csv_path}:{line_no}: duplicate metadata key {key!r}")
                metadata[key] = fields[1].strip()
                continue
            if header is None:
                if not all(_UNIT_HEADER_RE.fullmatch(c) for c in fields) or fields != _EXPECTED_HEADERS:
                    raise ValueError(
                        f"{csv_path}:{line_no}: expected exact ordered headers {_EXPECTED_HEADERS!r}, got {fields!r}"
                    )
                header = fields
                continue
            if len(fields) != len(header):
                raise ValueError(f"{csv_path}:{line_no}: expected {len(header)} columns, got {len(fields)}")
            ws_mps, kw = float(fields[0]), float(fields[1])
            if not (math.isfinite(ws_mps) and math.isfinite(kw)) or not (0.0 <= ws_mps <= 100.0) or kw < 0.0:
                raise ValueError(f"{csv_path}:{line_no}: out-of-domain physical point ({ws_mps}, {kw})")
            rows.append((ws_mps, kw))

    doc_id = metadata.get("document_id", "")
    if not re.fullmatch(r"DOC-\d{6} Rev [A-Z]", doc_id):
        raise ValueError(f"{csv_path}: invalid document_id={doc_id!r}")
    if len(rows) < 2 or any(b[0] <= a[0] for a, b in pairwise(rows)):
        raise ValueError(f"{csv_path}: wind_speed_mps must be strictly increasing with >=2 points")
    return PowerCurveTable(document_id=doc_id, points_mps_kw=tuple(rows))
```

### 6.4 Functional Core / Imperative Shell & `TEST-01` Independent Oracle

```python
# ANTI-PATTERN (Tautological Test): Copies the production formula into the test and pins a raw float boolean
def test_dscr_bad() -> None:
    cfads, service = 130.0, 100.0
    result = compute_period_dscr(cfads_lkr=cfads, debt_service_lkr=service)
    assert result == cfads / service  # Tautological copy of implementation!
    assert (result >= 1.30) is True   # Sub-ULP float boundary flip risk; zero zero-service edge check


# PREFERRED (`TEST-01`): Closed-form independent conservation check + responsiveness guard + zero-service contract
import pytest


def test_dscr_closed_form_and_responsiveness() -> None:
    # 1. Closed-form analytic case (390M CFADS over 200M principal + 100M interest = 1.30x)
    base_dscr = compute_period_dscr(cfads_lkr=390_000_000.0, debt_service_lkr=300_000_000.0)
    assert base_dscr == pytest.approx(1.30, rel=1e-12)

    # 2. Driver-responsiveness guard (perturbing CFADS downward strictly decreases DSCR)
    stressed_dscr = compute_period_dscr(cfads_lkr=360_000_000.0, debt_service_lkr=300_000_000.0)
    assert stressed_dscr < base_dscr
    assert stressed_dscr == pytest.approx(1.20, rel=1e-12)

    # 3. Zero debt-service edge contract (FIN-01: distinguish None/undefined from 0.0)
    assert compute_period_dscr(cfads_lkr=390_000_000.0, debt_service_lkr=0.0) is None
```
