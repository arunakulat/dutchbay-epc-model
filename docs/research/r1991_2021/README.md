# R06: shared BESS physical and monetary conservation ledger

Part of #1991 / #2021. Source-independent method draft; no grid, OEM, dispatch,
tariff or legal entitlement qualification. No production KPI change.

## Literature and design comparison

[Service stacking using energy storage systems for grid applications — A review (2023)](https://www.sciencedirect.com/science/article/pii/S2352152X23000361)
surveys constrained scheduling and highlights why independently valued services
cannot simply be added. [Multi-service battery energy storage system optimization and control (2022)](https://www.sciencedirect.com/science/article/pii/S0306261922000885)
addresses the different time resolutions of power and energy services.
[Scenario-Based Intraday Multi-Service Co-Optimization (2026)](https://www.mdpi.com/1996-1073/19/19/4619)
illustrates shared converter capacity, terminal SOC and reserved headroom in a
scenario-contingent benchmark. Perfect-information dispatch is an upper-bound
screen, not evidence of implementable forecasting/control. [BLAST documentation](https://research-hub.nlr.gov/en/publications/battery-lifetime-analysis-and-simulation-tool-blast-documentation/)
describes temperature, SOC history and cycling influences on degradation.
[SAM battery life guidance](https://samrepo.nlr.gov/help/battery_life.html)
distinguishes cycle and calendar degradation inputs. Sources reviewed via public
abstracts/documentation; no claims of equipment-specific calibration.

| Method | Value | Limitation | Decision |
|---|---|---|---|
| Independent standalone service estimates | Simple | Double-booked energy/power and duplicated cash | Reject additive use |
| Sequential interval conservation ledger | Transparent, exact accounting, hostile controls | No optimized schedule, dynamic or contingency proof | First method |
| Multi-service LP/MILP with reserve scenarios | Dispatch and revenue opportunity cost | Needs activation duration, nonanticipativity, settlement and grid constraints | Follow-up |
| Degradation-aware lifecycle/thermal model | SoH and replacements | Requires measured/calibrated cell and duty data | Integrate only with admitted evidence |
| Cost-share allocation or marginal contribution | Entity attribution | Does not create physical capacity; economic/legal rights differ | Separate event allocation from operation |

## Physical ledger

One asset, one ordered interval ledger. DC opening/closing stored energy E,
AC charge C and discharge D, charge efficiency ec and discharge efficiency ed,
DC auxiliary consumption A: E_next=E+ec*C-D/ed-A. Loss L=(1-ec)*C+
(1/ed-1)*D+A gives exact conservation E+C=E_next+D+L.
Use one declared SoH-adjusted usable energy (nameplate*SoH), explicit SOC
floor/ceiling and separate charge/discharge directions. Reuse canonical
bess_soc_state and split_reserves. Reject overlapping firming/frequency discharge
reserve and curtailment charge headroom at both endpoints. Check aggregate
directional AC energy budget for the interval against rated MW*hours; this is
not instantaneous MW, MVA, ramp, activation duration, trajectory or protection
proof. Reject simultaneous charge/discharge in the simplified model rather than
guessing a convention. All steps link opening to prior closing and have unique
ordered identities; no hidden reset. A multi-year implementation must represent
degradation/augmentation and replacement as explicit state transitions, including
stored-energy transfer/loss, and cannot create MWh by changing SoH.

## Financial ledger

Each original external cash event has a unique identity, currency, kind, date
and contractual right (last two required for production). Allocate once in its
native denomination; retain rational fractions until explicit settlement rounding.
Sum of each SPV allocation must equal the external total per currency and kind.
No automatic cross-currency aggregation, speculative revenue or double booking.
The reference uses a single declared basis-point split across synthetic events;
different event-specific allocation bases and intercompany settlement require
separate reviewed rules. Unique event ID is not proof of entitlement or absence
of semantic duplicates. Production must bind to meter and contractual settlement
identity, reconcile charging-energy cost, service eligibility and actual
CAPEX/OPEX; cash flow consolidation eliminates intercompany entries.

## Repository assessment and evaluation

analytics/grid/capabilities/bess_soc.py is the reserve SSOT; do not duplicate
the production SOC model. analytics/grid/hybrid/poc_aggregation.py handles POC
boundaries, not service payments. finance/bess_revenue.py contains existing
capacity/energy charge and SoH functions; finance/bess_lcos.py consumes
degradation and throughput. analytics/wind/wind_bess_options_runner.py and
app/reports/interaction_grid_emit.py are screening surfaces; do not sum their
standalone values as consolidated economics. Reuse these contracts through a
separate opted-in production ledger after R05 common asset events and agreed
R03 financing. Preserve R07 physical restoration, PCS/DC common-mode, dynamic
and utility gates.

The synthetic two-interval control uses exact rational arithmetic and checks
total AC/DC energy and losses. Hostile tests include start/end reserve conflict,
directional budget, duplicate/discontinuous interval, excessive auxiliary,
simultaneous cycling, invalid shares and duplicate monetary event. Different
allocations leave external totals invariant. No simulation of thermal, power
quality or actual contracts, no canonical default change. Full implementation
needs dispatch/time series, actual activation envelopes, lifetime state transitions,
meter/FX/legal event identity and independent specialist acceptance.

Run from root:
`python -m pytest -q -p no:cacheprovider --no-cov --import-mode=importlib docs/research/r1991_2021/test_method.py`.
