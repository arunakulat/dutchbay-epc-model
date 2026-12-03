# HH02 — Mixed-height PyWake resource screen (#2074)

This bounded research adapter implements an actual heterogeneous-turbine
PyWake evaluation on a common, explicit reference-height Weibull distribution.
Each physical turbine participates once in the reciprocal flow; per-owner gross
and post-wake energy reconcile to the physical total. It reuses the existing
Gaussian wake-expansion closure. Homogeneous parity, reference-height identity,
single-turbine no-wake behavior, mixed-height response, and ownership
conservation are tested with synthetic inputs.

**Limits:** steady sector distributions and scalar power-law shear only.
Not a chronological resource producer, MCP admission, directional/temporal
shear or veer reconciliation, density normalization, P50/P90 estimate,
structural or electrical assessment, or canonical finance input. The caller
must supply curves on one explicitly consistent density basis. No real project
data is included. The next resource sub-slice must bind actual aligned mast/
reference records, source admission, height-dependent uncertainty and frozen
chronological yield to the canonical resource chain. HH01 remains a separate
draft; no production imports or configuration changed.

Run explicitly:
`python -m pytest -q -p no:cacheprovider docs/research/hub_height_2074_resource/test_resource_method.py`.

No HOLD or reliance authority changes. Independent domain/assurance review
and exact-head owner merge approval remain outstanding.
