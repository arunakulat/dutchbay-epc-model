# Sources and dependency register

Research observed 2026-11-22. These are primary-source reference links, not downloaded or approved executable packages. Recheck current upstream revision, license and compatibility before adopting code. No third-party skill body has been copied into this pack. Local skill procedures are original synthesis. Read only sources relevant to the current task.

| Source | Role and adoption boundary |
|---|---|
| https://agentskills.io/specification | Portable skill format; host features still vary. |
| https://github.com/anthropics/skills/tree/main/skills/skill-creator | Evaluation/benchmark design reference; inspect exact revision and licensing before reuse. |
| https://claude.com/resources/articles/improving-skill-creator-test-measure-and-refine-agent-skills | 2026 skill evaluation perspective. |
| https://github.com/openai/plugins | Current Codex plugin examples; openai/skills reported deprecated during research. |
| https://huggingface.co/docs/hub/agents-skills | Dataset/evaluation/experiment skill candidates; remote execution or publication needs task authority. |
| https://huggingface.co/learn/context-course/unit1/introduction | Learning route for skills, MCP, plugins, subagents and hooks. |
| https://github.com/github/awesome-copilot | Community agents/instructions/skills; discovery only. |
| https://www.skills.sh/ | Cross-agent discovery; popularity is not validation. |
| https://hypothesis.readthedocs.io/en/latest/stateful.html | Property/stateful testing; already declared in DutchBay. |
| https://github.com/boxed/mutmut | Focused mutation testing candidate; runtime compatibility not qualified. |
| https://github.com/benfred/py-spy | Profiling candidate; privilege and process-data scope must be checked. |
| https://docs.astral.sh/ruff/ | Existing linting tool; use current repository configuration. |
| https://mypy.readthedocs.io/ | Existing typing tool; use current repository configuration. |
| https://pandera.readthedocs.io/ | Existing data-validation dependency; preserve canonical contracts. |
| https://www.quantlib.org/ | Independent finance-check candidate; conventions and bindings need qualification. |
| https://github.com/NatLabRockies/pysam | Matched SAM technology/finance benchmark candidate; expose defaults. |
| https://gitlab.windenergy.dtu.dk/TOPFARM/PyWake | DTU upstream; existing DutchBay wind integration. |
| https://topfarm.pages.windenergy.dtu.dk/PyWake/ | Wind-model documentation and learning reference. |
| https://gitlab.windenergy.dtu.dk/TOPFARM/TopFarm2 | Existing optimizer upstream; reverify source before code adoption. |
| https://github.com/pvlib/pvlib-python | Existing PV integration; documented examples. |
| https://github.com/NatLabRockies/HOPP | Hybrid benchmark candidate; disclose shared engine lineage. |
| https://docs.pypsa.org/latest/ | Dispatch/storage/network comparison candidate; separate scope and assumptions. |

Existing versus available: the research inspected declarations for Hypothesis, Ruff, mypy, PyWake, TopFarm, pvlib and Pandera. This does not prove every optional backend imports or is qualified. No mutmut, py-spy, QuantLib, PySAM, HOPP or PyPSA installation is performed by this pack. Benchmark selection does not authorize model migration or shared-venv mutation.

## Scheduled execution and continuity research — 2026-12-15

Primary-source reading only; no external package, endpoint, model or runtime installed.

| Source | Relevant finding and adoption boundary |
|---|---|
| https://help.openai.com/en/articles/10291617-scheduled-tasks-in-chatgpt | Existing-chat scheduled tasks can eventually continue in a new chat; eligible event triggers use supported app permissions. A task completion is not a domain acceptance receipt. |
| https://developers.openai.com/blog/skills-shell-tips | Use focused skills and durable external artifacts for long-horizon work; this does not establish capabilities of a particular ChatGPT scheduled run. |
| https://developers.openai.com/blog/eval-skills | Test task behavior, not only skill structure; independent variants and repeated evaluations remain required. |
| https://developers.openai.com/api/docs/guides/agents/running-agents | Approval interruption and resume are separate from starting another turn; API agent-state semantics are not proof of native ChatGPT task support. |
| https://developers.openai.com/blog/codex-as-a-platform | Documented Codex thread/turn interfaces are candidates for separately authorized qualification, not proof that existing native ChatGPT conversations are addressable. |
| https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api | Prefer supported events and respect retry deadlines; do not weaken existing atomic collector checks or create duplicate polling. |
