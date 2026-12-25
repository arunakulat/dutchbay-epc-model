# Five-volume feasibility report plan alignment (`#924` / `RW2-09`)

## Which plan a scenario gets (#2698)

A scenario names its plan in its own YAML:

```yaml
feasibility_volume_plan: config/feasibility_volume_plans/<plan>.yaml
```

A scenario that names none gets `config/feasibility_volume_plans/single_project.yaml`. That plan is for any
single project and states no project's facts. Any other name is refused, apart from the
portfolio plan below, which keeps the path that `DBPL-02` gives.

Each plan (`dutchbay.rw.volume_plan.v3`) states its own `structure`: the number of volumes by
scope, of annexes and of registers. Its parts must match that statement, in that order. To add
a plan for another project, copy the single-project plan into the folder, change it, and name
it in the scenario.

## The DutchBay and Blue Whale portfolio plan

The plan in `config/feasibility_volume_plan.yaml`, named by the five scenarios of that
portfolio, maps the canonical 20-section feasibility taxonomy
to strictly five volumes (`V1`–`V5`), four annexes (`ANN-A`, `ANN-B`, `ANN-C`,
`ANN-C-SYN`), and two registers (`REG`, `ESG`):

- `V1`–`V4` (`entity_scope: consolidated_farm`, minimum `2,500` words each):
  consolidated 13-SPV DutchBay Farm executive overview (`V1`), engineering,
  resource, grid and development (`V2`), capital, commercial, financing and
  accounting (`V3`), and returns, risk, ESG and DFI safeguards (`V4`).
- `V5` (`entity_scope: dedicated_entity_and_representative_spv`, minimum `2,500`
  words): **14 turbines total: 13 DutchBay SPVs (`T3–T15`, `T1` absent) + 1 Blue
  Whale (`T2`, Lot 5B)**; representative SPV = Turbine 15 (1 of 13 DutchBay
  SPVs). Covers site, land, permits, legal status, optimization alternatives,
  and the 22-year (2-year construction capitalization under IFRS 16 / SLFRS 16
  and IAS 16.16(b) plus 20-year `51%/49%` landowner lease-back waterfall per
  `config/spv/land_ownership_lease_waterfall.yaml`, COD `2032-04-01`) basis.
- `ANN-A`, `ANN-B`, `ANN-C`, `ANN-C-SYN`, `REG`, and `ESG`
  (`entity_scope: portfolio_shared`, `min_word_count: null`): shared annexes and
  registers, with `appendices_provenance_audit_trail` placed under `ANN-B` and
  `ANN-C.SYN` using the file-safe identifier `ANN-C-SYN`.

The plan also declares config-first editorial, front/back-matter, and visual
standards enforced fail-closed by
`app.reports.feasibility_volume_plan.project_volume_inventory` (producing
`dutchbay.rw.held_volume_inventory.v2`):

- **Editorial standards**: minimum word counts (`2,500` per volume, `1,500` for
  `executive_summary`), CFA / institutional analyst register, ADB-grounded strict
  DBPL typography (`app/reports/dbpl/style.py`, `docs/dbpl_styleguide.md`), and
  the 22-year SPV lease-back basis.
- **Front matter**: ordered `preface`, `executive_summary` (`>= 1,500` words),
  and `table_of_contents`.
- **Back matter**: ordered `index_of_charts_graphs_illustrations` and
  `general_subject_index`.
- **Visual standards**: uniform illustration style (`160 mm × 95 mm`), required
  captions, separate visual index binding in `back_matter`, and five required
  conceptual illustrations (`pywake_wake_effect_and_hub_height`,
  `met_mast_transfiguration`, `bess_dispatch_and_curtailment`,
  `debt_sizing_and_dscr_sculpting`, and `spv_22yr_land_lease_waterfall`).

When `plan_bytes` is omitted, `project_volume_inventory` reads the plan through a
single bounded non-symlink regular file descriptor (`O_NOFOLLOW | O_NONBLOCK`,
`16 MiB` limit). It verifies schema conformance (`extra="forbid"`, strict types,
no duplicate YAML keys), part counts and order, entity scopes, word-count floors,
front/back-matter and visual rules, exactly-once taxonomy coverage, and valid
non-self unique cross-references targeting `V1`–`V5`. Every part keeps
`component_status: requires_independent_content`, and all four authority flags
(`allocation_authorized`, `report_go`, `evidence_admitted`, `release_authorized`)
remain `False`. This module does not run the model, infer values, copy narrative,
admit evidence, approve exclusions, or emit PDFs.
