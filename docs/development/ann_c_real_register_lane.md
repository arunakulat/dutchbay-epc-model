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
| `producer_reconciliation` | Build `AnnCCostRegister` lines and producer receipts compatible with existing guards. |
| `joint_consumer_wiring` | Enable `apply_intake_to_plan` / joint execution admission behind `admission_enabled`. |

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
