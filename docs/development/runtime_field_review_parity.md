# Held runtime field-review parity

G2.02b.1 compares a pinned v1 runtime-config-lineage profile bundle (profiles with case and result) with a pinned historical leaf review JSON array. Run:

```sh
python -m scripts.runtime_field_review_parity --lineage /private/lineage.json --review /private/review.json --lineage-sha256 "$LINEAGE_PIN" --review-sha256 "$REVIEW_PIN"
```

Pins must be obtained independently of the artifact under inspection. Strict scalar observation comparison preserves Boolean, integer, float and null identity; historical screening target comparison permits integer/float numerical equivalence only. The legacy dotted/index notation is supported only for unambiguous alphanumeric, underscore and hyphen keys, and scalar leaves. Unsupported paths/layouts refuse. Checks full observation census, recorded screening match/discrepancy, separate blended-proxy target shape, and no effective admission. Source labels are not exact source bindings; target semantics, units, excerpts, supersession, legal authority and actual approval are not certified. No project values or outputs committed. This standalone consumer uses the versioned #2431 JSON contract, not an import dependency on an unlanded branch. Private input paths and values stay outside Git.
