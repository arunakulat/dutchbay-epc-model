# ANN-B literal native consumer parity (#2403)

This opt-in post-run consumer verifies an existing closed native receipt using
the canonical #2170 verifier and an independently established caller expectation
and trusted receipt digest. It compares literal Summary scalar KPI and Ratios
KPI rows, the workbook Manifest and F-5 notice, and Cashflow/annual CSV against
the native summary/standalone KPI JSON. It compares complete populations of the
scoped rows/columns, not merely the intersection. It refuses formulas and
spreadsheet errors in that scope. Numeric floats use relative tolerance 1e-12
and absolute tolerance 1e-8 to allow native Excel serialization; integers and
text/Boolean types are checked without numeric coercion in the workbook. CSV
has no native type metadata and null is represented by an empty field.
Unsupported row layouts refuse rather than silently exclude fields.

From the repository root with the governed environment:

```sh
python -m scripts.ann_b_consumer_parity \
  --root /absolute/path/to/closed-output-root \
  --receipt /absolute/path/to/closed-native-receipt.json \
  --expectation /absolute/path/to/independent-expectation.json \
  --trusted-sha256 "$TRUSTED_RECEIPT_SHA256" \
  --receipt-origin retained
```

The expectation uses the existing strict `ArtifactExpectation` schema and
must pin the entire inventory, run and invocation identity and emitter plan.
The receipt digest must come from a trusted external channel, not a digest
computed from an untrusted replacement receipt. For a separately qualified
retrospective capture, use `--receipt-origin retrospective`; that declaration
does not prove historical execution or trust. The caller must supply a
quiescent root. No source model, emitter default, or runtime config is changed.

The versioned `dutchbay.ann-b.consumer-parity.v1` result is printed to stdout;
callers may retain it privately. It is not a producer receipt, does not credit
transitive module execution, and always has finance_eligible=false. No PDF,
DebtService, covenant-disclosure values, ScenarioSummary, presentation
formatting, formula recalculation or economic correctness is certified.
Known Ratios covenant disclosures are explicitly listed as excluded. The optional
equity IRR presentation caveat is not a KPI and its wording is not assessed.
A nonempty scalar Summary and annual population are required. This verifier is
intentionally narrower than full ANN-B/ANN-C or Report Writer acceptance.

Only source, tests and documentation are version-controlled. Real expectations,
receipts, outputs and scenario values remain in authorized private storage.
