# Shared capability skills and next-login procedure

Work item: [#2056](https://github.com/arunakulat/dutchbay-epc-model/issues/2056).
This is procedural guidance, not a new governance source. Current owner instructions,
AGENTS.md and the canonical GWTF rules govern. No skill grants writer, review, merge,
release, lender, Board, publication or HOLD authority.

## Canonical content

The nine capability skills live in `.agents/skills/`. Claude's `.claude/skills/` aliases resolve to
the canonical files; they contain no forked text. File aliases preserve normal directory
traversal for repository checks. Codex and compatible Gemini hosts
can use project skill discovery. If a host does not support these paths or symlinks,
read the canonical files explicitly and report manual loading. Do not create a second
untracked copy or modify global host settings as part of login.

| Skill | Use |
|---|---|
| [DOG issue-to-PR delivery](../../.agents/skills/dutchbay-dog/SKILL.md) | Mandatory seven-stage method and evidence index for all issue-to-PR work |
| [Skill evaluation](../../.agents/skills/dutchbay-skill-evaluation/SKILL.md) | Baseline/candidate comparisons, held-out evaluation and source review |
| [Python code review](../../.agents/skills/dutchbay-python-code-review/SKILL.md) | Read-only six-pass Python 3.12 review across architecture, types, numerics, security and oracles |
| [Python verification and performance](../../.agents/skills/dutchbay-python-verification-performance/SKILL.md) | Property/stateful tests, mutation pilots and measured profiling |
| [Finance reconciliation](../../.agents/skills/dutchbay-finance-reconciliation/SKILL.md) | Independent cash flow, debt and financial-output checks |
| [Report parity](../../.agents/skills/dutchbay-report-parity/SKILL.md) | Run identity, units, provenance and reliance across outputs |
| [Report Writer](../../.agents/skills/dutchbay-report-writer/SKILL.md) | Evidence-bound editorial preparation, iterative qualification and recovery |
| [Renewable benchmarks](../../.agents/skills/dutchbay-renewable-benchmark/SKILL.md) | Equivalent wind, PV and storage/hybrid comparisons |
| [Delivery and recovery](../../.agents/skills/dutchbay-delivery-recovery/SKILL.md) | Exact objects, interrupted work and truthful delivery evidence |

The [source register](../../.agents/skills/dutchbay-skill-evaluation/references/sources.md)
records the November 22 research, including vendor catalogs and scientific tools, and the
[Python code-review source register](../../.agents/skills/dutchbay-python-code-review/references/sources.md)
and [Python 3.12 code review playbook](python_code_review_playbook.md) record the December 30
systems-provider and Python-craft synthesis. Each register is a
dated research inventory, not a current-version certification or executable dependency lock.
Recheck upstream revision, license and compatibility before acquiring code. No external
skill body or installer is vendored; these procedures are original synthesis.

## On next entry: Codex, Claude and Gemini

1. Complete the active checkout's normal startup, environment and ownership checks.
   Confirm the commit containing the skill pack. A draft checkout is a candidate; do not
   represent it as accepted on main or automatically deploy it to other hosts.
2. Discover the nine names or explicitly read the canonical files. Confirm each Claude
   alias resolves inside this same checkout. Report unsupported discovery honestly.
3. Read skill evaluation and the skill relevant to the current task. Keep other reference
   material unloaded until needed. The same text and acceptance standard apply to all hosts;
   actual model and tool capability may differ.
4. On an authorized evaluation task, exercise the
   [public development cases](../../.agents/skills/dutchbay-skill-evaluation/references/evaluation_cases.json).
   These 16 examples include expected answers and are practice, not hidden test evidence.
   An independent evaluator supplies fresh held-out variants before claims of improvement
   or equal proficiency. Routine login need not launch expensive benchmark runs.
5. Record a concise host acknowledgement in that task's governed evidence location:
   host and session, model/effort or unknown, commit and skill blob identities, discovery
   method, cases actually executed and results, dependency availability, and limitations.
   Keep private case data local. Do not publish secrets or raw trajectories.
6. Follow the current skill-creator/evaluation process for future changes and independent
   RECRUIT review where required. Do not treat this note as authority to merge or install
   missing libraries. Native discovery, manual loading, exercise and qualification are
   separate states.

## Qualification and dependency boundaries

The original local pack was prepared on November 22 but never installed or independently
accepted; interrupted reviews are NO_EVIDENCE. Its dated manifest was checked before this
repository adaptation. No previous acceptance is carried forward to these new bytes.
Repository presence and structural validation establish neither host uptake nor measured
performance. Maintain review/CI/host-evaluation status on #2056 and its draft PR rather
than copying a mutable status table into each skill.

The source inventory mentions existing Hypothesis, Ruff, mypy, Pandera, PyWake, TopFarm and
pvlib integrations. Inspect the current dependency lock and actual backend availability;
an optional dependency declaration is not an import or execution receipt. mutmut, py-spy,
QuantLib, PySAM, HOPP and PyPSA remain candidates until a scoped task qualifies them. This
pack installs no runtime dependencies and changes no scientific/financial calculation.
The independent workbook procedure does not assert that a workbook calculation engine has
run. Existing engineering, source, grid, covenant and reliance gates remain unchanged.
