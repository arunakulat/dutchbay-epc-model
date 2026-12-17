# Editorial register projection (held preparation)

The opt-in projection indexes the 15 editorial register dispositions against the
existing DBAY-FRC-001 package artifact manifest. It does not create a second
evidence register or render a report. Every editorial ID must occur exactly once.
An artifact-bound row requires a canonical artifact ID and independently retained
matching digest. Held, pending and not-applicable rows carry a reason and no
artifact reference. The receipt always reports qualification as not evaluated.

The caller must verify actual artifact bytes, source authenticity, register-specific
content, applicability, VIS-01 semantic verification and independent authority
separately. A matching digest does not prove that the artifact contains the stated
register. The index is not an achieved grade, report GO or release authorization.
No defaults or canonical producer paths are changed.


## Opt-in consumption at the DBPL PDF edge (RW2-01)

The existing evidence-readiness input accepts a nested typed
**DbplEditorialPreparationInput**. Supply the canonical package, immutable
artifact bytes, existing assembly provenance, editorial projection, section
crosswalk, cold-start handover and independently retained digest pins.
The existing emitter verifies the package and byte payloads, calls the canonical
projection and scorecard, verifies selected artifact pins are included in
assembly provenance and binds any skeleton claim reference to its canonical
section. An editorial exclusion cannot replace a package applicability decision.

Only aggregated register/section dispositions, declared cold-start status,
blocker count and an editorial-input digest appear in the held DBPL PDF and
its evidence-readiness receipt. Private claim references, handover record IDs,
and blocker reasons are not rendered. A digest proves identity, not semantic
correctness; cold-start status is declared, not independent acceptance.
Without the optional input the existing presentation and receipt are unchanged.
No new emitter flag or financial execution path is introduced.
