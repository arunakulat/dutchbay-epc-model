Added `scripts/steward_dispositions.py`, which backs up, ingests, rehearses and records a
ledger of semantic dispositions, reads every verdict back and can undo a run, with the public
ledger of 23 December 2026 and a runbook (#2670). It takes the journal, the register and the
search index from the STEWARD settings file. Governance tooling only; no model output
changes.
