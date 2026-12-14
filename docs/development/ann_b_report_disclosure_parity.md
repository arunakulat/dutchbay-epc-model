# ANN-B supplemental report disclosure parity (#2403)

From a clean checkout with the governed environment:

```sh
python -m scripts.ann_b_report_disclosure_parity --root /absolute/output/root \
  --receipt /absolute/closed-receipt.json \
  --expectation /absolute/independent-expectation.json \
  --trusted-sha256 "$TRUSTED_RECEIPT_SHA256" --receipt-origin retained
```

The caller independently establishes the existing strict ArtifactExpectation,
trusted receipt digest and quiescent root. Retrospective capture is not original
execution evidence. Reuses the native receipt verifier and canonical executive
workbook field allowlists and equity IRR caveat wording. Verifies the exact
DebtService period and aligned series population, ScenarioSummary, disclosed
Ratios covenant fields, and Summary caveat presence/placement and HOLD notice.
Requires explicit positive integer timeline and nonempty aligned debt and
covenant populations; unaligned known series are explicitly listed as excluded,
not silently credited. Unsupported layouts refuse. Float comparison uses
relative 1e-12 and absolute 1e-8 tolerance; identity periods, Boolean, text and
nulls are exact. No formulas/errors in the checked sheets. The ratio KPI values
and Summary scalar values are outside this supplementary scope (see #2404).
No financial recalculation, covenant verdict, source authenticity, PDF,
GEO, visual rendering or release certification. Returns versioned JSON on
stdout with finance_eligible=false. Source only in Git, no generated material.
