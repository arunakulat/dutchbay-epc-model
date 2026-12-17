# Held advisory preparation (Report Writer RW2-03)

The standalone, opt-in preparation adapter calls the landed tariff legal-status
report builder, the canonical development-readiness and conditions-precedent
builders, and the disconnected Budget 2027 arithmetic screens. It does not
change a configuration, rerun a pipeline, authenticate evidence, add Budget
inputs to finance or lender emission, or authorize reliance.

```bash
python -m app.reports.held_advisory_preparation /private/scenario.yaml --scenario-name REGISTRY_KEY
# Optional: independently retained canonical resolved-config SHA-256 and typed private JSON.
python -m app.reports.held_advisory_preparation /private/resolved.yaml --scenario-name REGISTRY_KEY --expected-config-sha256 SHA256 --budget-request /private/budget-requests.json
```

Use the explicit registry key rather than inferring a project's legal tariff
status from a filename. The supplied YAML is read literally; it is not resolved
by Hydra. A matching pin confirms equality to the supplied config digest only,
not that the config was used by an effective run or independently qualified.

Budget JSON may provide any subset of `pal` (`LevyEvidence` fields),
`storage_capacity` (`StorageCapacityQuote` fields),
`upstream_schedule` (explicit assumed project COD and planned upstream
completion years), or `mpip` (stated total and annual allocations in million
LKR). Use decimal strings, ISO dates, actual booleans and integer years.
No missing request is replaced with a default or zero. Structurally invalid
requests are refused; screened but unsupported evidence remains refused with
no payload. Canonical producer results are held, even when computation succeeds.
These outputs are not tax eligibility, guaranteed storage revenue, grid
readiness, drawdown clearance or release authority.

Store the generated JSON privately. Do not commit scenario, evidence, or
generated report contents. Independently verify actual-source authority,
configuration lineage, numerical/visual parity and report acceptance separately.
