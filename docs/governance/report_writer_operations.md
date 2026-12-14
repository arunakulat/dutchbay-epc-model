# Report Writer operating procedure

Work item: [#2408](https://github.com/arunakulat/dutchbay-epc-model/issues/2408).
This is source-safe procedural guidance, not an authority source or an implemented workflow engine. AGENTS.md, GWTF, current owner decisions and the [feasibility contract](../FEASIBILITY_REPORT_CONTRACT.md) govern. Preserve existing HOLDs and distinct producer, consumer, reviewer and release responsibilities. No new run, appointment or publication authority is granted here.

## Eight-step preparation and qualification

### Step 01 — Recover owner decisions (RW-ITER-01)
Recover authorized source and decision records, verify manifests and supersessions. Record entity, field, unit, source locator/hash, decision scope, date, authority and unresolved conflicts. Distinguish screening, diagnostic, effective and superseded states. Missing authority means WITHHOLD, not zero.

### Step 02 — Reconcile synthetic assumptions (RW-ITER-01/03)
Inventory submitted and resolved configuration, overrides, omitted/default fields, native producer requests and transitive assumptions. Match by source hash, locator, scenario and entity, not numeric equality. Separate constants and derived results from owner decisions. Assign residuals to existing custodians; prepare source-bound proposals with alternatives, uncertainty and downstream impacts. Do not fabricate quotes or widen distributions mechanically.

### Step 03 — Owner consultation (RW-ITER-01/04)
Group meaningful proposals by material decision and dependencies. Record CONFIRM, REVISE, REJECT or DEFER against exact proposal identity and scope. Retain valid earlier decisions; do not proxy approval or treat it as technical/legal evidence. Material changes invalidate affected downstream receipts and approvals.

### Step 04 — Exact subject and G0 (RW-ITER-01/04)
The authorized producer builds immutable configuration and request artifacts, with current schema, exact head/tree, invocation and resolved configuration identities, source and input manifests, expected outputs and explicit omissions. A separately authorized diagnostic may use held assumptions for discovery; effective execution requires exact G0 acceptance. Never infer G0 from a programme-level approval.

### Step 05 — Execution and iterative discovery (RW-ITER-02/03/04)
Only the authorized runtime custodian executes. Request all supported applicable options using canonical interfaces; separate incompatible profiles and do not bypass guards. Record actual emitter outcomes, non-run reasons, observed module records, native hashes, input/output and cohort identities. Static reachability, successful exit and an option request are not execution proof. Inspect hidden defaults, discrepancies, units, source scope and missing outputs. Return newly discovered assumptions to Steps 02–04 and repeat authorized execution until qualified convergence. No arbitrary iteration cap or report-edge recalculation.

### Step 06 — Independent assurance and G1 (RW-ITER-05)
Require actual independent native-consumer parity, domain evidence, exact-subject assurance and owner selection of an eligible alternative (G1). Compare all applicable receipts to independently retained expectations. Missing material evidence, unsupported exclusion, unexplained synthetic value or mixed run remains held. Do not infer assurance from tests or approval from a report score.

### Step 07 — Report assembly and editorial QA
Obtain separate explicit Report Writer GO before substantive manuscript drafting. During held preparation maintain editable skeletons, claim/source and numerical placeholders, cross-volume consistency, visual rights, ESG and conditions-precedent registers. Use canonical section IDs from [taxonomy](../../config/feasibility_sections.yaml), the [master template](../GLOBAL_FEASIBILITY_REPORT_MASTER_TEMPLATE.md), existing DBPL and [report parity](../../.agents/skills/dutchbay-report-parity/SKILL.md). ANN-A documents definitions/formulae; ANN-B observed applicable execution; ANN-C approved effective decisions/configuration; ANN-C.SYN isolated synthetic references. Never substitute held values as effective. Review native-to-report parity, captions, units, numbering, limitations and rendered pages. Maintain one source of truth for each material claim.

### Step 08 — Exact report acceptance and release
Freeze the editable and rendered report objects, source/run identities, register dispositions and remaining limitations; obtain independent review against the exact report subject. Separate owner circulation/reliance authority from G0, G1, Report Writer GO, repository merge and successful rendering. No implicit release.

## Continuity and recovery

Keep a private versioned iteration register with run purpose/authority, input and output identities, owner decisions, changed assumptions, module dispositions, verifier and residuals. Preserve private masters and immutable manifests in authorized custody, never public Git. Record successor identity, actual readback, permitted scope and unresolved access blockers; acknowledgement is not independent acceptance. Maintain a predecessor knowledge inventory with canonical destination or justified private-only/superseded disposition. Generic code and fictional fixtures may be published only through normal review and source-safe intake. Cold-start qualification must independently demonstrate recovery without relying on predecessor chat memory. This procedure does not itself demonstrate that qualification.
