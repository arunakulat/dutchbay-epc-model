# ANN-C real cost-register producer lane (RW2-10 P0, #2614)

Work item continuation: run intake records `with_registers` answers, but
`analytics.run_intake.apply_intake_to_plan` refuses non-synthetic register paths until
admitted registers replace the synthetic BOQ/development/import packages. This lane
reserves how that admission will work without relabeling synthetic types or bypassing
joint reconciliation.

Private screening manifests referenced from #2541/7819256447 remain custody-only until
an owner admission workflow promotes named bytes into effective configuration; this
document does not publish withheld commercial terms.

## Boundaries

1. **No synthetic relabeling.** `SyntheticJointMcPlan`, `SyntheticApproval`, and
   synthetic producer fixtures stay typed and named as synthetic. Real registers are
   separate `AnnCCostRegister` populations admitted through explicit producer and
   consumer paths.
2. **Fail-closed default.** `config/ann_c/real_register_lane.yaml` keeps
   `admission_enabled: false` and `bytes_admission_enabled: false`.
   `analytics.contracts.ann_c_real_register_lane` refuses producer admission unless a
   later change enables the lane under recorded owner workflow. Byte verification of
   named register files (`analytics.contracts.ann_c_intake_register_bytes`) stays behind
   `bytes_admission_enabled` and does not build `AnnCCostRegister` lines.
3. **Producer alignment.** Ingestion must reuse existing BOQ/development/import producer
   checks (`ann_c_producer_reconciliation`, native-currency guards) rather than
   duplicating reconciliation math.
4. **Consumer alignment.** Additional registers join the joint plant only through
   `admit_new` in `ann_c_joint_pipeline`, after non-overlap and finance-eligibility
   rules pass. `apply_intake_to_plan` wiring stays behind the same lane flag.
5. **No finance eligibility or HOLD lift.** Lane admission does not set
   `finance_eligible` or withdraw `HOLD_UNION` notices.

## Rollout stages (configuration `stages`)

| Stage | Purpose |
|---|---|
| `lane_reservation` | This document, committed YAML, loader contract, tests (#2614 dolphin 1). |
| `intake_bytes_admission` | Verify named register files from intake records (path + SHA-256); dolphin 2 module, no producer yet. |
| `producer_reconciliation` | `analytics.contracts.ann_c_real_register_producer`: verify bytes, parse strict YAML/JSON with exact-Decimal and duplicate-key rejection, build `CostStatus.ADMITTED_REGISTER` / `CostStatus.HELD` `AnnCCostRegister` lines bound to `verified_source_sha256`, and reuse `reconcile_native_wbs` conservation checks (#2614 dolphin 3). |
| `joint_consumer_wiring` | `analytics.contracts.ann_c_joint_pipeline` (`admit_new`) and `analytics.run_intake.apply_intake_to_plan`: admit validated non-overlapping priced lines behind `admission_enabled` while keeping `finance_eligible: false` and `SyntheticJointMcPlan` digests unchanged when empty (#2614 dolphin 4). |

## Configuration

```yaml
schema: dutchbay.ann_c.real_register_lane.v1
admission_enabled: false
bytes_admission_enabled: false
stages: [lane_reservation, intake_bytes_admission, producer_reconciliation, joint_consumer_wiring]
```

Load with `analytics.contracts.ann_c_real_register_lane.committed_real_register_lane()` or
`intake_register_lane_status()` for reporting.

## Related guards

- Run intake catalog: `config/run_intake/catalog.yaml` (`applies: with_registers`)
- Runtime evidence Q&A: `analytics/ann_c_evidence_submission_guard.py` (RT-02..RT-06)
- Joint execution: `analytics/contracts/ann_c_joint_pipeline.py` (`admit_new`)
- Stage 3 producer: `analytics/contracts/ann_c_real_register_producer.py` (`dutchbay.ann_c.admitted_cost_register.v1`; `HELD` lines excluded from `native` and disclosed in `admitted_real_registers[].held_line_ids`)
- Distinct non-synthetic enums: `CostStatus.ADMITTED_REGISTER` and `EvidenceKind.ADMITTED_REGISTER` in `analytics/contracts/ann_c_cost.py` (refused by `validate_ann_c_register(..., mode=SYNTHETIC_ONLY)`)

## Supplied registers outside this lane

This lane covers the synthetic joint plan, which runs only on its own fixture
(`scenarios/example_a.yaml`) and does not price an admitted register. A supplied register
for any scenario is used through `analytics/cost_package_registers.py` instead. That route
has its own switch, `cost_packages.use_registers`, set for each run and off by default. It
reports repriced results beside the run's own. See
[run_intake.md](run_intake.md#cost-package-registers).
