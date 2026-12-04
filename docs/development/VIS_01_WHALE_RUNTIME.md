# VIS-01 integrated WHALE candidate — runtime use and limitations

Work item #2156; R3. Candidate only. The specification draft #2157 remains separate.
No model computations or source admission are performed here. Owner-specific policy is private
and supplied through the existing authorized assembly boundary, never committed to public Git.

## B–E in one capability

The strict VisualSettings contract lives in analytics/visual_settings.py; VisualPolicy,
Catalogue, SourceAsset, Figure, Decision and VisualManifest live in
app/reports/visual_augmentation.py. The lightweight settings boundary keeps preflight
independent from the report model. The normalized catalogue
may contain separately reviewed EIA, map, engineering and PR assets. Every original and
asset file is root-relative and digest checked; only verified, rights-cleared and
sensitivity-cleared assets are selected. A historical source is conspicuously labelled.
No source SVG or remote URL is loaded. Raster evidence is decoded and re-encoded as PNG.
No automatic source admission or automatic redaction authority is implied.

The candidate searches admitted catalogue records by request tags and stable priority.
It creates six original conceptual vector diagrams and three same-context chart families
(net AEP exceedance bars, project/equity IRR bars, published schedule DSCR line). Exact plotted
values, unit, time/basis and originating manifest digest are retained. Missing values fail
closed, not zero. Concept graphics are labelled illustrative, not engineering results.

A policy maps existing canonical section IDs and volume roles to explicit document slots.
The combined lender report currently exposes executive, engineering, energy, returns and ESG
slots; conditionally absent source sections are not fabricated. The generic
augment_documents() seam accepts the actual private multi-volume assembler's documents
and explicit anchors. It returns amended documents and an immutable local bundle with
manifest, assets, cross-references and dispositions. Canonical lender HTML and DBPL PDF
use the existing emitter and print core; there is no parallel PDF renderer.

## Run configuration

In the run-level conf, lender_report.visuals is null by default. A non-null mapping accepts
enabled (true/false/null), root (authorized local directory), policy_path (root-relative),
policy_sha256 (exact lower-case SHA-256). True requests augmentation explicitly; false
disables; null follows emit_all only if an admitted policy is provided. An explicit
visual request requires an active lender report and its print stack. The existing
emit_lender_report switch is the parent emitter, so this is not a duplicate CLI or
a separate finance pipeline. Optional auto-mode failure is explicitly recorded.
Runtime status is in lender_report.visuals, with the manifest path/digest, distinct
assembly identity and actual placement coverage. Source policies bind the effective
configuration SHA and scenario variant; the caller provides actual originating run
manifest and canonical context. Use a freshly checked owner policy, not a stale snapshot.

See strict contract classes for the JSON shape; synthetic examples are constructed in
tests/app/test_visual_augmentation.py. No default source path, rights or project assumptions.

## Remaining qualification

Raw OCR/visual-assets inventory and PR artifacts must first be normalized into the
admitted catalogue with exact reviewed derivatives, source identities and rights.
This candidate does not automatically crawl remote PRs, extract PDF crops, perform OCR,
or invoke an external image generator. Such adapters require separately qualified
source handling and explicit permission; they are not silent fallbacks. Three chart
families and six concepts are a baseline, not comprehensive coverage of every desired
engineering, financial, ESG or optimization visualization.

Synthetic five-document placement and the actual combined report emitter are exercised;
the real private five-volume assembly, current optimized design/constraints and evidence
are not available in public test fixtures and require authorized integration and exact
report-object review. Actual figure admission, independent chart oracle, accessibility,
print-scale visual inspection, specialist R3 domain/assurance and all reliance/approval
gates remain mandatory. No project execution, release, or HOLD change.
