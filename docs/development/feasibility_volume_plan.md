# Proposed five-volume editorial intake

The existing five-volume delivery structure and ANN-A/B/C/C.SYN, REG and ESG
registers are mapped to the canonical feasibility taxonomy by
`config/feasibility_volume_plan.yaml`. The primary placements and cross-volume references reproduce the earlier
20-section editorial crosswalk (recovered and hash-verified in private custody).
The prior ANN umbrella position is proposed under ANN-B for the audit trail.
This is editorial planning, not an owner-approved effective allocation. Required exhibits, cross-references, visual and native producer
receipts remain to be supplied separately. ANN-C.SYN uses the file-safe part
identifier ANN-C-SYN.

Use `app.reports.feasibility_volume_plan.project_volume_inventory` with an
independently recovered resolved configuration. The module reads the plan,
checks its counts/order and exactly-once section coverage and valid, non-self/unique cross-references
against the canonical taxonomy, and reuses the existing coverage builder for declaration status.
Outputs include the configuration, logical taxonomy and plan digests, ordered
part IDs, titles, per-section source locators and explicit missing/invalid/draft
or declared dispositions. Every part requires independently authored content.
The module does not read or run the model, infer values, copy narrative into a
report, assert that a declaration is true, approve exclusions, or emit a PDF.

The RW assembler can use this inventory to prepare the external ordered
component expectation, supplying separately pinned content bytes from the same
fresh native run. Any changed allocation must be explicitly reviewed. Neither
the plan nor the resulting inventory self-certifies report completeness
against the external editorial mandate, evidence admission or report GO.
