# HH04b1 — committed paired-risk receipt consumer (#2074)

Research-only consumer of the pending joint-spv-committed-v1 receipt shape
observed in draft #2057 (0dea89fefd5def1bf8a8e0195f51a328e1a95ba4).
The producer is not merged. This adapter does not execute the joint producer,
admit wind data or compute consolidated NPV. Expected scenario, schedule,
population, receipt and ordered trial IDs must be bound independently upstream.
The common realized-driver identity and valuation evidence are caller-supplied;
this does not prove that actual driver matrices, shared cash flows, or cost
allocations match. Actual producer integration and source admission are gates.

Recompute paired marginal, union and intersection counts using canonical
noise-tolerant breach semantics, verify reported probabilities and weakest
normalized DSCR quantiles (not pooled DSCR), reject incomplete or altered
receipts, retain explicit failed/blocked engineering dispositions. Compare
externally supplied consolidated NPV and empirical union breach using the
canonical Pareto routine and a declared risk ceiling. Missing or incomparable
candidate data aborts; blocked feasible-search coverage withholds a best
candidate. These empirical fractions are not calibrated probabilities.

Synthetic serialized receipts only; no actual project run, canonical YAML,
KPI or production changes. All existing HOLDs remain. The pending producer
must be reconciled at its accepted head before use; full R3 and owner approval
remain outstanding. Tests:
`python -m pytest -q -p no:cacheprovider docs/research/hub_height_2074_joint_risk/test_joint_risk_method.py`.
