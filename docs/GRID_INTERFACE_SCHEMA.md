# Grid Interconnection Interface Schema (`grid` + per-tech `grid`)

The design-stage grid-strength / interconnection screen (`analytics.grid`,
issue #872 D1 / #873 D2) reads a single **config-first** block. Like the
`resource.wind` handoff it is a strict, versioned contract validated at
pre-flight by the CESSPIT schema guard — no silent defaults.

> **ADVISORY & KPI-NEUTRAL.** This block feeds the grid SCREEN only; it never
> touches the finance engine. Every published KPI (project/equity IRR, NPV,
> DSCR) is byte-identical whether or not the block is present. The feature is
> **default-OFF** — `grid.study_enabled: false` keeps the whole screen dormant.
>
> **NOT a bankable grid study.** An in-house Python screen is never the
> utility-accepted connection study; CEB/NSCC require PSS/E or PowerFactory
> against their confidential grid base case. See the provenance gate below.

## Enforcement (opt-in / validate-when-present)

`validate_config_for_v14` adds the `"grid"` module **only when a top-level
`grid` block is present**, and runs the per-tech grid rules **only when a
`generation.technologies.<name>.grid` block is present**. A scenario with no
grid anywhere is untouched (byte-identical). A **present** block is strict.

```python
from analytics.schema_guard import validate_config_for_v14
validate_config_for_v14(parsed_config, "scenario.yaml", ["grid"])
```

## Top-level `grid` block

```yaml
grid:
  study_enabled: false          # master gate (strict bool; default-OFF)
  allow_unvalidated_grid: true  # opt-in — REQUIRED for a screening_estimate Thevenin

  # D1 flat core (the scalars the closed-form / pandapower screen consumes today)
  poc_voltage_kv: 33.0
  source_fault_level_mva: 900.0
  source_rx: 0.083
  connection_r_ohm: 0.6
  connection_x_ohm: 6.0
  plant_rating_mva: 159.6

  # D2 structured per-site interconnection block (#873)
  poc:
    bus_name: "Puttalam 220kV Substation"
    nominal_kv: 33.0
    plant_rated_mva: 159.6
  thevenin:
    short_circuit_mva_min: 700.0   # IEC-60909 MIN — GOVERNS the screen
    short_circuit_mva_max: 1100.0  # IEC-60909 MAX — context only
    x_r: 12.0
    assumption_basis: "screening_estimate"  # or "utility_provided"
  scr:
    gfl_min: 3.0
    gfl_comfortable: 5.0
  gridcode:
    pf_range: [-0.95, 0.95]
    voltage_control_mode: "voltage_droop"
    lvrt_hvrt_envelope: "ceb_grid_code_2023"
    rc_k_factor: 2.0
    freq_ride_through: "47.5-51.5Hz continuous"
    harmonic_allocation: "IEC 61000-3-6 stage-2 (pending CEB allocation)"
```

(Live example: `scenarios/dutchbay_lendercase_2025Q4.yaml`.)

### Fields & validation

| Field | Rule |
|---|---|
| `study_enabled` | strict `bool` (a truthy string is rejected) |
| `poc_voltage_kv` | number, `> 0` |
| `source_fault_level_mva` | number, `> 0` |
| `source_rx` | number, `>= 0` |
| `connection_r_ohm` / `connection_x_ohm` | number, `>= 0` |
| `plant_rating_mva` | number, `> 0` (the SCR denominator) |
| `poc.bus_name` | non-empty string |
| `poc.nominal_kv` | number, `> 0` |
| `poc.plant_rated_mva` | number, `> 0` |
| `thevenin.short_circuit_mva_min` | number, `> 0`; **must be `<=` max** (min case governs) |
| `thevenin.short_circuit_mva_max` | number, `> 0` |
| `thevenin.x_r` | number, `>= 0` |
| `thevenin.assumption_basis` | enum: `utility_provided` \| `screening_estimate` |
| `thevenin.evidence` | mapping `{source_reference, source_sha256}`; **required for a `utility_provided` basis** (#1075) |
| `allow_unvalidated_grid` | strict `bool`; **required `true` for a `screening_estimate` basis** |

`scr.*` holds the project's own grid strength limits (short-circuit ratios). All are optional:

| Key | Meaning | Shared figure when not stated |
|---|---|---|
| `scr.gfl_min` | below it a grid-following inverter is at risk (weak grid) | 2 |
| `scr.gfl_comfortable` | above it a grid-following inverter is comfortable; must exceed `gfl_min` | 5 |
| `scr.emt_confirmation_below` | below it an electromagnetic-transient study must confirm the screen; must not be below `gfl_min` | 3, or `gfl_min` when that is higher |

The shared figures stand in `config/grid/screening_defaults.yaml`. The grid report names the
limits it used and each shared figure among them.

The screen judges the lower of two fault levels at the connection point: the one calculated
from `source_fault_level_mva` and the connection impedance, and the stated
`thevenin.short_circuit_mva_min`. Its notes say which one governed.

`gridcode.*` is the grid-code envelope.

### Ride-through limits and tender evidence (#2698)

The ride-through screen tests a plant against its own limits:

```yaml
grid:
  ride_through:                 # optional; every key but source is optional
    source: "<OEM data sheet or grid-code clause>"
    lvrt_enter_pu: <pu>         # voltage below which low-voltage ride-through starts
    hvrt_enter_pu: <pu>
    lvrt_k_factor: <gain>
    hvrt_k_factor: <gain>
    freq_trip_hz:               # [frequency in Hz, seconds until the plant trips]
      underfrequency: [[<Hz>, <s>], ...]
      overfrequency: [[<Hz>, <s>], ...]
    volt_trip_pu:
      overvoltage: [[<pu>, <s>], ...]
  tender_reference: "<tender>"  # optional; prints the evidence recorded for that tender
```

A limit missing there is read from `gridcode` (`rc_k_factor`, `freq_ride_through`), and
otherwise from the generic placeholder `config/grid/ride_through_placeholder.yaml`. The
report says which limits are the plant's own and which are the placeholder's. An unknown
field, an invalid value or a missing `source` is refused, and so are limits that contradict
each other, such as a trip limit inside the continuous band. A band that `gridcode` states is
kept. Without one, the slowest point of a trip table with two or more points per direction
stands for it; a table with the immediate trip points alone does not. `freq_ride_through` must state
one continuous band, as in `47.5-51.5Hz continuous`. `tender_reference` must name a
tender in `config/grid/tender_evidence.yaml`.

### System frequency and other screening figures (#2697)

A project states its own figures; the screens use the shared ones of
`config/grid/screening_defaults.yaml` for what is missing, and their notes name each one used.

```yaml
grid:
  nominal_frequency_hz: 60.0      # else the shared 50 Hz
  droop: <fraction>
  flicker_coefficient: <c>
  flicker_pst_limit: <Pst>
  freq_response_sustain_s: <s>
  gridcode:
    freq_ride_through: "58.5-61.5Hz continuous"
    droop_deadband_hz: <Hz>
    droop_response_band_hz: <Hz>
    voltage_window_pu: [<low>, <high>]
```

The continuous band must hold the system frequency, so a 60 Hz project states both. Its trip
limits stand under `ride_through.freq_trip_hz`, as above.

### Provenance gate (`assumption_basis` + `allow_unvalidated_grid`)

- `assumption_basis: utility_provided` — a fault level issued by the utility (CEB/NSCC
  for DutchBay). No opt-in needed, but the block must cite the document it came from
  (#1075): `thevenin.evidence.source_reference` names it and
  `thevenin.evidence.source_sha256` is the lowercase SHA-256 of its bytes as received,
  so it can be admitted under `DATA-01` and checked later. Without that block, or with
  an unknown key, a blank reference or a malformed digest, the guard **REFUSES** the
  basis, so a typed value cannot pass as utility data. Citing a document does not make
  the screen bankable.
- `assumption_basis: screening_estimate` — an in-house rule-of-thumb. It is **not
  bankable**, so the guard **REFUSES** it unless the block sets
  `allow_unvalidated_grid: true`. This mirrors `allow_unvalidated_flat_cf`
  (`finance.tech_types`): a user can never silently treat an estimate as
  bankable. The in-house screen is never bankable regardless
  (`GridStrengthResult.bankable is False`); this gate only governs whether an
  estimated input may feed it.

## Per-tech `generation.technologies.<name>.grid`

Opt-in per technology. A tech without a `grid` block is untouched. When present,
the tech must be a converter-interfaced class (`wind`, `solar`, `bess` —
`finance.grid.grid_types.MODELLED_GRID_TECHS`).

```yaml
generation:
  technologies:
    wind:
      capacity_mw: 159.6
      capacity_factor: 0.332
      grid:
        rated_mva: 168.0
        converter_type: "gfl"          # gfl | grid_following | gfm | grid_forming
        reactive_capability:
          pf_range: [-0.95, 0.95]
        transformer:
          impedance_pu: 0.10
        collector:
          impedance_pu: 0.02
        dynamic_model:                 # committed model => validated interface
          family: "REGC_A/REEC_A/REPC_A"
          params_ref: "tests/fixtures/grid/envision_enpcs01_gridcode.yaml"
          source: "Envision ENPCS01 PSS/E UDM V2"
        # allow_unvalidated_grid: true # REQUIRED if `dynamic_model` is omitted
```

| Field | Rule |
|---|---|
| `<tech>` | must be in `MODELLED_GRID_TECHS` (`wind`, `solar`, `bess`) |
| `grid.rated_mva` | number, `> 0` |
| `grid.converter_type` | enum: `gfl` \| `grid_following` \| `gfm` \| `grid_forming` |
| `grid.dynamic_model` | mapping `{family, params_ref, source}`; **if omitted the interface is enum-only and requires `allow_unvalidated_grid: true`** |

`transformer` / `collector` impedances and `reactive_capability` are carried for
the screen (descriptive). An **enum-only** interface (a bare `converter_type`
with no `dynamic_model`) is unvalidated and gated exactly like the estimated
Thevenin.

## Where it lives

- Schema + conditional rules: `analytics/grid/grid_interface_schema.py`
  (`validate_grid_block`).
- Type discriminators + opt-in gate: `finance/grid/grid_types.py`.
- Guard wiring: `analytics/schema_guard.py` (`_validate_grid_conditionals`, the
  present-only auto-enforce loop).
- Tests: `tests/grid/test_grid_config_d2.py` (D2) and
  `tests/grid/test_grid_scaffold.py` (D1 core).
