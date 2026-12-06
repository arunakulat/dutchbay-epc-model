- **Opt-in DBPL feasibility evidence-readiness annex (#2120).** Added strict literal-Boolean
  `lender_report.dbpl.evidence_readiness.enabled` (default `false`, never implicitly enabled by
  `emit_all`) and the fail-closed `app/reports/dbpl_evidence_readiness.py` projection embedded at
  the DBPL PDF output boundary (`to_dbpl_print_html` / `emit_lender_report_from_pipeline`). When
  omitted or `false`, existing HTML and DBPL print-input HTML outputs remain byte-identical. When
  `true`, validated run, scenario config, `#2191` assembly provenance, canonical 20-section
  artifact bindings (`byte_verified` vs `metadata_only` and explicit
  `missing`/`not_run`/`deferred` dispositions), review state, CPs/gaps, restricted-source
  filtering, and surviving `F-5`/`#1110`/`v15.6.1` HOLDs are projected without re-running
  evaluations, inventing KPIs, escalating grades, or resolving approvals. No KPI changes.
