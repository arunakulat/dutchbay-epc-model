# ANN-B held joint-risk consumer parity (#2403)

Run against the existing ANN-C synthetic joint report output (not a generic
Hydra emitter bundle), from the repository root:

```sh
python -m scripts.ann_b_joint_risk_parity --root /absolute/joint/report \
  --trusted-receipt-sha256 "$TRUSTED_RECEIPT_SHA256" \
  --expected-binding-sha256 "$EXPECTED_BINDING_SHA256" \
  --expected-cohort "$EXPECTED_COHORT"
```

Caller must independently establish the receipt, binding and cohort pins and
provide a quiescent root. The canonical joint-report verifier remains required;
the bounded no-follow reader checks artifact hashes before parsing.
This opt-in consumer checks the exact held trial and source identities, plant
project NPV vector, three joint raw percentile bands (P10/P50/P90) via independent
linear interpolation, and literal complete workbook population and raw band
sheets including F-5 notices. Bounds derive from the existing joint producer
(2–200 trials), not a historical trial count. Numeric comparison uses relative
1e-12 and absolute 1e-7 USD tolerance; exact identity cells are not rounded.
No formula caches, no source authenticity or economic correctness claim.
The raw percentiles are NOT downside-exceedance P90/P95; MC_Risk statistics,
other native vectors, VAT/cost/funding arithmetic, PDF and model recalculation
remain outside this bounded scope. Output is versioned JSON on stdout with
finance_eligible=false. No generated project material is committed.
