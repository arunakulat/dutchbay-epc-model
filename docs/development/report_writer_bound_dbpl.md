# RW2-08: held same-run DBPL binding

The binder is a post-run presentation consumer. It does not invoke the
model, infer project inputs, populate an absent annex, authorize the Report
Writer, or replace source authentication, evidence admission, numerical
surface parity, or independent qualification. It cannot make a historical
failed run valid. Use an independently established current strict scenario
and fresh successful native run only.

## Inputs

Prepare a private, independently authorized ordered component expectation
from the **complete** required report inventory. For the DutchBay + Blue
Whale Wind+BESS report, that inventory must contain all five volumes and
four annexes and any required registers. No part list is inferred from a
directory, and the binder cannot certify the supplied inventory is complete
against an external contract.

The expectation JSON has schema_id
`dutchbay.rw.held-bound-expectation.v1`, title, document_id,
scenario_name, native_summary_sha256, source_manifest_sha256, manifest,
assembly_id, assembled_at, assembler_version, and components (ordered
objects with part_id, kind, title, sha256). The manifest is precisely the
seven canonical run identity fields from analytics/run_identity.py, including
strict validation mode. Supply the expectation's SHA-256 from the independent
expectation custodian; deriving it from an untrusted bundle establishes no
authority.

Each named component is a single JSON file, named `<part_id>.json`, with
schema_id `dutchbay.rw.held-bound-component.v1`, part_id, kind (volume,
annex, or register), title, native_summary_sha256, manifest and blocks.
Blocks are source-located paragraph or heading (text, source), table
(caption, units, columns, rows, source), or figure (caption, alt,
png_base64, source). Tables must be rectangular; images must be bounded
single-frame PNG bytes. Text is escaped, not interpreted as HTML, and
images are embedded rather than retrieved. The native summary and source
manifest bytes are pinned separately; the source manifest is an opaque
pinned artifact, not independently authenticated by this consumer. The
native summary must record success, the same canonical run identity, and
resolved scenario configuration matching the config digest and name.

## Reproduce assembly

Using the governed interpreter and complete DBPL report stack:

```sh
python -m scripts.report_writer_bound_dbpl \
  --expectation /private/expectation.json \
  --expectation-sha256 "$INDEPENDENT_EXPECTATION_SHA256" \
  --native-summary /private/summary.json \
  --source-manifest /private/source-manifest.json \
  --components-dir /private/components \
  --output /private/new-held-report.pdf
```

All paths are existing private, regular files (except the new output). The
component directory may contain only exact expected component JSON files.
No hardcoded project values, no output overwrite, no model execution.
The binder re-reads inputs before exclusively publishing a staged PDF.

The canonical DBPL core prints once, producing a contents page with linked
page counters, component bookmarks, repeated F-5 HOLD caveats, source
locators and one canonical assembly-provenance attachment. The attachment
binds the exact component, expectation, source manifest and native summary
bytes; the symbolic original run ID identifies native summary bytes, not a
producer-issued UUID. The verifier resolves named links, compares printed
contents page numbers against bookmark pages, checks contiguous component
ranges, text geometry and canonical attachment bytes. It refuses missing,
extra or mixed parts and invalid print navigation before output. Standard
output is a JSON receipt with the exact PDF hash, page ranges, input
identity and explicit non-acceptance flags.

This is structural/byte/run-identity verification. It is **not** proof that
every narrative, numerical cell, chart or cited source is true or complete.
Qualify those independently, compare native numeric/workbook/report
surfaces, inspect every rendered page for visual and content parity, and
retain the owner/independent HOLDs. Only actual fresh-run evidence may be
used for the requested internal engineering PDF.
