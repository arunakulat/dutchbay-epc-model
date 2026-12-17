# Held native report surface consistency

This read-only comparison consumes a quiescent private native output directory
and a separate, independently retained expectation. It does not evaluate a
scenario, execute a producer, reconstruct financial values or attest evidence.
The exact six-file expectation JSON has a `config_sha256` field (canonical
evaluated scenario configuration SHA-256) and a `files` mapping from
`summary.json`, `kpis.json`, `debt_result.json`, `equity_distribution.json`,
`executive_workbook.xlsx`, and `lender_report.pdf` to their expected byte
SHA-256 values.

```bash
python -m scripts.report_writer_surface_parity /private/native-output \
  --expectation /private/independent-expectation.json \
  --scenario-yaml /private/original-scenario.yaml \
  --expected-scenario-yaml-sha256 ORIGINAL_YAML_BYTE_SHA256 \
  > /private/held-surface-receipt.json
```

The optional scenario YAML and its independently retained byte pin must be
supplied together. The canonical scenario loader and evaluated configuration
normalizer resolve it to the historical config pin, without running the finance
engine. A mismatched YAML is refused; omission is explicitly reported and never
implies original-source verification. A separately pinned resolved configuration
embedded in the summary must always agree with the run manifest. Both native
files and supplied YAML are rechecked after inspection. Keep the receipt private.

The comparison checks the three native JSON copies structurally, including
scalar types; the copied KPI and debt objects within the embedded scenario
result; literal workbook run identity using the canonical identity fields,
and every scalar KPI, with the canonical presentation caveat excluded.
The workbook must retain its canonical non-reliance notice; formulas, duplicate
labels, unexpected/missing KPI labels or mismatched identities are not silently
accepted. Only floating-point cell serialization uses documented relative
1e-12 and absolute 1e-10 technical comparison tolerances; integer and Boolean
expectations are exact. No financial thresholds or expected KPI values are
hardcoded.

PDF checks are restricted to extracted nonblank text on every page and text
bounding-box geometry (0.5 point technical rounding allowance). Attachment
presence is reported independently: it is not attachment validation, full
visual verification, PDF numerical parity, source authentication or actual
producer/evidence completeness. Use the separate closed native/paired receipt
interfaces and independently bound assembly-provenance checks for acceptance.

Exit 0 means the stated bounded surface checks are consistent; exit 1 means
a compared surface differs (a diagnostic JSON receipt is still emitted); exit 2
means the subject or expectation is refused. No return permits financial
reliance, report GO, effective execution, or release. Matching scenario values
are not proof that the underlying model contains no hardcoded assumptions or
that project inputs are independently verified. A changed real scenario must be
treated as a different run identity, not forced to match a historical scenario.
