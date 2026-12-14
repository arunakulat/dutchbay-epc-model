# Runtime configuration lineage audit (#2403)

Read-only, opt-in G2.01 consumer of a caller-pinned submitted YAML and retained
native summary. Use the governed interpreter from the repository root:

```sh
python -m scripts.runtime_config_lineage --submitted-yaml /absolute/input.yaml \
  --summary /absolute/summary.json --expectation /absolute/expectation.json
```

The expectation is independently obtained JSON, schema
`dutchbay.runtime-config-lineage-expectation.v1`, with required
`schema_id`, `submitted_yaml_sha256`, `summary_sha256`,
`resolved_config_sha256`, and `invocation_config_sha256`.
Each digest is lowercase hexadecimal SHA-256. Do not obtain a trusted pin
only from the artifact being verified.

The audit reuses the canonical resolved config hash; distinguishes submitted
file bytes, submitted parsed config, resolved configuration and invocation
claims. It verifies the retained invocation claim against the caller pin but
does not reconstruct or attest the invocation payload or prove which override
caused a change. A typed path array distinguishes map keys from sequence
indices, and null, false, zero, integral float, string and empty collections
from missing fields. Field changes are exact typed comparisons. Restrictive
consumer parser refuses duplicate/non-string keys, YAML aliases/anchors,
non-JSON scalar types, nonfinite values and excessive size/depth. It is not
the production scenario loader and may refuse otherwise valid YAML layouts.

Result JSON v1 on stdout contains observed configuration values; keep it
private where the inputs are restricted. No writes to scenarios or effective
config, no assumption approval, no owner authority inferred, no financing
admission or new model execution. Owner-decision binding, approved overrides,
MC-band qualification and seven missing emitter requests remain separate
follow-on work. Generated material is not committed.
