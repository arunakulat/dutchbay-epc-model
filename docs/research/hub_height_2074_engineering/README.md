# HH03 — Engineering constraints and native-currency CAPEX screen (#2074)

Research-only calculation: absolute tip elevation and conservative static
ground clearance use explicitly supplied allowances on a common vertical
datum. The caller supplies required external constraint dispositions, including
OEM structural/load suitability, geotechnical and logistics checks, permits,
noise, flicker, avifauna and utility constraints when applicable. No claim is
made that a geometric pass proves structural or environmental suitability.

A candidate/baseline cost comparison requires the same declared physical
asset/component scope and price basis. Shared items occur once. Missing,
duplicate, invalid and mismatched-currency lines fail closed. Totals and deltas
remain separated by currency; no FX, escalation, depreciation, IDC or finance
calculation is duplicated here. Scope changes require a separately reviewed
bridge; the code cannot infer completeness of a caller's declared WBS.

No actual project evidence, cost curves, structural certification, complete E&S
assessment or production WBS integration is supplied. The draft supports HH03
but does not complete it. Synthetic tests exercise arithmetic and refusals;
they do not validate OEM or engineering limits. No canonical YAML/KPI change.
F-5, #1110 and v15.6.1 remain. Independent review and owner merge approval
are outstanding.

Run explicitly:
`python -m pytest -q -p no:cacheprovider docs/research/hub_height_2074_engineering/test_engineering_method.py`.
