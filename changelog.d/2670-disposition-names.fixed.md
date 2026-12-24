`scripts/steward_dispositions.py` stops before its first write if the journal, the register and
the search index share a file name, because one backup would replace another (#2670). Governance
tooling only; no model output changes.
