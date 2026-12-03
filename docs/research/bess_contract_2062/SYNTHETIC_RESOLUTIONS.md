# Synthetic BESS gap resolutions — issue #2064

Status: synthetic engineering candidate, 3 December 2026. This is the single
interpretation register for the synthetic extension to draft #2063. It grants no
issuer interpretation, contractual entitlement, legal opinion, operational evidence
admission, lender/Board reliance or exit from F-5/#1110 or any other HOLD.

## Explicit decisions and alternatives

| Gap | Synthetic resolution | Alternative / actual qualification boundary |
|---|---|---|
| CEB LD-cap inclusion | `ceb_2025_synthetic_inside`: availability, efficiency and functional deductions share the 20% cap | `ceb_2025_synthetic_outside` excludes availability; issuer determination remains required |
| Cap base and sequence | Gross capacity charge after storage adjustment and represented-month proration is the base. Assess availability once, calculate functional LD on nonnegative availability-adjusted CC, apply the selected combined ceiling, floor payment at zero. Applied deductions equal gross minus cash payment | Assessed component LD can exceed applied deductions; this is disclosed by separate component fields, with no invented recovery of unpaid LD |
| First year / Year 0 | Explicit commissioned storage divided by contracted storage, capped at one. Commissioned storage cannot exceed the first observation's physical capacity | No invented Year 0 measurement. This assumes coincident commissioning/first physical observation; another epoch requires a different evidence model |
| Subsequent storage | Prior year-end observed ADSC / prior source-profile MDSC, capped at one; required ADSC cannot exceed corresponding physical storage | Actual metering/commissioning tests remain absent. Physical fade/augmentation control physical capacity and cost separately |
| Annual denominator | Represented-hour weighted MA across calendar-labelled buckets. Coverage is represented hours / calendar-month hours. Gross charge and annual cycle allowance are prorated by coverage | Reporting starts at a labelled calendar month; no inferred mid-month COD date or contractual anniversary convention |
| Reconciliation and timing | Only a complete 12-bucket reporting year meeting 97% weighted availability receives a refund. Remove availability, reapply the cap holding assessed efficiency/functional LD fixed, pay the attributable difference in the final bucket, no interest | Partial reporting years receive no early refund; 12 partially covered buckets are a complete reporting year only under this explicit synthetic convention |
| NSO GRTE precedence | `nso_2026_synthetic_esa` uses ESA cycle tiers | `nso_2026_synthetic_fixed85` uses the fixed Volume I minimum. Neither resolves the source hierarchy; both exclude availability from the LD cap per NSO clarification 54 |
| Dispatch exceptions | Deem affected dispatch ratio one; preserve declared MW for capacity. Outside-control categories suppress the actual-power override, rather than increasing declared capacity | Event/exemption labels are synthetic assertions, not verified cause evidence. Instructions above declared availability refuse |
| Zero dispatch/import | No instructions gives MDA one under the stated small-instruction rule. Zero adjusted charge with no export/adjustment gives absent RTE and no energy LD | Unexplained export, negative charge or energy creation refuses; absence of activity does not prove real availability |
| Energy carryover / self-discharge | Opening/closing stored-kWh inventory adjusts metered imports, without conversion uplift. Linear allowance uses declared eligible standby hours and opening inventory, bounded by declared natural loss and metered losses | Eligibility and causes require actual operational evidence. This is a synthetic accounting convention, not validation of those causes |
| Rainflow and cycle budgets | 15-minute SOC, range-weighted Rainflow with residual half cycles at each monthly boundary; carry unused annual 400-cycle allocation into the next year. Floor/allocation breaches disclosed without invented monetary damages | This implementation does not claim a certified counting standard. Monthly residual splitting and the repeated closed-block convention are explicit assumptions |
| Compressed observations | A repeated block must close inventory and align to full hours so hourly minima match its expansion. Calendar-month coverage cannot be exceeded | No full-month real meter history is claimed. Slot order starts at the reporting bucket's assumed hour boundary |

The four complete policy YAMLs under `config/bess_synthetic_policies/` carry business
parameters and the normalized assumption text. Official CEB and NSO profiles are
unchanged in authority and still unconditionally refuse settlement qualification.
Source defects SD-01..04 remain in the CEB source register; no synthetic resolution
repairs source bytes or missing lettering/denominator.

## Finance and risk boundary

The optional `revenue.synthetic_settlement` binding requires the literal
`SYNTHETIC_NOT_CONTRACTUAL`, an exact normalized request hash, matching battery
sizing and explicit contract horizon. It also requires a project name starting
with that literal and `metadata.synthetic_bess_assessment_evidence_kind` set to it.
An ordinary scenario name or missing assessment marker refuses. Duplicate scalar
availability/storage derates refuse. The default scenario has no binding and retains
its historical revenue behavior.

The result separately records observation/request, policy and complete-computation
identities. The complete identity binds request, policy, consumed source-profile
content and capacity rate. It is reproducibility evidence, not authentication of
observations. Finite input and derived-result guards prevent nonfinite ledgers.

The synthetic annual payments feed the existing canonical cashflow and standalone
BESS project-economics consumers. The assessment gateway checks exact annual revenue
parity across all three. Physical SoH and year-10 augmentation costs remain active;
monetary settlement is not multiplied by physical SoH again. Canonical CFADS, tax,
debt sizing, covenants and return metrics respond through
`analytics.evaluation_v14.evaluate_with_overrides()`; no finance formulas are copied.

The seeded downside assessment draws only artificial export shortfall. Every trial
uses the same settlement/finance path and retains trial input and KPI results.
Its finite-population lower revenue quantile/tail mean are descriptive, with no
convergence, real-world probability, calibration or bankability assertion. Existing
scenario warnings (depreciation tails, placeholder construction timing, sponsor
cures and multiple IRR roots) remain material. Negative NPV and coverage shortfalls
must not be disguised by a synthetic assumption or green engineering check.

## Reproduction and output acceptance

Use the governed Python 3.12 environment, active worktree first on `PYTHONPATH`:

```text
<governed-python> scripts/run_bess_synthetic_assessment.py
```

Hydra configuration: `conf/bess_synthetic_assessment.yaml`; explicit seed 2064,
16 trials, hypothetical 10 MW / 40 MWh daily closed blocks over 15 years. Rate,
capex, FX, tax, finance and operating assumptions inherit the named illustrative
scenario, whose content hash is recorded. This is not a CEB award or project budget.

Outputs are generated under `outputs/bess_synthetic_2064/<policy_id>/`:
JSON contains monthly/annual settlement, both finance consumers, KPIs, policy
sensitivities and the seeded population; XLSX is the existing canonical executive
workbook with the synthetic scenario name and F-5 notice; PDF uses the genuine
DBPL renderer and records font provenance. The workbook is an annual engine-value
projection, not an editable monthly formula calculator. JSON/XLSX/PDF values are
reconciled in tests; PDF pages and the workbook must also be inspected independently.
The output manifest pins file bytes and calculation identity. Historical objects
are preserved and superseded only for this synthetic demonstration.

Independent reviews must bind the final frozen commit/tree/base and subject
manifest. Earlier source-only acceptances and unfrozen advisory findings do not
constitute acceptance of this extension. Full-suite, readiness and merge gates
remain separate; the owner requested a draft and prohibited merge.
