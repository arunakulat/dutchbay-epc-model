- **Owner-isolated job audit read routes & bounded rotation (`#788`)** — added
  config-driven size rotation (`jobs_audit.max_audit_ledger_bytes` /
  `DUTCHBAY_JOBS_AUDIT_MAX_BYTES`) to `JobAuditLedger` under exclusive `flock` with
  `O_NOFOLLOW` symlink rejection on both `.jsonl` and `.jsonl.1`, `0o600` file modes,
  and newest-first cross-rotation `entries(owner=..., limit=..., job_id=...)` reads;
  exposed authenticated, owner-isolated `GET /v1/jobs/audit` (bounded by
  `jobs_audit.default_audit_read_limit` / `max_audit_read_limit`) and
  `GET /v1/jobs/audit/{job_id}` (non-leaking `404` across unknown and foreign jobs,
  `503` when `DUTCHBAY_JOBS_AUDIT_LOG` is disabled) before `GET /v1/jobs/{job_id}`.
