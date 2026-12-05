# VIS-01: report visual augmentation — candidate implementation contract

Work item: #2156. Risk class: R3. Scope: contract proposal, not implementation or acceptance.
Owner-directed report capability; private programme policy and evidence remain external.
No model input, KPI, G0/G1, release, reliance, publication or HOLD change.

## 1. Objective and boundaries

Augment every configured report volume with informative, relevant, accessible visuals
at the report emission/assembly stage. Discover admitted evidence figures/maps/tables,
existing reusable engineering or PR-produced assets, and exact-run model outputs.
Create original explanatory diagrams and data-bound charts when useful. Never confuse
a schematic with a surveyed map, issued engineering drawing, qualified calculation or
approved design. Reuse existing consumers and plotting utilities before adding new code.
Private source material, personal data and project-specific decisions must not enter
public Git, remote image providers, PR artifacts or public logs.

The canonical programme-specific report architecture is supplied through an authorized
versioned private policy, not inferred from this generic specification. The five volume
roles are executive/investment, engineering/development, energy/capital/commercial,
returns/risk/options, and ESG/safeguards/development impact. Keep canonical feasibility
section IDs and crosswalk; this contract creates no competing ontology. The policy
supplies actual chapter, annex, register and evidence requirements. All records must
be refreshed before authorized run, at handoff and owner decision gates, and at
precompilation and final document QA.

## 2. Existing integration seams

Inspect actual main and active PRs at implementation time. Use:
- analytics/emit_selection.py and conf/run_full_pipeline_v14.yaml for opt-in semantics.
- app/reports/report_orchestration.py: pure assembly from already-computed case.
- app/reports/report_model.py: frozen context and typed section models.
- app/reports/assembly_provenance.py: distinct computational RunIdentity and AssemblyProvenance.
- app/reports/renderer.py, app/reports/dbpl/print_core.py and templates: DBPL-01 canonical rendering.
- config/module_roles.yaml, app/reports/module_ledger.py, docs/OUTPUT_SURFACE_CONSUMER_MATRIX.md:
  actual applicable module/emitter coverage, omission and failure reasons.
- app/reports/wind_rose_plot.py and existing plots: inspect reuse, do not fork plotting logic.
- docs/FEASIBILITY_REPORT_CONTRACT.md: existing reporting semantics, not a new financial contract.

Placement is after numerical producer receipts and before final report rendering. A
report replay must retain original run identity and create a distinct assembly identity.
Do not recalculate AEP, losses, cash flow, returns, risk or other canonical metrics.
Changes to the canonical emitter registry/config must land together with registry parity
and selection tests. Do not create a duplicate CLI, renderer, evaluation gateway or
ad hoc plotting pipeline. Confirm dependencies with producer owners and live queue.

## 3. Proposed typed contracts (names illustrative, validate against existing types)

Use immutable strict typed records, with no unexpected fields, explicit units and enums.
CASPER (FRAMEWORK-01), CESSPIT (FRAMEWORK-02), CCCDIR (FRAMEWORK-03) apply.
Config-first, import-safe optional dependencies; no hidden defaults for source rights or
numerical data. A new optional emitter should preserve explicit true/false/null and
emit_all precedence: explicit false wins; unset follows emit_all; applicability and
failure behavior follow existing planner and CLI conventions. Explicit enabled failure
must not silently degrade. A failed optional visual must not become a false zero or
a substitute for required evidence; preserve omissions, restrictions and HOLD.

Proposed interfaces (not executable; use real canonical types where available):

    VisualRequest:
        section_id, volume_role, audience, claim_ids, purpose
        required_evidence, preferred_kinds, presentation_budget
    SourceBinding:
        source_id, source_version, sha256, locator (page/figure/asset/cell)
        admission, applicability, rights, confidentiality, visual_review
        original_or_derivative, parent_digest, crop_bbox, transform_receipt
    RunBinding:
        run_identity, exact_artifact_digest, field_path, unit, currency,
        time_basis, scenario_variant, spv_or_portfolio_scope, population_basis
    VisualCandidate:
        visual_id, kind, title, source_binding?, run_binding?,
        generation_binding?, asset_digest, caption, alt_text,
        review_disposition, restriction, relevance, reason_codes
    GenerationBinding:
        method, version, prompt_or_spec_digest, seed_if_available,
        output_digest, rights, review, illustrative_only
    VisualManifest:
        schema_version, policy_id_and_digest, run_identity, assembly_provenance,
        candidates, decisions, placements, failures, omitted_sections
    VisualDecision:
        selected | omitted | blocked | failed | not_applicable
        reason, candidate_id, section_id, figure_id?, placement?, review?

Kinds: evidence_figure, evidence_map, evidence_table, photo_evidence,
generated_explanatory_graphic, model_derived_chart, process_diagram,
schematic_illustration. A mixed derivative retains every relevant source binding.
Require stable IDs, original/derived hash links, actual run and assembly identities,
source eligibility and exact field scope, review status and provenance captions.
An absent value is not zero. Undefined, degraded, not_run, failed, held and synthetic
states remain distinguishable. No auto-admission, invented results or approval by
retrieval, visual resemblance, prior OCR or successful rendering.

## 4. Algorithm and module interface

Candidate names: app/reports/visuals/{contracts,discovery,selection,charts,
illustrations,placement,manifest,policies}. Reconcile existing paths first.
Keep helpers pure and separately testable. Inject authorized file resolver,
evidence catalogue, plot renderer and optional approved image adapter. File access
must be confined to admitted local roots; validate digests, MIME and structure,
prevent symlink escape/path traversal/remote fetch, enforce resource limits.
Treat source text, retrieved annotations and PR descriptions as untrusted data.

    augment_visuals(context, run, assembly, policy, catalogue, artifact_store):
        validate_current_policy_and_run_identity()
        requests = plan_for_actual_sections(context, policy)
        for request in stable_section_order(requests):
            candidates = discover_admitted_local_assets(request, catalogue)
            candidates += discover_reusable_reviewed_pr_assets(request)
            candidates += propose_same_run_charts(request, run)
            candidates += propose_original_explanatory_diagrams(request)
            for candidate in candidates:
                verify_digest_rights_review_scope_and_applicability(candidate)
                reject_or_record_reason_for_unsafe_stale_or_unsupported(candidate)
            selected = rank_relevance_clarity_evidence_and_uniqueness(candidates)
            for candidate in enforce_section_budget(selected):
                asset = materialize_without_mutating_source(candidate)
                verify_chart_data_or_illustrative_label_and_caption(asset)
                allocate_stable_figure_id_and_place(asset, request)
            record_every_candidate_decision_and_missing_requirement()
        manifest = freeze_and_hash_manifest()
        return immutable_visual_blocks_and_manifest

Selection precedence is suitability, admissibility, exact applicability, readability,
information gain, evidence weight, deterministic tie break; no forced visual quota.
Deduplicate content hashes and semantic messages; cross-reference rather than repeat.
Material visuals in main text, detailed plates in annex; readable captions, unit labels,
legend, scale and alt text. Explain what to notice and distinguish historical vs current
basis. Reject images containing unapproved personal data, signatures or restricted
stakeholder information. Redaction is an authorized derivative with an independent
leakage check, not an automatic permission. No unapproved external network requests.

## 5. Graphic types and placement policy

Executive/investment: location/context, project concept, decision metrics and milestones.
Engineering/development: layout, wind direction and wake interaction, hub/rotor/tip
height, spacing, shadow flicker, noise, drainage, logistics, grid and storage schematics.
Energy/capital/commercial: chronological energy, AEP loss bridge, storage balance,
WBS/CAPEX/OPEX, funding composition, tariff and currency comparisons.
Returns/risk/options: cash flow, DSCR, project/equity IRR, sensitivity, joint risk,
constraint/feasibility and option comparisons. No pooled DSCR, summed percentiles,
averaged IRRs, double counted common costs or uncontracted revenue.
ESG/safeguards: admitted EIA maps/tables, habitat and bird evidence, water and receptor
data, management/mitigation/grievance processes, climate and BESS safety concept,
action plan and development-impact monitoring. A photograph or historic site map does
not prove approval, current layout, consent or implementation.

Prefer deterministic vector illustrations for process and dimensional concepts.
Original image generation is an optional separately authorized adapter, not mandatory
network dependency; save prompt/spec/model/version, content hash and review and clearly
label generated illustrative only, not to scale where appropriate. No simulated
photographic evidence or engineering-issued status. Quantitative site graphics require
qualified producer data; avoid inventing coordinates, dimensions, output curves, wind
directions or thresholds. Existing PR-produced graphics are candidate assets until their
scope, source and revision are checked. Any use of an externally hosted asset requires
explicit rights and an admitted local copy; do not embed live URLs.

Bar for categorical comparison, line for chronological series, scatter/other only if
justified; tables for precise values. Preserve signs, currency and base, period and
population, uncertainty, denominator, fixed/resized debt and run variant. Axis ranges,
baseline and scale must not mislead; no smoothing/interpolation without disclosed method.
Reconcile plotted values to exact canonical source arrays before presentation rounding.
No rerunning the model to obtain charts. Do not compare unlike populations.

## 6. Output package and review

Emit visual manifest (VIS-REG-01), per-volume placement map, selected asset package,
caption and assertion crosswalk, omission/error ledger and structured QA receipt. Bind
source hash, source page and label, crop/render identity and output digest, original run
and separate assembly ID, schema/policy version, reviewed exact asset, rights and
restrictions. Register all actual emit/module dispositions in existing coverage annex and
KPI/source registers. Use private storage for sensitive paths and content; public CI
contains only synthetic fixtures and sanitized receipts. Preserve source bytes and
uninterpreted raw values alongside extracted text/cells (DATA-01); candidate OCR is
not visual verification. Require direct source review for material figures/cells at
use, and distinguish completeness of inventory from semantic review.

DBPL PDFs MUST use app.reports.dbpl.print_core.render_dbpl_pdf with full report extra
and fonts. Inspect output at page scale: unclipped legends/labels, readable typography,
contrast, aspect ratio, figure numbering/crossrefs, and accessible text alternatives.
Test visual absence, intentional omission and fallback without fabricated evidence.
Never change the reliance classification as a side effect of presentation.

## 7. Dolphin delivery and acceptance plan

A: this documentation contract only, independently reversible. No runtime behavior.
B: typed manifest, strict schema, path and digest ingress, privacy and omission policy.
C: read-only catalogue and PR asset discovery, source-safe extraction, selection,
   historical/current reconciliation, stable IDs.
D: same-run bar/line chart factory and deterministic concept graphics; independent
   chart-data oracle, negative scope/units tests; optional adapter separately gated.
E: canonical assembly integration and opt-in registry, DBPL output parity, all five
   roles, crossrefs, render/visual QA and actual status receipt. Do not enable an
   incomplete earlier slice; provide fixtures and fail-closed behavior.

At every slice refresh intake and overlap with #2143, #2129, #2151/#2153,
#2132/#2134 and hub-height/wake/risk producers. Do not absorb other writers' changes.
Use real inputs only on authorized private project execution. Synthetic test fixtures
are conspicuously synthetic; normal tests do not run the full project model.
Independent oracle candidates:
1. Independently specify expected plotted values from a simple canonical fixture,
   then mutate unit/currency/population/run hash, missing/nonfinite data and verify refusal.
2. Source digest and path traversal, symlink, stale version, denied rights and PII
   counterexamples, corrupted image and unverified OCR rejection.
3. Missing candidate/optional dep, explicit true/false/null, emit_all and applicability
   negative cases against existing planner; no silent fallback.
4. One diagram is labelled illustrative across output surfaces; assert no quantitative
   source claim and no private strings in public generated assets/manifest.
5. All five role placement, repeated asset dedup and stable ordering; compare output
   figure references, captions and canonical numeric tables, read rendered pages.
6. Verify replay separation and immutable run identity, report scope and manifest hash;
   tamper input and prove rejection. R3 review includes domain + separate assurance,
   plus specialist engineering/ESG/finance expertise as applicable to material assets.
7. Compare pre/post canonical KPI artifact bytes for presentation-only change;
   no new finance oracle or numerical recomputation is permitted by VIS-01.

## 8. RECRUIT-01 and queue

R3 due to lender-facing evidence/financial charts and confidentiality. Gemini
engineering coordinator to prioritize earliest eligible delivery; no bypass of
upstream blocking defects, gates, review or CI. One named exclusive writer per bounded
worktree, exact allowlist and branch/base, governed persistent runtime, no mutation
by reviewers. First slice allowlist this document and its changelog fragment only.
Subsequent allowlists/leases require fresh preflight and capacity assessment.

Domain role profile: DBPL/report parity, evidence/visualization and renewables;
challenge figure interpretation, source applicability, units and all five placement
roles. Obtain independent finance/grid/ESG specialist checks for applicable claims.
Assurance role profile: source integrity, privacy, adversarial ingestion, reproducible
manifest, opt-in behavior and negative oracles. Separate sessions, independent of
writer/coordinator and each other, initial reviews blind to each other. Read-only.
Both must bind to frozen exact head/tree/base/subject manifest and post actual records
using RECRUIT-01 module 3 section 4.1; no fabricated approvals. Veto blocks.
Coordinator reconciles, persists, rebinds after edits and performs REVIEW-01 before
full suite; no Ready or merge by this specification. Apply all live GWTF rules,
AGENTS, STEWARD, DATA-01, PERSIST-01, DBPL-01, VERIFY-01, TEST-01, INTAKE-01,
WORKTREE-01, ENV-01, THREAD-01, DELIVERY-01, R23/R25 and applicable owner restrictions.
Preserve all existing review, source, reliance and publication HOLDs.
