# ANN-B joint funding/VAT/management cash parity (#2403)

```sh
python -m scripts.ann_b_joint_cash_parity --root /absolute/joint/report \
  --trusted-receipt-sha256 "$TRUSTED_RECEIPT_SHA256" \
  --expected-binding-sha256 "$EXPECTED_BINDING_SHA256" \
  --expected-cohort "$EXPECTED_COHORT"
```

Caller independently supplies trusted pins and a quiescent root. Existing joint
receipt verifier and bounded descriptor reader are mandatory. Verify baseline
and 2–200 compact trials: USD-only cumulative IDC cent presentation and
original/residual identities, separate exact rational one-year LKR VAT cash and
liability closure, and additive broad-risk disclosures. The baseline management
cash projection is checked against plant and transmission source vectors,
valuation offsets and dated VAT interest translated once, including common-rate
NPVs. Compact trials omit full group cash rows; they are not credited for that
check. The canonical producer cent rounding boundary is reused, not a second
funding engine. Unsupported layouts refuse. No statutory consolidation,
authenticity, effective project terms, covenant or economic reliance is certified.
No generated materials committed; versioned result on stdout with
finance_eligible=false. Source-claim and lifecycle verification remain #2419 and
#2414 respectively.
