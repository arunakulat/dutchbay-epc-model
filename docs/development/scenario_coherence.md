# Scenario coherence check (#2541, Role A)

A scenario can pass the schema guard and still disagree with itself. Under the owner's
REAL-YAML-first directive (#2541/7810629302), a scenario's own identities are reconciled
before any number in it is relied on. `analytics/scenario_coherence.py` checks them
read-only. It never edits the scenario, fills a missing value or runs the model.

```bash
python scripts/scenario_coherence.py scenarios/dutchbay_lendercase_2025Q4.yaml --out report.json
```

Exit codes: 0 means every check passed or did not apply, 1 means at least one check is
`HOLD`, and 2 means the file could not be read. The report records the scenario's path and
SHA-256.

| Check | Identity |
|---|---|
| `nameplate` | the wind technology's `capacity_mw` (else `project.capacity_mw`) = `turbine.n_turbines` × `turbine.rated_power_mw` |
| `technology_capacity` | `project.capacity_mw` = Σ `generation.technologies.*.capacity_mw` of the generating technologies (storage excluded) |
| `capex_per_kw` | `capex.capex_per_kw_usd` = `capex.usd_total` / (capacity × 1000) |
| `opex_per_kw` | `opex.opex_per_kw_yr_usd` = `opex.usd_per_year` / (capacity × 1000) |
| `capex_components` | Σ `generation.technologies.*.capex_usd` = `capex.usd_total` |
| `opex_breakdown` | Σ `opex.breakdown.*` = `opex.usd_per_year` (a residual must be disclosed) |
| `mc_range[<name>]` | every `monte_carlo.parameters` range contains the scenario's base value for `<name>` |
| `aep_capacity_factor` | `expected_results.net_aep_p50_gwh` = capacity × 8760 h × `project.capacity_factor` / 1000 |

Each result is one of:
- `PASS`: the identity holds within the tolerances in `config/scenario_coherence/rules.yaml`. Those tolerances only absorb rounding in recorded values; change them there, with a reason.
- `HOLD`: the identity fails, and the detail line names the fields and values.
- `NOT_APPLICABLE`: the scenario does not carry every field the check needs.

Capex figures are compared at their stated price year (#1899). `capex.usd_total`,
`capex.capex_per_kw_usd`, the per-technology `capex_usd` and a Monte Carlo
`capex.usd_total` range are all stated at `capex.price_basis.price_year`, and the Monte
Carlo engine samples the total at that year before escalating it. A configuration whose
price basis was already applied (`capex.price_basis_applied`) is refused, because its total
is escalated while its per-kW figure is not.

The check reads the raw YAML mapping, as written. A `HOLD` is a finding for the scenario's
owner to correct or disclose. It is not a model failure, and it does not reinterpret a
historical run.
