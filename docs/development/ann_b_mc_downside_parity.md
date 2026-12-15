# ANN-B joint MC downside consumer parity (#2403)

Use from the repository root with the governed environment:

```sh
python -m scripts.ann_b_mc_downside_parity --root /absolute/joint/report \
  --trusted-receipt-sha256 "$TRUSTED_RECEIPT_SHA256" \
  --expected-binding-sha256 "$EXPECTED_BINDING_SHA256" \
  --expected-cohort "$EXPECTED_COHORT" --expected-dscr-floor "$EXPECTED_DSCR_FLOOR"
```

The caller must independently establish pins and exact covenant floor from
the approved diagnostic subject, not infer them from workbook labels. The
root must be quiescent. Reuses the joint report verifier and bounded
descriptor reads. Only the complete finite held synthetic joint population
(2–200 trials) is supported; missing/undefined/nonfinite scoped vectors
refuse, never drop trials or invent zeros. Five native metric vectors feed
an independent linear interpolation and sample-standard-deviation oracle.
P90/P95 are downside exceedance (raw 10th/5th percentile); breach probability
uses the canonical representation-noise tolerance to avoid false sculpt
breaches. All 15 fields of the seven literal MC_Risk rows are checked, plus
four explicit MC_Population Run disclosures. Numeric tolerance is relative
1e-12 and absolute 1e-8; counts, scope and text are exact.
The reported zero failed/toy counts are compared disclosures, not a new
execution or producer attestation. No ranking of undefined IRR, alternate
denominator, other MC_Population rows, raw joint bands, economic
recalculation, PDF, financing reliance or fixed-debt stress qualification.
Result JSON v1 on stdout, finance_eligible=false; no material written to Git.
