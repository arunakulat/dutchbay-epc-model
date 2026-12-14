# ANN-B native finance parity (#2403)

Use the opt-in module against any supported closed native output bundle from the
repository root with the governed interpreter:

```sh
python -m scripts.ann_b_finance_parity --root /absolute/output/root \
  --receipt /absolute/closed-receipt.json \
  --expectation /absolute/independent-expectation.json \
  --trusted-sha256 "$TRUSTED_RECEIPT_SHA256" --receipt-origin retained
```

The existing strict ArtifactExpectation and detached receipt verifier establish
the expected inventory, resolved run, invocation and emitter plan. The caller
must independently establish the expectation and trusted digest. Use
`retrospective` for separately qualified historical captures; this is not
original execution evidence. The root must be quiescent. Native KPI, debt and
equity JSON must match their summary blocks structurally and type-sensitively.

This read-only verifier independently sums explicit annual USD CFADS, IDC
tranches and annual equity distributions, compares disclosed equity KPI copies
and checks the funding source/use components. The funding contract is the
existing finance.debt.funding._build_funding: import levies are an of-which
CAPEX disclosure, not an additional use. The two/three independently rounded
components permit at most 0.01/0.02 USD rounding residual respectively. Only
the disclosed sources-minus-uses difference is reported; this does not
certify funding balance or lender feasibility. Finite numeric comparisons use
relative tolerance 1e-12 and absolute USD tolerance 0.01 (1e-9 for equity IRR).
Undefined IRR/NPV remains undefined. Unknown funding layouts fail closed.
It neither recomputes NPV/IRR nor assumes period DSCR equals headline DSCR.
Debt-service timebase/bridge, covenant compliance, CSV/workbook/PDF parity,
source applicability and economic correctness are outside this scope.

Versioned result `dutchbay.ann-b.finance-parity.v1` is JSON on stdout and
always finance_eligible=false. No model rerun or changes to defaults.
No generated scenario materials or private receipts are committed.
