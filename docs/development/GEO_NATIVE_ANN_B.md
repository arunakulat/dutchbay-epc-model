# Native GEO diagnostic producer entry point (ANN-B, #2249)

Run explicitly, using a private JSON request and a new output directory:

    python -m scripts.geo_native_ann_b --scenario SCENARIO.yaml --request REQUEST.json --output PRIVATE_RUN_DIR

No generated data, GeoTIFF, report, request or output receipt belongs in Git.
The eight adapters reuse the existing GEO producers; each is explicitly requested. It makes no changes to
the scenario, energy calculations, financial results or power curve store.
It is a separate diagnostic profile, not a same-financial-run receipt or a
replacement for the closed native pipeline verifier. It never admits inputs
for effective project use. The user supplies locally retained source files.

## Request contract

JSON schema version `geo-native-ann-b.v1`. Required top-level fields:
`schema_version`, `scenario_sha256` (original scenario bytes),
`resolved_config_sha256` (canonical evaluated configuration digest).
At least one of `boundary`, `gwa`, `roughness`, `mcdm`, `rix`, `arco`,
`power_curve`, `synthetic_mcp` must be present; omitted or null
tasks are explicitly recorded as skipped missing inputs, not executed.

Every source descriptor has exactly these fields: absolute local `path`,
lowercase SHA-256 `sha256`, nonblank `identity` and `revision`, and
`classification` of `synthetic` or `reference_only`. These are declared
metadata, not external authentication. Compute the configuration digest with
`config_sha256(evaluated_scenario_config(load_scenario_config(path)))` using
the existing analytics functions. Compute file digests from original bytes.
No network retrieval or implicit project source selection is performed.

Task fields:

* boundary: `raster`, `polygon` source descriptors, `variable`, `crs`
  (EPSG:4326). Polygon is RFC 7946 GeoJSON without legacy CRS overrides;
  pixel-centre clipping uses the existing producer. Empty domains refuse.
* gwa: `raster` source descriptor, `variable`, positive `height_m`,
  `units`, `bbox` as west/south/east/north inside source extent.
  GWA is reference only, not an AEP source.
* roughness: `raster` source descriptor and explicit `z0_metres` mapping
  canonical integer class code strings to positive roughness lengths in metres.
  Unknown classes refuse rather than accepting the legacy fallback.

For boundary, GWA, roughness and MCDM, inputs must be self-contained,
single-band north-up EPSG:4326 GeoTIFFs with
finite, complete cells. Wind rasters must be floating point; landcover class
rasters must be integral. External sidecar/mask-dependent inputs, reprojection,
masked inputs and other grid types are outside these adapters and require
a separately qualified extension. The producer copies and verifies input bytes
before use. It refuses invalid requests, duplicate JSON keys, source mismatch,
scenario mismatch, unknown CRS, out-of-bounds requests, unmapped classes and
preexisting destinations. Files are staged privately before directory
publication; a failed producer does not publish a partial bundle.

Additional task fields:

* mcdm: `criteria` (name to source descriptor), `directions` (benefit or
  cost), `breakpoints` (two numbers per criterion), `pairwise_matrix`,
  `criterion_order`, and `exclusion` (binary integer raster descriptor).
  Criterion grids must share identical CRS, transform and shape. Exclusions
  are zeroed using the canonical veto. Inconsistent AHP matrices refuse.
* rix: `slope` (complete degree-slope raster on a projected metre grid),
  `reference` ([row, column]), `turbines` (label to [row, column]),
  `radius_m`, `critical_slope_deg`, `delta_threshold`. Neighbourhoods
  must fit the source grid; output is a point diagnostic JSON report.
* arco: `series` (CSV descriptor), `timestamp_column`,
  `wind_speed_column`, `start_utc`, `end_utc`, `height_m`,
  `drift_tolerance_pct`. Two explicit columns; finite nonnegative m/s,
  uninterrupted UTC hourly chronology and scenario reference height.
  Only validation against the declared Weibull baseline; no rebasing.
  This does not establish long-term climatic representativeness.
* power_curve: `table` (CSV descriptor with exactly wind_speed_ms,power_kw),
  `key`, `manufacturer`, `model`, `rated_capacity_kw`,
  `hub_heights_m`, `cut_in_ms`, `cut_out_ms`. Local numerical validation
  only. No OEM authentication, model selection or canonical store write.
* synthetic_mcp: `config` (pinned JSON matching the existing synthetic MCP
  generator schema), `reference_summary` (pinned local reference bytes),
  `generated_at_utc`. Config source pins must match the scenario bytes
  and reference descriptor; synthetic classification and finance fence
  are mandatory. No claim of real mast measurements or calibration.

## Output and scope

The output directory contains requested native GeoTIFFs, provenance sidecars,
resource/terrain diagnostic JSON files,
and a receipt with exact file hashes and canonical module execution ledger
records. Verify the receipt and output bytes before any reuse; this receipt
is a producer observation, not an independently authenticated signature.
Keep the request and receipt in the authorized private evidence store.
Only code, synthetic test generators and required source-control metadata are
versioned. Coverage-map reachability is `script`, not `pipeline` or
independent acceptance.

Trailing GAP 1 tasks: shared pipeline/closed native receipt integration after
#2352 custody is reconciled; same-run enabled/disabled AEP/KPI parity;
independently accepted source admissions and protected landing. Standalone
execution is not a same-run financial integration receipt. No effective source, finance or
Report Writer release follows from this diagnostic pathway.
