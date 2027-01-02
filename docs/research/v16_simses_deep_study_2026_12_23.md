# SimSES deep study — recommended capability path for DutchBay

> **Target release / task:** Version 16 task (saved 2026-12-23 for later retrieval)

**My recommendation is to use SimSES as a source of physical modeling methods and independently evaluated reference calculations, with monthly BESS cash-flow reconciliation feeding quarterly CFADS.** Keep DutchBay’s existing financial engine authoritative and introduce any new physical capability incrementally.

The source study strengthens the case for SimSES. Its architecture is particularly useful for learning how to separate battery physics, conversion losses, degradation, thermal behavior and dispatch. It also reveals several limitations that matter under DutchBay’s verification standards.

I inspected the upstream source at commit [`d8bb7906ed58bb47be531f09e031ad6f4bf5ee39`](https://github.com/tum-ees/simses/tree/d8bb7906ed58bb47be531f09e031ad6f4bf5ee39), including the battery solver, converter, degradation algorithms, cycle detector, thermal models, cell data and tests. I also examined DutchBay’s existing chronological dispatch and subannual finance interfaces.

## 1. Revise Stage 3 to monthly reconciliation and quarterly CFADS

Annotation 1

You are right that the financial reconciliation should follow DutchBay’s move toward quarterly CFADS. I would use **monthly physical and commercial reconciliation, aggregated into quarterly CFADS and debt-service periods**, with annual totals retained for reconciliation to the existing finance engine.

That gives us three useful resolutions.

| Resolution | Purpose | Examples |
|---|---|---|
| Hourly or 15-minute | Physical operation | SOC, charging, discharge, curtailment, losses, outages, connection limits |
| Monthly | Commercial and cash-flow reconciliation | Eligible exports, charging expenditure, capacity payments, availability deductions, O&M, augmentation and working capital |
| Quarterly | Financing assessment | CFADS, debt service, DSCR, reserve movements and liquidity troughs |
| Annual | Reconciliation and lifecycle assessment | Sum of monthly flows, annual financial statements, lifecycle economics and existing annual KPI checks |

### What DutchBay already supports

`finance/monthly_cascade_v14.py` describes a default-off monthly cascade that distinguishes three calculation bases.

- **Computed** lines use monthly drivers, including seasonal energy and revenue.
- **Time-accrued** lines use calendar duration, including fixed O&M and BESS capacity charges.
- **Allocated** lines retain annual figures distributed across months where actual payment timing is not yet modeled.

The module also describes quarterly sculpting (`F-5` lifted by Owner directive on 2026-12-21, while surviving active governance HOLDs `#1110`, `v15.6.1`, `HOLD-79-80`, and `TEST-02 NOT_READY` remain enforced). Its module documentation warns that monthly results remain non-bankable screening/advisory outputs subject to the active HOLD boundaries.

`finance/subannual_rows_v14.py` separately identifies an important distinction. Allocating annual figures across quarters does not independently derive quarterly tax, FX or escalation effects.

This is directly relevant to BESS. We should avoid spreading annual BESS revenue evenly across quarters when the underlying charging opportunity, discharge eligibility or contracted availability varies by season.

### Proposed monthly BESS reconciliation

For every month, produce a reconciled physical and commercial record.

| Physical ledger | Commercial ledger |
|---|---|
| Renewable energy available | Eligible generation and BESS export revenue |
| Renewable and grid charging | Charging purchase cost or documented opportunity cost |
| AC discharged energy | Contractually remunerated discharged energy |
| Conversion and auxiliary losses | Applicable tariffs, fees and deductions |
| SOC at opening and closing | Capacity payments and availability adjustments |
| SoH and equivalent full cycles | O&M, augmentation and replacement cash events |
| Unserved instructions and curtailment | Receivables, payables and payment timing |

Then feed the appropriate cash movements into the existing monthly CFADS cascade.

The physical energy ledger should carry SOC continuously across month and quarter boundaries. Resetting SOC every month can create artificial charging opportunities or destroy stored energy.

The commercial ledger must distinguish energy delivered from cash collected. A December export paid in January belongs to different physical and cash periods.

### Quarterly aggregation

For quarter \(q\),

\[
CFADS_q = \sum_{m \in q} CFADS_m
\]

where monthly CFADS is calculated using the applicable cash-flow conventions.

Quarterly DSCR should use the relevant quarter’s debt service,

\[
DSCR_q = \frac{CFADS_q}{DebtService_q}
\]

subject to DutchBay’s defined numerator, denominator and zero-debt-service treatment. Quarterly DSCR should be calculated from the aggregated amounts, avoiding an arithmetic average of monthly ratios.

Preserve actual instalment dates and distinguish quarterly debt sculpting from quarterly reporting.

**Seasonality matters differently by revenue model.**

- A capacity-charge contract can earn relatively stable time-based revenue while experiencing seasonal availability deductions.
- An energy tariff can produce seasonal revenue variation through charging availability and eligible discharge.
- Merchant arbitrage depends on chronological price spreads, charging costs, market access and dispatch rules.
- A hybrid project can experience seasonal competition between direct export and battery charging at a shared connection.

The proposed approach allows those differences to reach CFADS without inventing commercial rights or silently changing the existing finance conventions.

---

## 2. What the SimSES source actually does

Annotation 2

The most useful lessons are in the separation of model responsibilities and the explicit treatment of physical state.

### A. Battery electrical model

The implementation in [`battery/battery.py`](https://github.com/tum-ees/simses/blob/d8bb7906ed58bb47be531f09e031ad6f4bf5ee39/src/simses/battery/battery.py) models a battery pack using identical cells arranged in series and parallel.

Its equivalent-circuit calculation uses

\[
V = OCV(SOC,T) + V_{hys} + R_{int}I
\]

and solves

\[
P = I(OCV+V_{hys}+R_{int}I)
\]

for current.

The step function then:

1. Refreshes cell properties from the current SOC and temperature.
2. Solves for the current required by the power setpoint.
3. Applies current limits derived from C-rate, voltage and SOC constraints.
4. Applies an optional derating strategy.
5. Updates SOC, terminal voltage, delivered power and heat.
6. Advances the degradation model when enabled.

The code updates SOC using current and elapsed time in seconds, with a conversion from hours to seconds.

**Lesson for DutchBay**

DutchBay’s current `analytics/storage_dispatch.py` already enforces energy, power, efficiency, outage and shared connection constraints. SimSES adds a more detailed representation of the physical reasons why a requested setpoint may be infeasible.

A sensible first enhancement would be to distinguish:

- Requested AC power.
- Delivered AC power.
- Unserved instruction.
- SOC limitation.
- Power or C-rate limitation.
- Voltage or temperature derating where modeled.

That could improve explainability even before adopting a detailed electrical solver.

**Important limitation**

SimSES operates with positive charging and negative discharging. DutchBay’s chronological instruction convention uses negative charging and positive discharging.

The unit conversion between W and MW, seconds and hours, and the sign reversal must be explicit and tested.

### B. Converter and loss models

The [`converter/converter.py`](https://github.com/tum-ees/simses/blob/d8bb7906ed58bb47be531f09e031ad6f4bf5ee39/src/simses/converter/converter.py) implementation separates AC/DC conversion from battery storage behavior.

It clamps the requested AC power to the converter rating, converts the request to DC, advances the downstream storage and, when the DC mismatch exceeds 1%, recalculates the AC-side power.

The repository includes fixed-efficiency and equipment-specific converter models under [`model/converter`](https://github.com/tum-ees/simses/tree/d8bb7906ed58bb47be531f09e031ad6f4bf5ee39/src/simses/model/converter).

**Lesson for DutchBay**

A more informative loss model could separate:

| Loss component | Potential treatment |
|---|---|
| Battery internal loss | SOC-, temperature- or current-dependent |
| PCS conversion loss | Direction-specific efficiency curve |
| HVAC consumption | Explicit auxiliary load when evidence permits |
| Other auxiliaries | Authored load or separately supported model |
| Connection losses | Existing project-specific boundary |

This would allow comparisons between fixed AC-to-AC RTE assumptions and duty-cycle-dependent efficiency.

The converter’s 1% recomputation threshold deserves specific scrutiny during qualification. A small mismatch can become material over many intervals. We should independently reconcile delivered AC energy against DC energy and losses at each step and over the month.

We should also establish whether a manufacturer’s quoted RTE already includes HVAC and PCS losses before introducing additional loss terms.

### C. Calendar and cycle degradation

This is the area with the clearest potential value for DutchBay.

The [`DegradationModel`](https://github.com/tum-ees/simses/blob/d8bb7906ed58bb47be531f09e031ad6f4bf5ee39/src/simses/degradation/degradation.py) composes separate calendar and cyclic models.

Calendar aging is updated every timestep. Cycle aging is updated when a half-cycle is detected.

For example, the Gasper LFP calendar implementation uses a temperature- and SOC-dependent coefficient and a power-law continuation. Its cyclic counterpart uses temperature, depth of discharge, C-rate and equivalent full cycles.

The shared [`power_law_continuation`](https://github.com/tum-ees/simses/blob/d8bb7906ed58bb47be531f09e031ad6f4bf5ee39/src/simses/model/degradation/gasper_common.py) function handles a trajectory of the form

\[
Q_{loss}=kx^p
\]

by determining an equivalent accumulated exposure:

\[
x_{\text{virtual}} =
\left(\frac{Q_{loss}}{k}\right)^{1/p}
\]

and advancing it by the next exposure increment.

This provides a way to apply changing stress conditions while retaining accumulated capacity loss.

**Lesson for DutchBay**

Our existing `finance/bess_revenue.py` supports geometric fade and an optional separable calendar/cycle model, together with augmentation schedules.

The opportunity is to investigate whether chronological operating conditions can justify a better-supported SoH trajectory than a fixed annual fade assumption.

For seasonal analysis, the progression would be

\[
SoH_{m+1}=SoH_m-\Delta SoH_{calendar,m}
-\Delta SoH_{cycle,m}
\]

with augmentation or replacement represented separately when supported.

This is a conceptual state equation. The specific degradation equations and calibration would require independent qualification.

#### A significant limitation in the upstream evidence

The Gasper LFP model source identifies a specific approximately 2019-vintage 250 Ah prismatic LFP cell. Its calendar and cyclic implementations return zero for resistance increase because the underlying published model supplies capacity-fade equations only.

Consequently, selecting that aging pair does not establish a resistance-growth trajectory or a future power-delivery guarantee.

The upstream source also discusses differences between the fitted cell and modern products. I would treat those observations as applicability cautions. A project-specific prediction still requires manufacturer or independently supported data.

Sources — [Gasper LFP calendar implementation](https://github.com/tum-ees/simses/blob/d8bb7906ed58bb47be531f09e031ad6f4bf5ee39/src/simses/model/degradation/gasper_lfp_gr_calendar.py), [cyclic implementation](https://github.com/tum-ees/simses/blob/d8bb7906ed58bb47be531f09e031ad6f4bf5ee39/src/simses/model/degradation/gasper_lfp_gr_cyclic.py), [aging model guide](https://tum-ees.github.io/simses/guides/aging-models/).

### D. Cycle detection

The [`HalfCycleDetector`](https://github.com/tum-ees/simses/blob/d8bb7906ed58bb47be531f09e031ad6f4bf5ee39/src/simses/degradation/cycle_detector.py) identifies changes in SOC direction.

For a completed half-cycle, it calculates:

- Absolute SOC swing.
- Mean SOC from sampled interval midpoints.
- Average C-rate from the SOC swing and elapsed moving time.
- Equivalent full-cycle contribution equal to half the SOC swing.

Rest periods do not trigger a cycle or contribute to its elapsed moving time.

This is a useful, inspectable algorithm. It also presents several qualification questions.

| Question | Why it matters |
|---|---|
| How are incomplete cycles treated at month-end? | Monthly boundaries can bias counted throughput or aging. |
| How are nested SOC excursions treated? | Reversal counting and rainflow methods can produce different cycle distributions. |
| How does timestep size affect mean SOC? | The implementation averages samples; irregular intervals require scrutiny. |
| What happens under tiny SOC oscillations? | Numerical noise may create additional reversals. |
| How is the final unclosed half-cycle treated? | A reversal-triggered calculation can defer aging until a later step. |

For DutchBay, retain the cycle detector’s state across periods. Compare its equivalent full cycles with independently calculated energy throughput and, where relevant, an independently specified rainflow benchmark.

A monthly report should state whether it includes only completed half-cycles or a provisional treatment of open cycles.

### E. Thermal modeling

SimSES provides an ambient model and a more detailed container thermal model.

The [thermal documentation](https://tum-ees.github.io/simses/concepts/thermal/) and [`thermal/container.py`](https://github.com/tum-ees/simses/blob/d8bb7906ed58bb47be531f09e031ad6f4bf5ee39/src/simses/thermal/container.py) describe a model with battery, internal air and wall temperature nodes, HVAC control and optional solar heat loading.

The container implementation uses forward Euler stepping. HVAC control and HVAC electrical consumption are separated. The default hardware model uses a constant coefficient of performance.

**Lesson for DutchBay**

Thermal modeling should be a later, separately qualified capability.

For a Sri Lanka case, relevant inputs could include ambient temperature, solar exposure, enclosure characteristics and cooling equipment performance. Those inputs need evidence. A generic container model cannot establish actual site cooling demand.

Forward Euler also makes timestep sensitivity and numerical stability relevant. An hourly financial interval does not imply that an hourly thermal integration step is adequate.

I would require convergence checks using smaller thermal timesteps before allowing thermal results to influence financially material outputs.

### F. Cell data and supporting artifacts

The source contains cell models and CSV lookup tables, including Sony LFP OCV, hysteresis, entropy and internal-resistance data.

The Sony LFP implementation identifies a 3 Ah cylindrical cell. It uses SOC interpolation for several properties and SOC/temperature interpolation for resistance.

These files are useful examples of how model parameters and lookup tables are organized. They are not automatically representative of a utility-scale BESS.

The artifact chain we should retain for any qualified model is

\[
\text{Source document}
\rightarrow \text{parameter or lookup table}
\rightarrow \text{model revision}
\rightarrow \text{simulation}
\rightarrow \text{monthly receipt}
\rightarrow \text{financial result}
\]

For every material input, record the source, unit, applicability range, transformation and hash where appropriate.

---

## 3. Which lessons should become DutchBay capabilities?

I would separate the opportunities into five increments.

| Priority | Capability | Expected value | Qualification burden |
|---:|---|---|---|
| 1 | Monthly physical-to-commercial reconciliation | High, directly supports quarterly CFADS | Medium |
| 2 | Continuous SOC and cycle accounting across periods | High, prevents seasonal and boundary distortions | Medium |
| 3 | Explicit AC/DC loss and auxiliary accounting | High where charging cost or efficiency is material | Medium–high |
| 4 | Calibrated calendar and cycle aging | High for lifecycle economics and augmentation | High |
| 5 | Thermal and dynamic electrical derating | Conditional on project data and materiality | High |

The first two can build on DutchBay’s existing chronological ledger without requiring a SimSES dependency.

The third can use SimSES as a comparison source for converter treatment.

The fourth is where a qualified external degradation model may offer the strongest incremental benefit.

The fifth should remain conditional on having suitable equipment and environmental data.

### Why this ordering

The current ledger already validates physical source and destination accounting, SOC limits, power limits, outages and connection constraints.

Its contract explicitly identifies static authored SoH and the absence of cycle aging and sub-interval dynamics.

Adding a detailed cell solver before resolving monthly commercial mapping would leave the most immediate CFADS problem unresolved. The sequence above makes the accounting boundary useful first, then introduces additional physical fidelity where it can be measured.

---

## 4. Proposed architecture under DutchBay’s controls

```text
Governed scenario, weather and contract inputs
                    |
                    v
     Chronological dispatch instructions
                    |
         +----------+----------+
         |                     |
         v                     v
 Existing DutchBay        Optional SimSES
 physical ledger          reference model
         |                     |
         +----------+----------+
                    |
                    v
       Physical reconciliation
       - AC/DC energy balance
       - SOC and power constraints
       - losses and throughput
       - SoH and cycle state
                    |
                    v
        Monthly commercial mapping
       - eligible paid energy
       - capacity payments
       - charging cost
       - penalties and augmentation
                    |
                    v
       Existing monthly CFADS cascade
                    |
                    v
       Quarterly financing periods
       - CFADS
       - scheduled debt service
       - DSCR and liquidity
                    |
                    v
       Annual reconciliation and reporting
```

### Key architectural decisions

**Keep the simulator outside the authoritative finance calculation.**

SimSES should initially produce comparison evidence. Any later production handoff would require a typed, versioned contract and explicit commercial mapping.

**Retain a single financial authority.**

Use DutchBay’s canonical evaluation gateway, financial calculations and debt conventions. Do not introduce a competing IRR, NPV, tax or debt engine.

**Preserve the current default behavior.**

A disabled or absent optional physical model must leave existing scenarios unchanged.

**Keep physical and financial assumptions explicit.**

A simulated 34 MWh discharge does not automatically establish 34 MWh of paid energy. The contract may restrict the eligible window, source of charging, export limit or settlement treatment.

**Keep jurisdiction and technology explicit.**

Sri Lanka’s capacity-charge and energy-tariff scenarios need their own commercial assumptions. Merchant markets elsewhere can use separate market-specific rules. The physical battery model should remain reusable across those cases.

---

## 5. Independent qualification plan

I would evaluate SimSES against both DutchBay and independent analytical checks. Agreement between two implementations alone is insufficient.

### Test 1 — Energy conservation

For a controlled AC-to-AC case, suppose 40 MWh is charged at 85% RTE, with equal opening and closing stored energy and no additional losses.

\[
E_{discharge}=40\times0.85=34\text{ MWh}
\]

This is an illustrative oracle. A 40 MWh nameplate battery may not accept 40 MWh of AC charging energy within its SOC window.

Check the actual energy balance with the correct storage boundary:

\[
E_{stored,end}-E_{stored,start}
=E_{charge,stored}-E_{discharge,stored}-E_{other\,losses}
\]

Record converter and auxiliary losses separately where they are outside the stored-energy boundary.

### Test 2 — Seasonal dispatch

Use a synthetic hybrid case with deliberately different monthly generation profiles.

Test:

- High renewable availability and constrained export.
- Low renewable availability and insufficient charging energy.
- Restricted grid charging.
- A shared point-of-connection limit.
- BESS outage periods.
- A dispatch window crossing a month boundary.

Verify that changing the seasonal profile changes monthly eligible energy and quarterly CFADS in the expected direction.

A flat annual profile would not demonstrate this capability.

### Test 3 — Degradation responsiveness

Hold the cell model and initial state fixed, then vary one driver at a time.

| Variation | Expected check |
|---|---|
| Higher temperature | Explain the modeled change using the selected aging equation and its valid range |
| More cycling | Check cyclic aging and throughput responsiveness |
| Different SOC window | Check usable energy and aging implications |
| Zero cycling | Calendar aging may continue |
| No aging | SoH remains unchanged |
| Different timestep | Quantify numerical sensitivity |
| Month boundary moved | Total lifetime result should remain consistent within justified tolerance |

Do not assume every aging model responds monotonically to every driver across all ranges. The selected equation and calibration determine the appropriate expectation.

### Test 4 — Financial reconciliation

For each month, compare the qualified physical result against:

- Existing BESS revenue assumptions.
- Charging cost and ownership treatment.
- Contractual availability.
- Augmentation expenditure.
- Payment timing.
- Monthly CFADS.

Aggregate to quarters and compare debt-service coverage on actual instalment dates.

Then reconcile the monthly and quarterly totals to the annual finance engine wherever the conventions match.

Any difference due to actual timing, FX, indexation or tax payment dates should be separately explained.

### Test 5 — Finance sensitivity and safeguards

Measure the effect on:

- Quarterly minimum DSCR.
- Quarterly CFADS troughs.
- Annual project and equity IRR.
- NPV.
- LCOS.
- Debt sizing, if the applicable finance path uses the changed assumptions.

A materially different result requires attribution. For example, a lower quarterly DSCR might arise from seasonal revenue, a debt instalment date, charging costs or a physical constraint.

Keep the surviving active governance HOLD boundaries (`#1110`, `v15.6.1`, `HOLD-79-80`, and `TEST-02 NOT_READY`; `F-5` lifted by Owner directive on 2026-12-21) intact. A successful simulation would confer no lender or covenant reliance authority.

---

## 6. How I would use the upstream tests

SimSES includes tests for batteries, converters, cell models, thermal containers, ambient thermal behavior, degradation and cycle detection.

The inspected degradation tests contain checks for zero-duration behavior, sensitivity and approximate consistency across different step sizes.

These are valuable starting points for designing DutchBay tests.

I would use three levels of evidence.

| Evidence | What it establishes |
|---|---|
| Upstream tests and published equations | The selected implementation has documented intended behavior |
| DutchBay independent oracles | Our integration preserves units, conservation, boundaries and financial conventions |
| Manufacturer or measured project evidence | The selected model and parameters are suitable for the actual project |

Upstream tests do not establish that our particular integration is correct. A match to SimSES also has limited independence if DutchBay has copied the same equations and coefficients.

The most valuable independent checks are simple closed-form balances, invariants and separately sourced physical benchmarks.

For aging, the original published model and BLAST-Lite lineage provide additional material to investigate. SimSES’s port and BLAST-Lite are related implementations, so a comparison between them should disclose that shared origin.

---

## 7. What I would learn from the programming approach

The upstream code offers several patterns worth considering within DutchBay’s existing architecture.

### Composable models

The battery, converter, degradation and thermal components have distinct responsibilities. This makes it possible to replace one component while holding the others fixed.

DutchBay can use the same separation concept with typed inputs and outputs appropriate to its own interfaces.

### Explicit state

Battery state, degradation state and cycle-detector state are represented separately.

For DutchBay’s monthly and quarterly work, this suggests a structured period-boundary receipt containing:

- Opening and closing SOC.
- Opening and closing SoH.
- Accumulated calendar and cycle losses.
- Pending cycle-detection state.
- Cumulative energy throughput.
- Model revision and input identity.

This would make restart and reconciliation behavior inspectable.

### Data-driven models

The cell models load lookup tables from packaged data files. DutchBay should preserve the provenance of equivalent tables and validate their units and supported ranges before use.

A production implementation should also identify whether interpolation or extrapolation occurred.

### Separation of policy and physics

SimSES’s battery step accepts a setpoint. It does not establish the economically optimal dispatch or the right to receive payment for it.

DutchBay’s existing chronological ledger already observes this boundary. Any future optimizer should produce explicit instructions with declared objectives and constraints.

Perfect-foresight results should be labelled as such when used for merchant comparisons.

---

## 8. Recommended delivery sequence

I would structure this as four independently assessable increments under the applicable DutchBay delivery controls.

### Increment 1 — Monthly BESS reconciliation using the existing ledger

**Deliverable**

A default-off, typed monthly aggregation and reconciliation design for existing chronological BESS receipts.

**Acceptance**

- Continuous SOC across periods.
- Monthly energy balances reconcile.
- Source attribution survives aggregation.
- Monthly commercial treatment is explicit.
- Quarterly totals reconcile to the monthly cascade.
- Existing annual outputs remain unchanged when disabled.

This is the highest immediate value increment.

### Increment 2 — Bounded SimSES reference evaluation

**Deliverable**

A pinned, reproducible physical comparison using a selected upstream revision and an explicitly specified cell/converter case.

**Acceptance**

- Verified license and dependency inventory.
- Matched units and sign conventions.
- Independent energy-balance checks.
- Explained differences against the existing ledger.
- No changes to the shared governed Python environment for exploratory convenience.

The source study is complete at the code-reading level. This increment would establish executable evidence.

### Increment 3 — Calendar/cycle aging qualification

**Deliverable**

A comparison of DutchBay’s existing fade options against a selected calibrated chronological aging model.

**Acceptance**

- Explicit chemistry and calibration basis.
- Period-boundary state continuity.
- Independent throughput and aging checks.
- Separate calendar and cycle attribution.
- Augmentation treatment reconciled with existing commercial logic.
- Monthly and quarterly financial impact quantified.

Do not promote a generic cell model into project-specific warranty or degradation evidence without supporting data.

### Increment 4 — Conditional thermal and converter refinement

**Deliverable**

A qualified refinement for cases where temperature or converter operating point materially affects delivered energy or costs.

**Acceptance**

- Equipment and site inputs supported.
- Timestep-convergence evidence.
- AC/DC and auxiliary energy accounting.
- Sensitivity to temperature and operating point.
- Demonstrated benefit sufficient to justify maintenance and runtime cost.

Financially material production changes would follow DutchBay’s applicable version, changelog, independent review and verification requirements.

---

## 9. What I would avoid

There are several concrete failure modes worth keeping outside the initial scope.

- **Automatic replacement of existing RTE.** A simulated efficiency needs a matching AC boundary and duty cycle.
- **Applying both simulated and existing fade.** This could double-count degradation.
- **Applying annual availability multipliers to already outage-adjusted discharge.** This could double-count unavailability.
- **Resetting battery state at quarter-end.** This can distort seasonal economics.
- **Treating all discharged energy as remunerated.** Contract terms determine eligibility.
- **Using a generic cell fit as a project warranty curve.** The model’s calibration may differ materially from the installed equipment.
- **Inferring financial improvement from greater physical detail.** The improvement must be demonstrated against the intended decision and evidence standard.
- **Assuming a successful upstream test suite qualifies DutchBay.** Our adapters, financial mapping and boundary conditions need independent checks.

---

## 10. Final recommendation

**Proceed conceptually with a monthly BESS physical-to-commercial reconciliation capability, supporting quarterly CFADS and debt-service assessment. Use SimSES as the leading reference for subsequent physical-model qualification.**

The most promising immediate improvement is to connect the existing chronological physical ledger to seasonally resolved commercial records and the monthly CFADS cascade. That can expose meaningful quarterly financing risk using capabilities already present in DutchBay.

SimSES then provides a credible route to test whether dynamic degradation, converter losses and thermal behavior add sufficient value.

### Evidence and limitations

- **Upstream source studied** — [SimSES commit `d8bb7906`](https://github.com/tum-ees/simses/tree/d8bb7906ed58bb47be531f09e031ad6f4bf5ee39).
- **DutchBay source inspected** — `analytics/storage_dispatch.py`, `analytics/storage_dispatch_contracts.py`, `analytics/grid/capabilities/bess_soc.py`, `finance/bess_revenue.py`, `finance/monthly_cascade_v14.py` and `finance/subannual_rows_v14.py`.
- **Environment** — governed Python 3.12.16 verified during the preceding assessment.
- **Study method** — upstream source inspection, documentation review and comparison with existing DutchBay interfaces.
- **Limitations** — no SimSES simulation, numerical benchmark or financial rerun was executed. The proposed capabilities and acceptance criteria remain unqualified.
- **Repository state** — no DutchBay files, dependencies, branches or production calculations were changed. A temporary upstream clone was used for source inspection.

The resulting recommendation is a technical roadmap for review. It establishes no new release, covenant, lender or Board reliance authority.
