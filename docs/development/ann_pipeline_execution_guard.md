# Default-off ANN pipeline execution and receipt guard (#2249)

The opt-in guard (`analytics/ann_pipeline_execution_guard.py`) enforces #2249
disabled-path baseline parity, per-package SHA-256 receipt binding, and
structured owner Q&A without touching `analytics/pipeline_v14_enhanced.py`:

- When `enabled=False`, baseline parity is preserved (`baseline_preserved=True`,
  `effective_admitted=False`, `bankable=False`).
- When `enabled=True`, all `EXECUTED` records require `source_path`,
  `source_sha256`, and `output_sha256`; `FAILED` producers raise immediately;
  `HELD`, `NOT_RUN`, and unapproved packages emit open
  `AnnPipelineOwnerQuestion` items (`Q-ANN-01`..).
- Effective admission (`synthetic_only=False`) is refused unless all declared
  packages are `EXECUTED`, `owner_approved=True`, and
  `runtime_evidence_verified=True`. `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) is
  always preserved and `bankable` remains `False`.
