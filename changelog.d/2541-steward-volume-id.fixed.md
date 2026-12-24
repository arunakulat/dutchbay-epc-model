STEWARD backup, watchdog and semantic ingest no longer stop when macOS gives their disk a new
device number at restart. They accept it only if the inode and the permanent volume UUID still
match (#2541). Backup and watchdog need the new optional `journal_volume_uuid` setting.
Governance tooling only; no model output changes.
