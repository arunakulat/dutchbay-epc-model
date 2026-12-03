# Hub-height optimization — HH01 research contract (#2074)

**Screening only.** This source-independent slice ranks a declared finite set
of complete, discrete tower configurations against an externally supplied common
resource, chronology and valuation basis. It requires every declared constraint
to be dispositioned. It rejects malformed results and withholds the best
candidate when an unresolved candidate could change the ranking. It does not
certify the evaluator, source evidence, OEM heights, search completeness, site
suitability, or any actual project result.

The primary ranking uses supplied after-tax unlevered project NPV, with a stable
candidate-ID tie break. No financial formulas, wake calculations, statutory
assumptions, or proprietary data are introduced. The one-period test arithmetic
is a synthetic ranking oracle, not a financial engine.

## WHALE integration sequence (not implemented here)

- HH02: height-consistent source admission, MCP, directional shear and density,
  AEP and reciprocal mixed-height wakes through existing resource modules.
- HH03: certified tower and site constraints, receptor screening, and candidate
  cost WBS with evidence and price vintage.
- HH04: canonical financial gateway, shared dispatch, risk and Pareto outputs.
- HH05: default-off YAML/Hydra integration, module registry and coverage map,
  exact run receipts, report and workbook parity. Coordinate existing shared
  registry, emitter and portfolio PRs before changing their files.

Run the bounded tests explicitly with the governed Python environment:
`python -m pytest -q -p no:cacheprovider docs/research/hub_height_2074/test_method.py`.

This research contract is deliberately not imported by the production pipeline.
No KPI, configuration, default, financial run, reliance status or HOLD changes.
F-5, #1110 and v15.6.1 remain in force. Independent engineering and assurance
review and explicit owner merge approval remain outstanding.
