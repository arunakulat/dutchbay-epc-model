- **Outside callers can no longer switch scenario validation off (#2680).** `POST /run-pipeline`
  accepted `validation_mode: off`. With it, the lender case with its currency depreciation
  removed returned a project IRR of 6.2% instead of being refused. The endpoint and
  `app/services/pipeline_service.py` now accept only `strict` and say so in the refusal.
  `scripts/export_to_excel.py` ran with validation off and now runs `strict`. Requests that
  leave the field out, or send `strict`, are unchanged. `docs/ARCHITECTURE.md` lists the
  remaining internal uses. No model output changes.
